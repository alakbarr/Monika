from __future__ import annotations

import asyncio
import base64
import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from monika.application.agent.chat.prompt_builder import PromptBuilderMixin
from monika.application.analysis.tools.domain.computer_use_tool import (
    _SNAPSHOT_METADATA,
    _SNAPSHOT_TTL_SECONDS,
    record_snapshot_metadata,
    validate_snapshot_metadata,
)
from monika.application.analysis.tools.domain.multimodal_tools import (
    ChartVisionInput,
    handle_chart_vision_analyze,
    store_validated_upload,
)
from monika.infrastructure.browser.playwright_controller import PlaywrightBrowserController
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy, resolve_and_validate_host
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate


@pytest.mark.asyncio
async def test_ssrf_proxy_blocks_private_loopback_ports_and_requires_auth() -> None:
    with pytest.raises(PermissionError, match="loopback"):
        await resolve_and_validate_host("localhost", 80)

    with pytest.raises(PermissionError, match="private/reserved"):
        await resolve_and_validate_host("127.0.0.1", 443)

    with pytest.raises(PermissionError, match="disallowed port"):
        await resolve_and_validate_host("93.184.216.34", 8080)

    proxy = SSRFEnforcingProxy(require_auth=True)
    port = await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
        await writer.drain()
        resp = await asyncio.wait_for(reader.read(1024), timeout=3.0)
        writer.close()
        await writer.wait_closed()
        assert b"407 Proxy Authentication Required" in resp

        creds = base64.b64encode(f"{proxy.username}:{proxy.password}".encode("ascii")).decode("ascii")
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", port)
        writer2.write(
            f"CONNECT 127.0.0.1:443 HTTP/1.1\r\nHost: 127.0.0.1:443\r\nProxy-Authorization: Basic {creds}\r\n\r\n".encode(
                "ascii"
            )
        )
        await writer2.drain()
        resp2 = await asyncio.wait_for(reader2.read(1024), timeout=3.0)
        writer2.close()
        await writer2.wait_closed()
        assert b"403 Forbidden" in resp2
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_playwright_controller_aria_refs_and_close() -> None:
    controller = PlaywrightBrowserController()
    refs = controller.build_aria_refs(
        [
            {"role": "button", "name": "Submit Order", "value": ""},
            {"role": "textbox", "name": "Lot Size", "value": "0.01"},
        ]
    )
    assert refs == [
        {"ref": "e1", "role": "button", "name": "Submit Order", "value": ""},
        {"ref": "e2", "role": "textbox", "name": "Lot Size", "value": "0.01"},
    ]
    await controller.close()
    assert controller._browser is None
    assert controller._proxy is None


def test_prompt_builder_detects_image_mime_from_magic_bytes() -> None:
    builder = PromptBuilderMixin()
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    webp_bytes = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 16
    gif_bytes = b"GIF89a" + b"\x00" * 16
    jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 16

    for payload, expected_mime in [
        (png_bytes, "image/png"),
        (webp_bytes, "image/webp"),
        (gif_bytes, "image/gif"),
        (jpg_bytes, "image/jpeg"),
    ]:
        blocks = builder._format_user_message_payload("inspect", image_bytes=payload)
        assert isinstance(blocks, list)
        img_block = next(b for b in blocks if b.get("type") == "image")
        assert img_block["source"]["media_type"] == expected_mime


@pytest.mark.asyncio
async def test_uploads_endpoint_strips_exif_and_enforces_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    buf = io.BytesIO()
    img = Image.new("RGB", (24, 16), color=(12, 34, 56))
    exif = Image.Exif()
    exif[0x010E] = "SensitiveCameraGPSMetadata"
    img.save(buf, format="JPEG", exif=exif)
    raw_jpg = buf.getvalue()

    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops_upload_key")
    monkeypatch.setenv("DASHBOARD_API_KEY", "")

    app = assemble_unified_dashboard_app()
    client = TestClient(app)

    unauth_res = client.post(
        "/api/v1/uploads",
        data={"session_id": "sess-upload-1"},
        files={"file": ("chart.jpg", raw_jpg, "image/jpeg")},
    )
    assert unauth_res.status_code == 401

    res = client.post(
        "/api/v1/uploads",
        headers={"X-API-Key": "ops_upload_key"},
        data={"session_id": "sess-upload-1"},
        files={"file": ("chart.jpg", raw_jpg, "image/jpeg")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["mime_type"] == "image/jpeg"
    assert body["width"] == 24
    assert body["height"] == 16
    saved_path = Path(body["locator"])
    assert saved_path.exists()
    with Image.open(saved_path) as reloaded:
        assert len(reloaded.getexif()) == 0

    bad_res = client.post(
        "/api/v1/uploads",
        headers={"X-API-Key": "ops_upload_key"},
        files={"file": ("bad.bin", b"not an image or supported document", "application/octet-stream")},
    )
    assert bad_res.status_code == 400

    with pytest.raises(ValueError, match="exceeds maximum"):
        store_validated_upload(raw_jpg, session_id="s1", max_bytes=10)

    vision = await handle_chart_vision_analyze(
        ChartVisionInput(image_path_or_base64=str(saved_path), symbol="XAUUSD", timeframe="M15")
    )
    assert vision["success"] is True
    assert any(block.get("type") == "image" for block in vision["content_blocks"])


def test_computer_use_snapshot_metadata_binding_and_ttl() -> None:
    _SNAPSHOT_METADATA.clear()
    snap_id = "snap_unit_1"
    record_snapshot_metadata(snap_id, hwnd=12345, rect=(0, 0, 800, 600), dpi=(1.25, 1.25))

    assert validate_snapshot_metadata(snap_id, 12345, (0, 0, 800, 600), (1.25, 1.25)) is None
    assert "mismatch" in (validate_snapshot_metadata(snap_id, 99999, (0, 0, 800, 600), (1.25, 1.25)) or "")
    assert "mismatch" in (validate_snapshot_metadata(snap_id, 12345, (10, 0, 810, 600), (1.25, 1.25)) or "")
    assert "mismatch" in (validate_snapshot_metadata(snap_id, 12345, (0, 0, 800, 600), (1.0, 1.0)) or "")

    _SNAPSHOT_METADATA[snap_id] = (
        time.monotonic() - _SNAPSHOT_TTL_SECONDS - 1.0,
        12345,
        (0, 0, 800, 600),
        (1.25, 1.25),
    )
    assert "Stale" in (validate_snapshot_metadata(snap_id, 12345, (0, 0, 800, 600), (1.25, 1.25)) or "")


def test_voice_safety_gate_rejects_questions_but_accepts_imperative() -> None:
    q1 = VoiceSafetyGate.extract_trade_intent("Should I buy EURUSD right now?")
    assert q1.is_trade_command is False

    q2 = VoiceSafetyGate.extract_trade_intent("apa sebaiknya buy gold xauusd")
    assert q2.is_trade_command is False

    cmd = VoiceSafetyGate.extract_trade_intent("buy 0.1 lot eurusd")
    assert cmd.is_trade_command is True
    assert cmd.action == "BUY"
    assert cmd.symbol == "EURUSD"
