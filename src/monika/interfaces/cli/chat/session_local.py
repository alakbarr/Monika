"""
Local ChatAgent Execution Helper for Monika Interactive CLI Session.
"""

from __future__ import annotations

import inspect
import sys
import time
from typing import Any, List, Optional

from monika.interfaces.cli.chat.renderer import ThinkingScrubber
from monika.interfaces.cli.chat.session_artifacts import (
    format_pending_action_card,
    save_local_agent_artifacts,
)


async def execute_local_turn(session: Any, text: str, model: str, t0: float) -> None:
    """Stream or execute turn using local ChatAgent engine."""
    if not session.local_agent:
        session.renderer.render_notice("Local engine unavailable.", level="error")
        return

    scrubber = ThinkingScrubber()
    session.renderer.render_agent_header(f"{model} (local)")
    session.renderer.render_thinking_spinner("Processing local analytical pipeline...")

    full_content_chunks: List[str] = []
    full_thinking_chunks: List[str] = []
    thinking_rendered = False
    tokens_out_est = 0

    def _token_push(token: str) -> None:
        nonlocal tokens_out_est, thinking_rendered
        session.renderer.clear_thinking_spinner()
        tokens_out_est += 1
        think_part, content_part = scrubber.process_chunk(token)
        if think_part:
            full_thinking_chunks.append(think_part)
        if content_part:
            if not thinking_rendered and (full_thinking_chunks or scrubber.get_full_thinking()):
                thinking_rendered = True
                th_text = "".join(full_thinking_chunks) or scrubber.get_full_thinking()
                session.renderer.render_thinking_card(th_text, scrubber.elapsed_time or (time.time() - t0))
            full_content_chunks.append(content_part)
            sys.stdout.write(content_part)
            sys.stdout.flush()

    try:
        handle_fn = getattr(session.local_agent, "handle", None)
        accepts_callback = False
        sig: Optional[inspect.Signature] = None
        if callable(handle_fn):
            try:
                sig = inspect.signature(handle_fn)
                accepts_callback = "token_callback" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
            except TypeError, ValueError:
                accepts_callback = False

        if accepts_callback:
            handle_kwargs: dict[str, Any] = {"token_callback": _token_push}
            if sig is not None and (
                "session_id" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            ):
                raw_sid = getattr(session, "session_id", None) or getattr(
                    session.local_agent, "user_id", "cli:repl_user"
                )
                handle_kwargs["session_id"] = str(raw_sid)
            reply_text, pending = await session.local_agent.handle(text, **handle_kwargs)
        else:
            reply_text, pending = await session.local_agent.handle(text)
        session.renderer.clear_thinking_spinner()
        if reply_text and not full_content_chunks:
            sys.stdout.write(reply_text)
            sys.stdout.flush()

        sys.stdout.write("\n")
        sys.stdout.flush()

        final_text = reply_text if reply_text else "".join(full_content_chunks).strip()
        if not thinking_rendered:
            thinking_text = "".join(full_thinking_chunks) or scrubber.get_full_thinking()
            if thinking_text:
                session.renderer.render_thinking_card(thinking_text, scrubber.elapsed_time or (time.time() - t0))

        session.history.append({"sender": "agent", "text": final_text})
        active_surf = getattr(getattr(session.local_agent, "agent_harness", None), "_active_surface", None)
        if active_surf is not None and hasattr(session, "command_router"):
            session.command_router.surface = active_surf
        save_local_agent_artifacts(session.local_agent, session.renderer)

        if pending:
            action_dict = format_pending_action_card(pending)
            session.pending_action_id = action_dict["action_id"]
            session.renderer.render_approval_card(action_dict)

        latency = time.time() - t0
        tokens_in_est = max(1, len(text.split()) * 4 // 3)
        if tokens_out_est == 0:
            tokens_out_est = max(1, len(final_text.split()) * 4 // 3)

        session.renderer.render_telemetry_footer(
            tokens_in=tokens_in_est,
            tokens_out=tokens_out_est,
            latency_s=latency,
        )
        session.prompt_manager.update_telemetry(
            latency_s=latency,
            tokens=tokens_in_est + tokens_out_est,
        )
    except Exception as e:
        session.renderer.render_notice(f"Execution error: {e}", level="error")
