"""Full statement and branch coverage tests for infrastructure.credentials."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from monika.infrastructure.credentials import (
    CredentialPool,
    FailoverReason,
    KeyHealth,
    LLMCredentialPool,
    get_credential_pool,
)
from monika.infrastructure.credentials.credential_pool import CredentialStatus
from monika.infrastructure.credentials.taxonomy import ErrorClassifier, RecoveryAction
from monika.infrastructure.credentials.taxonomy import classifier as tax_classifier
from monika.infrastructure.credentials.taxonomy import models as tax_models
from monika.infrastructure.credentials.taxonomy import reasons as tax_reasons


def test_key_health_status_headers_and_failures() -> None:
    kh = KeyHealth(key="sk-test-1234567890", provider="openai")
    assert kh.status == CredentialStatus.STATUS_OK

    # Model cooldown & expiration cleanup
    kh.model_cooldowns["gpt-4o"] = time.time() + 30.0
    assert kh.is_model_available("gpt-4o") is False
    kh.model_cooldowns["gpt-4o"] = time.time() - 1.0
    assert kh.is_model_available("gpt-4o") is True
    assert "gpt-4o" not in kh.model_cooldowns

    # Rate limited & STATUS_EXHAUSTED
    kh.mark_rate_limited(cooldown_seconds=15.0)
    assert kh.status == CredentialStatus.STATUS_EXHAUSTED
    assert kh.is_model_available("gpt-4o") is False
    kh.cooldown_until = 0.0

    # update_from_headers: empty/non-dict, invalid values, epoch reset, proactive cooldown
    kh.update_from_headers({})
    kh.update_from_headers(
        {
            "x-ratelimit-remaining-requests": "not-int",
            "x-ratelimit-remaining-tokens": "bad-int",
            "retry-after": "not-float",
        }
    )
    kh.update_from_headers(
        {
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": str(time.time() + 30.0),
        }
    )
    assert kh.is_in_cooldown is True
    kh.cooldown_until = 0.0

    kh.update_from_headers(
        {
            "x-ratelimit-remaining-tokens": "50",
            "retry-after": "12",
        }
    )
    assert kh.is_in_cooldown is True
    kh.cooldown_until = 0.0

    # 5 consecutive transient errors trigger 120s safety cooldown
    for _ in range(5):
        kh.mark_failure(reason=FailoverReason.TIMEOUT)
    assert kh.is_in_cooldown is True
    assert kh.is_active is True

    # Permanent failure disables key -> STATUS_DEAD
    kh.mark_failure(reason="invalid_api_key detected")
    assert kh.status == CredentialStatus.STATUS_DEAD


@pytest.mark.asyncio
async def test_credential_pool_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    CredentialPool.reset()
    for env_key in (
        "GEMINI_API_KEYS",
        "GEMINI_PAID_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEYS",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEYS",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEYS",
        "DEEPSEEK_API_KEY",
        "GROQ_API_KEYS",
        "GROQ_API_KEY",
        "ZAI_API_KEYS",
        "ZAI_API_KEY",
        "GLM_API_KEY",
        "OPENCODE_API_KEYS",
        "OPENCODE_API_KEY",
        "OPENROUTER_PAID_API_KEY",
        "OPENROUTER_API_KEYS",
        "OPENROUTER_API_KEY",
        "TYPESAFE_API_KEYS",
        "TYPESAFE_API_KEY",
        "NINEROUTER_API_KEY",
        "NINEROUTER_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "CODEX_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # _initialize_from_env reading from vault and env fallback
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key-1, sk-env-key-2")

    def _fake_vault_get(name: str) -> str | None:
        if name == "GEMINI_API_KEY":
            return "sk-vault-gem-1"
        return None

    with (
        patch("monika.core.security.credential_vault.vault.get_secret", side_effect=_fake_vault_get),
        patch("monika.core.security.credential_vault.vault.register_secret", side_effect=RuntimeError("vault down")),
    ):
        pool = get_credential_pool()
        assert pool.has_provider_keys("gemini") is True
        assert pool.total_keys("openai") == 2
        assert pool.total_keys() >= 3

    # add_key edge cases: blank and duplicate
    before = pool.total_keys("openai")
    pool.add_key("openai", "   ")
    pool.add_key("openai", "sk-env-key-1")
    assert pool.total_keys("openai") == before

    # is_model_available with provider and without provider + keyless cooldowns
    assert pool.is_model_available("m1", provider="nonexistent") is False
    pool.mark_model_rate_limited("openai", "gpt-4o", retry_after=20.0)
    assert pool.is_model_available("gpt-4o", provider="openai") is False
    assert pool.is_model_available("gpt-4o") is False

    # Expire keyless cooldown and verify cleanup + active non-matching model cooldown + multi-provider loop
    pool._keyless_model_cooldowns[("openai", "gpt-4o")] = time.time() - 5.0
    for kh in pool._pools["openai"]:
        kh.model_cooldowns.clear()
    assert pool.is_model_available("gpt-4o", provider="openai") is True
    pool._keyless_model_cooldowns[("openai", "gpt-old")] = time.time() - 5.0
    pool._keyless_model_cooldowns[("openai", "other-active")] = time.time() + 60.0
    # Make openai keys unavailable for untagged lookup so loop advances to gemini, and also miss all providers
    for kh in pool._pools["openai"]:
        kh.model_cooldowns["target-model"] = time.time() + 60.0
        kh.model_cooldowns["blocked-all"] = time.time() + 60.0
    for kh in pool._pools["gemini"]:
        kh.model_cooldowns["blocked-all"] = time.time() + 60.0
    assert pool.is_model_available("target-model") is True
    assert pool.is_model_available("blocked-all") is False
    # Fresh key get_key (not in _recently_exhausted)
    assert pool.get_key("gemini") == "sk-vault-gem-1"
    # When all pools are cleared, untagged lookup returns False
    empty_pool = CredentialPool(auto_init_env=False)
    assert empty_pool.is_model_available("any-model") is False
    assert empty_pool.all_exhausted("ghost") is True
    assert empty_pool.mark_model_rate_limited("ghost", "m", cooldown_seconds=12.0) == 12.0

    # Rotation strategies: fill_first, round_robin, random, least_used, plus recently_exhausted fallback
    for strategy in ("fill_first", "round_robin", "random", "least_used"):
        p = CredentialPool(auto_init_env=False, rotation_strategy=strategy)
        p.add_key("openai", "k1")
        p.add_key("openai", "k2")
        p._recently_exhausted["k1"] = time.time() + 10.0
        p._recently_exhausted["k2"] = time.time() + 10.0
        # All eligible keys are in _recently_exhausted -> falls back to eligible without filter
        got = await p.get_active_key("openai")
        assert got in ("k1", "k2")

    # Unknown provider get_key -> None; all dead keys -> None (no cooldown warning)
    p_dead = CredentialPool(auto_init_env=False)
    assert p_dead.get_key("unknown") is None
    p_dead.add_key("openai", "k_dead")
    p_dead.report_failure("openai", "k_dead", is_permanent=True)
    assert p_dead.get_key("openai") is None

    # report_success / report_rate_limit / record_response_headers on missing key
    p_dead.report_success("openai", "not-found")
    assert p_dead.report_rate_limit("openai", "not-found", cooldown_seconds=25.0) == 25.0
    p_dead.record_response_headers("openai", "k_dead", {"x-ratelimit-remaining": "5"})
    p_dead.record_response_headers("openai", "not-found", {"x-ratelimit-remaining": "5"})

    # validate_entitlement edge cases
    p_ent = CredentialPool(auto_init_env=False)
    p_ent.add_key("openai", "k_valid")
    p_ent.add_key("openai", "k_err10")
    p_ent.add_key("openai", "k_old")
    p_ent.add_key("openai", "k_dead")
    p_ent.report_failure("openai", "k_dead", is_permanent=True)
    for kh in p_ent._pools["openai"]:
        if kh.key == "k_err10":
            kh.consecutive_errors = 10
        if kh.key == "k_old":
            kh.created_at = time.time() - (400 * 86400.0)
    assert p_ent.validate_entitlement("") is False
    assert p_ent.validate_entitlement("k_unknown") is False
    assert p_ent.validate_entitlement("k_dead") is False
    assert p_ent.validate_entitlement("k_err10") is False
    assert p_ent.validate_entitlement("k_old", max_age_days=30) is False
    assert p_ent.validate_entitlement("k_valid") is True

    # report_failure MODEL_ENTITLEMENT / MODEL_NOT_FOUND & transient non-matching key
    p_ent.report_failure("openai", "k_valid", reason=FailoverReason.MODEL_NOT_FOUND, model="m-missing")
    p_ent.report_failure("openai", "", reason=FailoverReason.MODEL_ENTITLEMENT, model="m-ent")
    p_ent.report_failure("openai", "k_valid", reason=FailoverReason.TIMEOUT)
    p_ent.report_failure("openai", "k_nonexistent", reason=FailoverReason.TIMEOUT)

    # get_pool_status with provider=None
    status_all = p_ent.get_pool_status()
    assert "openai" in status_all
    assert p_ent.all_exhausted("openai") is False
    CredentialPool.reset()


@pytest.mark.asyncio
async def test_llm_credential_pool_and_taxonomy_reexports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_KEYS_A", "ka, kb, ka, your_gemini_api_key_here")
    monkeypatch.setenv("TEST_KEYS_B", "")
    pool = LLMCredentialPool.from_env("openai", ["TEST_KEYS_A", "TEST_KEYS_B"])
    assert pool.total_keys() == 2

    empty = LLMCredentialPool("openai", keys=[])
    assert await empty.get_active_key() is None

    k1 = await pool.get_active_key()
    assert k1 == "ka"
    await pool.report_rate_limited("ka", cooldown_seconds=30.0)
    await pool.report_rate_limited("nonexistent", cooldown_seconds=30.0)
    k2 = await pool.get_active_key()
    assert k2 == "kb"
    await pool.report_rate_limited("kb", cooldown_seconds=30.0)
    assert await pool.get_active_key() is None

    await pool.report_success("ka")
    await pool.report_success("nonexistent")

    # Verify taxonomy facade exports work cleanly
    assert tax_classifier.ErrorClassifier is ErrorClassifier
    assert tax_models.RecoveryAction is RecoveryAction
    assert tax_reasons.FailoverReason is FailoverReason
    assert ErrorClassifier.classify(Exception("429 rate limit exceeded")).recovery == RecoveryAction.ROTATE_CREDENTIAL
