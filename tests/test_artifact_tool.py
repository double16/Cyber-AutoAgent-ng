import ast
import asyncio
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from modules.handlers.tool_router import ToolRouterHook
from modules.tools.artifact import (
    ARTIFACT_DIRECTORY_LISTING_LIMIT,
    ARTIFACT_MAX_BYTES_PER_READ,
    ARTIFACT_MIN_BYTES_PER_READ,
    ARTIFACT_READ_OVERLAP_GUARD_MARKER,
    ARTIFACT_READ_POLICY_VIOLATION_MARKER,
    ARTIFACT_READ_REPEAT_GUARD_MARKER,
    artifact_max_bytes_for_context_window,
    artifact_review_metadata,
    create_artifact_reader,
    create_artifact_searcher,
    create_bounded_artifact_reader,
    create_bounded_artifact_searcher,
    resolve_operation_artifact_path,
    resolve_tool_result_max_chars,
)

READ_ARTIFACT = create_artifact_reader(48_000)
SEARCH_ARTIFACT = create_artifact_searcher()


def test_artifact_read_and_search_tools_have_separate_schemas():
    read_schema = READ_ARTIFACT.tool_spec["inputSchema"]["json"]["properties"]
    search_schema = SEARCH_ARTIFACT.tool_spec["inputSchema"]["json"]["properties"]

    assert READ_ARTIFACT.tool_name == "read_artifact"
    assert {"start_line", "max_lines", "start_byte", "max_bytes"} <= read_schema.keys()
    assert "search_pattern" not in read_schema
    assert SEARCH_ARTIFACT.tool_name == "search_artifact"
    assert {"search_pattern", "match_offset", "max_matches"} <= search_schema.keys()
    assert "start_line" not in search_schema
    bounded_schema = create_bounded_artifact_searcher(max_searches=1).tool_spec["inputSchema"]["json"]["properties"]
    for schema in (search_schema, bounded_schema):
        assert schema["context_lines"]["minimum"] == 0
        assert schema["context_lines"]["maximum"] == 20
        assert "0 through 20" in schema["context_lines"]["description"]
        assert schema["context_lines"]["default"] == 2
        assert schema["max_matches"]["minimum"] == 1
        assert schema["max_matches"]["maximum"] == 50
        assert schema["max_matches"]["default"] == 25
        assert "1 through 50" in schema["max_matches"]["description"]


def test_search_artifact_context_range_accepts_twenty_inclusive(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("needle\n", encoding="utf-8")
    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        assert "'match_count': 1" in SEARCH_ARTIFACT("evidence.txt", "needle", context_lines=0)
        assert "'match_count': 1" in SEARCH_ARTIFACT("evidence.txt", "needle", context_lines=10)
        assert "'match_count': 1" in SEARCH_ARTIFACT("evidence.txt", "needle", context_lines=20)
        with pytest.raises(ValueError, match="context_lines must be between 0 and 20"):
            SEARCH_ARTIFACT("evidence.txt", "needle", context_lines=21)
        with pytest.raises(ValueError, match="context_lines must be between 0 and 20"):
            SEARCH_ARTIFACT("evidence.txt", "needle", context_lines=-1)


@pytest.mark.parametrize("bounded", [False, True])
def test_search_artifact_returns_twenty_lines_before_and_after_match(tmp_path: Path, bounded):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("before\n" * 20 + "needle\n" + "after\n" * 20, encoding="utf-8")
    searcher = create_bounded_artifact_searcher(max_searches=1) if bounded else SEARCH_ARTIFACT
    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = ast.literal_eval(searcher("evidence.txt", "needle", context_lines=20))
    assert [line["line"] for line in result["matches"][0]["context"]] == list(range(1, 42))


def test_search_artifact_match_limit_boundaries_and_validation(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("needle\n" * 51, encoding="utf-8")
    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        minimum = ast.literal_eval(SEARCH_ARTIFACT("evidence.txt", "needle", max_matches=1))
        maximum = ast.literal_eval(SEARCH_ARTIFACT("evidence.txt", "needle", max_matches=50))

        assert len(minimum["matches"]) == 1
        assert minimum["match_limit_reached"] is True
        assert len(maximum["matches"]) == 50
        assert maximum["match_limit_reached"] is True
        with pytest.raises(ValueError, match="max_matches must be between 1 and 50"):
            SEARCH_ARTIFACT("evidence.txt", "needle", max_matches=0)
        with pytest.raises(ValueError, match="max_matches must be between 1 and 50"):
            SEARCH_ARTIFACT("evidence.txt", "needle", max_matches=51)


def test_artifact_page_budget_scales_with_context_window_and_clamps():
    assert artifact_max_bytes_for_context_window(1) == ARTIFACT_MIN_BYTES_PER_READ
    assert artifact_max_bytes_for_context_window(48_000) == 19_200
    assert artifact_max_bytes_for_context_window(1_000_000) == ARTIFACT_MAX_BYTES_PER_READ


def test_tool_result_max_chars_converts_context_tokens_to_characters():
    assert resolve_tool_result_max_chars(40_000) == 16_000
    assert resolve_tool_result_max_chars(40_000) == 16_000
    assert resolve_tool_result_max_chars(100_000) == 30_000
    assert resolve_tool_result_max_chars(40_000, "12000") == 12_000
    assert resolve_tool_result_max_chars(40_000, "invalid") == 16_000
    assert resolve_tool_result_max_chars(40_000, "0") == 16_000


@pytest.mark.parametrize(
    ("context_window_tokens", "error_type"),
    [(0, ValueError), (-1, ValueError), (True, TypeError), ("48000", TypeError)],
)
def test_artifact_page_budget_rejects_invalid_context_window(context_window_tokens, error_type):
    with pytest.raises(error_type, match="positive integer"):
        artifact_max_bytes_for_context_window(context_window_tokens)


def test_read_artifact_returns_bounded_lines(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = READ_ARTIFACT("evidence.txt", start_line=2, max_lines=2)

    assert "'content': 'two\\nthree'" in result
    assert "'total_lines': 4" in result


def test_search_artifact_supports_literal_and_regex_context(tmp_path: Path):
    artifact = tmp_path / "bundle.js"
    artifact.write_text("zero\nTOKEN=abc\none\nTOKEN=def\n", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        literal = ast.literal_eval(
            SEARCH_ARTIFACT(
                "bundle.js",
                search_pattern="TOKEN=",
                context_lines=1,
            )
        )
        regex = ast.literal_eval(
            SEARCH_ARTIFACT(
                "bundle.js",
                search_pattern=r"TOKEN=[a-z]+",
                search_regex=True,
                context_lines=0,
            )
        )

    assert literal["match_count"] == 2
    assert literal["matches"][0]["line"] == 2
    assert literal["matches"][0]["context"][0]["line"] == 1
    assert regex["regex"] is True
    assert [match["line"] for match in regex["matches"]] == [2, 4]


def test_bounded_artifact_search_scans_full_file_and_paginates_matches(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "source.map"
    artifact.write_text("first\nneedle\nthird\nneedle\nfifth\n", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_searcher(
            max_searches=2,
            allowed_artifact_refs=["artifact:artifacts/source.map"],
            max_searches_per_artifact=2,
        )
        first = ast.literal_eval(
            reader(
                "artifact:artifacts/source.map",
                search_pattern="needle",
                max_matches=1,
            )
        )
        second = ast.literal_eval(
            reader(
                "artifact:artifacts/source.map",
                search_pattern="needle",
                max_matches=1,
                match_offset=first["next_match_offset"],
            )
        )
        invalid_reader = create_bounded_artifact_searcher(
            max_searches=1,
            allowed_artifact_refs=["artifact:artifacts/source.map"],
        )
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_POLICY_VIOLATION_MARKER):
            invalid_reader(
                "artifact:artifacts/source.map",
                search_pattern="[",
                search_regex=True,
            )

    assert [match["line"] for match in first["matches"]] == [2]
    assert [match["line"] for match in second["matches"]] == [4]
    assert first["match_count"] == second["match_count"] == 2
    assert first["scanned_lines"] == second["scanned_lines"] == 5
    assert first["next_match_offset"] == 1
    assert second["next_match_offset"] is None


def test_search_artifact_finds_late_match_past_read_page_limits(tmp_path: Path):
    artifact = tmp_path / "large.txt"
    artifact.write_text("\n".join([*(f"line {number}" for number in range(1, 2000)), "needle"]) + "\n")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = ast.literal_eval(
            SEARCH_ARTIFACT(
                "large.txt",
                search_pattern="needle",
            )
        )

    assert [match["line"] for match in result["matches"]] == [2000]
    assert result["scanned_lines"] == 2000
    assert result["eof"] is True


def test_search_artifact_preserves_match_in_oversized_line_with_bounded_output(tmp_path: Path):
    artifact = tmp_path / "bundle.js"
    artifact.write_text("x" * 2000 + "needle" + "y" * 2000 + "\n", encoding="utf-8")
    searcher = create_artifact_searcher(max_output_chars=500)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        output = searcher("bundle.js", search_pattern="needle", context_lines=0)

    result = ast.literal_eval(output)
    assert len(output) <= 500
    assert result["match_count"] == 1
    assert result["matches"][0]["line"] == 1
    assert "needle" in result["matches"][0]["content"]
    assert result["matches"][0]["match_column"] == 2001
    assert result["matches"][0]["content_truncated"] is True
    assert result["next_match_offset"] is None


def test_search_artifact_output_limit_pages_without_empty_match_loop(tmp_path: Path):
    artifact = tmp_path / "bundle.js"
    artifact.write_text(("x" * 1000 + "needle" + "y" * 1000 + "\n") * 2, encoding="utf-8")
    searcher = create_artifact_searcher(max_output_chars=500)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        first = ast.literal_eval(searcher("bundle.js", search_pattern="needle", context_lines=0))
        second = ast.literal_eval(
            searcher("bundle.js", search_pattern="needle", context_lines=0, match_offset=first["next_match_offset"])
        )

    assert [match["line"] for match in first["matches"]] == [1]
    assert first["next_match_offset"] == 1
    assert [match["line"] for match in second["matches"]] == [2]
    assert second["next_match_offset"] is None


def test_search_artifact_rejects_limit_too_small_for_match_metadata(tmp_path: Path):
    (tmp_path / "evidence.txt").write_text("needle\n", encoding="utf-8")
    searcher = create_artifact_searcher(max_output_chars=40)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match="too small for a matching excerpt"):
            searcher("evidence.txt", search_pattern="needle", context_lines=0)


def test_search_artifact_paging_returns_empty_after_last_match(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("needle\nother\n", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = ast.literal_eval(
            SEARCH_ARTIFACT(
                "evidence.txt",
                search_pattern="needle",
                match_offset=1,
            )
        )

    assert result["match_count"] == 1
    assert result["matches"] == []
    assert result["next_match_offset"] is None


def test_read_artifact_serialized_line_page_stays_below_router_limit(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    lines = [f"line-{index}: {'x' * 40}" for index in range(1, 301)]
    artifact.write_text("\n".join(lines) + "\n", encoding="utf-8")
    reader = create_artifact_reader(40_000, max_output_chars=4_000)

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        first = ast.literal_eval(reader("evidence.txt", max_lines=200))
        second = ast.literal_eval(reader("evidence.txt", start_line=first["end_line"] + 1, max_lines=200))

    assert len(str(first)) <= 4_000
    assert first["end_line"] < 200
    assert second["start_line"] == first["end_line"] + 1
    assert second["content"].startswith(lines[first["end_line"]])


def test_router_does_not_truncate_reader_result_within_its_ceiling(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("x" * 10_270, encoding="utf-8")
    reader = create_artifact_reader(40_000, max_output_chars=16_000)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        output = reader("evidence.txt", max_bytes=10_270)

    result = {"content": [{"text": output}]}
    event = types.SimpleNamespace(result=result, tool_use={"name": "read_artifact"})
    hook = ToolRouterHook(max_result_chars=16_000, artifact_threshold=16_000)
    asyncio.run(hook._truncate_large_results_async(event))

    assert len(output) <= 16_000
    assert event.result is result


def test_read_artifact_serialized_byte_page_stays_below_router_limit(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("x" * 10_000, encoding="utf-8")
    reader = create_artifact_reader(40_000, max_output_chars=1_000)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        first = ast.literal_eval(reader("evidence.txt", start_byte=0, max_bytes=10_000))
        second = ast.literal_eval(
            reader("evidence.txt", start_byte=first["next_start_byte"], max_bytes=10_000 - first["next_start_byte"])
        )

    assert len(str(first)) <= 1_000
    assert first["next_start_byte"] is not None
    assert second["start_byte"] == first["next_start_byte"]
    assert second["content"]


def test_artifact_reader_uses_its_context_window_not_legacy_byte_override(monkeypatch, tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("x" * 100, encoding="utf-8")
    monkeypatch.setenv("CYBER_WORKFLOW_ARTIFACT_MAX_BYTES_PER_READ", "64")
    reader = create_artifact_reader(48_000)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        assert "x" * 100 in reader("evidence.txt")


def test_bounded_artifact_reader_uses_valid_and_invalid_environment_read_limits(monkeypatch):
    monkeypatch.setenv("CYBER_WORKFLOW_ARTIFACT_READ_LIMIT", "invalid")
    create_bounded_artifact_reader(context_window_tokens=48_000)
    monkeypatch.setenv("CYBER_WORKFLOW_ARTIFACT_READ_LIMIT", "2")
    create_bounded_artifact_reader(context_window_tokens=48_000)


def test_artifact_reader_rejects_invalid_output_and_byte_page_parameters(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("evidence", encoding="utf-8")

    with pytest.raises(ValueError, match="max_output_chars"):
        create_artifact_reader(48_000, max_output_chars=0)
    with pytest.raises(ValueError, match="max_reads_per_artifact"):
        create_bounded_artifact_reader(context_window_tokens=48_000, max_reads_per_artifact=0)
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match="byte paging requires"):
            READ_ARTIFACT("evidence.txt", start_byte=0)
    with pytest.raises(ValueError, match="max_bytes"):
        artifact_review_metadata("evidence.txt", 0)

def test_read_artifact_returns_paginated_content_when_line_page_reaches_byte_limit(tmp_path: Path):
    artifact = tmp_path / "minified.js"
    oversized_content = "x" * 19_201
    artifact.write_text(oversized_content, encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        first = ast.literal_eval(READ_ARTIFACT("minified.js"))
        second = ast.literal_eval(
            READ_ARTIFACT(
                first["pagination"]["path"],
                start_byte=first["pagination"]["start_byte"],
                max_bytes=first["pagination"]["max_bytes"],
            )
        )

    assert first["content"] == oversized_content[:19_200]
    assert first["truncated"] is True
    assert first["truncation_reason"] == "byte_limit_reached"
    assert first["next_start_byte"] == 19_200
    assert first["pagination"]["start_byte"] == first["next_start_byte"]
    assert first["pagination"]["max_bytes"] == 19_200
    assert second["content"] == "x"
    assert second["eof"] is True
    assert second["truncated"] is False


def test_read_artifact_reads_oversized_minified_content_by_byte_page(tmp_path: Path):
    artifact = tmp_path / "minified.js"
    artifact.write_text("x" * 19_201, encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("minified.js", start_byte=19_100, max_bytes=101)

    assert "'start_byte': 19100" in result
    assert "'end_byte': 19201" in result
    assert "'eof': True" in result


def test_read_artifact_defaults_byte_page_to_zero_offset(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("abcdef", encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("evidence.txt", max_bytes=3)

    assert "'start_byte': 0" in result
    assert "'end_byte': 3" in result
    assert "'content': 'abc'" in result


def test_read_artifact_combines_byte_and_line_limits_with_contiguous_pages(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    lines = [f"line-{index}" for index in range(1, 36)]
    content = "\n".join(lines) + "\n"
    artifact.write_text(content, encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        first = ast.literal_eval(
            READ_ARTIFACT("evidence.txt", start_byte=0, max_bytes=16_000, max_lines=30)
        )
        second = ast.literal_eval(
            READ_ARTIFACT(
                "evidence.txt",
                start_byte=first["next_start_byte"],
                max_bytes=16_000,
                max_lines=30,
            )
        )

    assert first["content"] == "\n".join(lines[:30]) + "\n"
    assert first["next_start_byte"] == len(first["content"].encode("utf-8"))
    assert second["content"] == "\n".join(lines[30:]) + "\n"
    assert first["content"] + second["content"] == content


def test_read_artifact_allows_start_line_only_at_zero_byte_offset(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("one\ntwo\nthree\n", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        pytest.raises(ValueError, match="start_line requires"),
    ):
        READ_ARTIFACT("evidence.txt", start_line=2, start_byte=1, max_bytes=8)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = ast.literal_eval(READ_ARTIFACT("evidence.txt", start_line=2, max_bytes=8, max_lines=2))

    assert result["start_byte"] == 0
    assert result["content"] == "two\n"
    assert result["next_start_byte"] == len(b"one\ntwo\n")


def test_read_artifact_paginates_utf8_content_by_bytes(tmp_path: Path):
    artifact = tmp_path / "unicode.txt"
    artifact.write_text("é" * 9_601, encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = ast.literal_eval(READ_ARTIFACT("unicode.txt"))

    assert result["end_byte"] == 19_200
    assert result["next_start_byte"] == 19_200
    assert result["truncation_reason"] == "byte_limit_reached"


def test_read_artifact_prefers_artifact_directory_for_relative_paths(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "evidence.txt").write_text("artifact copy", encoding="utf-8")
    (tmp_path / "evidence.txt").write_text("root copy", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = READ_ARTIFACT("evidence.txt")

    assert "artifact copy" in result
    assert "artifact:artifacts/evidence.txt" in result


def test_read_artifact_falls_back_to_operation_root_for_relative_paths(tmp_path: Path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "evidence.txt").write_text("root file", encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("tools/evidence.txt")

    assert "root file" in result
    assert "artifact:tools/evidence.txt" in result


def test_resolve_operation_artifact_path_accepts_canonical_and_absolute_references(tmp_path: Path):
    artifact = tmp_path / "artifacts" / "evidence.txt"
    artifact.parent.mkdir()
    artifact.write_text("evidence", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        assert resolve_operation_artifact_path("artifact:artifacts/evidence.txt") == str(artifact)
        assert resolve_operation_artifact_path("artifact: artifacts/evidence.txt") == str(artifact)
        assert resolve_operation_artifact_path("artifact_id: evidence.txt") == str(artifact)
        assert resolve_operation_artifact_path(str(artifact)) == str(artifact)

        with pytest.raises(ValueError, match="Artifact does not exist"):
            resolve_operation_artifact_path("artifact:artifacts/missing.txt")


def test_read_artifact_lists_immediate_files_when_given_a_directory(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "zeta.txt").write_text("zeta", encoding="utf-8")
    (artifacts / "alpha.txt").write_text("alpha", encoding="utf-8")
    nested = artifacts / "nested"
    nested.mkdir()
    (nested / "hidden.txt").write_text("hidden", encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("artifacts")

    assert "'status': 'directory'" in result
    assert "requires one file" in result
    assert "artifact:artifacts/alpha.txt" in result
    assert "artifact:artifacts/zeta.txt" in result
    assert result.index("artifact:artifacts/alpha.txt") < result.index("artifact:artifacts/zeta.txt")
    assert "hidden.txt" not in result


def test_search_artifact_lists_files_when_given_a_directory(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "evidence.txt").write_text("needle", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        result = ast.literal_eval(SEARCH_ARTIFACT("artifacts", "needle"))

    assert result["status"] == "directory"
    assert "search_artifact requires one file" in result["message"]
    assert result["artifact_refs"] == ["artifact:artifacts/evidence.txt"]


def test_bounded_search_directory_lists_only_allowed_files_without_spending_search(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    allowed = artifacts / "allowed.txt"
    denied = artifacts / "denied.txt"
    allowed.write_text("needle", encoding="utf-8")
    denied.write_text("needle", encoding="utf-8")
    allowed_ref = "artifact:artifacts/allowed.txt"

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        searcher = create_bounded_artifact_searcher(max_searches=1, allowed_artifact_refs=[allowed_ref])
        directory_result = ast.literal_eval(searcher("artifacts", search_pattern="needle"))
        search_result = ast.literal_eval(searcher(allowed_ref, search_pattern="needle"))

    assert directory_result["status"] == "directory"
    assert directory_result["artifact_refs"] == [allowed_ref]
    assert "denied.txt" not in str(directory_result)
    assert search_result["match_count"] == 1


def test_bounded_search_directory_guidance_respects_output_limit(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    evidence = artifacts / "evidence.txt"
    evidence.write_text("needle", encoding="utf-8")
    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        searcher = create_bounded_artifact_searcher(
            max_searches=1,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
            max_output_chars=1,
        )
        with pytest.raises(ValueError, match="output limit is too small"):
            searcher("artifacts", search_pattern="needle")


def test_artifact_directory_guidance_rejects_unrepresentable_output(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "evidence.txt").write_text("proof", encoding="utf-8")
    reader = create_artifact_reader(48_000, max_output_chars=1)

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
        pytest.raises(ValueError, match="output limit is too small"),
    ):
        reader("artifacts")


def test_read_artifact_directory_listing_is_bounded(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    for index in range(ARTIFACT_DIRECTORY_LISTING_LIMIT + 1):
        (artifacts / f"evidence-{index:02}.txt").write_text(str(index), encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("artifacts")

    assert result.count("artifact:artifacts/evidence-") == ARTIFACT_DIRECTORY_LISTING_LIMIT
    assert "'omitted_file_count': 1" in result


def test_read_artifact_directory_listing_handles_empty_directory(tmp_path: Path):
    (tmp_path / "artifacts").mkdir()

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        result = READ_ARTIFACT("artifacts")

    assert "'artifact_refs': []" in result
    assert "Retry with one listed artifact_ref" in result


def test_read_artifact_rejects_traversal_and_missing_files(tmp_path: Path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match="outside"):
            READ_ARTIFACT(str(outside))
        with pytest.raises(ValueError, match="does not exist"):
            READ_ARTIFACT("missing.txt")
        with pytest.raises(ValueError, match="outside"):
            READ_ARTIFACT("../../outside.txt")


def test_bounded_reader_rejects_directory_without_consuming_a_read(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    evidence = artifacts / "evidence.txt"
    evidence.write_text("proof", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=1,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
        )
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_POLICY_VIOLATION_MARKER):
            reader("artifacts")
        assert "proof" in reader("artifact:artifacts/evidence.txt")


@pytest.mark.parametrize("start_line,max_lines", [(0, 10), (1, 0), (1, 501)])
def test_read_artifact_validates_bounds(tmp_path: Path, start_line: int, max_lines: int):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("one", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        pytest.raises(ValueError),
    ):
        READ_ARTIFACT(str(artifact), start_line=start_line, max_lines=max_lines)


def test_bounded_reader_enforces_per_agent_limit(tmp_path: Path):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("one", encoding="utf-8")
    reader = create_bounded_artifact_reader(max_reads=1, context_window_tokens=48_000)

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        assert "one" in reader(str(artifact))
        limit = ast.literal_eval(reader(str(artifact), start_line=2))

    assert limit["status"] == "not_directly_readable"
    assert limit["reason"] == "evaluator_read_budget_exhausted"


def test_bounded_reader_defaults_byte_page_to_zero_offset(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "evidence.txt"
    artifact.write_text("abcdef", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=1,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
        )
        result = reader("artifact:artifacts/evidence.txt", max_bytes=3)

    assert "'start_byte': 0" in result
    assert "'end_byte': 3" in result
    assert "'content': 'abc'" in result

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        line_boundary_reader = create_bounded_artifact_reader(
            max_reads=1,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
        )
        line_limited_result = line_boundary_reader(
            "artifact:artifacts/evidence.txt",
            start_byte=0,
            max_bytes=3,
            max_lines=1,
        )

    assert "'content': 'abc'" in line_limited_result
    with pytest.raises(RuntimeError, match=ARTIFACT_READ_POLICY_VIOLATION_MARKER):
        line_boundary_reader(
            "artifact:artifacts/evidence.txt",
            start_line=1,
            start_byte=1,
            max_bytes=3,
            max_lines=1,
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start_byte": 1}, "missing max_bytes"),
        ({"max_bytes": 0}, "max_bytes=0 must be at least 1 byte"),
        ({"max_bytes": 100_000}, "max_bytes=100000 exceeds the maximum byte page size of 19200 bytes"),
        (
            {"start_line": 1, "start_byte": 1, "max_bytes": 3},
            "start_line requires start_byte=0",
        ),
    ],
)
def test_artifact_readers_report_specific_byte_page_validation_errors(
    tmp_path: Path,
    kwargs: dict[str, int],
    message: str,
):
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("evidence", encoding="utf-8")

    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match=message):
            READ_ARTIFACT(str(artifact), **kwargs)

        bounded_reader = create_bounded_artifact_reader(
            max_reads=1,
            context_window_tokens=48_000,
            allowed_artifact_refs=[str(artifact)],
        )
        with pytest.raises(RuntimeError, match=f"{ARTIFACT_READ_POLICY_VIOLATION_MARKER}:.*{message}"):
            bounded_reader(str(artifact), **kwargs)


def test_bounded_reader_allows_paginated_authorized_artifact_reads(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    evidence = artifacts / "evidence.txt"
    evidence.write_text("\n".join(str(index) for index in range(1, 13)), encoding="utf-8")
    other = artifacts / "other.txt"
    other.write_text("not authorized", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=8,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
            max_reads_per_artifact=4,
            max_lines_per_read=2,
        )

        assert "'content': '1\\n2'" in reader("artifact:artifacts/evidence.txt", max_lines=200)
        assert "'content': '3\\n4'" in reader("artifact:artifacts/evidence.txt", start_line=3, max_lines=2)
        assert "'content': '5\\n6'" in reader("artifact:artifacts/evidence.txt", start_line=5, max_lines=2)
        assert "'content': '7\\n8'" in reader("artifact:artifacts/evidence.txt", start_line=7, max_lines=2)
        page_limit = ast.literal_eval(reader("artifact:artifacts/evidence.txt", start_line=9, max_lines=2))
        assert page_limit["status"] == "not_directly_readable"
        assert page_limit["reason"] == "artifact_page_budget_exhausted"
        assert page_limit["content"] == ""

        duplicate_reader = create_bounded_artifact_reader(
            max_reads=4,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
            max_reads_per_artifact=4,
            max_lines_per_read=2,
        )
        duplicate_reader("artifact:artifacts/evidence.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            duplicate_reader("artifact:artifacts/evidence.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            duplicate_reader("artifact:artifacts/evidence.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_POLICY_VIOLATION_MARKER):
            duplicate_reader("artifact:artifacts/other.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_POLICY_VIOLATION_MARKER):
            duplicate_reader("artifact:artifacts/missing.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            duplicate_reader("artifact:artifacts/evidence.txt", start_line=0, max_lines=2)


def test_bounded_reader_allows_distinct_byte_pages_for_large_artifact(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "minified.js"
    artifact.write_text("x" * 19_201, encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/minified.js"],
            omitted_large_artifact_sizes={"artifact:artifacts/minified.js": 19_201},
            max_reads_per_artifact=2,
        )
        first = reader("artifact:artifacts/minified.js", max_bytes=19_200)
        second = reader("artifact:artifacts/minified.js", start_byte=19_200, max_bytes=19_200)

    assert "'start_byte': 0" in first
    assert "'next_start_byte': 19200" in first
    assert "'start_byte': 19200" in second
    assert "'eof': True" in second


def test_bounded_reader_preserves_other_artifacts_after_one_reaches_its_page_limit(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    first = artifacts / "first.txt"
    first.write_text("one\ntwo", encoding="utf-8")
    second = artifacts / "second.txt"
    second.write_text("three\nfour", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/first.txt", "artifact:artifacts/second.txt"],
            max_reads_per_artifact=1,
        )

        assert "one" in reader("artifact:artifacts/first.txt", max_lines=1)
        page_limit = ast.literal_eval(reader("artifact:artifacts/first.txt", start_line=2))
        assert page_limit["reason"] == "artifact_page_budget_exhausted"
        assert "three" in reader("artifact:artifacts/second.txt", max_lines=1)
        total_limit = ast.literal_eval(reader("artifact:artifacts/second.txt", start_line=2))
        assert total_limit["reason"] == "evaluator_read_budget_exhausted"


def test_bounded_reader_rejects_overlapping_line_and_byte_pages(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    lines = artifacts / "lines.txt"
    lines.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    bytes_artifact = artifacts / "bytes.txt"
    bytes_artifact.write_text("abcdefgh", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        line_reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/lines.txt"],
        )
        assert "one" in line_reader("artifact:artifacts/lines.txt", max_lines=2)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            line_reader("artifact:artifacts/lines.txt", start_line=1, max_lines=3)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            line_reader("artifact:artifacts/lines.txt", start_line=3, max_lines=2)

        byte_reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/bytes.txt"],
        )
        assert "abcd" in byte_reader("artifact:artifacts/bytes.txt", start_byte=0, max_bytes=4)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            byte_reader("artifact:artifacts/bytes.txt", start_byte=2, max_bytes=4)
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            byte_reader("artifact:artifacts/bytes.txt", start_byte=4, max_bytes=4)


def test_bounded_reader_allows_byte_retry_after_byte_limited_line_page(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "large.txt"
    artifact.write_text("\n".join("x" * 200 for _ in range(500)), encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=4,
            context_window_tokens=40_000,
            allowed_artifact_refs=["artifact:artifacts/large.txt"],
        )
        line_page = ast.literal_eval(reader("artifact:artifacts/large.txt", max_lines=500))
        assert line_page["truncation_reason"] == "byte_limit_reached"

        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            reader("artifact:artifacts/large.txt", max_lines=500)

        byte_page = ast.literal_eval(
            reader("artifact:artifacts/large.txt", start_byte=0, max_bytes=16_000)
        )

        with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
            reader("artifact:artifacts/large.txt", start_byte=0, max_bytes=16_000)

    assert byte_page["start_byte"] == 0
    assert byte_page["end_byte"] == 16_000


def test_bounded_reader_replays_overlapping_page_once_after_context_reduction(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "evidence.txt"
    artifact.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    reduction_state = {"epoch": 0}

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=1,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/evidence.txt"],
            context_reduction_state=reduction_state,
        )
        initial = ast.literal_eval(reader("artifact:artifacts/evidence.txt", max_lines=120))
        reduction_state["epoch"] = 1
        replay = ast.literal_eval(reader("artifact:artifacts/evidence.txt", start_line=4, max_lines=120))

    assert initial["content"] == "one\ntwo\nthree\nfour"
    assert replay["content"] == initial["content"]
    assert replay["compression_recovery"] is True
    assert replay["compression_recovery_epoch"] == 1

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
        pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER),
    ):
        reader("artifact:artifacts/evidence.txt", start_line=3, max_lines=120)


def test_bounded_reader_terminally_guards_nearby_byte_pages(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    artifact = artifacts / "bytes.txt"
    artifact.write_text("x" * 1_000, encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=3,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/bytes.txt"],
        )
        assert "'end_byte': 100" in reader("artifact:artifacts/bytes.txt", start_byte=0, max_bytes=100)
        nearby = ast.literal_eval(
            reader("artifact:artifacts/bytes.txt", start_byte=356, max_bytes=100)
        )
        assert nearby["status"] == "not_directly_readable"
        assert nearby["reason"] == "nearby_page"
        guarded = ast.literal_eval(
            reader("artifact:artifacts/bytes.txt", start_byte=100, max_bytes=100)
        )
        assert guarded["reason"] == "artifact_byte_page_guarded"
        with pytest.raises(RuntimeError, match=ARTIFACT_READ_REPEAT_GUARD_MARKER):
            reader("artifact:artifacts/bytes.txt", start_byte=100, max_bytes=100)


def test_bounded_reader_accepts_paginated_oversized_page_and_consumes_read_budget(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    oversized = artifacts / "minified.js"
    oversized.write_text("x" * 19_201, encoding="utf-8")
    small = artifacts / "evidence.txt"
    small.write_text("proof", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/minified.js", "artifact:artifacts/evidence.txt"],
        )

        result = ast.literal_eval(reader("artifact:artifacts/minified.js"))
        assert result["truncation_reason"] == "byte_limit_reached"
        continuation = ast.literal_eval(
            reader(
                result["pagination"]["path"],
                start_byte=result["pagination"]["start_byte"],
                max_bytes=result["pagination"]["max_bytes"],
            )
        )
        assert continuation["content"] == "x"
        assert continuation["eof"] is True
        budget_guidance = ast.literal_eval(reader("artifact:artifacts/evidence.txt"))
        assert budget_guidance["reason"] == "evaluator_read_budget_exhausted"


def test_bounded_reader_requires_explicit_byte_page_for_large_artifact(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    oversized = artifacts / "minified.js"
    oversized.write_text("x" * 19_201, encoding="utf-8")
    small = artifacts / "evidence.txt"
    small.write_text("proof", encoding="utf-8")

    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        reader = create_bounded_artifact_reader(
            max_reads=2,
            context_window_tokens=48_000,
            allowed_artifact_refs=["artifact:artifacts/minified.js", "artifact:artifacts/evidence.txt"],
            omitted_large_artifact_sizes={"artifact:artifacts/minified.js": 19_201},
        )

        with pytest.raises(RuntimeError, match=r"Artifact is 19201 bytes") as error:
            reader("artifact:artifacts/minified.js")
        assert "requires explicit byte paging" in str(error.value)
        assert "start_byte" in str(error.value)
        assert "max_bytes" in str(error.value)
        assert "max_lines" in str(error.value)
        assert "'start_byte': 0" in reader("artifact:artifacts/minified.js", max_bytes=19_200)
        assert "proof" in reader("artifact:artifacts/evidence.txt")


@pytest.mark.parametrize("scope", ["total", "artifact"])
def test_artifact_search_limit_explains_scope_and_exposes_controller_state(tmp_path, scope):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("needle\n")
    second.write_text("needle\n")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        search = create_bounded_artifact_searcher(
            max_searches=1 if scope == "total" else 3, max_searches_per_artifact=1,
        )
        search(path=str(first), search_pattern="needle")
        with pytest.raises(RuntimeError) as caught:
            search(path=str(second if scope == "total" else first), search_pattern="changed")
        assert "1/1" in str(caught.value)
        assert "cannot restore searches" in str(caught.value)
        assert search.artifact_limit_state["scope"] == scope
        if scope == "artifact":
            assert "another allowed artifact" in str(caught.value)
            assert "needle" in search(path=str(second), search_pattern="needle")
            assert search.artifact_limit_state == {}
        else:
            assert "across all artifacts" in str(caught.value)


@pytest.mark.parametrize("scope", ["total", "artifact"])
def test_artifact_read_limit_guidance_explains_scope(tmp_path, scope):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("one\ntwo\nthree\n")
    second.write_text("other\n")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        read = create_bounded_artifact_reader(
            max_reads=1 if scope == "total" else 3, max_reads_per_artifact=1, context_window_tokens=48_000,
        )
        read(path=str(first), start_line=1, max_lines=1)
        guidance = read(path=str(second if scope == "total" else first), start_line=2, max_lines=1)
        assert "1/1" in guidance
        assert "cannot restore reads" in guidance
        assert read.artifact_limit_state["scope"] == scope
        if scope == "artifact":
            assert "other" in read(path=str(second), start_line=1, max_lines=1)
            assert read.artifact_limit_state == {}


@pytest.mark.parametrize("name", ["read_artifact", "search_artifact"])
def test_runtime_artifact_limits_keep_counts_and_controller_state(tmp_path, name):
    from strands.hooks.events import AfterToolCallEvent

    from modules.handlers.tool_recovery import EvaluatorArtifactReadLimitHook

    path = tmp_path / "evidence.txt"
    path.write_text("needle\nsecond\nthird\n")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        item = (
            create_bounded_artifact_searcher(max_searches=1)
            if name == "search_artifact"
            else create_bounded_artifact_reader(max_reads=1, context_window_tokens=48_000)
        )
        hook = EvaluatorArtifactReadLimitHook([item])

        async def run():
            for ordinal in range(3):
                inputs = {"path": str(path)}
                if name == "search_artifact":
                    inputs["search_pattern"] = f"pattern-{ordinal}"
                else:
                    inputs.update(start_line=ordinal + 1, max_lines=1)
                use = {"toolUseId": str(ordinal), "name": name, "input": inputs}
                results = [result async for result in item.stream(use, {})]
                event = AfterToolCallEvent(
                    agent=None, selected_tool=item, tool_use=use, invocation_state={}, result=results[-1],
                )
                hook._after_tool(event)
                if ordinal == 1:
                    assert "1/1" in str(event.result)
                    assert not hook.exhausted
                if ordinal == 2:
                    assert hook.exhausted
                    assert event.invocation_state["request_state"]["stop_event_loop"]

        asyncio.run(run())

def _assert_inline_inspection(output, tool_name, tmp_path, selected_tool, ceiling=16000, threshold=5334):
    result = {"status": "success", "toolUseId": "inspect", "content": [{"text": output}]}
    event = types.SimpleNamespace(result=result, tool_use={"name": tool_name}, selected_tool=selected_tool)
    artifacts = tmp_path / "router-results"
    hook = ToolRouterHook(max_result_chars=ceiling, artifact_threshold=threshold, artifacts_dir=artifacts)
    asyncio.run(hook._truncate_large_results_async(event))
    assert event.result is result
    assert event.result["content"][0]["text"] == output
    assert len(output) <= ceiling
    assert not artifacts.exists()


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("source_kind", ["http", "network", "filesystem"])
def test_inspection_pages_stay_inline_through_router(tmp_path, bounded, source_kind):
    path = tmp_path / f"{source_kind}.txt"
    path.write_text("needle: 'quoted' \\" + "é界🙂" * 8000, encoding="utf-8")
    budget = resolve_tool_result_max_chars(40000)
    reader = (create_bounded_artifact_reader(context_window_tokens=40000, max_output_chars=budget)
              if bounded else create_artifact_reader(40000, max_output_chars=budget))
    searcher = (create_bounded_artifact_searcher(max_output_chars=budget)
                if bounded else create_artifact_searcher(max_output_chars=budget))
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        output = reader(path.name)
        _assert_inline_inspection(output, "read_artifact", tmp_path, reader)
        payload = ast.literal_eval(output)
        assert payload["content"].startswith("needle:")
        assert payload["next_start_byte"] > 0
        output = searcher(path.name, "needle")
        _assert_inline_inspection(output, "search_artifact", tmp_path, searcher)
        assert ast.literal_eval(output)["matches"][0]["content"].startswith("needle:")


@pytest.mark.parametrize("max_bytes", [101, 1024, 10000])
def test_byte_pagination_reconstructs_unicode_without_gaps(tmp_path, max_bytes):
    source = "é界🙂\\'\n" * 400
    path = tmp_path / "source.txt"
    path.write_text(source, encoding="utf-8")
    reader = create_artifact_reader(40000, max_output_chars=1000)
    offset = 0
    pages = []
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        while True:
            output = reader(path.name, start_byte=offset, max_bytes=max_bytes)
            payload = ast.literal_eval(output)
            assert len(output) <= 1000
            assert payload["end_byte"] > offset
            assert payload["end_byte"] == offset + len(payload["content"].encode("utf-8"))
            pages.append(payload["content"])
            if payload["eof"]:
                assert payload["next_start_byte"] is None
                break
            offset = payload["next_start_byte"]
    assert "".join(pages) == source


def test_oversized_line_for_inline_budget_returns_byte_page(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("x" * 3000 + "\nlast\n", encoding="utf-8")
    reader = create_artifact_reader(40000, max_output_chars=1000)
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        payload = ast.literal_eval(reader(path.name))
    assert payload["content"]
    assert payload["next_start_byte"] == len(payload["content"])
    assert payload["truncation_reason"] == "output_limit_reached"


def test_search_pagination_keeps_all_matches_inline(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("\n".join(f"needle {index} " + "x" * 500 for index in range(30)), encoding="utf-8")
    searcher = create_artifact_searcher(max_output_chars=1000)
    offset = 0
    lines = []
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        while True:
            output = searcher(path.name, "needle", match_offset=offset)
            _assert_inline_inspection(output, "search_artifact", tmp_path, searcher, threshold=1000)
            payload = ast.literal_eval(output)
            lines.extend(match["line"] for match in payload["matches"])
            if payload["next_match_offset"] is None:
                break
            assert payload["next_match_offset"] > offset
            offset = payload["next_match_offset"]
        output = searcher(path.name, "absent")
        _assert_inline_inspection(output, "search_artifact", tmp_path, searcher, threshold=1000)
        assert ast.literal_eval(output)["matches"] == []
    assert lines == list(range(1, 31))


def test_reader_rejects_nonprogressing_unicode_page(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("🙂", encoding="utf-8")
    reader = create_artifact_reader(40000, max_output_chars=1000)
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match="one complete character"):
            reader(path.name, start_byte=0, max_bytes=1)
        payload = ast.literal_eval(reader(path.name, start_byte=4, max_bytes=4))
        assert payload["content"] == ""
        assert payload["eof"] is True


def test_reader_rejects_budget_that_only_fits_metadata(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("🙂" * 1000, encoding="utf-8")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        # An unusable budget must fail rather than yield a stalled page.
        from modules.tools.artifact import _read_artifact_bytes

        with pytest.raises(ValueError, match="too small"):
            _read_artifact_bytes(path.name, 0, 1000, max_output_chars=1)


def test_bounded_recovery_result_stays_within_inline_budget(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("x" * 2000, encoding="utf-8")
    state = {"epoch": 0}
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        reader = create_bounded_artifact_reader(
            context_window_tokens=40000, max_output_chars=1000, context_reduction_state=state
        )
        first = reader(path.name, start_byte=0, max_bytes=2000)
        state["epoch"] = 1
        replay = reader(path.name, start_byte=0, max_bytes=2000)
        _assert_inline_inspection(replay, "read_artifact", tmp_path, reader, threshold=1000)
    assert ast.literal_eval(replay)["content"] == ast.literal_eval(first)["content"]
    assert ast.literal_eval(replay)["compression_recovery"] is True


def test_metadata_only_budget_cannot_return_stalled_page(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("🙂" * 1000, encoding="utf-8")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        reader = create_artifact_reader(40000)
        metadata = ast.literal_eval(reader(path.name, start_byte=0, max_bytes=1000))
        metadata.update(content="", end_byte=0, next_start_byte=0, truncation_reason="line_limit_reached")
        metadata["pagination"]["start_byte"] = 0
        constrained_reader = create_artifact_reader(40000, max_output_chars=len(str(metadata)))
        with pytest.raises(ValueError, match="one complete character"):
            constrained_reader(path.name, start_byte=0, max_bytes=1000)


@pytest.mark.parametrize(
    ("pages", "rejected"),
    [
        ([(1, 138), (138, 30)], False),
        ([(1, 138), (139, 30)], False),
        ([(1, 3), (3, 3), (5, 3)], False),
        ([(1, 3), (2, 3)], True),
        ([(1, 3), (1, 3)], True),
        ([(1, 3), (3, 1)], True),
        ([(1, 3), (3, 3), (3, 4)], True),
        ([(3, 3), (1, 3)], False),
        ([(1, 1), (1, 2), (2, 2)], False),
    ],
)
def test_bounded_reader_one_line_buffer(tmp_path: Path, pages, rejected):
    artifact = tmp_path / "lines.txt"
    artifact.write_text("\n".join(str(i) for i in range(1, 167)), encoding="utf-8")
    with patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)):
        reader = create_bounded_artifact_reader(max_reads=10, context_window_tokens=48_000)
        for index, (start, count) in enumerate(pages):
            if rejected and index == len(pages) - 1:
                with pytest.raises(RuntimeError, match=ARTIFACT_READ_OVERLAP_GUARD_MARKER):
                    reader(str(artifact), start_line=start, max_lines=count)
            else:
                payload = ast.literal_eval(reader(str(artifact), start_line=start, max_lines=count))
                assert payload["start_line"] == start
                assert payload["content"].splitlines() == [
                    str(i) for i in range(start, min(167, start + count))
                ]


@pytest.mark.parametrize("bounded", [False, True])
def test_search_alternation_is_explicit_in_schema_and_result(tmp_path, bounded):
    (tmp_path / "manifest.txt").write_text("unassessed_gaps\nresolution_status\n")
    with (
        patch("modules.tools.artifact._operation_output_root", return_value=str(tmp_path)),
        patch("modules.tools.memory._operation_output_root", return_value=str(tmp_path)),
    ):
        from modules.tools.artifact import create_bounded_artifact_searcher

        search = create_bounded_artifact_searcher() if bounded else SEARCH_ARTIFACT
        schema = search.tool_spec["inputSchema"]["json"]["properties"]
        assert schema["search_regex"]["default"] is False
        assert "alternation" in schema["search_regex"]["description"]
        pattern = "unassessed_gaps|resolution_status"
        literal = ast.literal_eval(search("manifest.txt", pattern))
        regex = ast.literal_eval(search("manifest.txt", pattern, search_regex=True))
    assert literal["match_count"] == 0
    assert literal["search_mode"] == "literal" and literal["search_pattern"] == pattern
    assert regex["match_count"] == 2 and regex["search_mode"] == "regex"
