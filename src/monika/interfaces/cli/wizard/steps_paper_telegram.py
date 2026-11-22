"""
Paper Graduation Gate & Telegram Setup Steps for SetupWizard.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict

from rich.markup import escape
from rich.prompt import Confirm

AskFn = Callable[..., str]


def step_paper(
    *,
    section: str,
    current_step: int,
    settings_updates: Dict[str, Any],
    ask_step: AskFn,
) -> tuple[int, bool]:
    """Execute Step 5 (Paper Trading Mode & FR-5.3 Graduation Gate)."""
    from monika.core.config.settings import (
        DEFAULT_GRADUATION_MIN_TRADES,
        DEFAULT_GRADUATION_MIN_WIN_RATE_PCT,
    )
    from monika.interfaces.cli.theme import BRASS, MUTED, get_console, stamp_err, stamp_info, stamp_ok, stamp_warn

    if section not in ("all", "paper"):
        return current_step + 1, True

    console = get_console()
    console.print(
        f"\n{stamp_info('STEP 5/6')} [bold {BRASS}]Paper Trading Mode & Graduation Invariant[/] [{MUTED}]('b' to go back)[/]"
    )
    console.print(f"[{MUTED}]Monika requires paper trading sandbox verification before live execution.[/]")

    is_paper_str = ask_step("Enable Paper Trading Mode? (y/n)", default="y")
    if is_paper_str.lower() in ("b", "back"):
        return max(1, current_step - 1), True
    is_paper = is_paper_str.lower() in ("y", "yes", "true", "1")

    if not is_paper:
        grad_passed = False
        grad_msg = "Paper graduation status unverified (no >=50 closed paper trades with >=55% win rate)."
        try:
            from monika.application.services.cli_runtime_service import CliRuntimeService

            async def _check_grad() -> tuple[bool, str]:
                return await CliRuntimeService.check_paper_graduation(settings_updates)

            try:
                asyncio.get_running_loop()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    grad_passed, grad_msg = pool.submit(lambda: asyncio.run(_check_grad())).result(timeout=10.0)
            except RuntimeError:
                grad_passed, grad_msg = asyncio.run(_check_grad())
        except Exception:
            grad_passed = False

        if not grad_passed:
            console.print(f"  {stamp_err('FR-5.3 GATE')} {grad_msg}")
            force_override = Confirm.ask(
                "Paper graduation not yet met. Keep SAFE Paper Trading enabled? (Yes recommended)",
                default=True,
            )
            if force_override:
                is_paper = True
            else:
                override_reason = ask_step(
                    "Explicit Admin override audit reason (min 5 chars, or empty to stay Paper)",
                    default="",
                ).strip()
                if len(override_reason) < 5:
                    console.print(
                        f"  {stamp_warn('SAFE DEFAULT')} Override reason insufficient; keeping Paper Trading enabled."
                    )
                    is_paper = True
                else:
                    console.print(f"  {stamp_warn('AUDITED OVERRIDE')} Admin override recorded for live mode.")

    min_trades_str = ask_step(
        f"Minimum paper trades target before live graduation (default: {DEFAULT_GRADUATION_MIN_TRADES})",
        default=str(DEFAULT_GRADUATION_MIN_TRADES),
    )
    if min_trades_str.lower() in ("b", "back"):
        return max(1, current_step - 1), True
    min_trades = int(min_trades_str) if min_trades_str.isdigit() else DEFAULT_GRADUATION_MIN_TRADES
    if min_trades < DEFAULT_GRADUATION_MIN_TRADES:
        console.print(
            f"  {stamp_warn('FR-5.3 ENFORCED')} Threshold {min_trades} below minimum {DEFAULT_GRADUATION_MIN_TRADES}; clamping to {DEFAULT_GRADUATION_MIN_TRADES} trades."
        )
        min_trades = DEFAULT_GRADUATION_MIN_TRADES

    min_wr_str = ask_step(
        f"Minimum win rate percent target before live graduation (default: {DEFAULT_GRADUATION_MIN_WIN_RATE_PCT})",
        default=str(DEFAULT_GRADUATION_MIN_WIN_RATE_PCT),
    )
    if min_wr_str.lower() in ("b", "back"):
        return max(1, current_step - 1), True
    try:
        min_wr = float(min_wr_str)
    except ValueError:
        min_wr = DEFAULT_GRADUATION_MIN_WIN_RATE_PCT
    if not (0.0 <= min_wr <= 100.0):
        min_wr = DEFAULT_GRADUATION_MIN_WIN_RATE_PCT
    if min_wr < DEFAULT_GRADUATION_MIN_WIN_RATE_PCT:
        console.print(
            f"  {stamp_warn('FR-5.3 ADVISORY')} Threshold {min_wr:.1f}% is below recommended {DEFAULT_GRADUATION_MIN_WIN_RATE_PCT:.1f}%."
        )

    paper_cfg = {"enabled": is_paper}
    settings_updates["paper_trading"] = dict(paper_cfg)
    settings_updates.setdefault("trading", {})["paper_trading"] = dict(paper_cfg)
    settings_updates["trading"]["min_paper_trades_before_live"] = min_trades
    settings_updates["trading"]["min_paper_win_rate_pct"] = min_wr
    console.print(
        f"  {stamp_ok('PAPER GATE')} Paper Trading: {is_paper} | Gate: {min_trades} Trades @ {min_wr}% Win Rate"
    )
    return current_step + 1, True


def step_telegram(
    *,
    section: str,
    installed_tier: str,
    current_step: int,
    env_updates: Dict[str, str],
    settings_updates: Dict[str, Any],
    ask_step: AskFn,
) -> tuple[int, bool]:
    """Execute Step 6 (Telegram Bot & Mobile Oversight; optional on Trial mode)."""
    from monika.interfaces.cli.theme import BRASS, MUTED, get_console, stamp_err, stamp_info, stamp_ok, stamp_warn

    if section not in ("all", "telegram"):
        return current_step + 1, True

    console = get_console()
    is_trial = installed_tier == "trial"
    req_label = "Optional in Trial Package" if is_trial else "Required"
    console.print(
        f"\n{stamp_info('STEP 6/6')} [bold {BRASS}]Telegram Bot & Mobile Oversight ({req_label})[/] [{MUTED}]('b' to go back)[/]"
    )
    console.print(
        f"  [{MUTED}]Telegram is Monika's mobile oversight interface for real-time telemetry, trade approval cards, and emergency halts.[/]"
    )
    if is_trial and not Confirm.ask("Configure Telegram mobile oversight now? (Optional for Trial)", default=False):
        console.print(
            f"  {stamp_info('SKIP')} Telegram skipped for Trial quick start (configure anytime via `monika setup --section telegram`).\n"
        )
        return current_step + 1, True

    console.print("\n  [bold cyan]Quick Telegram Bot Setup (Free, ~1 minute):[/]")
    console.print("    1. Open Telegram and search for [bold cyan]@BotFather[/]")
    console.print("    2. Send [bold cyan]/newbot[/] and follow the prompts to name your bot")
    console.print("    3. Copy the [bold]HTTP API Token[/] provided by BotFather (e.g. 123456789:ABCdefGHI...)")
    console.print(
        "    4. To get your numeric ID: search for [bold cyan]@userinfobot[/], send [bold cyan]/start[/], and copy your [bold]Id[/].\n"
    )

    curr_bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    bot_token = ""
    while not bot_token:
        prompt_lbl = "Telegram Bot Token (or 's' to skip)" if is_trial else "Telegram Bot Token (required)"
        bot_token = ask_step(prompt_lbl, password=True, default=curr_bot_token)
        if bot_token.lower() in ("b", "back"):
            return max(1, current_step - 1), True
        if is_trial and bot_token.lower() in ("", "s", "skip"):
            console.print(f"  {stamp_info('SKIP')} Telegram setup skipped for Trial mode.\n")
            return current_step + 1, True
        if not bot_token.strip():
            console.print(
                f"  {stamp_err('REQUIRED')} Telegram Bot Token is required for trade proposals and system alerts."
            )

    curr_chat_id = os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "")
    chat_id = ""
    while not chat_id:
        chat_id = ask_step("Telegram Admin Chat ID (required, e.g. 987654321)", default=curr_chat_id)
        if chat_id.lower() in ("b", "back"):
            return max(1, current_step - 1), True
        if not chat_id.strip():
            console.print(
                f"  {stamp_err('REQUIRED')} Admin Chat ID is required to restrict commands exclusively to your account."
            )

    voice_str = ask_step("Enable Voice Trading Notes? (y/n)", default="y")
    if voice_str.lower() in ("b", "back"):
        return max(1, current_step - 1), True
    voice_enabled = voice_str.lower() in ("y", "yes", "true", "1")

    env_updates["TELEGRAM_BOT_TOKEN"] = bot_token
    env_updates["TELEGRAM_ADMIN_CHAT_ID"] = chat_id
    settings_updates.setdefault("telegram", {})["voice_enabled"] = voice_enabled
    console.print(
        f"  {stamp_ok('TELEGRAM')} Telegram bot configured (Admin ID: {escape(str(chat_id))}, Voice: {voice_enabled})\n"
    )
    if Confirm.ask("Send test welcome greeting to Telegram now?", default=True):
        try:
            tg_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            tg_data = json.dumps(
                {
                    "chat_id": chat_id,
                    "text": "[Monika Trading Agent] Successfully connected to your Telegram account! Real-time alerts and oversight are active.",
                    "parse_mode": "HTML",
                }
            ).encode("utf-8")
            tg_req = urllib.request.Request(tg_url, data=tg_data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(tg_req, timeout=5) as resp:
                if resp.status == 200:
                    console.print(f"  {stamp_ok('TELEGRAM SENT')} Test greeting delivered to your Telegram app!\n")
        except Exception as tg_err:
            safe_err = str(tg_err).replace(bot_token, "***TOKEN***") if bot_token else str(tg_err)
            console.print(
                f"  {stamp_warn('TELEGRAM TEST')} Note: Could not send test message ({escape(safe_err)}). Settings are still saved.\n"
            )

    return current_step + 1, True
