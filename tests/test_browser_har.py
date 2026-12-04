"""Disk-backed HAR publication regression tests."""

import json

import pytest

from modules.tools.browser_har import HarEntries


def test_disk_entries_and_pretty_publication(tmp_path):
    entries = HarEntries(tmp_path)
    for index in range(100):
        entries.append({"request": {"url": f"https://example.test/{index}"}, "text": "λ"})
    assert len(entries) == 100
    assert not hasattr(entries, "entries")
    target = tmp_path / "network.har"
    entries.publish(target, dropped=3)
    data = json.loads(target.read_text())
    assert len(data["log"]["entries"]) == 100
    assert data["log"]["_dropped_captures"] == 3
    assert target.read_text().endswith("\n")
    assert "λ" in target.read_text()


def test_empty_publication(tmp_path):
    entries = HarEntries(tmp_path)
    target = tmp_path / "network.har"
    entries.publish(target)
    assert json.loads(target.read_text())["log"]["entries"] == []


def test_failed_publication_preserves_previous_file(tmp_path, monkeypatch):
    entries = HarEntries(tmp_path)
    target = tmp_path / "network.har"
    target.write_text("previous")

    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr("modules.tools.browser_har.os.replace", fail)
    with pytest.raises(OSError, match="disk failure"):
        entries.publish(target)
    assert target.read_text() == "previous"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([target.name, entries.path.name])


@pytest.mark.asyncio
async def test_queue_overflow_and_single_worker(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "network.har")
    session._capture_request = AsyncMock()
    for _ in range(130):
        session._record_request(type("Request", (), {})())
    assert session.har_dropped == 2
    assert len(session.har_tasks) == 1
    await asyncio.gather(*session.har_tasks)
    assert session._capture_request.await_count == 128
    session.har_closing = True
    session._record_request(type("Request", (), {})())
    assert session.har_queue.empty()


@pytest.mark.asyncio
async def test_worker_continues_after_capture_failure(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session._capture_request = AsyncMock(side_effect=[OSError("disk full"), None])
    for _ in range(2):
        session._record_request(type("Request", (), {})())
    await asyncio.gather(*session.har_tasks)
    assert session.har_dropped == 1
    assert session.har_queue.empty()


@pytest.mark.asyncio
async def test_summary_reuses_capture_without_reading_response(tmp_path):
    from types import SimpleNamespace

    from modules.tools.browser import BrowserService
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "continuous.har")
    session.har_entries = HarEntries(tmp_path)
    session.har_entries.append({"_capture_sequence": 7,
                                "request": {"method": "GET", "url": "https://example.test/"},
                                "response": {"status": 200}})
    service = SimpleNamespace(stagehand=session, artifacts_dir=str(tmp_path))
    request = SimpleNamespace(_caa_capture_sequence=7)
    summary = await BrowserService.simplify_requests_for_llm(service, [request])
    assert "status=200" in summary
    assert "Full HAR saved" in summary
    assert len(list(tmp_path.glob("network_calls_*.har"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 40])
async def test_summary_bounds_preview_and_selects_only_current_requests(tmp_path, count):
    from types import SimpleNamespace

    from modules.tools.browser import BrowserService
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "continuous.har")
    session.har_entries = HarEntries(tmp_path)
    for index in range(count):
        session.har_entries.append({"_capture_sequence": index,
                                    "request": {"method": "GET", "url": "https://example.test/"},
                                    "response": {"status": 200}})
    service = SimpleNamespace(stagehand=session, artifacts_dir=str(tmp_path))
    requests = [SimpleNamespace(_caa_capture_sequence=index) for index in range(count)]
    summary = await BrowserService.simplify_requests_for_llm(service, requests)
    assert len(summary.splitlines()) <= 21
    data = json.loads(next(tmp_path.glob("network_calls_*.har")).read_text())
    assert len(data["log"]["entries"]) == count


@pytest.mark.asyncio
@pytest.mark.parametrize("has_entry", [False, True])
async def test_summary_timeout_returns_partial_capture_and_worker_continues(tmp_path, monkeypatch, has_entry):
    import asyncio
    from types import SimpleNamespace

    from modules.tools.browser import BrowserService
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "continuous.har")
    session.har_entries = HarEntries(tmp_path)
    entry = {"_capture_sequence": 7,
             "request": {"method": "GET", "url": "https://example.test/"},
             "response": {"status": 200}}
    if has_entry:
        session.har_entries.append(entry)
    ready = asyncio.Event()
    session.har_queue.put_nowait(object())

    async def finish_capture():
        await ready.wait()
        session.har_queue.get_nowait()
        if not has_entry:
            session.har_entries.append(entry)
        session.har_queue.task_done()
        session._flush_har()

    worker = asyncio.create_task(finish_capture())
    real_timeout = asyncio.timeout
    monkeypatch.setattr("modules.tools.browser.asyncio.timeout", lambda seconds: real_timeout(0.001))
    service = SimpleNamespace(stagehand=session, artifacts_dir=str(tmp_path))
    try:
        summary = await BrowserService.simplify_requests_for_llm(
            service, [SimpleNamespace(_caa_capture_sequence=7)]
        )
        assert "Network capture incomplete" in summary
        assert not worker.done()
        partial = json.loads(next(tmp_path.glob("network_calls_*.har")).read_text())
        assert len(partial["log"]["entries"]) == int(has_entry)
    finally:
        ready.set()
        await worker
    assert len(json.loads((tmp_path / "continuous.har").read_text())["log"]["entries"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 128])
async def test_response_receipts_snapshot_survives_mutation(count):
    from collections import deque
    from types import SimpleNamespace

    from modules.tools.browser import _interaction_response_receipts

    requests = deque(maxlen=128)

    async def response():
        requests.append(SimpleNamespace())
        return SimpleNamespace(status=200)

    for index in range(count):
        requests.append(SimpleNamespace(method="GET", url=f"https://example.test/{index}", response=response))
    receipts = await _interaction_response_receipts(requests)
    assert [r["url"] for r in receipts] == [f"https://example.test/{index}" for index in range(count)]


@pytest.mark.asyncio
async def test_collector_preserves_explicit_empty_snapshot():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from modules.tools.browser import InteractionCollector

    browser = SimpleNamespace(simplify_metadata_for_llm=AsyncMock(return_value="summary"))
    collector = InteractionCollector(browser)
    collector.requests.append(object())
    frozen = collector.snapshot_requests()
    collector.requests.clear()
    await collector.summarize(frozen)
    assert browser.simplify_metadata_for_llm.call_args.kwargs["requests"] == frozen
    collector.requests.append(object())
    await collector.summarize(())
    assert browser.simplify_metadata_for_llm.call_args.kwargs["requests"] == ()
