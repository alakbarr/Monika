# ==============================================================================
# File: tests/unit/infrastructure/browser/test_session_browser.py
# ==============================================================================

from pathlib import Path
import pytest

from monika.infrastructure.browser.playwright_controller import PlaywrightUnavailableError
from monika.infrastructure.browser.session_browser import (
    CompactDomExtractor,
    SessionBrowserController,
)


def test_compact_dom_extractor_compression():
    raw_html = (
        "<!DOCTYPE html><html><head><title>Forex Portal</title>"
        "<style>body { color: red; }</style>"
        "<script>console.log('track');</script></head>"
        "<body>"
        "<h1>Economic Calendar</h1>"
        "<p>Upcoming high volatility interest rate decision.</p>"
        "<form action='/submit'>"
        "  <input type='text' name='search_symbol' value='EURUSD'>"
        "  <button id='btn-search'>Search Quotes</button>"
        "</form>"
        "<a href='/pairs/gbpusd'>GBP/USD Details</a>"
        "</body></html>"
    )

    extractor = CompactDomExtractor()
    extractor.feed(raw_html)
    extractor.close()

    assert extractor.title == "Forex Portal"
    assert extractor.interactive_count >= 3  # input, button, link

    compressed = extractor.get_compressed_dom()
    assert "# Economic Calendar" in compressed
    assert '[input:text] name="search_symbol"' in compressed
    assert '[button] id="btn-search" text="Search Quotes"' in compressed
    assert '[link] href="/pairs/gbpusd" text="GBP/USD Details"' in compressed

    # Verify style and script noise were completely stripped
    assert "color: red" not in compressed
    assert "console.log" not in compressed


@pytest.mark.asyncio
async def test_session_browser_controller_file_navigation(tmp_path: Path):
    sample_page = tmp_path / "dashboard.html"
    sample_page.write_text(
        "<html><head><title>MT5 Bridge</title></head>"
        "<body>"
        "<h2>Order Execution Dashboard</h2>"
        "<input type='text' name='lot_size' value='0.10'>"
        "<button id='btn-submit'>Submit Order</button>"
        "<a href='/history'>View History</a>"
        "</body></html>",
        encoding="utf-8",
    )

    controller = SessionBrowserController(data_root=tmp_path / "sessions")
    session_id = "test-browser-sess-01"

    # 1. Navigate to file:// must be blocked (fail-closed SSRF policy)
    snapshot = await controller.navigate(session_id, sample_page.as_uri())
    assert snapshot.status_code == 403
    assert "MT5 Bridge" not in snapshot.compressed_dom
    assert "Submit Order" not in snapshot.compressed_dom

    # 2. Type text / Click button without live Playwright page must fail closed (no fake mocks)
    with pytest.raises(PlaywrightUnavailableError):
        await controller.type_text(session_id, target_name="lot_size", text="0.50")

    with pytest.raises(PlaywrightUnavailableError):
        await controller.click(session_id, target="Submit Order")

    # 3. Close session
    closed = await controller.close_session(session_id)
    assert closed is True
