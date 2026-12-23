"""
LLM Providers & Risk Guardrails Setup Steps for SetupWizard.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict

from rich.prompt import Confirm

from monika.interfaces.cli.wizard.probes import detect_9router_status, test_llm_connection

AskFn = Callable[..., str]


def step_llm(
    *,
    section: str,
    installed_tier: str,
    current_step: int,
    env_updates: Dict[str, str],
    settings_updates: Dict[str, Any],
    ask_step: AskFn,
) -> tuple[int, bool]:
    """Execute Step 3 (LLM Provider Credentials, 9Router & Task Role Profiles)."""
    from monika.core.config.profile_applicator import ProfileApplicator
    from monika.interfaces.cli.theme import (
        BRASS,
        MUTED,
        PAPER,
        get_console,
        stamp_err,
        stamp_info,
        stamp_ok,
        stamp_warn,
    )

    if section not in ("all", "llm"):
        return current_step + 1, True

    console = get_console()
    console.print(
        f"\n{stamp_info('STEP 3/6')} [bold {BRASS}]LLM Provider Credentials & Multi-Key Setup[/] [{MUTED}]('b' to go back)[/]"
    )
    console.print(
        f"  [{MUTED}]Monika requires an AI model to evaluate macro news, detect SMC structure, and conduct Bull/Bear debates.[/]"
    )
    console.print(
        f"  [{MUTED}]Google Gemini Free Tier is recommended as a zero-cost option (no credit card required).[/]"
    )
    console.print(f"  [{PAPER}]Get a free Gemini API key: [bold cyan]https://aistudio.google.com/apikey[/][/]")
    console.print(
        f"  [{MUTED}]Quota Tip: Flash-Lite provides ~500 RPD per key. Adding 2-3 keys enables automatic failover rotation.[/]\n"
    )

    curr_gemini = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY", "")
    gemini_input = ask_step(
        "Google Gemini API Key(s) (comma-separated if multiple)", password=True, default=curr_gemini
    )
    if gemini_input.lower() in ("b", "back"):
        return max(1, current_step - 1), True

    cleaned_gemini_keys = [k.strip() for k in gemini_input.split(",") if k.strip()]
    if len(cleaned_gemini_keys) == 1:
        console.print(
            f"  [{MUTED}]1 Gemini API key registered. Adding 2-3 keys enables automatic failover rotation.[/]"
        )
        if Confirm.ask("Add a 2nd Gemini API key now for automatic failover?", default=False):
            k2 = ask_step("Paste 2nd Gemini API Key", password=True)
            if k2.strip():
                cleaned_gemini_keys.append(k2.strip())
                if Confirm.ask("Add a 3rd Gemini API key now?", default=False):
                    k3 = ask_step("Paste 3rd Gemini API Key", password=True)
                    if k3.strip():
                        cleaned_gemini_keys.append(k3.strip())

    if cleaned_gemini_keys:
        env_updates["GEMINI_API_KEYS"] = ",".join(cleaned_gemini_keys)
        env_updates["GEMINI_API_KEY"] = cleaned_gemini_keys[0]
        console.print(
            f"  {stamp_ok('GEMINI POOL')} Registered {len(cleaned_gemini_keys)} Gemini key(s) in active pool."
        )
        if Confirm.ask("Test Gemini API key validity now (1-token completion)?", default=True):
            valid_cnt = 0
            for idx, key_cand in enumerate(cleaned_gemini_keys, 1):
                masked = f"...{key_cand[-6:]}" if len(key_cand) > 6 else key_cand
                console.print(f"    Testing key #{idx} ({masked})...", end=" ")
                if test_llm_connection("gemini", key_cand):
                    valid_cnt += 1
            console.print(
                f"  {stamp_ok('GEMINI CHECK')} {valid_cnt}/{len(cleaned_gemini_keys)} key(s) verified operational.\n"
            )

    has_any_key = bool(cleaned_gemini_keys or os.environ.get("GEMINI_API_KEY"))
    if not has_any_key:
        console.print(
            f"  {stamp_warn('NO GEMINI')} Gemini skipped. You must configure at least one alternative provider below.\n"
        )
        want_more_providers = True
    elif installed_tier == "full":
        want_more_providers = True
    else:
        want_more_providers = Confirm.ask(
            "Configure additional AI providers (OpenRouter, Groq, Anthropic, OpenAI)?", default=False
        )

    openrouter_key = ""
    groq_key = ""
    anthropic_key = ""
    openai_key = ""

    if want_more_providers:
        console.print(f"  [{MUTED}]Alternative Provider Options:[/]")
        openrouter_key = ask_step(
            "OpenRouter API Key (https://openrouter.ai/keys)",
            password=True,
            default=os.environ.get("OPENROUTER_API_KEY", ""),
        )
        if openrouter_key.lower() in ("b", "back"):
            return max(1, current_step - 1), True

        groq_key = ask_step(
            "Groq API Key (https://console.groq.com/keys)",
            password=True,
            default=os.environ.get("GROQ_API_KEY", ""),
        )
        if groq_key.lower() in ("b", "back"):
            return max(1, current_step - 1), True

        anthropic_key = ask_step(
            "Anthropic Claude API Key (https://console.anthropic.com/)",
            password=True,
            default=os.environ.get("ANTHROPIC_API_KEY", ""),
        )
        if anthropic_key.lower() in ("b", "back"):
            return max(1, current_step - 1), True

        openai_key = ask_step(
            "OpenAI API Key (https://platform.openai.com/api-keys)",
            password=True,
            default=os.environ.get("OPENAI_API_KEY", ""),
        )
        if openai_key.lower() in ("b", "back"):
            return max(1, current_step - 1), True

    if openrouter_key:
        env_updates["OPENROUTER_API_KEY"] = openrouter_key
    if groq_key:
        env_updates["GROQ_API_KEY"] = groq_key
        if Confirm.ask("Test Groq API key validity now?", default=True):
            test_llm_connection("groq", groq_key)
    if anthropic_key:
        env_updates["ANTHROPIC_API_KEY"] = anthropic_key
        if Confirm.ask("Test Anthropic API key validity now?", default=True):
            test_llm_connection("anthropic", anthropic_key)
    if openai_key:
        env_updates["OPENAI_API_KEY"] = openai_key
        if Confirm.ask("Test OpenAI API key validity now?", default=True):
            test_llm_connection("openai", openai_key)

    all_candidate_keys = [
        cleaned_gemini_keys,
        openrouter_key or os.environ.get("OPENROUTER_API_KEY"),
        groq_key or os.environ.get("GROQ_API_KEY"),
        anthropic_key or os.environ.get("ANTHROPIC_API_KEY"),
        openai_key or os.environ.get("OPENAI_API_KEY"),
    ]
    if not any(bool(k) for k in all_candidate_keys):
        console.print(
            f"\n{stamp_err('KEY REQUIRED')} [bold red]At least one AI Provider API key is required for Monika to operate![/]"
        )
        console.print(f"  [{MUTED}]Obtain a free Gemini key at https://aistudio.google.com/apikey and try again.[/]\n")
        return current_step, True

    console.print("\n  [bold cyan]9Router AI Gateway (Strongly Recommended)[/]")
    console.print(
        f"  [{MUTED}]Functions as an intelligent local proxy on localhost:20128 for model load-balancing and failover.[/]"
    )
    router_stat = detect_9router_status()
    llm_cfg = settings_updates.setdefault("llm", {})
    if router_stat["running"]:
        console.print(f"  {stamp_ok('9ROUTER')} 9Router AI Gateway detected active on localhost:20128.")
        llm_cfg.setdefault("nine_router", {})["enabled"] = True
    elif router_stat["router_installed"]:
        enable_9r = Confirm.ask("Enable 9Router AI Gateway (localhost:20128)?", default=True)
        if enable_9r:
            llm_cfg.setdefault("nine_router", {})["enabled"] = True
            console.print(
                f"  {stamp_ok('9ROUTER')} 9Router AI Gateway enabled. Starts automatically with the launcher.\n"
            )
    else:
        console.print(f"  [{MUTED}]Node.js/npx not detected. 9Router skipped for now.[/]")
        console.print(f"  [{PAPER}]Tip: Install Node.js from https://nodejs.org to enable 9Router later.[/]\n")

    console.print(f"\n[bold {BRASS}]Select Model Configuration Profile (Automatically Maps All 49 Task Roles):[/]")
    console.print(
        f"  1. [bold {BRASS}]High Analysis — High Frequency[/]: Scalping & intraday trading, deep multi-step reasoning"
    )
    console.print(
        f"  2. [bold {BRASS}]High Analysis — Low Frequency[/]: Swing trading & macro, deep reasoning, conservative rate limits"
    )
    console.print(
        f"  3. [bold {BRASS}]Simple Tasks — High Frequency[/]: Rapid signals, continuous polling, Flash-Lite (500 RPD)"
    )
    console.print(
        f"  4. [bold {BRASS}]Simple Tasks — Low Frequency[/]: Passive monitoring 1-2x/day, minimal token usage"
    )
    console.print(
        f"  5. [bold {BRASS}]Low Latency — Smart[/]: Swift reaction to price spikes with high-fidelity validation"
    )
    console.print(
        "  6. [bold green]Low Latency — Cost-Optimized (Default)[/]: Free-tier friendly, fast execution, ideal for testing"
    )
    console.print(f"  7. [bold {MUTED}]Keep Current Configuration[/]: Retain existing task_roles in settings.yaml")
    default_profile_choice = "6" if installed_tier == "trial" else "5"
    preset_choice = ask_step("Select profile (1-7)", default=default_profile_choice)

    profile_map = {
        "1": "high_analysis_high_freq",
        "2": "high_analysis_low_freq",
        "3": "simple_task_high_freq",
        "4": "simple_task_low_freq",
        "5": "low_latency_smart",
        "6": "low_latency_cheap",
    }
    if preset_choice in profile_map:
        sel_prof = profile_map[preset_choice]
        mock_env = {**os.environ, **env_updates}
        detected_provs = ProfileApplicator.detect_available_providers(mock_env)
        roles_dict = ProfileApplicator.build_task_roles_config(sel_prof, detected_provs)
        # Merge in place to preserve existing sub-keys such as llm.nine_router.enabled (F9-CRIT-17)
        llm_cfg.update({"active_profile": sel_prof, "task_roles": roles_dict})
        console.print(f"  {stamp_ok('PROFILE')} Successfully mapped all 49 task roles for profile '{sel_prof}'.")

    return current_step + 1, True


def step_risk(
    *,
    section: str,
    current_step: int,
    settings_updates: Dict[str, Any],
    ask_step: AskFn,
    existing_settings: Dict[str, Any] | None = None,
) -> tuple[int, bool]:
    """Execute Step 4 (Strategy & Risk Guardrails)."""
    from monika.core.config._profile_mode_preserve import (
        normalize_decision_mode,
        record_previous_decision_mode,
        resolve_preserved_decision_mode,
    )
    from monika.core.config.strategy_profiles import StrategyProfileService
    from monika.interfaces.cli.theme import BRASS, MUTED, get_console, stamp_info, stamp_ok

    if section not in ("all", "risk"):
        return current_step + 1, True

    console = get_console()
    ssot_profiles = StrategyProfileService.list_profiles()
    console.print(
        f"\n{stamp_info('STEP 4/6')} [bold {BRASS}]Strategy & Risk Profile Guardrails[/] [{MUTED}]('b' to go back)[/]"
    )
    console.print(f"[{MUTED}]Select strategy profile (SSOT from core/config/strategy_profiles.py):[/]")
    for idx, spec in enumerate(ssot_profiles, start=1):
        console.print(
            f"  {idx}. [bold]{spec.label}[/]: CAGR {spec.expected_cagr_pct}, "
            f"WR {spec.expected_win_rate_pct}, Max DD {spec.expected_max_dd_pct}"
        )
    custom_idx = len(ssot_profiles) + 1
    console.print(f"  {custom_idx}. [bold cyan]Custom Parameters[/]: Manual risk parameters input")

    profile_choice = ask_step(f"Select strategy profile (1-{custom_idx})", default="1")
    if profile_choice.lower() in ("b", "back"):
        return max(1, current_step - 1), True

    if profile_choice.isdigit() and 1 <= int(profile_choice) <= len(ssot_profiles):
        selected_spec = ssot_profiles[int(profile_choice) - 1]
        base_settings = existing_settings if isinstance(existing_settings, dict) else settings_updates
        preserved_dm = resolve_preserved_decision_mode(base_settings)
        patch = StrategyProfileService.build_settings_patch(
            selected_spec.profile_id,
            decision_mode_override=preserved_dm,
        )["trading"]
        trading_sec = settings_updates.setdefault("trading", {})
        record_previous_decision_mode(
            base_settings,
            trading_sec,
            new_mode=normalize_decision_mode(patch.get("decision_mode")),
        )
        for k, v in patch.items():
            if k == "risk" and isinstance(trading_sec.get("risk"), dict):
                trading_sec["risk"].update(v)
            else:
                trading_sec[k] = v
        console.print(
            f"  {stamp_ok('PROFILE SET')} {selected_spec.short_name} "
            f"| Mode: {trading_sec.get('decision_mode', selected_spec.decision_mode)} "
            f"| Risk: {selected_spec.risk['risk_percent_per_trade']}% "
            f"| Daily DD: {selected_spec.risk['max_daily_drawdown_percent']}% "
            f"| Max Positions: {selected_spec.risk['max_concurrent_positions']}"
        )
    else:
        r_str = ask_step("Max risk per trade percent (e.g. 1.0)", default="1.0")
        risk_pct = float(r_str) if r_str.replace(".", "", 1).isdigit() else 1.0
        dd_str = ask_step("Max daily drawdown percent (e.g. 3.5)", default="3.5")
        max_dd = float(dd_str) if dd_str.replace(".", "", 1).isdigit() else 3.5
        pos_str = ask_step("Max concurrent open positions (e.g. 3)", default="3")
        max_pos = int(pos_str) if pos_str.isdigit() else 3

        settings_updates.setdefault("trading", {}).setdefault("risk", {})
        settings_updates["trading"]["risk"]["risk_percent_per_trade"] = risk_pct
        settings_updates["trading"]["risk"]["max_daily_drawdown_percent"] = max_dd
        settings_updates["trading"]["risk"]["max_concurrent_positions"] = max_pos
        console.print(f"  {stamp_ok('RISK SET')} Risk: {risk_pct}% | Max DD: {max_dd}% | Max Positions: {max_pos}")

    return current_step + 1, True
