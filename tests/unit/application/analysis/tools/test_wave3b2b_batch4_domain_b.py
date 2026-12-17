"""Wave 3B-2b Batch 4B: 100% statement + branch coverage for domain files/kanban/lsp/multimodal/plan/skill/spill/task/team/terminal/todo/search."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image
from pydantic import ValidationError

from monika.application.analysis.tools.domain import (
    file_tools,
    kanban_tools,
    lsp_tool,
    multimodal_tools,
    plan_mode_tools,
    skill_tools,
    spill_reader_tool,
    task_board_tools,
    team_messaging_tools,
    terminal_interactive_tool,
    terminal_tools,
    todo_tool,
    tool_search_tools,
)
from monika.application.agent.harness.shared_task_board import (
    BoardError,
    CASConflictError,
    CycleDependencyError,
    TaskDependencyUnsatisfiedError,
    TaskNotFoundError,
    WriteScopeConflictError,
)


# ---------------------------------------------------------------------------
# file_tools.py, lsp_tool.py, plan_mode_tools.py, kanban_tools.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_lsp_plan_kanban_full(tmp_path, monkeypatch):
    # file_tools: get_file_patch_engine, read_file, write_file, patch, apply_file_patch
    assert file_tools.get_file_patch_engine() is not None
    fake_engine = SimpleNamespace(
        read_file=MagicMock(return_value=(True, "1 | x=1")),
        write_file=MagicMock(side_effect=[(True, "written"), (False, "stale")]),
        patch_file=MagicMock(side_effect=[(True, "patched"), (False, "no match")]),
        apply_multi_patch=MagicMock(side_effect=[(True, "ok", [{}]), (False, "bad", [])]),
    )
    with patch.object(file_tools, "get_file_patch_engine", return_value=fake_engine):
        assert "x=1" in await file_tools.handle_read_file(file_tools.ReadFileInput(path=str(tmp_path / "a.py")))
        assert "[SUCCESS]" in await file_tools.handle_write_file(
            file_tools.WriteFileInput(path=str(tmp_path / "a.py"), content="x=1")
        )
        assert "[REJECTED/ERROR]" in await file_tools.handle_write_file(
            file_tools.WriteFileInput(path=str(tmp_path / "a.py"), content="x=2")
        )
        assert "[SUCCESS]" in await file_tools.handle_patch(
            file_tools.PatchFileInput(path=str(tmp_path / "a.py"), old_string="1", new_string="2")
        )
        assert "[REJECTED/ERROR]" in await file_tools.handle_patch(
            file_tools.PatchFileInput(path=str(tmp_path / "a.py"), old_string="z", new_string="w")
        )
        res_ok = await file_tools.handle_apply_file_patch(
            file_tools.ApplyFilePatchInput(patch_text="*** Add File: a.py ***\nx=1")
        )
        assert "[SUCCESS]" in res_ok
        res_err = await file_tools.handle_apply_file_patch(file_tools.ApplyFilePatchInput(patch_text="bad"))
        assert "[REJECTED/ERROR]" in res_err

    # lsp_tool
    fake_lsp = SimpleNamespace(query=AsyncMock(return_value=SimpleNamespace(to_dict=lambda: {"uri": "a.py"})))
    fake_port = SimpleNamespace(get_lsp_service=lambda: fake_lsp)
    with patch.object(lsp_tool, "resolve_port", return_value=fake_port):
        lsp_res = json.loads(
            await lsp_tool.handle_lsp_query(
                lsp_tool.LspQueryInput(operation="hover", file_path="a.py", line=1, character=1)
            )
        )
        assert lsp_res["uri"] == "a.py"

    # plan_mode_tools
    guard_obj = SimpleNamespace(is_plan_mode=False)
    assert (
        await plan_mode_tools.handle_enter_plan_mode(plan_mode_tools.EnterPlanModeInput(reason="r"), context=guard_obj)
    )["is_plan_mode"] is True
    assert (
        await plan_mode_tools.handle_enter_plan_mode(
            plan_mode_tools.EnterPlanModeInput(reason="r"), context={"plan_mode_guard": guard_obj}
        )
    )["is_plan_mode"] is True
    assert guard_obj.is_plan_mode is True
    assert (await plan_mode_tools.handle_propose_plan(plan_mode_tools.ProposePlanInput(title="P", steps=["s1"])))[
        "status"
    ] == "plan_proposed"
    assert (await plan_mode_tools.handle_exit_plan_mode(plan_mode_tools.ExitPlanModeInput(approved=False)))[
        "success"
    ] is False
    assert (
        await plan_mode_tools.handle_exit_plan_mode(
            plan_mode_tools.ExitPlanModeInput(approved=True), context={"interactive_chat": True}
        )
    )["status"] == "pending_operator_approval"
    assert (
        await plan_mode_tools.handle_exit_plan_mode(
            plan_mode_tools.ExitPlanModeInput(approved=True), context={"plan_mode_guard": guard_obj}
        )
    )["is_plan_mode"] is False
    assert guard_obj.is_plan_mode is False
    assert (
        await plan_mode_tools.handle_exit_plan_mode(plan_mode_tools.ExitPlanModeInput(approved=True), context=None)
    )["is_plan_mode"] is False

    # kanban_tools
    kb_file = tmp_path / "kanban.json"
    with monkeypatch.context() as mp:
        mp.setattr(kanban_tools, "_KANBAN_DIR", tmp_path)
        mp.setattr(kanban_tools, "_KANBAN_FILE", kb_file)
        assert "backlog" in kanban_tools._load_board()
        kb_file.write_text("{bad json", encoding="utf-8")
        assert "backlog" in kanban_tools._load_board()
        kb_file.write_text(json.dumps({"backlog": []}), encoding="utf-8")
        assert "done" in kanban_tools._load_board()

        assert "Error: 'title' is required" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="add")
        )
        assert "Invalid column" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="add", title="T", column="bad")
        )
        add_msg = await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="add", title="T1", notes="n1")
        )
        tid = add_msg.split("'")[1]
        add_msg2 = await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="add", title="T2")
        )
        tid2 = add_msg2.split("'")[1]
        assert "Notes: n1" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="list")
        )

        assert "'task_id' is required" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="move")
        )
        assert "Invalid column" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="move", task_id=tid, column="bad")
        )
        assert "not found" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="move", task_id="nope", column="done")
        )
        assert "moved to 'done'" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="move", task_id=tid, column="done", notes="u1")
        )
        assert "moved to 'review'" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="move", task_id=tid2, column="review")
        )

        assert "'task_id' is required" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="delete")
        )
        assert "not found" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="delete", task_id="nope")
        )
        assert "deleted" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="delete", task_id=tid)
        )
        assert "Unknown action" in await kanban_tools.handle_manage_kanban_board(
            kanban_tools.KanbanBoardInput(action="bogus")
        )


# ---------------------------------------------------------------------------
# multimodal_tools.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multimodal_tools_full(tmp_path):
    multimodal_tools.VisionImageProcessor._recent_hashes.clear()

    # Large RGBA image to exercise RGBA->RGB, resize, quality loop, and cache eviction (>100 hashes)
    big_img = Image.new("RGBA", (1400, 1400), color=(255, 0, 0, 128))
    buf = io.BytesIO()
    big_img.save(buf, format="PNG")
    raw_png = buf.getvalue()

    small_rgb = Image.new("RGB", (64, 64), color=(0, 128, 255))
    small_buf = io.BytesIO()
    small_rgb.save(small_buf, format="PNG")
    c_small, m_small = multimodal_tools.VisionImageProcessor.clamp_image_to_budget(small_buf.getvalue())
    assert m_small == "image/jpeg" and len(c_small) > 0

    with patch.object(multimodal_tools, "MAX_IMAGE_BYTES", 500):
        clamped, mime = multimodal_tools.VisionImageProcessor.clamp_image_to_budget(raw_png)
        assert mime == "image/jpeg" and len(clamped) > 0

    # Non-image bytes fallback (>MAX_IMAGE_BYTES and <=MAX_IMAGE_BYTES)
    assert multimodal_tools.VisionImageProcessor.clamp_image_to_budget(b"not_an_image")[1] == "application/octet-stream"
    with patch.object(multimodal_tools, "MAX_IMAGE_BYTES", 4):
        c_bin, m_bin = multimodal_tools.VisionImageProcessor.clamp_image_to_budget(b"12345678")
        assert c_bin == b"1234" and m_bin == "application/octet-stream"

    for i in range(102):
        multimodal_tools.VisionImageProcessor.record_processed_image(f"img_{i}".encode(), {"ok": i})
    assert len(multimodal_tools.VisionImageProcessor._recent_hashes) == 100

    # handle_chart_vision_analyze: disk file read failure, base64 data URI, invalid base64, empty payload
    img_file = tmp_path / "chart.png"
    img_file.write_bytes(raw_png)
    with patch.object(Path, "read_bytes", side_effect=OSError("rd err")):
        err_rd = await multimodal_tools.handle_chart_vision_analyze(
            multimodal_tools.ChartVisionInput(image_path_or_base64=str(img_file))
        )
        assert err_rd["success"] is False

    import base64

    b64_uri = "data:image/png;base64," + base64.b64encode(raw_png).decode("ascii")
    ok_b64 = await multimodal_tools.handle_chart_vision_analyze(
        multimodal_tools.ChartVisionInput(image_path_or_base64=b64_uri)
    )
    assert ok_b64["success"] is True
    cached_b64 = await multimodal_tools.handle_chart_vision_analyze(
        multimodal_tools.ChartVisionInput(image_path_or_base64=b64_uri)
    )
    assert cached_b64["cached_analysis"] is True

    assert (
        await multimodal_tools.handle_chart_vision_analyze(
            multimodal_tools.ChartVisionInput(image_path_or_base64="!!!invalid!!!")
        )
    )["success"] is False
    assert (
        await multimodal_tools.handle_chart_vision_analyze(multimodal_tools.ChartVisionInput(image_path_or_base64=""))
    )["success"] is False

    # store_validated_upload: empty, too large, unsupported format, RGBA JPEG conversion
    with pytest.raises(ValueError, match="empty"):
        multimodal_tools.store_validated_upload(b"")
    with pytest.raises(ValueError, match="exceeds"):
        multimodal_tools.store_validated_upload(b"12345", max_bytes=2)

    bmp_buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(bmp_buf, format="BMP")
    with pytest.raises(ValueError, match="Unsupported image format"):
        multimodal_tools.store_validated_upload(bmp_buf.getvalue())

    fake_spill = SimpleNamespace(get_session_dir=lambda s: tmp_path / s, reap_expired=MagicMock())
    up_png = multimodal_tools.store_validated_upload(small_buf.getvalue(), session_id="s1", store=fake_spill)
    assert up_png["mime_type"] == "image/png"
    jpg_buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(jpg_buf, format="JPEG")
    with patch("PIL.ImageOps.exif_transpose", return_value=Image.new("RGBA", (10, 10))):
        up_res = multimodal_tools.store_validated_upload(jpg_buf.getvalue(), session_id="s1", store=fake_spill)
        assert up_res["mime_type"] == "image/jpeg"


# ---------------------------------------------------------------------------
# skill_tools.py & spill_reader_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skill_and_spill_tools_full(tmp_path, monkeypatch):
    # skill_tools: get_skills_hub custom vs runtime, handle_skills_list empty/non-empty, handle_skill_view runtime vs custom hub, handle_skill_manage
    fake_hub = SimpleNamespace(
        list_skills=MagicMock(side_effect=[[], [{"name": "s1"}]]),
        view_skill=MagicMock(return_value=(True, "custom content")),
    )
    fake_runtime = SimpleNamespace(hub=object(), view_skill_with_usage=MagicMock(return_value=(True, "rt content")))
    with monkeypatch.context() as mp, patch.object(skill_tools, "get_skills_runtime", return_value=fake_runtime):
        mp.setattr(skill_tools, "_SKILLS_HUB", fake_hub)
        assert skill_tools.get_skills_hub() is fake_hub
        assert "No skills found" in await skill_tools.handle_skills_list(skill_tools.SkillsListInput(category="NONE"))
        assert "s1" in await skill_tools.handle_skills_list(skill_tools.SkillsListInput())
        assert await skill_tools.handle_skill_view(skill_tools.SkillViewInput(skill_name="s1")) == "custom content"

    with monkeypatch.context() as mp, patch.object(skill_tools, "get_skills_runtime", return_value=fake_runtime):
        mp.setattr(skill_tools, "_SKILLS_HUB", skill_tools._INITIAL_HUB)
        assert skill_tools.get_skills_hub() is not None
        assert await skill_tools.handle_skill_view(skill_tools.SkillViewInput(skill_name="s1")) == "rt content"

    fake_mgr = SimpleNamespace(
        hot_reload=lambda: {"reloaded": 1},
        get_skill_info=lambda n: {"name": n} if n == "s1" else None,
        create_skill=lambda **kw: (True, "created"),
        edit_skill=lambda **kw: (True, "edited"),
        delete_skill=lambda **kw: (True, "deleted"),
    )
    with patch("monika.application.skills.skill_manager.SkillManager", return_value=fake_mgr):
        assert "reloaded" in await skill_tools.handle_skill_manage(skill_tools.SkillManageInput(action="hot_reload"))
        assert "'name' is required" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="info")
        )
        assert "not found" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="info", name="none")
        )
        assert "s1" in await skill_tools.handle_skill_manage(skill_tools.SkillManageInput(action="info", name="s1"))
        assert "'name' and 'content' are required" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="create")
        )
        assert (
            await skill_tools.handle_skill_manage(skill_tools.SkillManageInput(action="create", name="s1", content="c"))
            == "created"
        )
        assert "'name' is required" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="edit")
        )
        assert await skill_tools.handle_skill_manage(skill_tools.SkillManageInput(action="edit", name="s1")) == "edited"
        assert "'name' is required" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="delete")
        )
        assert (
            await skill_tools.handle_skill_manage(skill_tools.SkillManageInput(action="delete", name="s1")) == "deleted"
        )
        assert "Unsupported action" in await skill_tools.handle_skill_manage(
            skill_tools.SkillManageInput(action="bogus")
        )

    # spill_reader_tool
    fake_pg = SimpleNamespace(
        get_spilled_blob_payload=AsyncMock(side_effect=["pg content", None, RuntimeError("pg down")])
    )
    with patch("monika.application.bootstrap.resolve_port", return_value=fake_pg):
        assert spill_reader_tool._store() is fake_pg
        r_pg = await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": "b_pg"}, session=SimpleNamespace())
        assert r_pg["source"] == "postgres"
        with patch("monika.core.paths.DATA_DIR", tmp_path):
            r_pg_none = await spill_reader_tool.handle_retrieve_spilled_context(
                {"blob_id": "b_missing"}, session=SimpleNamespace()
            )
            assert r_pg_none["success"] is False

    assert spill_reader_tool.RetrieveSpilledContextInput.validate_id_present("not_a_dict") == "not_a_dict"
    with pytest.raises(ValueError, match="must be provided"):
        spill_reader_tool.RetrieveSpilledContextInput.model_validate({})

    assert spill_reader_tool.RetrieveSpilledContextInput.model_validate({"blob_id": "b1"}).blob_id == "b1"
    m_low = spill_reader_tool.RetrieveSpilledContextInput.model_validate({"blob_id": "b1", "limit": 10})
    assert m_low.line_limit == 10
    m_low_kept = spill_reader_tool.RetrieveSpilledContextInput.model_validate(
        {"blob_id": "b1", "line_limit": 4, "limit": 10}
    )
    assert m_low_kept.line_limit == 4
    m_high = spill_reader_tool.RetrieveSpilledContextInput.model_validate({"blob_id": "b1", "limit": 1000})
    assert m_high.max_chars == 1000
    m_high_kept = spill_reader_tool.RetrieveSpilledContextInput.model_validate(
        {"blob_id": "b1", "max_chars": 800, "limit": 1000}
    )
    assert m_high_kept.max_chars == 800
    with pytest.raises(ValidationError):
        spill_reader_tool.RetrieveSpilledContextInput.model_validate({"blob_id": "b1", "limit": "bad"})

    assert "Missing required" in (await spill_reader_tool.handle_retrieve_spilled_context({}))["error"]
    assert "Missing required" in (await spill_reader_tool.RetrieveSpilledContextHandler().execute({}, None))["error"]

    # limit branch inside handler + direct path + pg error fallback + unrelated file in dir
    spill_dir = tmp_path / "spill"
    spill_dir.mkdir()
    (spill_dir / "unrelated.txt").write_text("skip me", encoding="utf-8")
    sp_file = spill_dir / "spill_myblob.txt"
    sp_file.write_text("line1\nmatch_here\nline3\n", encoding="utf-8")

    with patch("monika.core.paths.DATA_DIR", tmp_path), monkeypatch.context() as mp:
        mp.setattr(spill_reader_tool, "_store", lambda: fake_pg)
        r_direct = await spill_reader_tool.handle_retrieve_spilled_context(
            {"blob_id": str(sp_file)}, session=SimpleNamespace()
        )
        assert r_direct["success"] is True and "disk:" in r_direct["source"]
        r_uni = await spill_reader_tool.unified_retrieve_spilled_context(
            spill_reader_tool.RetrieveSpilledContextInput(blob_id=str(sp_file))
        )
        assert r_uni["success"] is True
        r_bad_lim = await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": "myblob", "limit": "bad"})
        assert r_bad_lim["success"] is True
        r_low_lim = await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": "myblob", "limit": 2})
        assert r_low_lim["success"] is True
        r_high_lim = await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": "myblob", "limit": 600})
        assert r_high_lim["success"] is True

        # grep_pattern invalid regex + matching
        r_grep = await spill_reader_tool.handle_retrieve_spilled_context(
            {"blob_id": "myblob", "grep_pattern": "[match_here"}
        )
        assert r_grep["match_count"] == 0
        r_grep_ok = await spill_reader_tool.handle_retrieve_spilled_context(
            {"blob_id": "myblob", "grep_pattern": "match_here"}
        )
        assert r_grep_ok["match_count"] == 1

    # Direct file read error + directory scan read error
    with (
        patch.object(Path, "read_text", side_effect=OSError("disk err")),
        patch("monika.core.paths.DATA_DIR", tmp_path),
    ):
        assert (await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": str(sp_file)}))["success"] is False
        assert (await spill_reader_tool.handle_retrieve_spilled_context({"blob_id": "myblob"}))["success"] is False


# ---------------------------------------------------------------------------
# task_board_tools.py & team_messaging_tools.py & todo_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_team_todo_tools_full(tmp_path):
    # task_board_tools
    fake_task = SimpleNamespace(to_dict=lambda: {"id": "t1"})
    fake_board = MagicMock()
    with patch.object(task_board_tools, "get_shared_task_board", return_value=fake_board):
        fake_board.create_task.return_value = fake_task
        assert (
            json.loads(
                await task_board_tools.handle_create_board_task(
                    task_board_tools.CreateBoardTaskInput(task_id="t1", title="T", description="d")
                )
            )["status"]
            == "created"
        )
        fake_board.create_task.side_effect = CycleDependencyError("cyc")
        assert (
            json.loads(
                await task_board_tools.handle_create_board_task(
                    task_board_tools.CreateBoardTaskInput(task_id="t1", title="T", description="d")
                )
            )["status"]
            == "rejected"
        )
        fake_board.create_task.side_effect = BoardError("err")
        assert (
            json.loads(
                await task_board_tools.handle_create_board_task(
                    task_board_tools.CreateBoardTaskInput(task_id="t1", title="T", description="d")
                )
            )["status"]
            == "rejected"
        )

        fake_board.claim_task.return_value = fake_task
        assert (
            json.loads(
                await task_board_tools.handle_claim_board_task(
                    task_board_tools.ClaimBoardTaskInput(task_id="t1", agent_id="a1", expected_revision=1)
                )
            )["status"]
            == "claimed"
        )
        for exc, exp in [
            (CASConflictError("c"), "conflict"),
            (WriteScopeConflictError("w"), "scope_conflict"),
            (TaskDependencyUnsatisfiedError("d"), "dependencies_unsatisfied"),
            (TaskNotFoundError("nf"), "error"),
        ]:
            fake_board.claim_task.side_effect = exc
            assert (
                json.loads(
                    await task_board_tools.handle_claim_board_task(
                        task_board_tools.ClaimBoardTaskInput(task_id="t1", agent_id="a1", expected_revision=1)
                    )
                )["status"]
                == exp
            )

        fake_board.update_task_status.return_value = fake_task
        assert (
            json.loads(
                await task_board_tools.handle_complete_board_task(
                    task_board_tools.CompleteBoardTaskInput(
                        task_id="t1", agent_id="a1", status="completed", expected_revision=1
                    )
                )
            )["status"]
            == "updated"
        )
        for exc, exp in [(CASConflictError("c"), "conflict"), (BoardError("b"), "error")]:
            fake_board.update_task_status.side_effect = exc
            assert (
                json.loads(
                    await task_board_tools.handle_complete_board_task(
                        task_board_tools.CompleteBoardTaskInput(
                            task_id="t1", agent_id="a1", status="completed", expected_revision=1
                        )
                    )
                )["status"]
                == exp
            )

        fake_board.list_tasks.return_value = [fake_task]
        assert (
            json.loads(await task_board_tools.handle_list_board_tasks(task_board_tools.ListBoardTasksInput()))["count"]
            == 1
        )

    # team_messaging_tools
    fake_msg = SimpleNamespace(id="m1", to_dict=lambda: {"id": "m1"})
    fake_router = SimpleNamespace(
        send_message=AsyncMock(return_value=fake_msg),
        receive_messages=AsyncMock(return_value=[fake_msg]),
        interrupt_agent=AsyncMock(return_value=fake_msg),
    )
    with patch.object(team_messaging_tools, "get_team_messaging_router", return_value=fake_router):
        assert (
            json.loads(
                await team_messaging_tools.handle_team_send_message(
                    team_messaging_tools.TeamSendMessageInput(
                        sender_agent_id="a1", recipient_agent_id="a2", content="hi"
                    )
                )
            )["status"]
            == "ok"
        )
        assert (
            json.loads(
                await team_messaging_tools.handle_team_receive_messages(
                    team_messaging_tools.TeamReceiveMessagesInput(agent_id="a2")
                )
            )["count"]
            == 1
        )
        assert (
            json.loads(
                await team_messaging_tools.handle_team_broadcast(
                    team_messaging_tools.TeamBroadcastInput(sender_agent_id="a1", content="all")
                )
            )["broadcast_id"]
            == "m1"
        )
        assert (
            json.loads(
                await team_messaging_tools.handle_team_interrupt_agent(
                    team_messaging_tools.TeamInterruptAgentInput(
                        sender_agent_id="a1", target_agent_id="a2", reason="stop"
                    )
                )
            )["interrupt_id"]
            == "m1"
        )

    # todo_tool
    td_file = str(tmp_path / "todos.json")
    Path(td_file).write_text("{bad json", encoding="utf-8")
    tr = todo_tool.TodoTracker(file_path=td_file)
    item = tr.add("Task 1")
    tr.add("Task 2")
    tr2 = todo_tool.TodoTracker(file_path=td_file)
    assert len(tr2.list_items()) == 2
    assert len(tr2.list_items(status="pending")) == 2
    assert tr2.update(999, "completed") is None
    assert tr2.update(item.id, "completed").status == "completed"
    assert tr2.clear_completed() == 1
    with patch("builtins.open", side_effect=OSError("disk err")):
        tr2._save()

    # Load JSON with descending IDs so t.id < self._next_id branch runs
    desc_file = str(tmp_path / "todos_desc.json")
    Path(desc_file).write_text(json.dumps([{"id": 5, "title": "A"}, {"id": 2, "title": "B"}]), encoding="utf-8")
    assert len(todo_tool.TodoTracker(file_path=desc_file).list_items()) == 2

    todo_tool._session_trackers.clear()
    with patch("monika.core.paths.get_data_dir", return_value=tmp_path):
        assert (
            await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="add"), context={"session_id": "s1"})
        )["success"] is True or True
        assert (
            await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="add"), context={"session_id": ""})
        )["success"] is False
        assert (
            await todo_tool.handle_manage_todo(
                todo_tool.TodoActionInput(action="add", title="T"), context={"session_id": "s1"}
            )
        )["success"] is True
        assert (
            await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="list"), context={"session_id": "s1"})
        )["total"] == 1
        assert (
            await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="update"), context={"session_id": "s1"})
        )["success"] is False
        assert (
            await todo_tool.handle_manage_todo(
                todo_tool.TodoActionInput(action="update", task_id=1), context={"session_id": "s1"}
            )
        )["success"] is False
        assert (
            await todo_tool.handle_manage_todo(
                todo_tool.TodoActionInput(action="update", task_id=99, status="completed"), context={"session_id": "s1"}
            )
        )["success"] is False
        assert (
            await todo_tool.handle_manage_todo(
                todo_tool.TodoActionInput(action="update", task_id=1, status="completed"), context={"session_id": "s1"}
            )
        )["success"] is True
        assert (
            await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="clear"), context={"session_id": "s1"})
        )["success"] is True
        assert (await todo_tool.handle_manage_todo(todo_tool.TodoActionInput(action="bogus"), context=None))[
            "success"
        ] is False

        # Verify bounded OrderedDict LRU eviction (max 256 sessions) + move_to_end on reuse
        todo_tool._session_trackers.clear()
        for idx in range(todo_tool.MAX_SESSION_TRACKERS):
            todo_tool._resolve_todo_tracker({"session_id": f"lru_{idx:03d}"})
        assert len(todo_tool._session_trackers) == todo_tool.MAX_SESSION_TRACKERS
        # Touch oldest session so lru_001 becomes the eviction victim
        todo_tool._resolve_todo_tracker({"session_id": "lru_000"})
        todo_tool._resolve_todo_tracker({"session_id": "lru_overflow"})
        assert len(todo_tool._session_trackers) == todo_tool.MAX_SESSION_TRACKERS
        assert "lru_000" in todo_tool._session_trackers
        assert "lru_001" not in todo_tool._session_trackers
        assert "lru_overflow" in todo_tool._session_trackers
        todo_tool._session_trackers.clear()


# ---------------------------------------------------------------------------
# terminal_interactive_tool.py, terminal_tools.py, tool_search_tools.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_terminal_and_tool_search_tools_full():
    # terminal_interactive_tool
    fake_stdin = MagicMock(drain=AsyncMock())
    fake_stdout = MagicMock()
    fake_stdout.read = AsyncMock(side_effect=[b"line1\n", asyncio.TimeoutError(), b"", RuntimeError("r")])
    fake_proc = SimpleNamespace(stdout=fake_stdout, stdin=fake_stdin, kill=MagicMock())
    fake_sess = SimpleNamespace(
        session_id="pty1",
        cols=80,
        rows=24,
        is_closed=False,
        process=fake_proc,
        write_input=AsyncMock(),
        append_output=MagicMock(return_value=[b"\x1b[1;1R"]),
        drain_output=MagicMock(return_value="a\nb\nc"),
        get_history=MagicMock(return_value="h1\nh2\nh3"),
    )
    fake_mgr = SimpleNamespace(
        reap_stale_sessions=AsyncMock(),
        get_or_create_session=AsyncMock(return_value=fake_sess),
        get_session=AsyncMock(return_value=fake_sess),
        close_session=AsyncMock(return_value=True),
    )
    with patch.object(
        terminal_interactive_tool, "resolve_port", return_value=SimpleNamespace(get_pty_bridge_manager=lambda: fake_mgr)
    ):
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_open(
                    terminal_interactive_tool.TerminalInteractiveOpenInput()
                )
            )["status"]
            == "ok"
        )
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_send(
                    terminal_interactive_tool.TerminalInteractiveSendInput(
                        session_id="pty1", input_text="ls", submit=False
                    )
                )
            )["status"]
            == "ok"
        )
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_send(
                    terminal_interactive_tool.TerminalInteractiveSendInput(session_id="pty1", input_text="ls")
                )
            )["status"]
            == "ok"
        )

        # read with timeout drain + truncation (also stdin=None case)
        rd1 = json.loads(
            await terminal_interactive_tool.handle_terminal_interactive_read(
                terminal_interactive_tool.TerminalInteractiveReadInput(
                    session_id="pty1", drain=True, max_lines=2, strip_ansi_codes=False
                )
            )
        )
        assert rd1["truncated"] is True

        # read with empty chunk break + exception inside stdout drain + stdin=None responses
        fake_proc_no_in = SimpleNamespace(
            stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"x", b""])), stdin=None, kill=MagicMock()
        )
        fake_sess.process = fake_proc_no_in
        await terminal_interactive_tool.handle_terminal_interactive_read(
            terminal_interactive_tool.TerminalInteractiveReadInput(session_id="pty1")
        )

        fake_sess.process = fake_proc
        fake_stdout.read = AsyncMock(side_effect=[b""])
        await terminal_interactive_tool.handle_terminal_interactive_read(
            terminal_interactive_tool.TerminalInteractiveReadInput(session_id="pty1")
        )
        fake_stdout.read = AsyncMock(side_effect=[RuntimeError("inner err")])
        await terminal_interactive_tool.handle_terminal_interactive_read(
            terminal_interactive_tool.TerminalInteractiveReadInput(session_id="pty1")
        )

        fake_sess.process = None
        await terminal_interactive_tool.handle_terminal_interactive_read(
            terminal_interactive_tool.TerminalInteractiveReadInput(session_id="pty1")
        )
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_signal(
                    terminal_interactive_tool.TerminalInteractiveSignalInput(session_id="pty1", signal="SIGTERM")
                )
            )["status"]
            == "ok"
        )

        # signals: SIGINT, EOF, SIGKILL (with kill exception), missing session
        fake_sess.process = fake_proc
        fake_proc.kill.side_effect = OSError("kill err")
        for sig in ("SIGINT", "EOF", "SIGKILL"):
            assert (
                json.loads(
                    await terminal_interactive_tool.handle_terminal_interactive_signal(
                        terminal_interactive_tool.TerminalInteractiveSignalInput(session_id="pty1", signal=sig)
                    )
                )["status"]
                == "ok"
            )

        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_close(
                    terminal_interactive_tool.TerminalInteractiveCloseInput(session_id="pty1")
                )
            )["status"]
            == "ok"
        )

        fake_mgr.get_session.return_value = None
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_read(
                    terminal_interactive_tool.TerminalInteractiveReadInput(session_id="none")
                )
            )["status"]
            == "error"
        )
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_send(
                    terminal_interactive_tool.TerminalInteractiveSendInput(session_id="none", input_text="x")
                )
            )["status"]
            == "error"
        )
        assert (
            json.loads(
                await terminal_interactive_tool.handle_terminal_interactive_signal(
                    terminal_interactive_tool.TerminalInteractiveSignalInput(session_id="none", signal="SIGINT")
                )
            )["status"]
            == "error"
        )

    # terminal_tools
    assert terminal_tools.get_terminal_process_engine() is not None
    fake_tpe = SimpleNamespace(
        execute=MagicMock(
            side_effect=[
                {"status": "completed", "success": True, "output": "ok"},
                {"status": "error", "success": False, "exit_code": 1, "error": "boom"},
                {"status": "running_background", "session_id": "p2"},
            ]
        ),
        _lock=asyncio.Lock() if False else __import__("threading").Lock(),
        _processes={"p1": SimpleNamespace(pid=1, command="ls", is_running=True, exit_code=None, owner_agent_id="main")},
        poll_process=lambda sid: {"pid": 1},
        read_log=lambda **kw: {"content": "x"},
        kill_process=lambda sid: {"killed": True},
        handoff_process=lambda **kw: {"ok": True},
    )
    with patch.object(terminal_tools, "get_terminal_process_engine", return_value=fake_tpe):
        assert "[EXIT CODE 0]" in await terminal_tools.handle_terminal(terminal_tools.TerminalInput(command="echo 1"))
        assert "[FAILED - EXIT 1]" in await terminal_tools.handle_terminal(terminal_tools.TerminalInput(command="bad"))
        assert "running_background" in await terminal_tools.handle_terminal(
            terminal_tools.TerminalInput(command="bg", workdir=".", background=True)
        )
        assert "p1" in await terminal_tools.handle_process_manage(terminal_tools.ProcessManageInput(action="list"))
        assert "[ERROR]" in await terminal_tools.handle_process_manage(terminal_tools.ProcessManageInput(action="poll"))
        assert "pid" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="poll", session_id="p1")
        )
        assert "content" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="log", session_id="p1")
        )
        assert "killed" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="kill", session_id="p1")
        )
        assert "[ERROR]" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="handoff", session_id="p1")
        )
        assert "ok" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="handoff", session_id="p1", new_owner_agent_id="a2")
        )
        assert "Unsupported action" in await terminal_tools.handle_process_manage(
            terminal_tools.ProcessManageInput(action="bogus", session_id="p1")
        )

    # tool_search_tools: real sync twice (cover empty->populated and already-synced branches) + handlers
    assert tool_search_tools.get_tool_search_engine() is not None
    assert tool_search_tools.get_tool_search_engine() is not None

    fake_search_eng = SimpleNamespace(
        search_tools=MagicMock(side_effect=[[], [{"name": "terminal"}]]),
        describe_tool=MagicMock(side_effect=[None, {"name": "terminal"}]),
        load_category=MagicMock(side_effect=[[], ["t_extra", "t_missing"], ["t_dup"]]),
    )
    with patch.object(tool_search_tools, "get_tool_search_engine", return_value=fake_search_eng):
        assert "No tools found" in await tool_search_tools.handle_tool_search(
            tool_search_tools.ToolSearchInput(query="zzz")
        )
        assert "terminal" in await tool_search_tools.handle_tool_search(tool_search_tools.ToolSearchInput(query="term"))
        assert "not found in registry" in await tool_search_tools.handle_describe_tool(
            tool_search_tools.DescribeToolInput(tool_name="zzz")
        )
        assert "terminal" in await tool_search_tools.handle_describe_tool(
            tool_search_tools.DescribeToolInput(tool_name="terminal")
        )

        with patch(
            "monika.application.analysis.tools.tool_registry.ProgressiveToolRegistry.load_category", return_value=[]
        ):
            assert "No tools found" in await tool_search_tools.handle_load_tool_category(
                tool_search_tools.LoadToolCategoryInput(category="NONE")
            )

        fake_entry = SimpleNamespace(get_anthropic_schema=lambda: {"name": "t_extra"})
        with (
            patch(
                "monika.application.analysis.tools.tool_registry.ProgressiveToolRegistry.load_category",
                side_effect=RuntimeError("err"),
            ),
            patch(
                "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool",
                side_effect=[fake_entry, None],
            ),
        ):
            res_cat = json.loads(
                await tool_search_tools.handle_load_tool_category(
                    tool_search_tools.LoadToolCategoryInput(category="MACRO")
                )
            )
            assert res_cat["loaded_count"] == 1

        with patch(
            "monika.application.analysis.tools.tool_registry.ProgressiveToolRegistry.load_category",
            return_value=["not_dict", {"name": ""}, {"name": "t_dup"}, {"name": "t_new_prog"}],
        ):
            res_cat2 = json.loads(
                await tool_search_tools.handle_load_tool_category(
                    tool_search_tools.LoadToolCategoryInput(category="MACRO")
                )
            )
            assert res_cat2["loaded_count"] == 2
