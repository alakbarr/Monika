from __future__ import annotations

import asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from monika.application.evals.eval_runner import ABEvalRunner
from monika.core.telemetry.tracing.otlp_exporter import OTLPSpanExporter
from monika.interfaces.dashboard.routes.common import StreamSequenceManager, get_buffered_events_since
from monika.interfaces.dashboard.routes.websocket import websocket_router
from monika.interfaces.gateway.acp_server import AcpServer


def test_ws_ticket_and_since_seq_buffer() -> None:
    from monika.interfaces.dashboard.rbac import Role

    app = FastAPI()

    @app.middleware("http")
    async def _inject_viewer_role(request, call_next):
        request.state.role = Role.VIEWER
        return await call_next(request)

    app.include_router(websocket_router)
    client = TestClient(app)

    res = client.post("/api/v1/ws/ticket")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "success"
    assert isinstance(body["ticket"], str) and len(body["ticket"]) > 10

    seq1 = StreamSequenceManager.record_event({"type": "delta", "session_id": "s_ws_1", "text": "a"})["seq"]
    seq2 = StreamSequenceManager.record_event({"type": "delta", "session_id": "s_ws_1", "text": "b"})["seq"]
    missed = get_buffered_events_since(seq1)
    assert any(ev.get("seq") == seq2 for ev in missed)


@pytest.mark.asyncio
async def test_otlp_exporter_non_blocking_async_export(monkeypatch: pytest.MonkeyPatch) -> None:
    exporter = OTLPSpanExporter(endpoint="http://127.0.0.1:4318/v1/traces", batch_size=2, enabled=False)
    exporter._enabled = True

    async def _fake_flush_async() -> bool:
        exporter._buffer.clear()
        return True

    monkeypatch.setattr(exporter, "flush_async", _fake_flush_async)
    exporter.export_span({"trace_id": "t1", "span_id": "s1", "name": "step_1"})
    exporter.export_span({"trace_id": "t1", "span_id": "s2", "name": "step_2"})
    await asyncio.sleep(0.02)
    assert len(exporter._buffer) == 0


@pytest.mark.asyncio
async def test_keyless_multi_turn_ci_corpus_and_acp_binding() -> None:
    runner = ABEvalRunner()
    report = await runner.run_keyless_multi_turn_corpus()
    assert report["total"] > 0
    assert report["all_passed"] is True

    acp = AcpServer(unified_loop=object())
    assert acp.unified_loop is not None
