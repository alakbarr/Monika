"""Omnichannel notification broadcaster (WebSocket + Telegram/NotifierPort) for autonomous missions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import html
import logging

from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.mission_store_port import MissionRecord
from monika.domain.ports.notifier import NotifierPort, get_notifier

logger = logging.getLogger("Monika.Application.Agent.Missions.Notifier")


def _resolve_outbound_notifier() -> NotifierPort | None:
    notifier = get_notifier()
    if notifier is not None:
        return notifier
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        return resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).create_notifier()
    except Exception as exc:
        logger.debug("AgentRuntimeOpsPort notifier unavailable for mission dispatch: %s", exc)
        return None


def _format_channel_message(
    mission: MissionRecord,
    event_type: str,
    message: str,
    attachments: Sequence[str] = (),
) -> str:
    safe_id = html.escape(mission.mission_id)
    safe_goal = html.escape(mission.goal[:140])
    safe_msg = html.escape((message or "").strip()[:1200])
    safe_event = html.escape(event_type.upper())
    header = f"[MISI OTONOM | {safe_event}] <code>{safe_id}</code> ({mission.archetype.value})"
    progress = f"Gelombang: {mission.current_wave}/{mission.budget.max_waves} | Skor: {mission.best_score:.3f}"
    body_lines = [header, f"Tujuan: {safe_goal}", progress]
    if safe_msg:
        body_lines.append(safe_msg)
    if attachments:
        att_list = ", ".join(html.escape(str(a)) for a in list(attachments)[:5])
        body_lines.append(f"Lampiran: {att_list}")
    return "\n".join(body_lines)


async def dispatch_mission_notification(
    mission: MissionRecord,
    event_type: str,
    message: str,
    attachments: Sequence[str] = (),
) -> None:
    """Broadcast mission lifecycle progress across Dashboard WebSocket and external NotifierPort."""
    now_iso = datetime.now(timezone.utc).isoformat()
    att_items = [str(a) for a in attachments if str(a).strip()]
    ws_payload: dict[str, object] = {
        "timestamp": now_iso,
        "mission_id": mission.mission_id,
        "event": event_type,
        "status": mission.status.value,
        "archetype": mission.archetype.value,
        "current_wave": mission.current_wave,
        "max_waves": mission.budget.max_waves,
        "best_score": mission.best_score,
        "summary": message,
        "attachments": att_items,
    }
    for channel_event in ("mission_progress", "mission_updated"):
        try:
            await broadcast_live_event(channel_event, ws_payload)
        except Exception as exc:
            logger.debug("Mission WS broadcast '%s' failed for %s: %s", channel_event, mission.mission_id, exc)

    notifier = _resolve_outbound_notifier()
    if notifier is None:
        return

    formatted = _format_channel_message(mission, event_type, message, att_items)
    ev_norm = event_type.strip().lower()
    try:
        if ev_norm in {"halted", "failed"}:
            await notifier.send_critical(formatted)
        elif ev_norm in {"approval", "decision"}:
            await notifier.send_warning(formatted)
        else:
            await notifier.send_info(formatted)
    except Exception as exc:
        logger.warning("Mission external notification failed for %s (%s): %s", mission.mission_id, event_type, exc)


__all__ = ["dispatch_mission_notification"]
