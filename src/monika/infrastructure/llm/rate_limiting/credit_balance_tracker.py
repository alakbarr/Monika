"""
Credit Balance & Quota Tracker — Layanan pemantau saldo kredit live dan kuota seluruh provider.

Fitur:
1. OpenRouter Live Credits & Key Quota API (GET /api/v1/credits, GET /api/v1/key)
2. DeepSeek Live Balance API (GET /user/balance)
3. Google Gemini & Groq Free Tier Daily Quota Consumption Tracker (Database RPD/TPD)
4. Anthropic & OpenAI Monthly Expense Aggregator (Database)
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import aiohttp
from sqlalchemy import and_, func, or_, select

from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import TokenUsageLog
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.CreditBalanceTracker")

_ORIGINAL_AIOHTTP_CLIENT_SESSION = aiohttp.ClientSession


class _SessionLease:
    """Reuses shared HttpClientFactory pool in production while preserving mock ClientSession tests."""

    def __init__(self, timeout: aiohttp.ClientTimeout) -> None:
        self._timeout = timeout
        self._owned: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> aiohttp.ClientSession:
        if aiohttp.ClientSession is _ORIGINAL_AIOHTTP_CLIENT_SESSION:
            return await HttpClientFactory.get_instance().get_session()
        self._owned = aiohttp.ClientSession(timeout=self._timeout)
        return await self._owned.__aenter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._owned is not None:
            await self._owned.__aexit__(exc_type, exc, tb)
            self._owned = None


class CreditBalanceTracker:
    """Layanan terpusat untuk memeriksa sisa kredit live dan kuota API seluruh provider."""

    @staticmethod
    async def fetch_openrouter_credits(api_key: Optional[str] = None) -> Dict[str, Any]:
        """
        Mengambil informasi sisa kredit OpenRouter untuk OPENROUTER_PAID_API_KEY (tier berbayar)
        serta status kesehatan pool OPENROUTER_API_KEYS (tier gratisan).
        Endpoint:
          - GET https://openrouter.ai/api/v1/credits
          - GET https://openrouter.ai/api/v1/key
        """
        from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import get_free_keys, get_paid_key

        paid_key = api_key or get_paid_key()
        free_keys = get_free_keys()

        result = {
            "provider": "openrouter",
            "status": "unconfigured",
            "remaining_usd": None,
            "total_credits_usd": None,
            "total_usage_usd": None,
            "key_limit_usd": None,
            "key_usage_usd": None,
            "is_free_tier": False,
            "rate_limit": None,
            "paid_key": {
                "configured": bool(paid_key),
                "status": "unconfigured",
                "remaining_usd": None,
                "total_credits_usd": None,
                "total_usage_usd": None,
                "message": "",
            },
            "free_keys": {
                "configured_count": len(free_keys),
                "active_count": 0,
                "status": "unconfigured" if not free_keys else "ok",
                "details": [],
            },
        }

        timeout = aiohttp.ClientTimeout(total=6.0)
        try:
            async with _SessionLease(timeout) as session:
                # 1. Query Paid Key (Saldo Berbayar)
                if paid_key and paid_key.strip() not in ("", "dummy", "placeholder", "dummy_key"):
                    headers_paid = {
                        "Authorization": f"Bearer {paid_key.strip()}",
                        "HTTP-Referer": "https://tradeagent.local",
                        "X-Title": "AI Trading Agent",
                    }
                    try:
                        async with session.get(
                            "https://openrouter.ai/api/v1/credits", headers=headers_paid, timeout=timeout
                        ) as resp:
                            if resp.status == 200:
                                data = (await resp.json()).get("data", {})
                                total_credits = float(data.get("total_credits", 0.0) or 0.0)
                                total_usage = float(data.get("total_usage", 0.0) or 0.0)
                                remaining = round(max(0.0, total_credits - total_usage), 4)

                                result["total_credits_usd"] = round(total_credits, 4)
                                result["total_usage_usd"] = round(total_usage, 4)
                                result["remaining_usd"] = remaining
                                result["status"] = "ok"

                                result["paid_key"]["status"] = "ok"
                                result["paid_key"]["total_credits_usd"] = round(total_credits, 4)
                                result["paid_key"]["total_usage_usd"] = round(total_usage, 4)
                                result["paid_key"]["remaining_usd"] = remaining
                            elif resp.status == 401:
                                result["paid_key"]["status"] = "auth_error"
                                result["paid_key"]["message"] = "OPENROUTER_PAID_API_KEY tidak valid (401)."
                                result["status"] = "auth_error"
                            elif resp.status == 402:
                                result["paid_key"]["status"] = "insufficient_credits"
                                result["paid_key"]["message"] = "Saldo OPENROUTER_PAID_API_KEY habis ($0.00)."
                    except Exception as e:
                        logger.debug(f"OpenRouter paid key credits check failed: {e}")
                        result["paid_key"]["status"] = "error"
                        result["paid_key"]["message"] = str(e)

                # 2. Query Free Keys Pool (Kunci-Kunci Model Gratisan)
                for idx, fk in enumerate(free_keys):
                    if not fk or fk.strip() in ("", "dummy", "placeholder", "dummy_key"):
                        continue
                    headers_free = {
                        "Authorization": f"Bearer {fk.strip()}",
                        "HTTP-Referer": "https://tradeagent.local",
                        "X-Title": "AI Trading Agent",
                    }
                    try:
                        async with session.get(
                            "https://openrouter.ai/api/v1/key", headers=headers_free, timeout=timeout
                        ) as resp:
                            if resp.status == 200:
                                kdata = (await resp.json()).get("data", {})
                                result["free_keys"]["active_count"] += 1
                                result["free_keys"]["details"].append(
                                    {
                                        "index": idx + 1,
                                        "label": kdata.get("label", f"key_{idx + 1}"),
                                        "is_free_tier": bool(kdata.get("is_free_tier", True)),
                                        "status": "active",
                                    }
                                )
                            else:
                                result["free_keys"]["details"].append(
                                    {"index": idx + 1, "status": f"http_{resp.status}"}
                                )
                    except Exception as e:
                        logger.debug(f"OpenRouter free key #{idx + 1} check failed: {e}")

                if not result["paid_key"]["configured"] and result["free_keys"]["active_count"] > 0:
                    result["status"] = "free_tier_only"

        except asyncio.TimeoutError:
            result["status"] = "timeout"
            result["message"] = "Koneksi ke OpenRouter API timeout (6s)."
        except Exception as e:
            result["status"] = "error"
            result["message"] = str(e)

        return result

    @staticmethod
    async def fetch_deepseek_balance(api_key: Optional[str] = None) -> Dict[str, Any]:
        """
        Mengambil saldo live akun DeepSeek via endpoint resmi GET https://api.deepseek.com/user/balance.
        """
        key = api_key or os.environ.get("DEEPSEEK_API_KEY")
        if not key or key.strip() in ("", "dummy", "placeholder"):
            return {
                "provider": "deepseek",
                "status": "unconfigured",
                "message": "DEEPSEEK_API_KEY tidak disetel di environment.",
            }

        headers = {"Authorization": f"Bearer {key.strip()}", "Accept": "application/json"}

        result = {
            "provider": "deepseek",
            "status": "unknown",
            "is_available": False,
            "total_balance_usd": None,
            "granted_balance_usd": None,
            "topped_up_balance_usd": None,
            "currency": "USD",
        }

        timeout = aiohttp.ClientTimeout(total=6.0)
        try:
            async with _SessionLease(timeout) as session:
                async with session.get(
                    "https://api.deepseek.com/user/balance", headers=headers, timeout=timeout
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        result["is_available"] = bool(data.get("is_available", True))
                        balance_infos = data.get("balance_infos", [])
                        if balance_infos:
                            info = balance_infos[0]
                            result["currency"] = info.get("currency", "USD")
                            result["total_balance_usd"] = float(info.get("total_balance", 0.0) or 0.0)
                            result["granted_balance_usd"] = float(info.get("granted_balance", 0.0) or 0.0)
                            result["topped_up_balance_usd"] = float(info.get("topped_up_balance", 0.0) or 0.0)
                        result["status"] = "ok"
                    elif resp.status == 401:
                        result["status"] = "auth_error"
                        result["message"] = "DeepSeek API Key tidak valid."
                    elif resp.status == 402:
                        result["status"] = "insufficient_balance"
                        result["message"] = "Saldo DeepSeek habis ($0.00)."
                    else:
                        result["status"] = f"http_{resp.status}"
                        result["message"] = f"DeepSeek returned status {resp.status}"
        except asyncio.TimeoutError:
            result["status"] = "timeout"
            result["message"] = "Koneksi ke DeepSeek API timeout (6s)."
        except Exception as e:
            result["status"] = "error"
            result["message"] = str(e)

        return result

    @staticmethod
    async def get_daily_quota_summary(session=None) -> Dict[str, Any]:
        """
        Menghitung konsumsi kuota harian Free Tier (RPD/TPD) untuk Gemini & Groq
        berdasarkan pemanggilan yang tercatat sejak 00:00 UTC hari ini.
        """
        from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import (
            PT_TZ,
            canonical_gemini_model_name,
            get_model_quota,
            get_pool_key_counts,
            get_today_pt,
        )
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        now_utc = datetime.now(timezone.utc)
        today_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        pt_day_start_utc = (
            datetime.now(PT_TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        )
        window_cond = or_(
            and_(func.lower(TokenUsageLog.provider) == "gemini", TokenUsageLog.timestamp >= pt_day_start_utc),
            and_(func.lower(TokenUsageLog.provider) != "gemini", TokenUsageLog.timestamp >= today_utc),
        )

        async def _query(s):
            stmt = (
                select(
                    TokenUsageLog.provider,
                    TokenUsageLog.model_name,
                    func.count(TokenUsageLog.id).label("call_count"),
                    func.coalesce(func.sum(TokenUsageLog.total_tokens), 0).label("sum_tokens"),
                )
                .where(window_cond)
                .group_by(TokenUsageLog.provider, TokenUsageLog.model_name)
            )
            rows = (await s.execute(stmt)).all()
            return rows

        if session:
            rows = await _query(session)
        else:
            async with get_session() as s:
                rows = await _query(s)

        GeminiRateLimiter._ensure_disk_loaded()
        _, healthy_gemini_keys, _, _ = get_pool_key_counts(GeminiRateLimiter)
        today_pt = get_today_pt()
        limiter_counts: dict[str, int] = {}
        with GeminiRateLimiter._STATE_LOCK:
            for k, val in list(GeminiRateLimiter._daily_counts.items()):
                if isinstance(k, tuple) and len(k) >= 2 and isinstance(val, dict) and val.get("date") == today_pt:
                    canon_k = canonical_gemini_model_name(str(k[0])).lower()
                    limiter_counts[canon_k] = limiter_counts.get(canon_k, 0) + int(val.get("count", 0))

        gemini_labels = {
            "gemini-3.8-flash": "Gemini 3.8 Flash",
            "gemini-3.7-flash": "Gemini 3.7 Flash",
            "gemini-3.6-flash": "Gemini 3.6 Flash",
            "gemini-3.5-flash": "Gemini 3.5 Flash",
            "gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite",
            "gemini-3.1-flash-lite": "Gemini 3.1 Flash-Lite",
            "gemini-3.0-flash-preview": "Gemini 3.0 Flash",
            "gemini-decision-2": "Gemini Decision 2",
            "gemini-decision-1": "Gemini Decision 1",
            "gemini-4-hydrogen": "Gemini 4 Hydrogen",
            "gemini-helium": "Gemini Helium",
            "gemini-embedding-2": "Gemini Embedding 2",
        }
        # Limits standar Google Gemini (per-key RPD x healthy independent GCP keys, PT reset) & Groq Free Tier (UTC)
        LIMITS: dict[str, dict[str, Any]] = {
            m: {
                "rpd_limit": get_model_quota(m, tier="free").rpd * healthy_gemini_keys,
                "label": lbl,
                "is_gemini": True,
            }
            for m, lbl in gemini_labels.items()
        }
        LIMITS.update(
            {
                "groq-compound": {"rpd_limit": 250, "tpd_limit": 2000000, "label": "Groq Compound"},
                "groq-compound-mini": {"rpd_limit": 250, "tpd_limit": 2000000, "label": "Groq Compound Mini"},
                "groq-gpt-oss-120b": {"rpd_limit": 1000, "tpd_limit": 200000, "label": "Groq GPT-OSS 120B"},
                "groq-gpt-oss-20b": {"rpd_limit": 1000, "tpd_limit": 200000, "label": "Groq GPT-OSS 20B"},
                "qwen3.6-27b": {"rpd_limit": 1000, "tpd_limit": 2000000, "label": "Groq Qwen 3.6 27B"},
                "groq-qwen3.6-27b": {"rpd_limit": 1000, "tpd_limit": 2000000, "label": "Groq Qwen 3.6 27B"},
                "qwen3.8-27b": {"rpd_limit": 1000, "tpd_limit": 2000000, "label": "Groq Qwen 3.8 27B"},
                "groq-qwen3.8-27b": {"rpd_limit": 1000, "tpd_limit": 2000000, "label": "Groq Qwen 3.8 27B"},
            }
        )
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            for mid, spec in snap.document.models.items():
                key_l = mid.lower()
                if spec.status != "active" or key_l in LIMITS:
                    continue
                if spec.provider == "gemini" and spec.pricing.is_free and spec.capabilities.model_class != "embedding":
                    LIMITS[key_l] = {
                        "rpd_limit": get_model_quota(mid, tier="free").rpd * healthy_gemini_keys,
                        "label": mid,
                        "is_gemini": True,
                    }
                elif spec.provider == "groq":
                    rpd_val = int((spec.rate_limits.rpd if spec.rate_limits else None) or 1000)
                    tpd_val = int((spec.rate_limits.tpd if spec.rate_limits else None) or 200000)
                    LIMITS[key_l] = {"rpd_limit": rpd_val, "tpd_limit": tpd_val, "label": mid}
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC credit quota enrichment skipped: %s", exc)

        quota_data: dict[str, dict[str, Any]] = {}
        for r in rows:
            m = str(r.model_name).lower()
            norm_m = m.replace("/", "-")
            cfg = LIMITS.get(m) or LIMITS.get(norm_m)
            if cfg:
                key_name = norm_m
                rpd_limit = int(cfg["rpd_limit"])
                used_calls = int(r.call_count)
                if cfg.get("is_gemini"):
                    used_calls = max(used_calls, limiter_counts.get(canonical_gemini_model_name(key_name).lower(), 0))
                remaining_calls = max(0, rpd_limit - used_calls)
                quota_data[key_name] = {
                    "label": cfg["label"],
                    "used_calls": used_calls,
                    "rpd_limit": rpd_limit,
                    "remaining_calls": remaining_calls,
                    "pct_used": round((used_calls / rpd_limit) * 100, 1) if rpd_limit else 0.0,
                    "total_tokens_today": r.sum_tokens,
                }

        # Masukkan model penting yang belum dipanggil di DB (atau hanya tercatat di rate limiter PT)
        for m, cfg in LIMITS.items():
            if m not in quota_data:
                rpd_limit = int(cfg["rpd_limit"])
                used_calls = (
                    limiter_counts.get(canonical_gemini_model_name(m).lower(), 0) if cfg.get("is_gemini") else 0
                )
                remaining_calls = max(0, rpd_limit - used_calls)
                quota_data[m] = {
                    "label": cfg["label"],
                    "used_calls": used_calls,
                    "rpd_limit": rpd_limit,
                    "remaining_calls": remaining_calls,
                    "pct_used": round((used_calls / rpd_limit) * 100, 1) if rpd_limit else 0.0,
                    "total_tokens_today": 0,
                }

        return quota_data

    @staticmethod
    async def get_monthly_expense_summary(session=None) -> Dict[str, Any]:
        """
        Menghitung akumulasi estimasi pengeluaran per provider sejak awal bulan berjalan.
        """
        now = datetime.now(timezone.utc)
        first_day_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        async def _query(s):
            stmt = (
                select(
                    TokenUsageLog.provider,
                    func.count(TokenUsageLog.id).label("total_calls"),
                    func.coalesce(func.sum(TokenUsageLog.total_tokens), 0).label("total_tokens"),
                    func.coalesce(func.sum(TokenUsageLog.cached_tokens), 0).label("cached_tokens"),
                    func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0).label("total_cost"),
                )
                .where(TokenUsageLog.timestamp >= first_day_of_month)
                .group_by(TokenUsageLog.provider)
            )
            return (await s.execute(stmt)).all()

        if session:
            rows = await _query(session)
        else:
            async with get_session() as s:
                rows = await _query(s)

        expenses = {}
        total_month_usd = 0.0
        total_month_calls = 0

        for r in rows:
            prov = str(r.provider).lower()
            cost = float(r.total_cost or 0.0)
            total_month_usd += cost
            total_month_calls += r.total_calls
            expenses[prov] = {
                "calls": r.total_calls,
                "tokens": r.total_tokens,
                "cached_tokens": r.cached_tokens,
                "cost_usd": round(cost, 4),
            }

        return {
            "month_str": now.strftime("%B %Y"),
            "total_month_usd": round(total_month_usd, 4),
            "total_month_calls": total_month_calls,
            "by_provider": expenses,
        }

    @classmethod
    async def get_full_credit_report(cls) -> Dict[str, Any]:
        """
        Mengumpulkan seluruh metrik saldo live, sisa kuota, dan pengeluaran bulan berjalan.
        """
        or_task = cls.fetch_openrouter_credits()
        ds_task = cls.fetch_deepseek_balance()
        quota_task = cls.get_daily_quota_summary()
        expense_task = cls.get_monthly_expense_summary()

        or_res, ds_res, quota_res, expense_res = await asyncio.gather(
            or_task, ds_task, quota_task, expense_task, return_exceptions=True
        )

        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "openrouter": or_res if not isinstance(or_res, Exception) else {"status": "error", "message": str(or_res)},
            "deepseek": ds_res if not isinstance(ds_res, Exception) else {"status": "error", "message": str(ds_res)},
            "quotas": quota_res if not isinstance(quota_res, Exception) else {},
            "expenses": expense_res if not isinstance(expense_res, Exception) else {},
        }
