"""
Diagnostic token-optimized live probe across 6 frontier models via OpenRouter.
Tests:
- Claude Sonnet 5.5 (anthropic/claude-sonnet-5.5)
- Gemini 3.8 Flash (google/gemini-3.8-flash)
- GPT 6.1 Sol (openai/gpt-6.1-sol)
- DeepSeek V4.1 Flash (deepseek/deepseek-v4.1-flash)
- GLM 5.3 Flash (z-ai/glm-5.3-flash)
- Muse Spark 1.3 (meta/muse-spark-1.3)

Strictly token-budgeted (<600 tokens total across all 6 models).
"""

from __future__ import annotations
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent.parent.parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import asyncio
import json
import logging
import os
import sys
import time
from typing import Any, Dict

# Silence verbose logging
logging.basicConfig(level=logging.WARNING)

from monika.core.config.settings import load_settings
from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

PROBE_MODELS = [
    ("Claude Sonnet 5.5", "anthropic/claude-sonnet-5.5"),
    ("Gemini 3.8 Flash", "google/gemini-3.8-flash"),
    ("GPT 6.1 Sol", "openai/gpt-6.1-sol"),
    ("DeepSeek V4.1 Flash", "deepseek/deepseek-v4.1-flash"),
    ("GLM 5.3 Flash", "z-ai/glm-5.3-flash"),
    ("Muse Spark 1.3", "meta/muse-spark-1.3"),
]

SYSTEM_PROMPT = "You are an automated diagnostic probe. Output valid JSON only, no markdown, no explanation."
USER_MESSAGE = 'Respond ONLY with exact JSON: {"symbol": "EURUSD", "status": "ok"}'


async def probe_single_model(name: str, model_slug: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.monotonic()
    provider = OpenRouterProvider(
        model=model_slug,
        max_tokens=40,
        thinking_level="none",
        settings=settings,
        temperature=0.0,
    )
    try:
        response = await provider.generate_content(
            system_prompt=SYSTEM_PROMPT,
            user_message=USER_MESSAGE,
        )
        latency_ms = (time.monotonic() - t0) * 1000
        text = getattr(response, "text", str(response)).strip()

        # Clean potential markdown formatting
        cleaned_text = text
        if cleaned_text.startswith("```"):
            lines = cleaned_text.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            cleaned_text = "\n".join(lines).strip()

        parsed = json.loads(cleaned_text)
        has_symbol = parsed.get("symbol") == "EURUSD"
        has_status = parsed.get("status") == "ok"
        has_thought_leak = "<think>" in text or "<thought>" in text

        usage = getattr(response, "usage", {}) or {}
        total_tokens = usage.get("total_tokens") or (len(USER_MESSAGE) + len(text)) // 4

        return {
            "name": name,
            "model_slug": model_slug,
            "success": has_symbol and has_status and not has_thought_leak,
            "latency_ms": latency_ms,
            "total_tokens": total_tokens,
            "response": cleaned_text,
            "error": None,
        }
    except Exception as exc:
        latency_ms = (time.monotonic() - t0) * 1000
        return {
            "name": name,
            "model_slug": model_slug,
            "success": False,
            "latency_ms": latency_ms,
            "total_tokens": 0,
            "response": None,
            "error": str(exc),
        }


async def main():
    try:
        settings = load_settings()
    except Exception:
        settings = {}

    print("=" * 80)
    print("MONIKA FRONTIER MODEL LIVE PROBE (OPENROUTER GATEWAY)")
    print("=" * 80)

    results = []
    total_tokens_consumed = 0

    for name, slug in PROBE_MODELS:
        print(f"Probing {name:20s} ({slug}) ... ", end="", flush=True)
        res = await probe_single_model(name, slug, settings)
        results.append(res)
        tokens = res.get("total_tokens", 0)
        total_tokens_consumed += tokens
        if res["success"]:
            print(f"[OK] {res['latency_ms']:.0f}ms | ~{tokens} tokens")
        else:
            print(f"[FAIL] {res['error'] or res['response']}")

    print("-" * 80)
    print(f"Total Tokens Consumed: {total_tokens_consumed} tokens (Budget: <600 tokens)")
    all_ok = all(r["success"] for r in results)
    print(f"Overall Probe Status: {'ALL PASSED' if all_ok else 'SOME FAILED'}")
    print("=" * 80)

    for r in results:
        status_str = "PASS" if r["success"] else "FAIL"
        print(
            f"| {r['name']:20s} | {r['model_slug']:30s} | {status_str:4s} | {r['latency_ms']:6.0f}ms | {r['total_tokens']:3d} tok |"
        )

    return 0 if all_ok else 1


if __name__ == "__main__":
    code = asyncio.run(main())
    sys.exit(code)
