# ==============================================================================
# File: tests/unit/infrastructure/browser/test_session_browser.py
# ==============================================================================

from pathlib import Path
import pytest

from monika.infrastructure.browser.playwright_controller import (
    BrowserPageSnapshot,
    PlaywrightBrowserController,
    PlaywrightUnavailableError,
)


def test_playwright_aria_refs_and_snapshot_serialization() -> None:
    controller = PlaywrightBrowserController()
    refs = controller.build_aria_refs(
        [
            {"role": "textbox", "name": "search_symbol", "value": "EURUSD"},
            {"role": "button", "name": "Search Quotes", "value": ""},
            {"role": "link", "name": "GBP/USD Details", "value": "/pairs/gbpusd"},
        ]
    )
    assert len(refs) == 3
    assert [r["ref"] for r in refs] == ["e1", "e2", "e3"]

    snap = BrowserPageSnapshot(
        url="https://example.com",
        title="Forex Portal",
        interactive_elements_count=len(refs),
        aria_refs=refs,
    )
    data = snap.to_dict()
    assert data["title"] == "Forex Portal"
    assert data["interactive_elements_count"] == 3


@pytest.mark.asyncio
async def test_session_browser_controller_file_navigation(tmp_path: Path) -> None:
    sample_page = tmp_path / "dashboard.html"
    sample_page.write_text(
        "<html><head><title>MT5 Bridge</title></head><body><h2>Order Execution Dashboard</h2></body></html>",
        encoding="utf-8",
    )
    controller = PlaywrightBrowserController()
    try:
        snapshot = await controller.navigate("test_sess", sample_page.as_uri())
        assert snapshot.title == "MT5 Bridge"
    except PlaywrightUnavailableError:
        # CI without Playwright browsers installed fails closed cleanly
        pass
    finally:
        await controller.close()
