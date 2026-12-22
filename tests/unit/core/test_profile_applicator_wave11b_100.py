"""Wave 11B tests closing edge coverage gaps in core/config/profile_applicator.py."""

from __future__ import annotations

from types import SimpleNamespace

from monika.core.config import profile_applicator as pa_mod


def test_profile_applicator_alias_and_auth_none_branches() -> None:
    spec_9r = SimpleNamespace(
        id="m-9r",
        provider="9router",
        provider_wire_models={},
        status="active",
        capabilities=SimpleNamespace(
            model_class="chat", supports_tool_calling=True, context_window=8192, max_output_tokens=1024
        ),
        reasoning=SimpleNamespace(supported=False),
    )
    assert pa_mod._model_matches_provider(spec_9r, "ninerouter", None) is True

    # _select_provider_pair: alias fallback (252-255), empty skip (257), distinct fallback loop (265->263)
    pspec_alias = SimpleNamespace(
        prefixes=(),
        model_aliases={"b-alias": "wire-b", "a-alias": "wire-a"},
        enabled=True,
        auth_mode="none",
        base_url="http://localhost:9999",
        base_url_env="",
        api_key_env="",
        fallback_api_key_envs=(),
    )
    snap_alias = SimpleNamespace(
        document=SimpleNamespace(models={}),
        provider_index={"custom_a": pspec_alias, "empty_p": SimpleNamespace(prefixes=(), model_aliases={})},
    )
    p1, p2 = pa_mod._select_provider_pair(snap_alias, ["empty_p", "custom_a"], "fast")
    assert "a-alias" in p1 and "b-alias" in p2

    # Duplicate id before distinct id exercises 265->263
    m1 = SimpleNamespace(
        id="m-same",
        provider="provx",
        provider_wire_models={},
        status="active",
        capabilities=SimpleNamespace(
            model_class="chat", supports_tool_calling=True, context_window=16000, max_output_tokens=2048
        ),
        reasoning=SimpleNamespace(supported=False),
    )
    m2 = SimpleNamespace(
        id="m-other",
        provider="provx",
        provider_wire_models={},
        status="active",
        capabilities=SimpleNamespace(
            model_class="chat", supports_tool_calling=True, context_window=8000, max_output_tokens=4096
        ),
        reasoning=SimpleNamespace(supported=False),
    )
    snap_dup = SimpleNamespace(
        document=SimpleNamespace(models={"1": m1, "2": m1, "3": m2}),
        provider_index={"provx": SimpleNamespace(prefixes=(), model_aliases={})},
    )
    pr, fb = pa_mod._select_provider_pair(snap_dup, ["provx"], "fast")
    assert pr != fb

    # detect_available_providers with auth_mode == "none" and base_url (346)
    orig_store = pa_mod.ModelCatalogStore.get_instance
    pa_mod.ModelCatalogStore.get_instance = staticmethod(
        lambda: SimpleNamespace(
            get_snapshot=lambda: SimpleNamespace(
                provider_index={"localx": pspec_alias}, document=SimpleNamespace(providers={"localx": pspec_alias})
            )
        )
    )
    try:
        det = pa_mod.ProfileApplicator.detect_available_providers(env_dict={})
        assert det.get("localx") is True
    finally:
        pa_mod.ModelCatalogStore.get_instance = orig_store
