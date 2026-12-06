"""Tests for Fase P3-D: Omnichannel document/image upload, unified owner_principal_id, and durable approvals."""

from __future__ import annotations

import builtins
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
import zipfile

from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.chat.pending_actions import (
    PendingAction,
    list_active_persisted_pending_actions,
    serialize_open_approval_item,
)
from monika.application.agent.chat_agent import ChatAgent
from monika.application.agent.harness.spill_store import SpillStore
from monika.application.analysis.tools.domain import document_parser as dp
from monika.application.analysis.tools.domain.memory_tool import MemoryActionInput, handle_memory_tool
from monika.application.analysis.tools.domain.multimodal_tools import store_validated_upload
from monika.core.security.owner_principal import (
    DEFAULT_OWNER_PRINCIPAL_ID,
    get_configured_owner_principal_id,
    resolve_owner_principal_id,
)
from monika.domain.risk.approval_hub import ApprovalHub
from monika.infrastructure.database.repositories.agent_chat_repository import SqlAlchemyAgentChatRepository
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard.routes.ws import agent_chat as ac_mod
from monika.interfaces.telegram.controllers import callback_execution, trading_orders


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 18), (20, 90, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _make_docx_bytes(paragraph: str = "Q4 Macro Outlook") -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph(paragraph)
    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "Asset"
    tbl.cell(0, 1).text = "Bias"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Levels"
    ws.append(["Symbol", "Support", "Resistance"])
    ws.append(["XAUUSD", 2320.5, 2385.0])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(text: str = "Federal Reserve FOMC Minutes") -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 260 Td ({text}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    font = writer._add_object(
        __import__("pypdf.generic", fromlist=["DictionaryObject"]).DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    page[NameObject("/Resources")] = writer._add_object(
        __import__("pypdf.generic", fromlist=["DictionaryObject"]).DictionaryObject(
            {
                NameObject("/Font"): __import__("pypdf.generic", fromlist=["DictionaryObject"]).DictionaryObject(
                    {NameObject("/F1"): font}
                )
            }
        )
    )
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Shared DocumentParser + ZIP-bomb + SpillStore confinement
# ---------------------------------------------------------------------------


def test_document_parser_all_formats_guards_and_confinement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SpillStore(root_dir=tmp_path)

    # MIME extension resolution branches
    assert dp.normalize_document_extension("report.PDF") == ".pdf"
    assert dp.normalize_document_extension(None, "application/pdf; charset=utf-8") == ".pdf"
    assert dp.normalize_document_extension(None, "text/plain") == ".txt"
    assert dp.normalize_document_extension(None, "text/html") == ".html"
    assert dp.normalize_document_extension(None, "unknown/custom-bin") == ""

    # Error branches: empty, oversized, .xls, unsupported ext, empty text, corrupt zip, zip bomb
    with pytest.raises(ValueError, match="empty"):
        dp.parse_and_sanitize_document_bytes(b"", filename="a.txt")
    with pytest.raises(ValueError, match="melebihi batas maksimum"):
        dp.parse_and_sanitize_document_bytes(b"abc", filename="a.txt", max_bytes=2)
    with pytest.raises(ValueError, match="legacy Excel"):
        dp.parse_and_sanitize_document_bytes(b"123", filename="old.xls")
    with pytest.raises(ValueError, match="belum didukung"):
        dp.parse_and_sanitize_document_bytes(b"123", filename="bin.exe")
    with pytest.raises(ValueError, match="ext"):
        dp.extract_document_sync(b"abc", ".exe")
    with pytest.raises(ValueError, match="tidak dapat diekstrak"):
        dp.parse_and_sanitize_document_bytes(b"   \n  ", filename="blank.txt")
    with pytest.raises(ValueError, match="korup"):
        dp.check_zip_bomb(b"not-a-zip")

    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sheet1.xml", "A" * (dp.MAX_ZIP_UNCOMPRESSED_BYTES + 2048))
    with pytest.raises(ValueError, match="melebihi batas aman"):
        dp.check_zip_bomb(bomb_buf.getvalue())

    # Valid DOCX, XLSX, CSV, JSON (valid & invalid), PDF, plain MD + truncation
    docx_res = dp.parse_and_sanitize_document_bytes(_make_docx_bytes(), filename="memo.docx")
    assert (
        docx_res.ext == ".docx"
        and "Q4 Macro Outlook" in docx_res.sanitized_text
        and "Asset | Bias" in docx_res.sanitized_text
    )

    xlsx_res = dp.parse_and_sanitize_document_bytes(_make_xlsx_bytes(), filename="levels.xlsx")
    assert xlsx_res.ext == ".xlsx" and "XAUUSD | 2320.5 | 2385" in xlsx_res.sanitized_text

    # Cover empty/long xlsx sheet capping branches
    monkeypatch.setattr(dp, "MAX_XLSX_ROWS_PER_SHEET", 3)
    xlsx_capped_txt, _ = dp.extract_xlsx_sync(_make_xlsx_bytes())
    assert "Symbol" in xlsx_capped_txt
    csv_capped_txt, _ = dp.extract_csv_sync(b"a,b\n,\n1,2\n3,4\n")
    assert csv_capped_txt == "a | b\n1 | 2"
    monkeypatch.undo()

    # Blank/multi-row XLSX & DOCX tables/rows coverage
    empty_doc_buf = io.BytesIO()
    from docx import Document as _DocCls

    d_empty = _DocCls()
    d_empty.add_table(rows=1, cols=1)
    d_empty.save(empty_doc_buf)
    assert dp.extract_docx_sync(empty_doc_buf.getvalue())[0] == ""

    empty_wb_buf = io.BytesIO()
    import openpyxl as _oxl

    w_empty = _oxl.Workbook()
    assert w_empty.active is not None
    w_empty.active.append([None, None])
    w_empty.save(empty_wb_buf)
    assert dp.extract_xlsx_sync(empty_wb_buf.getvalue())[0] == ""

    monkeypatch.setattr(dp, "MAX_XLSX_ROWS_PER_SHEET", 2)
    big_wb_buf = io.BytesIO()
    w_big = _oxl.Workbook()
    assert w_big.active is not None
    w_big.active.append(["H1", "H2"])
    w_big.active.append(["R1", "1"])
    w_big.active.append(["R2", "2"])
    w_big.save(big_wb_buf)
    big_xlsx_txt, _ = dp.extract_xlsx_sync(big_wb_buf.getvalue())
    assert "R1 | 1" in big_xlsx_txt and "R2" not in big_xlsx_txt
    monkeypatch.undo()

    json_ok, _ = dp.extract_plain_text_sync(b'{"a":1}', ".json")
    assert '"a": 1' in json_ok
    json_bad, _ = dp.extract_plain_text_sync(b"{not-json", ".json")
    assert json_bad == "{not-json"

    pdf_res = dp.parse_and_sanitize_document_bytes(_make_pdf_bytes(), filename="fomc.pdf")
    assert pdf_res.ext == ".pdf" and "Federal Reserve FOMC Minutes" in pdf_res.sanitized_text

    md_trunc = dp.parse_and_sanitize_document_bytes(b"line\n" * 50, filename="notes.md", max_chars=20)
    assert md_trunc.truncated is True and len(md_trunc.sanitized_text) <= 20

    # Missing optional dependencies graceful RuntimeError branches
    docx_sample = _make_docx_bytes()
    xlsx_sample = _make_xlsx_bytes()
    orig_import = builtins.__import__
    for missing_pkg in ("pypdf", "docx", "openpyxl"):

        def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == missing_pkg:
                raise ImportError(f"missing {missing_pkg}")
            return orig_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _fake_import)
        if missing_pkg == "pypdf":
            with pytest.raises(RuntimeError, match="pypdf"):
                dp.extract_pdf_pages_sync(b"%PDF")
        elif missing_pkg == "docx":
            with pytest.raises(RuntimeError, match="python-docx"):
                dp.extract_docx_sync(docx_sample)
        else:
            with pytest.raises(RuntimeError, match="openpyxl"):
                dp.extract_xlsx_sync(xlsx_sample)
        monkeypatch.setattr(builtins, "__import__", orig_import)

    # PDF with blank page skips empty text page cleanly
    from pypdf import PdfWriter

    blank_pdf_w = PdfWriter()
    blank_pdf_w.add_blank_page(width=200, height=200)
    blank_pdf_buf = io.BytesIO()
    blank_pdf_w.write(blank_pdf_buf)
    blank_pdf_txt, blank_pdf_cnt = dp.extract_pdf_pages_sync(blank_pdf_buf.getvalue())
    assert blank_pdf_txt == "" and blank_pdf_cnt == 1

    # Persist document & image in session SpillStore and test load_session_upload_attachments
    doc_meta = dp.store_validated_document_upload(
        b"symbol,bias\nXAUUSD,BULL\n",
        filename="bias.csv",
        session_id="sess_web_1",
        store=store,
    )
    img_meta = store_validated_upload(_make_png_bytes(), session_id="sess_web_1", store=store)

    # Empty / non-list fast paths
    assert dp.load_session_upload_attachments("sess_web_1", None, store=store) == (None, [])

    # External path outside SpillStore session dir MUST be rejected (anti-LFI)
    outside_file = tmp_path / "secret.json"
    outside_file.write_text('{"kind": "document", "formatted_block": "LEAK"}', encoding="utf-8")

    # Bad / missing / non-dict / unsupported-ext JSON & lookup by upload_id fallback
    bad_json = store.get_session_dir("sess_web_1") / "doc_1_bad.json"
    bad_json.write_text("{corrupt", encoding="utf-8")
    non_doc_json = store.get_session_dir("sess_web_1") / "doc_2_other.json"
    non_doc_json.write_text('{"kind": "document", "formatted_block": ""}', encoding="utf-8")
    list_json = store.get_session_dir("sess_web_1") / "doc_3_list.json"
    list_json.write_text("[1, 2]", encoding="utf-8")
    subdir_entry = store.get_session_dir("sess_web_1") / "bad_dir1.json"
    subdir_entry.mkdir(exist_ok=True)
    empty_png = store.get_session_dir("sess_web_1") / "empty_emp1.png"
    empty_png.write_bytes(b"")
    other_txt = store.get_session_dir("sess_web_1") / "note_txt1.txt"
    other_txt.write_text("plain", encoding="utf-8")

    # Call 1: malformed, blank, outside-path, bad json, empty json
    assert dp.load_session_upload_attachments(
        "sess_web_1",
        [
            "not-a-dict",
            {"upload_id": "", "locator": ""},
            {"locator": str(outside_file)},
            {"locator": str(bad_json)},
            {"locator": str(non_doc_json)},
        ],
        store=store,
    ) == (None, [])

    # Call 1b: list JSON + non-file directory entry via upload_id fallback
    assert dp.load_session_upload_attachments(
        "sess_web_1",
        [
            {"locator": str(list_json)},
            {"upload_id": "dir1"},
        ],
        store=store,
    ) == (None, [])

    # Call 2: valid doc by upload_id + valid image + duplicate image ignored + empty image + unknown suffix
    loaded_img, loaded_docs = dp.load_session_upload_attachments(
        "sess_web_1",
        [
            {"locator": str(empty_png), "upload_id": "emp1"},
            {"locator": str(other_txt), "upload_id": "txt1"},
            {"upload_id": doc_meta["upload_id"]},
            {"locator": img_meta["locator"], "upload_id": img_meta["upload_id"]},
            {"locator": img_meta["locator"], "upload_id": "second_img_ignored"},
        ],
        store=store,
    )
    assert loaded_img is not None and loaded_img.startswith(b"\x89PNG")
    assert len(loaded_docs) == 1 and "LEAK" not in loaded_docs[0] and "<untrusted_document" in loaded_docs[0]

    # Missing upload_id / symlink-like escape / non-matching glob fallback
    assert dp.load_session_upload_attachments(
        "sess_web_1",
        [{"upload_id": "!!!"}, {"upload_id": "missing_id"}],
        store=store,
    ) == (None, [])
    assert dp.load_session_upload_attachments("missing_sess", [{"upload_id": "missing_id"}], store=store) == (None, [])


# ---------------------------------------------------------------------------
# 2. Unified owner_principal_id + Omnichannel Memory + Non-Admin Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_owner_principal_unification_and_omnichannel_memory_parity(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MONIKA_OWNER_PRINCIPAL_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_ADMIN_CHAT_ID", raising=False)

    assert get_configured_owner_principal_id({}) == DEFAULT_OWNER_PRINCIPAL_ID
    assert get_configured_owner_principal_id({"security": {"owner_principal_id": "master_desk"}}) == "master_desk"
    monkeypatch.setenv("MONIKA_OWNER_PRINCIPAL_ID", "env_owner")
    assert get_configured_owner_principal_id({}) == "env_owner"
    monkeypatch.delenv("MONIKA_OWNER_PRINCIPAL_ID", raising=False)

    assert resolve_owner_principal_id("x", explicit_principal="custom_adm") == "custom_adm"
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "777001")
    assert (
        resolve_owner_principal_id("dm:777001:1", explicit_principal="!!!", is_admin=True, interface="telegram")
        == "owner"
    )
    monkeypatch.delenv("TELEGRAM_ADMIN_CHAT_ID", raising=False)
    assert resolve_owner_principal_id("", is_admin=True) == "owner"
    assert resolve_owner_principal_id("", is_admin=False) == ""
    assert resolve_owner_principal_id("owner", is_admin=False) == "owner"

    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "777001")
    assert resolve_owner_principal_id("dm:777001:1", is_admin=True, interface="telegram") == "owner"
    assert resolve_owner_principal_id("dash_admin", is_admin=True, interface="web") == "owner"
    assert resolve_owner_principal_id("cli_user", is_admin=True, interface="cli") == "owner"
    # Non-admin operator remains strictly isolated
    assert resolve_owner_principal_id("user_beta", is_admin=False, interface="telegram") == "user_beta"
    assert resolve_owner_principal_id("dm:888002:0", is_admin=False, interface="telegram") == "dm:888002:0"

    # End-to-end DB round-trip: save via Telegram admin ChatAgent -> read via Web & CLI ChatAgents!
    repo = SqlAlchemyAgentChatRepository()

    @asynccontextmanager
    async def _tx_open():
        yield db_session

    monkeypatch.setattr(repo, "open_tx", _tx_open)
    settings = {"security": {"owner_principal_id": "owner"}, "llm": {}}

    tg_agent = ChatAgent(settings=settings, user_id="dm:777001:1", is_admin=True, interface="telegram")
    web_agent = ChatAgent(
        settings=settings,
        user_id="dash_session_tab99",
        is_admin=True,
        interface="interactive",
        principal_id=resolve_owner_principal_id("dash_admin", settings=settings, is_admin=True, interface="web"),
    )
    cli_agent = ChatAgent(settings=settings, user_id="cli_user", is_admin=True, interface="cli")
    non_admin_agent = ChatAgent(settings=settings, user_id="dm:888002:0", is_admin=False, interface="telegram")

    assert tg_agent.principal_id == web_agent.principal_id == cli_agent.principal_id == "owner"
    assert non_admin_agent.principal_id == "dm:888002:0"

    with patch("monika.application.bootstrap.resolve_port", return_value=repo):
        exec_tg = SimpleNamespace(user_id=tg_agent.user_id, principal_id=tg_agent.principal_id, is_admin=True)
        res_add = await handle_memory_tool(
            MemoryActionInput(action="add", scope="user", key="preferred_session", value="London-NY overlap"),
            executor=exec_tg,
            session=db_session,
        )
        assert res_add["status"] == "success"

        # CLI reads exact same owner memory
        exec_cli = SimpleNamespace(user_id=cli_agent.user_id, principal_id=cli_agent.principal_id, is_admin=True)
        res_cli = await handle_memory_tool(
            MemoryActionInput(action="list", scope="user"),
            executor=exec_cli,
            session=db_session,
        )
        assert res_cli["count"] == 1 and "London-NY overlap" in res_cli["entries"][0]["value"]

        # Web prompt_builder injects the memory into system_prompt <user_memory_notes>
        web_prompt = await web_agent._build_system_prompt(
            db_session, domain_profile="trading", task_role="chat_medium", task_prompt="hi"
        )
        web_text = "\n".join(web_prompt) if isinstance(web_prompt, tuple) else str(web_prompt)
        assert "London-NY overlap" in web_text

        # Non-admin user NEVER sees owner's memory
        other_prompt = await non_admin_agent._build_system_prompt(
            db_session, domain_profile="trading", task_role="chat_medium", task_prompt="hi"
        )
        other_text = "\n".join(other_prompt) if isinstance(other_prompt, tuple) else str(other_prompt)
        assert "London-NY overlap" not in other_text


# ---------------------------------------------------------------------------
# 3. Web Upload Route + WS Attachment Turn + Durable Reload/Telegram Approvals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_omnichannel_web_upload_ws_and_durable_approvals(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ApprovalHub.reset_instance()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_k")
    monkeypatch.setattr("monika.application.agent.harness.spill_store.get_data_dir", lambda: tmp_path, raising=False)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)

    # 3A. Web POST /api/v1/uploads accepts documents (PDF/CSV) alongside PNG images
    valid_ws_sid = "dash:admin:11223344"
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        r_pdf = await client.post(
            "/api/v1/uploads",
            data={"session_id": valid_ws_sid},
            files={"file": ("fomc.pdf", _make_pdf_bytes("Rate cut guidance"), "application/pdf")},
        )
        assert r_pdf.status_code == 200
        pdf_payload = r_pdf.json()
        assert pdf_payload["kind"] == "document" and "Rate cut guidance" in (pdf_payload["extracted_text"] or "")

        r_img = await client.post(
            "/api/v1/uploads",
            data={"session_id": valid_ws_sid},
            files={"file": ("chart.png", _make_png_bytes(), "image/png")},
        )
        assert r_img.status_code == 200
        img_payload = r_img.json()
        assert img_payload["kind"] == "image"

        r_xls = await client.post(
            "/api/v1/uploads",
            data={"session_id": valid_ws_sid},
            files={"file": ("bad.xls", b"legacy", "application/vnd.ms-excel")},
        )
        assert r_xls.status_code == 400 and ".xlsx" in r_xls.json()["detail"]

        # Cover store_validated_document override hook cleanly
        from monika.interfaces.dashboard.routes import uploads as uploads_mod

        monkeypatch.setattr(
            uploads_mod,
            "store_validated_document",
            lambda _b, **_kw: {
                "upload_id": "doc_ovr",
                "locator": "spill/doc_ovr.json",
                "mime_type": "text/plain",
                "bytes_total": 3,
                "width": 0,
                "height": 0,
                "sha256": "abc",
                "kind": "document",
            },
        )
        r_doc_ovr = await client.post(
            "/api/v1/uploads",
            data={"session_id": valid_ws_sid},
            files={"file": ("note.txt", b"abc", "text/plain")},
        )
        assert r_doc_ovr.status_code == 200 and r_doc_ovr.json()["upload_id"] == "doc_ovr"
        monkeypatch.setattr(uploads_mod, "store_validated_document", None)

    # 3B. Durable PendingAction serialization & DB list/cleanup (valid + expired + corrupt)
    repo = SqlAlchemyAgentChatRepository()

    @asynccontextmanager
    async def _tx_open():
        yield db_session

    monkeypatch.setattr(repo, "open_tx", _tx_open)

    assert PendingAction._parse_iso_optional("not-a-date") is None
    now = datetime.now(timezone.utc)
    pa_valid = PendingAction(
        "act_web_1",
        "place_order",
        {"symbol": "XAUUSD", "direction": "BUY", "volume": 0.1},
        "BUY 0.1 XAUUSD",
        expires_at=now + timedelta(minutes=10),
    )
    pa_expired = PendingAction(
        "act_exp_1",
        "place_order",
        {"symbol": "EURUSD"},
        "Expired order",
        expires_at=now - timedelta(minutes=5),
    )
    await repo.upsert_pending_action(
        tx=db_session, action_id=pa_valid.action_id, payload_json=json.dumps(pa_valid.to_dict()), description="valid"
    )
    await repo.upsert_pending_action(
        tx=db_session, action_id=pa_expired.action_id, payload_json=json.dumps(pa_expired.to_dict()), description="exp"
    )
    await repo.upsert_pending_action(tx=db_session, action_id="act_corrupt", payload_json="{bad", description="bad")

    assert serialize_open_approval_item({"id": "d1"})["id"] == "d1"
    ser_pa = serialize_open_approval_item(pa_valid)
    assert ser_pa["action_id"] == "act_web_1" and ser_pa["expires_in"] >= 1

    hub_req = ApprovalHub.get_instance().create_request("hub_1", symbol="EURUSD", action="SELL")
    ser_hub = serialize_open_approval_item(hub_req)
    assert ser_hub["action_id"] == "hub_1" and ser_hub["params"]["symbol"] == "EURUSD"
    # Hub request with symbol="ALL" and non-dict details
    ser_all = serialize_open_approval_item(SimpleNamespace(token="h2", symbol="ALL", details="bad", expires_at=None))
    assert ser_all["params"] == {} and ser_all["expires_in"] == 120

    restored = await list_active_persisted_pending_actions(store=repo)
    assert [p.action_id for p in restored] == ["act_web_1"]
    # Expired & corrupt were cleaned automatically
    assert await repo.get_pending_action_payload(tx=db_session, action_id="act_exp_1") is None
    assert await repo.get_pending_action_payload(tx=db_session, action_id="act_corrupt") is None

    # Error/empty/sync store paths
    assert await list_active_persisted_pending_actions(store=SimpleNamespace()) == []
    sync_store = SimpleNamespace(
        list_pending_action_payloads=lambda **_kw: [],
        delete_pending_action=AsyncMock(return_value=0),
        open_tx=_tx_open,
    )
    assert await list_active_persisted_pending_actions(store=sync_store) == []
    boom_store = SimpleNamespace(
        list_pending_action_payloads=lambda **_kw: (_ for _ in ()).throw(RuntimeError("db down")),
        delete_pending_action=AsyncMock(return_value=0),
        open_tx=_tx_open,
    )
    assert await list_active_persisted_pending_actions(store=boom_store) == []

    # 3C. Telegram cmd_approvals & handle_approval_callback see & resolve persisted DB PendingAction
    replies: list[str] = []
    tg_msg = SimpleNamespace(
        chat=SimpleNamespace(send_action=AsyncMock()),
        reply_text=AsyncMock(side_effect=lambda txt, **_kw: replies.append(txt)),
    )
    tg_upd = SimpleNamespace(message=tg_msg, effective_user=SimpleNamespace(id=777001))
    bot = SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=lambda _u: True)
    with patch("monika.application.bootstrap.resolve_port", return_value=repo):
        await trading_orders.cmd_approvals(bot, tg_upd, SimpleNamespace(args=[]))
    assert replies and "act_web_1" in replies[0]

    # When Hub AND DB both hold act_web_1, cmd_approvals deduplicates cleanly
    ApprovalHub.get_instance().create_request("act_web_1", symbol="XAUUSD", action="BUY")
    with patch("monika.application.bootstrap.resolve_port", return_value=repo):
        await trading_orders.cmd_approvals(bot, tg_upd, SimpleNamespace(args=[]))
    ApprovalHub.reset_instance()

    edited_texts: list[str] = []
    query = SimpleNamespace(
        answer=AsyncMock(), edit_message_text=AsyncMock(side_effect=lambda t: edited_texts.append(t))
    )
    fake_tg_agent = SimpleNamespace(
        confirm_action=AsyncMock(return_value=(True, "Executed act_web_1")),
        reject_action=AsyncMock(return_value="Rejected act_web_1"),
    )
    bot._resolve_action_agent = AsyncMock(return_value=fake_tg_agent)
    assert await callback_execution.handle_approval_callback(bot, tg_upd, query, 777001, "appr_yes:act_web_1") is True
    assert "Executed act_web_1" in edited_texts[-1]
    assert await callback_execution.handle_approval_callback(bot, tg_upd, query, 777001, "appr_no:act_web_1") is True
    assert "Rejected act_web_1" in edited_texts[-1]
    bot._resolve_action_agent = AsyncMock(return_value=None)
    assert await callback_execution.handle_approval_callback(bot, tg_upd, query, 777001, "appr_yes:missing") is True
    assert await callback_execution.handle_approval_callback(bot, tg_upd, query, 777001, "appr_no:missing") is True

    # 3D. WebSocket /ws/agent-chat forwards image_bytes + doc block on attachment message and hydrates open_approvals on reload
    captured_calls: list[dict[str, Any]] = []

    class _HashableWsAgent:
        def __init__(self) -> None:
            self.is_admin = True
            self.principal_id = ""
            self.handle = AsyncMock(
                side_effect=lambda msg, **kw: (captured_calls.append({"msg": msg, **kw}) or "Analyzed attachment", None)
            )
            self.confirm_action = AsyncMock(side_effect=[(True, "ok"), (False, "fail")])
            self.approve_for_session = AsyncMock(side_effect=[(True, "ok"), (False, "fail")])
            self.reject_action = AsyncMock(return_value="denied")
            self.reset = AsyncMock(return_value=0)
            self.interrupt = MagicMock(return_value=True)

        def set_tool_event_listener(self, _fn: Any) -> None:
            return None

    fake_ws_agent = _HashableWsAgent()

    # Also test run_chat_turn_impl TypeError fallback when image_bytes is given on legacy handle(text)
    from monika.interfaces.dashboard.routes.ws.agent_chat_turn import run_chat_turn_impl

    ws_legacy_frames: list[dict[str, Any]] = []
    ws_legacy = SimpleNamespace(
        send_json=AsyncMock(side_effect=lambda p: ws_legacy_frames.append(p)), send_text=AsyncMock()
    )

    async def _legacy_handle(msg: str) -> tuple[str, None]:
        return (f"legacy:{msg}", None)

    legacy_agent = SimpleNamespace(handle=_legacy_handle)
    await run_chat_turn_impl(ws_legacy, legacy_agent, "dash_sess_1", "img prompt", [], image_bytes=b"\x89PNG\r\n\x1a\n")
    assert any(f.get("type") == "complete" and "legacy:img prompt" in f.get("text", "") for f in ws_legacy_frames)

    sent_ws_frames: list[dict[str, Any]] = []
    from starlette.websockets import WebSocketDisconnect

    incoming_msgs = iter(
        [
            json.dumps(
                {
                    "type": "message",
                    "text": "",
                    "model": "auto",
                    "attachments": [
                        {"upload_id": img_payload["upload_id"], "locator": img_payload["locator"], "kind": "image"},
                        {"upload_id": pdf_payload["upload_id"], "locator": pdf_payload["locator"], "kind": "document"},
                    ],
                }
            ),
            json.dumps(
                {
                    "type": "message",
                    "text": "",
                    "model": "auto",
                    "attachments": [
                        {"upload_id": pdf_payload["upload_id"], "locator": pdf_payload["locator"], "kind": "document"}
                    ],
                }
            ),
            json.dumps({"type": "approval_response", "action_id": "act_web_1", "decision": "allow_once"}),
            json.dumps({"type": "approval_response", "action_id": "act_web_1", "decision": "allow_once"}),
            json.dumps({"type": "approval_response", "action_id": "act_web_1", "decision": "allow_session"}),
            json.dumps({"type": "approval_response", "action_id": "act_web_1", "decision": "allow_session"}),
        ]
    )

    class _FakeWs:
        client = SimpleNamespace(host="127.0.0.1", port=50000)
        headers = {"x-api-key": "adm_k"}
        query_params = {"session_id": valid_ws_sid}
        cookies: dict[str, str] = {}
        state = SimpleNamespace()

        async def accept(self) -> None:
            return None

        async def close(self, **_kw: Any) -> None:
            return None

        async def send_json(self, payload: dict[str, Any]) -> None:
            sent_ws_frames.append(payload)

        async def send_text(self, payload: str) -> None:
            return None

        async def receive_text(self) -> str:
            await asyncio.sleep(0.02)
            try:
                return next(incoming_msgs)
            except StopIteration:
                raise WebSocketDisconnect(code=1000)

    import asyncio

    # Seed duplicate + blank-id Hub requests alongside DB persisted action
    req_act1 = ApprovalHub.get_instance().create_request("act_web_1", symbol="XAUUSD", action="BUY")
    dup_hub = SimpleNamespace(get_open_requests=lambda: [{"action_id": ""}, req_act1])
    # Also persist a second unseeded PendingAction so persisted.action_id not in seen_aids runs!
    pa_second = PendingAction(
        "act_web_2", "place_order", {"symbol": "GBPUSD"}, "BUY GBPUSD", expires_at=now + timedelta(minutes=10)
    )
    await repo.upsert_pending_action(
        tx=db_session, action_id=pa_second.action_id, payload_json=json.dumps(pa_second.to_dict()), description="second"
    )

    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance", return_value=dup_hub),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=fake_ws_agent),
        patch("monika.application.bootstrap.resolve_port", return_value=repo),
    ):
        await ac_mod.websocket_agent_chat(_FakeWs())

    open_apprs = [f for f in sent_ws_frames if f.get("type") == "open_approvals"]
    assert open_apprs and any(r["action_id"] == "act_web_2" for r in open_apprs[0]["requests"])
    assert captured_calls and captured_calls[0]["image_bytes"].startswith(b"\x89PNG")
    assert "<untrusted_document" in captured_calls[0]["msg"]
    assert "<untrusted_document" in captured_calls[1]["msg"]

    # Slotted ChatAgent in websocket_agent_chat exercises principal_id setattr fallback cleanly
    class _SlottedWsAgent:
        __slots__ = ("is_admin",)

        def __init__(self) -> None:
            self.is_admin = True

        def set_tool_event_listener(self, _fn: Any) -> None:
            return None

    class _QuickCloseWs(_FakeWs):
        async def receive_text(self) -> str:
            raise WebSocketDisconnect(code=1000)

    with (
        patch("monika.core.config.settings.load_settings", return_value={"llm": {"task_roles": {}}}),
        patch("monika.application.agent.chat_agent.ChatAgent", return_value=_SlottedWsAgent()),
        patch("monika.application.bootstrap.resolve_port", return_value=repo),
    ):
        await ac_mod.websocket_agent_chat(_QuickCloseWs())

    # 3E. Telegram media_vision remaining document edge branches (no-ext PDF MIME, unsupported ext, oversized body)
    from monika.interfaces.telegram.controllers import media_vision

    mv_replies: list[str] = []

    class _FakeDocFile:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def download_to_memory(self, buf: io.BytesIO) -> None:
            buf.write(self._payload)

    for doc_spec in (
        SimpleNamespace(
            file_name="no_ext_doc",
            mime_type="application/pdf",
            file_size=50,
            get_file=AsyncMock(return_value=_FakeDocFile(b"")),
        ),
        SimpleNamespace(
            file_name="bad.exe",
            mime_type="application/octet-stream",
            file_size=50,
            get_file=AsyncMock(return_value=_FakeDocFile(b"")),
        ),
        SimpleNamespace(
            file_name="big.pdf",
            mime_type="application/pdf",
            file_size=None,
            get_file=AsyncMock(return_value=_FakeDocFile(b"A" * (media_vision.MAX_DOCUMENT_BYTES + 10))),
        ),
    ):
        mv_upd = SimpleNamespace(
            message=SimpleNamespace(
                document=doc_spec,
                caption="",
                chat=SimpleNamespace(send_action=AsyncMock()),
                reply_text=AsyncMock(side_effect=lambda t, **_kw: mv_replies.append(t)),
                message_thread_id=None,
            ),
            effective_user=SimpleNamespace(id=777001),
            effective_chat=SimpleNamespace(id=777001),
        )
        await media_vision.handle_document_message(bot, mv_upd, SimpleNamespace(), SimpleNamespace())
    assert any("Format dokumen" in m or "melebihi batas" in m for m in mv_replies)
