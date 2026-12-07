# ==============================================================================
# File: interfaces/telegram/controllers/admin_models.py
# ==============================================================================

"""Telegram Admin Commands & Opaque Single-Use Callback Registry for UDMC Models & Providers."""

from __future__ import annotations

import html
import logging
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.services._model_catalog_ops import (
    CatalogConflictError,
    CatalogNotFoundError,
    CatalogValidationError,
)
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.telegram.controllers.common import authorized_admin_only

logger = logging.getLogger(__name__)


class TelegramModelCallbackRegistry:
    """Thread-safe 18-byte single-use chat_id-bound callback token store for <=64-byte Telegram buttons."""

    _DEFAULT_TTL_S = 900.0
    _MAX_ENTRIES = 1024

    def __init__(self, *, ttl_seconds: float = _DEFAULT_TTL_S, max_entries: int = _MAX_ENTRIES) -> None:
        self._ttl_s = max(5.0, float(ttl_seconds))
        self._max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[int, str, dict[str, Any], float]] = {}

    def _purge_expired_locked(self, now: float) -> None:
        expired = [tok for tok, (_cid, _act, _pay, ts) in self._entries.items() if now - ts > self._ttl_s]
        for tok in expired:
            del self._entries[tok]

    def mint(self, chat_id: int, action: str, payload: dict[str, Any]) -> str:
        """Issue an 18-character opaque token bound to `chat_id`."""
        token = secrets.token_urlsafe(13)[:18]
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            while len(self._entries) >= self._max_entries:
                oldest = next(iter(self._entries))
                del self._entries[oldest]
            self._entries[token] = (int(chat_id), str(action), dict(payload), now)
        return token

    def consume(self, chat_id: int, token: str) -> Optional[tuple[str, dict[str, Any]]]:
        """Atomically verify chat ownership & TTL and consume single-use token."""
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            rec = self._entries.get(token)
            if rec is None:
                return None
            owner_chat_id, action, payload, ts = rec
            if int(owner_chat_id) != int(chat_id):
                return None
            del self._entries[token]
            return action, dict(payload)


_MODEL_CALLBACK_REGISTRY = TelegramModelCallbackRegistry()


def get_model_callback_registry() -> TelegramModelCallbackRegistry:
    """Return the process-wide Telegram UDMC callback registry."""
    return _MODEL_CALLBACK_REGISTRY


def _extract_chat_id(update: Update) -> int:
    if update.effective_chat is not None:
        return int(update.effective_chat.id)
    if update.effective_user is not None:
        return int(update.effective_user.id)
    return 0


def _parse_kv_tokens(tokens: List[str]) -> tuple[List[str], Dict[str, str]]:
    pos: list[str] = []
    kv: dict[str, str] = {}
    for tok in tokens:
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k.strip().lower()] = v.strip()
        else:
            pos.append(tok.strip())
    return pos, kv


def _sync_bot_runtime_after_mutation(bot: Any) -> None:
    try:
        from monika.core.config.settings import load_settings

        updated = load_settings()
        if isinstance(getattr(bot, "settings", None), dict):
            bot.settings.clear()
            bot.settings.update(updated)
        if hasattr(bot, "_on_catalog_reloaded"):
            bot._on_catalog_reloaded(ModelCatalogStore.get_instance().get_snapshot())
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Optional bot runtime sync skipped after model/provider mutation: %s", exc)


async def _reply_model_list(bot: Any, update: Update, *, provider_filter: Optional[str] = None) -> None:
    from monika.application.services.telegram_command_service import TelegramCommandService
    from monika.core.config.settings import get_settings

    assert update.message is not None
    registry = TelegramCommandService.get_runtime_model_registry()
    settings = get_settings()
    task_roles = settings.get("llm", {}).get("task_roles", {})
    overrides = registry.get_all_overrides()

    lines = ["<b>● MODEL ROUTING &amp; UNIFIED CATALOG</b>\n"]
    for r in sorted(set(list(task_roles.keys()) + list(overrides.keys()))):
        cfg_role = task_roles.get(r, {})
        def_primary = cfg_role.get("primary", "unknown") if isinstance(cfg_role, dict) else str(cfg_role)
        def_fallback = cfg_role.get("fallback_1", "-") if isinstance(cfg_role, dict) else "-"
        ovr = overrides.get(r, {})
        cur_primary = ovr.get("primary", def_primary)
        cur_fallback = ovr.get("fallback_1", def_fallback)
        marker = "▸" if ovr else "•"
        lines.append(
            f"{marker} <b>{html.escape(str(r))}</b>:\n"
            f"  Primary: <code>{html.escape(str(cur_primary))}</code>\n"
            f"  Fallback: <code>{html.escape(str(cur_fallback))}</code>"
        )

    if provider_filter is not None:
        cat_models = ModelCatalogService.list_models(provider=provider_filter)
        lines.append(f"\n<b>Catalog ({html.escape(provider_filter)}): {len(cat_models)} models</b>")
        for m in cat_models[:12]:
            lines.append(f"• <code>{html.escape(str(m.get('id', '')))}</code> ({escape_tier_badge(m)})")

    lines.append(
        "\n<b>Usage:</b>\n"
        "• <code>/model set &lt;role&gt; &lt;model_id&gt; [slot]</code>\n"
        "• <code>/model add &lt;id&gt; &lt;provider&gt; [key=val...]</code>\n"
        "• <code>/model edit|remove|show|test &lt;id&gt;</code> | <code>/model sync</code>"
    )
    kb = [
        [
            InlineKeyboardButton("Switch Role Model", callback_data="mdl:menu"),
            InlineKeyboardButton("Reset Overrides", callback_data="mdl:reset_all"),
        ]
    ]
    await update.message.reply_text(
        "\n".join(lines)[:4000], parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb)
    )


def escape_tier_badge(item: Dict[str, Any]) -> str:
    pricing = item.get("pricing") or {}
    return "FREE" if pricing.get("is_free") else html.escape(str(item.get("status", "active")))


def _build_model_fields_from_kv(
    model_id: str, kv: Dict[str, str], base: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    data: Dict[str, Any] = dict(base) if base is not None else {"id": model_id}
    if "provider" in kv:
        data["provider"] = kv["provider"].lower()
    if "wire" in kv or "wire_model" in kv:
        data["wire_model"] = kv.get("wire_model") or kv["wire"]
    elif "wire_model" not in data:
        data["wire_model"] = model_id
    if "name" in kv or "display_name" in kv:
        data["display_name"] = kv.get("display_name") or kv["name"]
    if "base_url" in kv:
        data["base_url"] = kv["base_url"] or None
    if "api_key_env" in kv:
        data["api_key_env"] = kv["api_key_env"] or None
    if "status" in kv:
        data["status"] = kv["status"].lower()
    caps = dict(data.get("capabilities") or {})
    if "ctx" in kv or "context_window" in kv:
        caps["context_window"] = int(kv.get("context_window") or kv["ctx"])
    if "max_out" in kv or "max_output_tokens" in kv:
        caps["max_output_tokens"] = int(kv.get("max_output_tokens") or kv["max_out"])
    if caps:
        data["capabilities"] = caps
    pricing = dict(data.get("pricing") or {})
    if "in" in kv or "input" in kv:
        pricing["input_per_1m"] = float(kv.get("input") or kv["in"])
    if "out" in kv or "output" in kv:
        pricing["output_per_1m"] = float(kv.get("output") or kv["out"])
    if kv.get("free", "").lower() in ("true", "1", "yes"):
        pricing["is_free"] = True
        pricing["free_tier_eligible"] = True
        pricing["billing_mode"] = "free"
        data["cost_tier"] = "free"
    if pricing:
        data["pricing"] = pricing
    if "tags" in kv:
        data["tags"] = [t.strip() for t in kv["tags"].split(",") if t.strip()]
    return data


@authorized_admin_only
async def cmd_model(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Interactive & persisted UDMC model management (/model)."""
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        from monika.application.services.telegram_command_service import TelegramCommandService

        registry = TelegramCommandService.get_runtime_model_registry()
        args = [str(a) for a in (ctx.args or [])]
        subcmd = args[0].lower() if args else "list"

        if not args or subcmd == "list":
            prov_f = args[1] if len(args) > 1 else None
            await _reply_model_list(bot, update, provider_filter=prov_f)
            return

        if subcmd == "set" and len(args) >= 3:
            role = args[1].strip()
            model_name = args[2].strip()
            slot = args[3].strip().lower() if len(args) > 3 else "primary"
            if slot not in ("primary", "fallback_1", "fallback_2"):
                slot = "primary"
            if isinstance(registry, ModelCatalogStore):
                await ModelCatalogService.assign_role_model(role, model_id=model_name, slot=slot, store=registry)
                _sync_bot_runtime_after_mutation(bot)
            else:
                registry.set_role_model(role, model_name, slot=slot)
            await update.message.reply_text(
                f"<b>● MODEL HOT-SWAPPED</b>\nRole: <code>{html.escape(role)}</code>\n"
                f"Slot: <code>{html.escape(slot)}</code>\nModel: <code>{html.escape(model_name)}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd == "reset":
            role = args[1].strip() if len(args) > 1 else None
            registry.clear_overrides(role)
            target_desc = f"role '{html.escape(role)}'" if role else "all roles"
            await update.message.reply_text(
                f"<b>● MODEL OVERRIDES RESET</b>\nRestored {target_desc} to default settings.yaml configuration.",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd == "show" and len(args) >= 2:
            spec = ModelCatalogService.get_model(args[1].strip())
            await update.message.reply_text(
                f"<b>● MODEL SPEC</b>\nID: <code>{html.escape(spec.id)}</code>\n"
                f"Provider: <code>{html.escape(spec.provider)}</code> (wire=<code>{html.escape(spec.wire_model)}</code>)\n"
                f"Context: {spec.capabilities.context_window} | MaxOut: {spec.capabilities.max_output_tokens}\n"
                f"Status: <code>{html.escape(spec.status)}</code> | Free: {spec.pricing.is_free}",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd in ("add", "edit") and len(args) >= 2:
            pos, kv = _parse_kv_tokens(args[1:])
            model_id = pos[0]
            if subcmd == "add" and len(pos) >= 2 and "provider" not in kv:
                kv["provider"] = pos[1]
            if subcmd == "add" and len(pos) >= 3 and "wire_model" not in kv and "wire" not in kv:
                kv["wire_model"] = pos[2]
            existing = ModelCatalogService.get_model(model_id).model_dump(mode="python") if subcmd == "edit" else None
            saved = await ModelCatalogService.upsert_model(_build_model_fields_from_kv(model_id, kv, base=existing))
            _sync_bot_runtime_after_mutation(bot)
            await update.message.reply_text(
                f"<b>● MODEL SAVED</b>\nID: <code>{html.escape(saved.id)}</code>\n"
                f"Provider: <code>{html.escape(saved.provider)}</code>\nWire: <code>{html.escape(saved.wire_model)}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd == "remove" and len(args) >= 2:
            pos, kv = _parse_kv_tokens(args[1:])
            model_id = pos[0]
            replace_with = kv.get("replace_with") or kv.get("replace")
            try:
                res = await ModelCatalogService.delete_model(model_id, replace_with=replace_with)
                _sync_bot_runtime_after_mutation(bot)
                await update.message.reply_text(
                    f"<b>● MODEL REMOVED</b>\nDeleted: <code>{html.escape(str(res.get('deleted') or model_id))}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except CatalogConflictError as exc:
                chat_id = _extract_chat_id(update)
                cands = [m for m in ModelCatalogService.list_models(status="active") if m.get("id") != model_id][:5]
                kb = [
                    [
                        InlineKeyboardButton(
                            f"Replace -> {cand['id']}"[:48],
                            callback_data=f"mdl:t:{_MODEL_CALLBACK_REGISTRY.mint(chat_id, 'replace_delete', {'old_id': model_id, 'new_id': cand['id']})}",
                        )
                    ]
                    for cand in cands
                ]
                await update.message.reply_text(
                    f"<b>● DELETE BLOCKED (IN USE)</b>\n{html.escape(str(exc))}\nSelect a replacement model:",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(kb) if kb else None,
                )
            return

        if subcmd == "sync":
            pids = [a.strip().lower() for a in args[1:] if a.strip()] or None
            ensure_infra_ports_registered()
            diff = await ModelCatalogService.sync_providers(provider_ids=pids)
            new_cnt = sum(len(v) for v in (diff.get("added") or {}).values())
            await update.message.reply_text(
                f"<b>● DISCOVERY SYNCED</b>\nVersion: v{diff.get('discovery_version', 1)} | New: {new_cnt}",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd == "test" and len(args) >= 2:
            ensure_infra_ports_registered()
            probe = await ModelCatalogService.probe_model_live(args[1].strip())
            badge = "● PROBE OK" if probe.ok else "✕ PROBE FAILED"
            await update.message.reply_text(
                f"<b>{badge}</b>\nModel: <code>{html.escape(probe.model_id)}</code>\nLatency: {probe.latency_ms}ms"
                + (f"\nError: <code>{html.escape(probe.error)}</code>" if probe.error else ""),
                parse_mode=ParseMode.HTML,
            )
            return

        await update.message.reply_text(
            "Invalid format. Usage:\n"
            "• <code>/model [list [provider]]</code>\n"
            "• <code>/model show &lt;id&gt;</code> | <code>/model test &lt;id&gt;</code>\n"
            "• <code>/model add &lt;id&gt; &lt;provider&gt; [key=val]</code>\n"
            "• <code>/model edit &lt;id&gt; key=val...</code>\n"
            "• <code>/model remove &lt;id&gt; [replace_with=new]</code>\n"
            "• <code>/model sync [provider]</code> | <code>/model set &lt;role&gt; &lt;model&gt; [slot]</code>",
            parse_mode=ParseMode.HTML,
        )
    except (CatalogNotFoundError, CatalogValidationError, ValueError) as exc:
        await update.message.reply_text(f"<b>● MODEL ERROR</b>\n{html.escape(str(exc))}", parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.error(f"Error handling /model command: {exc}", exc_info=True)
        await update.message.reply_text(f"Error evaluating /model: {html.escape(str(exc))}", parse_mode=ParseMode.HTML)


@authorized_admin_only
async def cmd_provider(bot: Any, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Manage dynamic AI providers, routers, and harnesses (/provider)."""
    if not update.message:
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        args = [str(a) for a in (ctx.args or [])]
        subcmd = args[0].lower() if args else "list"

        if not args or subcmd == "list":
            rows = ModelCatalogService.list_providers(include_disabled=True)
            lines = [f"<b>● AI PROVIDERS, ROUTERS &amp; HARNESSES ({len(rows)})</b>\n"]
            for p in rows[:25]:
                state = "ACTIVE" if p.get("enabled", True) else "DISABLED"
                lines.append(
                    f"• <b>{html.escape(str(p.get('id')))}</b> ({html.escape(str(p.get('kind')))}/"
                    f"{html.escape(str(p.get('protocol')))}) — {state} · {p.get('model_count', 0)} models"
                )
            lines.append(
                "\n<b>Usage:</b>\n"
                "• <code>/provider add &lt;id&gt; kind=router protocol=openai_chat base_url=https://... api_key_env=...</code>\n"
                "• <code>/provider edit|remove|test &lt;id&gt;</code>"
            )
            await update.message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)
            return

        if subcmd in ("add", "edit") and len(args) >= 2:
            pos, kv = _parse_kv_tokens(args[1:])
            pid = pos[0].lower()
            data: Dict[str, Any] = (
                ModelCatalogService.get_provider(pid).model_dump(mode="python") if subcmd == "edit" else {"id": pid}
            )
            for key in ("kind", "protocol", "auth_mode", "base_url", "api_key_env", "display_name"):
                if key in kv:
                    data[key] = kv[key] or None
            if not data.get("display_name"):
                data["display_name"] = pid
            if "allow_local" in kv:
                data["allow_local_endpoint"] = kv["allow_local"].lower() in ("true", "1", "yes")
            if "enabled" in kv:
                data["enabled"] = kv["enabled"].lower() in ("true", "1", "yes")
            saved = await ModelCatalogService.upsert_provider(data)
            _sync_bot_runtime_after_mutation(bot)
            await update.message.reply_text(
                f"<b>● PROVIDER SAVED</b>\nID: <code>{html.escape(saved.id)}</code> ({html.escape(saved.kind)})",
                parse_mode=ParseMode.HTML,
            )
            return

        if subcmd == "remove" and len(args) >= 2:
            pos, kv = _parse_kv_tokens(args[1:])
            pid = pos[0].lower()
            cascade = kv.get("force", "").lower() in ("true", "1", "yes")
            try:
                res = await ModelCatalogService.delete_provider(pid, force_cascade=cascade)
                _sync_bot_runtime_after_mutation(bot)
                await update.message.reply_text(
                    f"<b>● PROVIDER REMOVED</b>\nDeleted: <code>{html.escape(res['deleted_provider'])}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except CatalogConflictError as exc:
                chat_id = _extract_chat_id(update)
                tok = _MODEL_CALLBACK_REGISTRY.mint(chat_id, "force_delete_provider", {"provider_id": pid})
                kb = [[InlineKeyboardButton(f"Force Cascade Delete {pid}", callback_data=f"mdl:t:{tok}")]]
                await update.message.reply_text(
                    f"<b>● PROVIDER DELETE BLOCKED</b>\n{html.escape(str(exc))}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(kb),
                )
            return

        if subcmd == "test" and len(args) >= 2:
            pid = args[1].strip().lower()
            ModelCatalogService.get_provider(pid)
            ensure_infra_ports_registered()
            await ModelCatalogService.sync_providers(provider_ids=[pid])
            rec = ModelCatalogStore.get_instance().get_snapshot().discovery.providers.get(pid)
            badge = "● PROVIDER OK" if rec is not None and rec.status == "ok" else "✕ PROVIDER PROBE ISSUE"
            await update.message.reply_text(
                f"<b>{badge}</b>\nProvider: <code>{html.escape(pid)}</code>\n"
                f"Status: <code>{html.escape(rec.status if rec else 'unknown')}</code> ({len(rec.models) if rec else 0} models)",
                parse_mode=ParseMode.HTML,
            )
            return

        await update.message.reply_text(
            "Invalid format. Usage: <code>/provider [list|add|edit|remove|test] ...</code>",
            parse_mode=ParseMode.HTML,
        )
    except (CatalogNotFoundError, CatalogValidationError, ValueError) as exc:
        await update.message.reply_text(f"<b>● PROVIDER ERROR</b>\n{html.escape(str(exc))}", parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.error(f"Error handling /provider command: {exc}", exc_info=True)
        await update.message.reply_text(
            f"Error evaluating /provider: {html.escape(str(exc))}", parse_mode=ParseMode.HTML
        )
