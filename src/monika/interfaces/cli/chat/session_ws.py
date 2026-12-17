"""
WebSocket Turn Streaming Helper for Monika Interactive CLI Chat.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, List

import aiohttp

from monika.interfaces.cli.chat.renderer import ThinkingScrubber


async def execute_ws_turn(session_obj: Any, text: str, model: str, t0: float) -> None:
    """Stream turn from daemon WebSocket."""
    assert session_obj.ws is not None
    scrubber = ThinkingScrubber()
    full_content_chunks: List[str] = []
    full_thinking_chunks: List[str] = []
    thinking_rendered = False
    tokens_out_est = 0

    session_obj.renderer.render_agent_header(model)
    session_obj.renderer.render_thinking_spinner("Formulating response...")

    await session_obj.ws.send_json({"type": "message", "text": text, "model": model})

    try:
        while True:
            msg = await asyncio.wait_for(session_obj.ws.receive(), timeout=90.0)
            if msg.type != aiohttp.WSMsgType.TEXT:
                break

            data = json.loads(msg.data)
            etype = data.get("type")

            if etype == "connection_established":
                continue

            session_obj.renderer.clear_thinking_spinner()

            if etype == "thought_delta":
                thought_chunk = data.get("text") or data.get("content") or ""
                if thought_chunk:
                    full_thinking_chunks.append(thought_chunk)
                    tokens_out_est += max(1, len(thought_chunk.split()))

            elif etype == "delta":
                delta_text = data.get("text", "")
                tokens_out_est += max(1, len(delta_text.split()))

                think_part, content_part = scrubber.process_chunk(delta_text)
                if think_part:
                    full_thinking_chunks.append(think_part)
                if content_part:
                    if not thinking_rendered and (full_thinking_chunks or scrubber.get_full_thinking()):
                        thinking_rendered = True
                        th_text = "".join(full_thinking_chunks) or scrubber.get_full_thinking()
                        session_obj.renderer.render_thinking_card(th_text, scrubber.elapsed_time or (time.time() - t0))

                    full_content_chunks.append(content_part)
                    sys.stdout.write(content_part)
                    sys.stdout.flush()

            elif etype == "tool_start":
                session_obj.renderer.render_tool_start(
                    data.get("tool", "tool"),
                    data.get("input", {}),
                )

            elif etype == "tool_result":
                session_obj.renderer.render_tool_result(
                    data.get("tool", "tool"),
                    summary=str(data.get("summary", "")),
                    duration_ms=0.0,
                )

            elif etype == "approval_request":
                action = data.get("action", {})
                session_obj.pending_action_id = action.get("action_id") or action.get("id")
                session_obj.renderer.render_approval_card(action)
                break

            elif etype == "chart_image":
                raw_name = str(data.get("filename") or f"chart_{int(time.time())}.png")
                safe_name = Path(os.path.basename(raw_name)).name or f"chart_{int(time.time())}.png"
                caption = data.get("caption", "")
                img_b64 = data.get("data") or data.get("image_base64") or ""
                if img_b64:
                    from monika.core import paths as core_paths

                    out_dir = (core_paths.get_data_dir() / "charts").resolve()
                    out_dir.mkdir(parents=True, exist_ok=True)
                    out_path = (out_dir / safe_name).resolve()
                    if out_path.is_relative_to(out_dir):
                        out_path.write_bytes(base64.b64decode(img_b64))
                        session_obj.renderer.render_notice(f"Chart saved: {out_path} ({caption})", level="info")

            elif etype == "file_download":
                raw_name = str(data.get("filename") or f"export_{int(time.time())}.bin")
                safe_name = Path(os.path.basename(raw_name)).name or f"export_{int(time.time())}.bin"
                file_b64 = data.get("data") or data.get("file_base64") or ""
                if file_b64:
                    from monika.core import paths as core_paths

                    out_dir = (core_paths.get_data_dir() / "exports").resolve()
                    out_dir.mkdir(parents=True, exist_ok=True)
                    out_path = (out_dir / safe_name).resolve()
                    if out_path.is_relative_to(out_dir):
                        out_path.write_bytes(base64.b64decode(file_b64))
                        session_obj.renderer.render_notice(f"File saved: {out_path}", level="info")

            elif etype == "complete":
                sys.stdout.write("\n")
                sys.stdout.flush()

                full_reply = "".join(full_content_chunks).strip() or data.get("text", "")
                if not thinking_rendered:
                    thinking_text = "".join(full_thinking_chunks) or scrubber.get_full_thinking()
                    if thinking_text:
                        session_obj.renderer.render_thinking_card(
                            thinking_text, scrubber.elapsed_time or (time.time() - t0)
                        )

                session_obj.history.append({"sender": "agent", "text": full_reply})

                latency = time.time() - t0
                tokens_in_est = max(1, len(text.split()) * 4 // 3)
                session_obj.renderer.render_telemetry_footer(
                    tokens_in=tokens_in_est,
                    tokens_out=tokens_out_est,
                    latency_s=latency,
                )
                session_obj.prompt_manager.update_telemetry(
                    latency_s=latency,
                    tokens=tokens_in_est + tokens_out_est,
                )
                break

            elif etype == "interrupted":
                sys.stdout.write("\n")
                sys.stdout.flush()
                session_obj.renderer.render_notice("Generation halted by operator interrupt.", level="warn")
                break

            elif etype == "error":
                sys.stdout.write("\n")
                sys.stdout.flush()
                session_obj.renderer.render_notice(f"{data.get('message')}", level="error")
                break

    except asyncio.TimeoutError:
        session_obj.renderer.render_notice("WebSocket stream timed out after 90 seconds.", level="error")
    except Exception as e:
        session_obj.renderer.render_notice(f"WebSocket error during turn: {e}", level="warn")
        session_obj.ws = None
