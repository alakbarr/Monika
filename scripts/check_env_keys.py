"""
Environment Key Audit Utility for Monika.
Supports both Trial/Paper Mode (--mode trial) and Full Live Mode (--mode full).
"""

import argparse
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dotenv import dotenv_values
from monika.core.config.settings import is_placeholder_secret
from monika.interfaces.cli.platform_compat import ensure_utf8_streams

TRIAL_REQUIRED = ["DATABASE_URL"]
LLM_PROVIDER_KEYS = [
    "GEMINI_API_KEY",
    "GEMINI_API_KEYS",
    "GEMINI_PAID_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENROUTER_API_KEYS",
    "OPENROUTER_PAID_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEYS",
    "OPENAI_API_KEY",
    "OPENAI_API_KEYS",
    "GROQ_API_KEY",
    "GROQ_API_KEYS",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEYS",
    "ZAI_API_KEY",
    "ZAI_API_KEYS",
    "GLM_API_KEY",
    "OPENCODE_API_KEY",
    "OPENCODE_API_KEYS",
    "TYPESAFE_API_KEY",
    "TYPESAFE_API_KEYS",
]
FULL_LIVE_REQUIRED = [
    "DATABASE_URL",
    "MONIKA_ORDER_SIGNING_SECRET",
    "MT5_ACCOUNT",
    "MT5_PASSWORD",
    "MT5_SERVER",
    "MT5_PATH",
]
RECOMMENDED = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_ADMIN_CHAT_ID", "FRED_API_KEY", "FINNHUB_API_KEY"]
OPTIONAL = ["EIA_API_KEY", "DASHBOARD_PORT", "MT5_COMMON_FILES_PATH", "TELEGRAM_ALLOWED_USERS"]


def _detect_default_mode() -> str:
    tier_file = REPO_ROOT / ".monika_tier"
    if tier_file.exists():
        val = tier_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
        if "full" in val or "live" in val:
            return "full"
    return "trial"


def check_keys(mode: str = "trial") -> None:
    ensure_utf8_streams()
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        print("File .env tidak ditemukan!")
        return

    print(f"Membaca dari: {env_path} (Mode: {mode.upper()})\n")
    raw_vals = dotenv_values(str(env_path))
    keys = {k for k, v in raw_vals.items() if v and not is_placeholder_secret(str(v))}

    req_list = FULL_LIVE_REQUIRED if mode == "full" else TRIAL_REQUIRED
    print(f"=== REQUIRED ({mode.upper()} MODE) ===")
    for k in req_list:
        print(f"[{'X' if k in keys else ' '}] {k}")

    has_any_llm = any(k in keys for k in LLM_PROVIDER_KEYS)
    print(
        f"\n=== LLM PROVIDERS (Minimal 1 aktif: {'OK' if has_any_llm else 'BELUM ADA di .env (atau via Antigravity CLI)'}) ==="
    )
    for k in LLM_PROVIDER_KEYS:
        print(f"[{'X' if k in keys else ' '}] {k}")

    print("\n=== RECOMMENDED ===")
    for k in RECOMMENDED:
        print(f"[{'X' if k in keys else ' '}] {k}")

    print("\n=== OPTIONAL ===")
    for k in OPTIONAL:
        print(f"[{'X' if k in keys else ' '}] {k}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify .env keys for Trial/Paper or Full Live mode.")
    parser.add_argument("--mode", choices=["trial", "full"], default=_detect_default_mode())
    args = parser.parse_args()
    check_keys(mode=args.mode)
