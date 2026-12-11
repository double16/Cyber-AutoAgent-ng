"""Native HTML usages retain form inputs, body encoding and link query strings."""

from modules.tools.html_request_inventory import html_inventory


def test_links_and_get_post_forms_are_separate_usages():
    result = html_inventory(
        """<a href="/api/file?path=a&type=text/plain">Read</a>
<a href="#part">Skip</a><a href="https://outside.test/x">External</a>
<form action="/api/search"><input name="q" required><input disabled name="skip">
<input type="submit" name="submit"><input name="empty" value=""></form>
<form action="/api/upload" method="post" enctype="multipart/form-data"><input type="file" name="file"></form>
<form onsubmit="send()"><input name="x"></form><form method="dialog"></form>""",
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    usages = [item["attributes"]["request_usage"] for item in result["items"]]
    assert len(usages) == 3
    assert usages[0]["parameters"][0]["value"]["value"] == "a"
    assert [p["name"] for p in usages[1]["parameters"]] == ["q", "empty"]
    assert usages[1]["parameters"][0]["required"] is True
    assert usages[2]["body"]["encoding"] == "multipart/form-data"
    assert usages[2]["body"]["fields"][0]["location"] == "body"
    assert usages[2]["body"]["fields"][0]["part_type"] == "file"
    assert "filename" not in usages[2]["body"]["fields"][0]
    assert {gap["reason"] for gap in result["unassessed_gaps"]} == {
        "script_controlled_form",
        "unsupported_form_method",
        "out_of_scope_usage",
    }
