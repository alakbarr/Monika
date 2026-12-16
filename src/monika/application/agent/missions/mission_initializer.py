"""Wave-0 Mission Initializer, Default-FAIL feature_list.json, progress.md & objective delta helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from monika.domain.ports.mission_store_port import MissionRecord

logger = logging.getLogger("Monika.Application.Agent.Missions.Initializer")

_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", "venv", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"}
)


def format_head_tail(text: str, max_chars: int = 3000) -> str:
    """Preserve both critical head failure context and recent tail within bounded char budget."""
    raw = str(text or "").strip()
    if max_chars <= 0:
        return ""
    if len(raw) <= max_chars:
        return raw
    if max_chars < 64:
        return raw[:max_chars]
    marker = "\n...[head+tail truncated]...\n"
    usable = max_chars - len(marker)
    head_len = usable // 2
    tail_len = usable - head_len
    return f"{raw[:head_len]}{marker}{raw[-tail_len:]}"


def _resolve_monika_dir(workspace_root: str | None) -> Path | None:
    clean = str(workspace_root or "").strip()
    if not clean:
        return None
    ws = Path(clean)
    if not ws.is_dir():
        return None
    return ws / ".monika"


def initialize_mission_artifacts(mission: MissionRecord) -> dict[str, Any]:
    """Initialize `.monika/feature_list.json` (Default-FAIL) and `.monika/progress.md` for a mission workspace."""
    monika_dir = _resolve_monika_dir(mission.criteria.workspace_root)
    if monika_dir is None:
        return {"initialized": False, "reason": "no_workspace"}
    monika_dir.mkdir(parents=True, exist_ok=True)
    fl_path = monika_dir / "feature_list.json"
    prog_path = monika_dir / "progress.md"

    existing_map: dict[str, dict[str, Any]] = {}
    if fl_path.is_file():
        try:
            loaded = json.loads(fl_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict) and loaded.get("mission_id") == mission.mission_id:
                for it in loaded.get("features") or []:
                    if isinstance(it, dict) and it.get("id"):
                        existing_map[str(it["id"])] = dict(it)
        except OSError, ValueError:
            existing_map = {}

    cmds = list(mission.criteria.verification_commands)
    features: list[dict[str, Any]] = []
    for idx, item in enumerate(mission.criteria.contract_items):
        cid = str(item.get("id") or f"C{idx + 1}")
        desc = str(item.get("description") or cid)
        cmd = str(
            item.get("verification_command") or (cmds[idx] if idx < len(cmds) else (cmds[0] if cmds else ""))
        ).strip()
        prev = existing_map.get(cid, {})
        features.append(
            {
                "id": cid,
                "description": desc,
                "passes": bool(prev.get("passes", False)) and bool(prev.get("evidence_hash")),
                "verification_command": cmd,
                "evidence_hash": prev.get("evidence_hash"),
            }
        )
    for chk in mission.criteria.required_checks:
        fid = f"CHECK:{chk}"
        if fid not in {f["id"] for f in features}:
            prev = existing_map.get(fid, {})
            features.append(
                {
                    "id": fid,
                    "description": f"Verification check '{chk}'",
                    "passes": bool(prev.get("passes", False)) and bool(prev.get("evidence_hash")),
                    "verification_command": cmds[0] if cmds else "",
                    "evidence_hash": prev.get("evidence_hash"),
                }
            )
    if not features:
        prev = existing_map.get("GOAL_1", {})
        features.append(
            {
                "id": "GOAL_1",
                "description": str(mission.goal)[:220],
                "passes": bool(prev.get("passes", False)) and bool(prev.get("evidence_hash")),
                "verification_command": cmds[0] if cmds else "",
                "evidence_hash": prev.get("evidence_hash"),
            }
        )

    payload = {
        "mission_id": mission.mission_id,
        "goal": mission.goal[:300],
        "archetype": mission.archetype.value,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "features": features,
    }
    fl_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if not prog_path.is_file():
        prog_path.write_text(
            f"# Mission Progress: {mission.mission_id}\nGoal: {mission.goal}\nFeatures initialized: {len(features)} (all default-FAIL)\n",
            encoding="utf-8",
        )
    return {"initialized": True, "feature_count": len(features), "feature_list_path": str(fl_path)}


def update_mission_artifacts(
    workspace_root: str | None,
    mission_id: str,
    *,
    wave_number: int,
    status: str,
    summary: str,
    passed_items: Sequence[str] = (),
    failed_items: Sequence[str] = (),
    verified_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[int, int]:
    """Update `feature_list.json` (only on empirical evidence) and append wave checkpoint to `progress.md`."""
    monika_dir = _resolve_monika_dir(workspace_root)
    if monika_dir is None:
        return 0, 0
    monika_dir.mkdir(parents=True, exist_ok=True)
    fl_path = monika_dir / "feature_list.json"
    prog_path = monika_dir / "progress.md"

    passed_ev_hashes = [
        str(ev.get("evidence_hash") or "")
        for ev in (verified_evidence or ())
        if isinstance(ev, Mapping) and ev.get("status") == "passed" and ev.get("evidence_hash")
    ]
    passed_targets = " ".join(
        str(ev.get("target") or "") + " " + str(ev.get("command") or "")
        for ev in (verified_evidence or ())
        if isinstance(ev, Mapping) and ev.get("status") == "passed"
    ).lower()

    passed_count = 0
    total_count = 0
    if fl_path.is_file():
        try:
            data = json.loads(fl_path.read_text(encoding="utf-8", errors="replace"))
            features = data.get("features") if isinstance(data, dict) else None
            if isinstance(features, list):
                passed_set = {str(x).strip() for x in passed_items if str(x).strip()}
                failed_set = {str(x).strip() for x in failed_items if str(x).strip()}
                for feat in features:
                    if not isinstance(feat, dict):
                        continue
                    fid = str(feat.get("id") or "")
                    fdesc = str(feat.get("description") or "")
                    if fid in failed_set or f"CONTRACT_{fid}" in failed_set or fdesc in failed_set:
                        feat["passes"] = False
                        feat["evidence_hash"] = None
                    elif (fid in passed_set or fdesc in passed_set) and passed_ev_hashes:
                        feat["passes"] = True
                        feat["evidence_hash"] = passed_ev_hashes[-1]
                    elif (
                        feat.get("verification_command")
                        and str(feat["verification_command"]).lower() in passed_targets
                        and passed_ev_hashes
                    ):
                        feat["passes"] = True
                        feat["evidence_hash"] = passed_ev_hashes[-1]
                    if feat.get("passes"):
                        passed_count += 1
                    total_count += 1
                data["updated_at"] = datetime.now(timezone.utc).isoformat()
                fl_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except (OSError, ValueError) as exc:
            logger.debug("Non-fatal feature_list update skipped: %s", exc)

    entry = (
        f"\n## Wave {wave_number} [{status}] ({datetime.now(timezone.utc).isoformat()})\n"
        f"- Passed features: {passed_count}/{total_count} | Evidence records: {len(passed_ev_hashes)}\n"
        f"{format_head_tail(summary, max_chars=1200)}\n"
    )
    try:
        prev = prog_path.read_text(encoding="utf-8", errors="replace") if prog_path.is_file() else ""
        combined = prev + entry
        if len(combined) > 16000:
            combined = format_head_tail(combined, max_chars=12000)
        prog_path.write_text(combined, encoding="utf-8")
    except OSError as exc:
        logger.debug("Non-fatal progress.md append skipped: %s", exc)
    return passed_count, total_count


def count_feature_list_status(workspace_root: str | None) -> tuple[int, int]:
    """Return `(passed_count, total_count)` from `.monika/feature_list.json` when present."""
    monika_dir = _resolve_monika_dir(workspace_root)
    if monika_dir is None:
        return 0, 0
    fl_path = monika_dir / "feature_list.json"
    if not fl_path.is_file():
        return 0, 0
    try:
        data = json.loads(fl_path.read_text(encoding="utf-8", errors="replace"))
        features = data.get("features") if isinstance(data, dict) else None
        if not isinstance(features, list):
            return 0, 0
        passed = sum(1 for f in features if isinstance(f, dict) and bool(f.get("passes")) and f.get("evidence_hash"))
        return passed, len(features)
    except OSError, ValueError:
        return 0, 0


def read_mission_progress_snapshot(workspace_root: str | None, max_chars: int = 2400) -> str:
    """Read compact `.monika/feature_list.json` + `.monika/progress.md` state for next-wave hydration."""
    monika_dir = _resolve_monika_dir(workspace_root)
    if monika_dir is None:
        return ""
    sections: list[str] = []
    fl_path = monika_dir / "feature_list.json"
    if fl_path.is_file():
        try:
            data = json.loads(fl_path.read_text(encoding="utf-8", errors="replace"))
            features = data.get("features") if isinstance(data, dict) else None
            if isinstance(features, list) and features:
                passed = sum(1 for f in features if isinstance(f, dict) and f.get("passes"))
                lines = [f"FEATURE_LIST ({passed}/{len(features)} PASS):"]
                for feat in features[:20]:
                    if isinstance(feat, dict):
                        mark = "PASS" if feat.get("passes") else "FAIL"
                        lines.append(f"- [{mark}] {feat.get('id')}: {str(feat.get('description') or '')[:140]}")
                sections.append("\n".join(lines))
        except (OSError, ValueError) as exc:
            logger.debug("feature_list snapshot read skipped: %s", exc)
    prog_path = monika_dir / "progress.md"
    if prog_path.is_file():
        try:
            raw_prog = prog_path.read_text(encoding="utf-8", errors="replace").strip()
            if raw_prog:
                sections.append("PROGRESS_LOG:\n" + format_head_tail(raw_prog, max_chars=max(400, max_chars // 2)))
        except OSError as exc:
            logger.debug("progress.md snapshot read skipped: %s", exc)
    return format_head_tail("\n\n".join(sections), max_chars=max_chars)


def compute_workspace_content_digest(workspace_root: str | None, max_files: int = 400) -> str:
    """Compute a fast deterministic digest over workspace files for objective plateau detection."""
    clean = str(workspace_root or "").strip()
    if not clean:
        return ""
    ws = Path(clean)
    if not ws.is_dir():
        return ""
    hasher = hashlib.sha256()
    seen = 0
    for root, dirs, files in os.walk(ws):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for fname in sorted(files):
            fpath = Path(root) / fname
            if ".monika" in fpath.parts and fname in ("progress.md",):
                continue
            try:
                st = fpath.stat()
                rel = fpath.relative_to(ws).as_posix()
                hasher.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode("utf-8", errors="replace"))
                seen += 1
            except OSError:
                continue
            if seen >= max_files:
                return hasher.hexdigest()[:16]
    return hasher.hexdigest()[:16]
