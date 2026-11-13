"""Phase P4 verification tests: SpillStore redaction, EXIF strip, SubagentPool depth=3 & cost ceiling."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.analysis.memory.mechanical_anchor_index import MechanicalAnchorIndex
from monika.application.analysis.subagent_spawner import DynamicSubagentPool, SubagentResult, SubagentSpec
from monika.application.analysis.tools.domain.multimodal_tools import VisionImageProcessor
from monika.infrastructure.storage.spill_store import SpillStore


def test_spill_store_redacts_secrets(tmp_path: Path) -> None:
    store = SpillStore(base_dir=str(tmp_path))
    res = store.spill_artifact(
        content="Authorization: Bearer sk-live-secret-token-1234567890abcdef",
        artifact_type="tool_out",
    )
    assert res["spilled"] is True
    on_disk = Path(res["file_path"]).read_text(encoding="utf-8")
    assert "sk-live-secret-token-1234567890abcdef" not in on_disk


def test_vision_image_processor_strips_exif() -> None:
    from PIL import Image

    img = Image.new("RGB", (64, 64), color=(10, 20, 30))
    exif = img.getexif()
    exif[271] = "SecretCameraVendor"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    raw = buf.getvalue()
    assert b"SecretCameraVendor" in raw

    clamped, mime = VisionImageProcessor.clamp_image_to_budget(raw)
    assert mime == "image/jpeg"
    assert b"SecretCameraVendor" not in clamped


@pytest.mark.asyncio
async def test_subagent_pool_nested_depth3_no_deadlock_and_cost_ceiling() -> None:
    pool = DynamicSubagentPool(max_concurrency=1, max_spawn_depth=3, max_cost_usd=0.10)

    async def fake_run(self):
        if self.spec.spawn_depth < 2:
            child_spec = SubagentSpec(
                worker_id=f"child_{self.spec.spawn_depth + 1}",
                role="repo_researcher",
                system_prompt="SYS",
                query="subtask",
                spawn_depth=self.spec.spawn_depth + 1,
                can_spawn=True,
            )
            child_res = await pool.spawn_worker(child_spec)
            assert child_res.success is True
        return SubagentResult(
            worker_id=self.spec.worker_id,
            role=self.spec.role,
            success=True,
            content="done",
            cost_usd=0.04,
        )

    with patch("monika.application.analysis.subagent_spawner.SubagentWorker.run", new=fake_run):
        root = SubagentSpec(
            worker_id="root",
            role="coding_agent",
            system_prompt="SYS",
            query="root",
            spawn_depth=0,
            can_spawn=True,
        )
        res = await pool.spawn_worker(root)
        assert res.success is True
        assert pool._total_cost_usd >= 0.12

        # Next spawn must fail-closed on max_cost_usd
        blocked = await pool.spawn_worker(
            SubagentSpec(worker_id="over_budget", role="coding_agent", system_prompt="SYS", query="x", spawn_depth=0)
        )
        assert blocked.success is False
        assert "cost ceiling" in (blocked.error or "").lower()


def test_mechanical_anchor_index_preserves_trading_levels() -> None:
    idx = MechanicalAnchorIndex()
    idx.extract_anchors("EURUSD H4 ATR: 0.0085 SL: 1.0765 TP: 1.0950 OB: 1.0810")
    rendered = idx.render_anchor_block()
    assert "1.0765" in rendered and "1.095" in rendered
