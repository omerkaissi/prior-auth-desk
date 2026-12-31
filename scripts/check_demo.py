"""Optional WebKit checks for the guest experience. Run with pytest, offline.

    python -m pytest -q scripts/check_demo.py

Uses the same optional Playwright WebKit installation as browser_walkthrough.py.
Does not start a server, open a user browser or need office credentials.
"""

import json

import pytest
from playwright.sync_api import sync_playwright

from scripts.build_demo import catalog_script, standalone_html


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as driver:
        engine = driver.webkit.launch()
        yield engine
        engine.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_guest_review(browser, tmp_path, width, height):
    standalone = tmp_path / "index.html"
    standalone.write_text(standalone_html(catalog_script()), encoding="utf-8")
    context = browser.new_context(
        viewport={"width": width, "height": height}, offline=True, accept_downloads=True,
    )
    page = context.new_page()
    page.set_default_timeout(5_000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    find = page.locator

    def exported():
        with page.expect_download() as event:
            page.click("#download")
        return json.loads(event.value.path().read_text(encoding="utf-8"))

    try:
        page.goto(standalone.as_uri())
        assert page.title() == "Prior Auth Desk · Interactive demo"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert find("#approve").is_disabled() and find("#download").is_hidden()
        assert "no report in packet" in find("#source-view mark").inner_text()
        page.click('[aria-label="View source for Member ID"]')
        assert "000742" in find("#field-origin").inner_text()
        page.keyboard.press("Escape")
        page.click("#show-follow-up")
        assert "copy of the report" in find("#follow-up").inner_text()
        page.keyboard.press("Escape")

        # Same source, different requirements. Switching back restores Office A.
        page.select_option("#office-select", "office-b")
        assert find("#approve").is_enabled()
        page.click("#approve")
        doc = exported()
        assert doc["synthetic"] and doc["simulation"]
        assert doc["review"]["office"] == "office-b"
        assert doc["local_metadata"]["attachments"] == ["order"]
        page.select_option("#office-select", "office-a")
        assert find("#approve").is_disabled() and not find("#export-view").text_content()

        page.check("#review-report")
        assert find("#approve").is_disabled() and find("#save").is_enabled()
        page.click("#save")
        page.click("#approve")
        doc = exported()
        assert doc["review"]["version"] == 2 and doc["fields"]["member_id"] == "000742"
        assert doc["local_metadata"]["attachments"] == ["order", "report"]
        page.select_option("#field-facility", "Demo Imaging Center 02")
        assert find("#download").is_disabled()
        page.click("#save")
        assert find("#download").is_disabled() and find("#approve").is_enabled()

        page.select_option("#case-select", "002")
        assert not find("#field-facility").input_value() and find("#approve").is_disabled()
        page.click("#reject")
        assert find("#download").is_disabled() and find("#approve").is_disabled()
        page.select_option("#field-facility", "Demo Imaging Center 02")
        page.click("#save")
        page.click("#approve")
        assert exported()["fields"]["facility"] == "Demo Imaging Center 02"
        page.click("#reset")
        page.click("#confirm-action")
        assert find("#audit li").count() == 1 and find("#approve").is_disabled()
        assert not errors
        assert not any(url.startswith(("http:", "https:")) for url in requests)
    finally:
        context.close()
