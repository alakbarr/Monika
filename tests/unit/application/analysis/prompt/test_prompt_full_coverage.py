"""Honest full-coverage tests for application/analysis/prompt modules."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.application.analysis.prompt import (
    PromptAssembler,
    PromptCompiler,
    PromptSSoTParameters,
    RiskContract,
    build_risk_contract,
    compile_four_block_prompt,
    quarantine_volatile_context,
    render_ssot_parameter_block,
    resolve_prompt_ssot_params,
)
from monika.application.analysis.prompt.prompt_agentic_builders import (
    build_stage1_agentic_prompt,
    build_stage2_agentic_prompt,
)
from monika.application.analysis.prompt.prompt_compiler_templates import (
    _build_compact_execution_scaffold,
    _build_self_check,
    _normalize_domain_profile,
    _safe_positive_float,
    _safe_positive_int,
)
from monika.application.analysis.prompt.prompt_section_registry import (
    PromptSectionRegistry,
    get_prompt_section_registry,
)
from monika.application.analysis.prompt.prompt_sections import (
    _resolve_stage_skill_config,
    _split_memory,
)
from monika.domain.ports.runtime_ports import PromptCapacityTier


def test_risk_contract_and_prompt_sections_and_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    # RiskContract render & non-dict multipliers fallback
    rc = build_risk_contract(
        "EURUSD",
        settings={"trading": {"risk": {"min_sl_atr_multiplier_by_symbol": "invalid"}}},
    )
    assert rc.min_sl_atr_multiplier == 1.0 and "CANONICAL RISK CONTRACT (EURUSD)" in rc.render_prompt_contract()

    # _resolve_stage_skill_config COMPACT + caveman_mode + _split_memory volatile prefixes
    eff_skills, prog, max_tok = _resolve_stage_skill_config(
        settings={},
        task_role="general",
        full_skills=["smc_ict_playbook", "caveman_mode"],
        compact_core_skills=["smc_ict_playbook"],
        model_name="meta/llama:free",
        provider_name="openrouter",
    )
    assert prog is True and max_tok == 4500 and "caveman_mode" in eff_skills

    stable, volatile = _split_memory("Keep line\nHEAT: 2.5\nPORTFOLIO_HEAT: 3%\n")
    assert "Keep line" in stable and "HEAT: 2.5" in volatile

    # PromptSectionRegistry full lifecycle
    PromptSectionRegistry.reset()
    reg = get_prompt_section_registry()
    assert reg.register("", "x") is False
    assert reg.register("sec_bad_pos", "static text here", position="invalid_pos") is True
    assert reg.register("sec_long", "X" * 20, position="before_instructions", max_chars=5) is True
    assert reg.register("sec_blank", lambda: "   ", position="after_memory") is True
    assert (
        reg.register("sec_boom", lambda: (_ for _ in ()).throw(RuntimeError("err")), position="system_append") is True
    )
    assert reg.register("sec_append", "tail note", position="system_append") is True

    assert "static text here" in "\n".join(reg.get_sections("after_memory"))
    assert "truncated" in reg.render_prefix()
    full_1 = reg.format_full_prompt("BASE_PROMPT")
    assert "BASE_PROMPT" in full_1 and "tail note" in full_1
    assert reg.unregister("sec_append") is True

    PromptSectionRegistry.reset()
    assert reg.format_full_prompt("") == ""

    # Static & dynamic registry error/blank handling
    reg.register_static_section("s1", 10, lambda: "   ")
    reg.register_static_section("s2", 20, lambda: (_ for _ in ()).throw(RuntimeError("s_err")))
    assert reg.assemble_static_prompt() == ""
    assert reg.unregister_static_section("s1") is True

    reg.register_dynamic_context("d1", 10, lambda: "   ")
    reg.register_dynamic_context("d2", 20, lambda: (_ for _ in ()).throw(RuntimeError("d_err")))
    wrapped, h1 = reg.assemble_dynamic_context_delta()
    assert wrapped is not None
    assert reg.unregister_dynamic_context("d1") is True
    PromptSectionRegistry.reset()

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.prompt.prompt_section_registry.get_container_singleton", lambda *a, **k: None
        )
        PromptSectionRegistry.reset()


def test_prompt_assembler_stage2_mixin_and_agentic_builders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assembler = PromptAssembler({"trading": {"caveman_mode": True}})

    # inject_anchor=False + explicit model_name triggering get_model_discipline exception
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.domain.ports.runtime_ports.get_model_discipline",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disc down")),
        )
        t1, t2, t3 = assembler.assemble_stage1_tiers(core_memory="", model_name="custom-x", inject_anchor=False)
        assert "TOOL_STUBS" in t2 or "AVAILABLE TOOL" in t2
        t1_s2, t2_s2, t3_s2 = assembler.assemble_stage2_tiers(
            symbol="BTCUSD",
            is_crypto=True,
            include_target_in_system=True,
            core_memory="HEAT: 1.5\n",
            model_name="custom-x",
            inject_anchor=False,
        )
        assert "CURRENT ANALYSIS TARGET" in t3_s2

    # assemble_stage2_tiers with is_commodity=True / is_crypto=True on EURUSD and inject_anchor=True
    t1_c, t2_c, t3_c = assembler.assemble_stage2_tiers(
        symbol="EURUSD",
        is_commodity=True,
        include_target_in_system=True,
        inject_anchor=True,
    )
    assert "EURUSD" in t3_c
    assert assembler.assemble_stage2_tiers(
        symbol="EURUSD", is_crypto=True, include_target_in_system=True, inject_anchor=True
    )[2]

    plain_assembler = PromptAssembler({})
    assert plain_assembler.assemble_stage1_tiers(model_name="claude-sonnet-4", inject_anchor=False)[1]
    assert plain_assembler.assemble_stage2_tiers(symbol="EURUSD", inject_anchor=False)[0]
    assert plain_assembler.assemble_stage2_system_tuple(symbol="EURUSD")[0]

    # Tiered & tuple builders & 3zone & agentic & compile_four_block wrappers
    tiered1 = assembler.assemble_stage1_tiered()
    tiered2 = assembler.assemble_stage2_tiered(symbol="EURUSD")
    assert tiered1.tier1_stable and tiered2.tier1_stable

    assert "EURUSD" in PromptAssembler.build_target_user_message("EURUSD")
    s1_sys, s1_dyn = assembler.assemble_stage1_system_tuple(core_memory="HEAT: 2.0", behavioral_alert="")
    assert "VOLATILE PORTFOLIO" in s1_dyn

    s1_full_sys, s1_full_usr = assembler.assemble_stage1(
        data_bundle="D1 bundle",
        portfolio_state={"equity": 10000},
        core_memory="Stable fact\nHEAT: 2.0",
        sticky_bias_context="",
    )
    assert "PORTFOLIO STATE" in s1_full_usr

    s2_tup_sys, s2_tup_dyn = assembler.assemble_stage2_system_tuple(
        symbol="EURUSD",
        core_memory="Stable mem\nHEAT: 1.5",
    )
    assert "VOLATILE PORTFOLIO STATE" in s2_tup_dyn

    _, s2_vol_usr = assembler.assemble_stage2(symbol="EURUSD", data_bundle="d", volatile_tail="tick=1.10")
    assert "VOLATILE TAIL" in s2_vol_usr

    from monika.application.analysis.prompt.prompt_sections import get_canonical_constitution

    assert (
        PromptAssembler.assemble_3zone_prompt("Anchor", "Context", "Ticks", domain_profile=None)["zone_a_anchor"]
        == "Anchor"
    )
    const_txt = get_canonical_constitution("trading")
    assert (
        const_txt
        in PromptAssembler.assemble_3zone_prompt(const_txt + "\nAnchor", "Context", "Ticks", domain_profile="trading")[
            "zone_a_anchor"
        ]
    )

    z3 = PromptAssembler.assemble_3zone_prompt(
        "Anchor", "Context", "Ticks", domain_profile="trading", workspace_reminder="ws"
    )
    assert "ws" in z3["zone_c_volatile_tail"]

    compiled = assembler.compile_four_block(task_prompt="run check")
    assert compiled.system_prompt

    # Agentic builders with caveman_mode=False AND non-empty identity AND failing LayeredMemoryManager
    assert build_stage1_agentic_prompt(settings={})[0]
    assert build_stage2_agentic_prompt(settings={})[0]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.memory.layered_memory.LayeredMemoryManager.get_identity",
            lambda self: "  Institutional Desk  ",
        )
        assert build_stage1_agentic_prompt(settings={})[0]
        assert build_stage2_agentic_prompt(settings={})[0]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.memory.layered_memory.LayeredMemoryManager.get_identity", lambda self: ""
        )
        assert build_stage1_agentic_prompt(settings={})[0]
        assert build_stage2_agentic_prompt(settings={})[0]

    # Empty identity coverage path + agentic builders with failing LayeredMemoryManager
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.memory.layered_memory.LayeredMemoryManager.get_identity",
            lambda self: (_ for _ in ()).throw(RuntimeError("mem err")),
        )
        s1a_sys, s1a_usr = assembler.assemble_stage1_agentic(
            core_memory="fact",
            behavioral_alert="alert!",
            model_name="llama:free",
            provider_name="openrouter",
        )
        s2a_sys, s2a_usr = assembler.assemble_stage2_agentic(
            symbol="EURUSD",
            has_prefetched_bundle=True,
            model_name="llama:free",
            provider_name="openrouter",
        )
        assert "BEHAVIORAL ALERT" in s1a_usr and "EURUSD" in s2a_usr

    # Empty identity on assemble_stage1_tiers & assemble_stage2_tiers & system_tuple
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.memory.layered_memory.LayeredMemoryManager.get_identity", lambda self: ""
        )
        assert assembler.assemble_stage1_tiers(inject_anchor=False)[0]
        assert assembler.assemble_stage2_tiers(symbol="EURUSD", inject_anchor=False)[0]
        assert assembler.assemble_stage2_system_tuple(symbol="EURUSD")[0]


def test_prompt_compiler_and_templates_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # _safe_positive helpers, _normalize_domain_profile, _build_self_check
    assert _safe_positive_float("1.5", 2.5) == 1.5
    assert _safe_positive_float("bad", 2.5) == 2.5 and _safe_positive_float(-1, 2.5) == 2.5
    assert _safe_positive_int("3", 7) == 3
    assert _safe_positive_int("bad", 7) == 7 and _safe_positive_int(0, 7) == 7
    assert _normalize_domain_profile("devops") == "devops"
    assert _normalize_domain_profile("coding") == "coding"
    assert _normalize_domain_profile("research") == "research"
    assert _normalize_domain_profile("cua") == "os_cua"
    assert _normalize_domain_profile("chat") == "general"

    params = PromptSSoTParameters()
    for prof in ("trading", "coding", "devops", "os_cua", "general", "research"):
        assert _build_self_check(prof, params)

    # All _build_compact_execution_scaffold branches
    for role in ("stage1", "bull_debate", "risk_verifier", "reflection_eval", "specialist_macro", "primary"):
        assert "COMPACT EXECUTION SCAFFOLD" in _build_compact_execution_scaffold(
            "trading", task_role=role, params=params
        )
    for prof in ("coding", "devops", "os_cua", "general", "research"):
        assert "COMPACT EXECUTION SCAFFOLD" in _build_compact_execution_scaffold(prof, params=params)

    # quarantine_volatile_context (including direct _VOLATILE_CONTEXT_LINE_RE line like FLOATING_PNL in stable core)
    st, vol = quarantine_volatile_context(
        dynamic_context="dyn",
        core_memory="stable\nHEAT: 2%\nFLOATING_PNL: +50\nUTC_NOW: 12:00\nUPDATED_AT: now",
        extra_volatile=["", "ex1"],
    )
    assert st == "stable" and "FLOATING_PNL: +50" in vol and "UPDATED_AT: now" in vol and "ex1" in vol

    # PromptCompiler OOP facade & _safe_client_model_provider & ensure_verification_self_check & compile_role_system_prompt
    pc = PromptCompiler({"trading": {}})
    assert pc.resolve_params("EURUSD").symbol == "EURUSD"
    assert pc.compile(
        domain_profile="coding",
        role_directive="Solve task",
        negative_constraints=["no stubs", ""],
        output_contract="JSON only",
        model_name="gpt-4",
    ).system_prompt

    assert PromptCompiler._safe_client_model_provider(None) == ("", "")
    client_prov_fn = SimpleNamespace(model="m1", _get_provider_name=lambda: "custom_p")
    assert PromptCompiler._safe_client_model_provider(client_prov_fn) == ("m1", "custom_p")
    client_prov_err = SimpleNamespace(model="m2", _get_provider_name=lambda: (_ for _ in ()).throw(RuntimeError("e")))
    assert PromptCompiler._safe_client_model_provider(client_prov_err) == ("m2", "")
    client_prov_nonstr = SimpleNamespace(model="m3", _get_provider_name=lambda: 123)
    assert PromptCompiler._safe_client_model_provider(client_prov_nonstr) == ("m3", "")

    assert (
        PromptCompiler.ensure_verification_self_check("<epistemic_verification_and_stopping_rubric> ok")
        == "<epistemic_verification_and_stopping_rubric> ok"
    )
    assert PromptCompiler.ensure_verification_self_check("base", task_role="summarizer") == "base"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.prompt.prompt_compiler.get_adaptive_thinking_allocator",
            lambda: SimpleNamespace(ZERO_THINKING_ROLES=set()),
        )
        assert PromptCompiler.ensure_verification_self_check("base", task_role="summarizer") == "base"
    assert "rubric" in PromptCompiler.ensure_verification_self_check(
        "base", task_role="stage2_per_asset_primary", domain_profile=""
    )
    assert PromptCompiler.ensure_verification_self_check("base", task_role="unknown_role", domain_profile="") == "base"
    assert "rubric" in PromptCompiler.ensure_verification_self_check("", domain_profile="research")

    # compile_role_system_prompt: COMPACT/:free, fallback_padded_prompt, force_anchor_for_capable (trading & non-trading & already anchored), default four_block
    free_res = PromptCompiler.compile_role_system_prompt(
        "hello", task_role="general", client=SimpleNamespace(model_name="llama:free", provider_name="groq")
    )
    assert "hello" in free_res
    assert (
        PromptCompiler.compile_role_system_prompt("base", task_role="general", fallback_padded_prompt="PADDED")
        == "PADDED"
    )
    assert PromptCompiler.compile_role_system_prompt(
        "hello", task_role="deep_research", domain_profile="research", force_anchor_for_capable=True
    )
    anchored = PromptCompiler.compile_role_system_prompt(
        "hello", task_role="stage2_per_asset_primary", domain_profile="trading", force_anchor_for_capable=True
    )
    assert (
        PromptCompiler.compile_role_system_prompt(
            anchored, task_role="stage2_per_asset_primary", domain_profile="trading", force_anchor_for_capable=True
        )
        == anchored
    )

    # Workspace instructions & skills failure paths + STANDARD workspace byte budget + compact workspace
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.skills.instruction_loader.load_workspace_instructions",
            lambda cwd=None: (_ for _ in ()).throw(RuntimeError("load fail")),
        )
        mp.setattr(
            "monika.application.skills.unified_runtime.get_skills_runtime",
            lambda: (_ for _ in ()).throw(RuntimeError("skills fail")),
        )
        c_err = compile_four_block_prompt(
            task_prompt="run", include_workspace_instructions=True, include_skills_index=True
        )
        assert not c_err.included_workspace_instructions and not c_err.skills_index_included

    # Valid workspace instruction loaded in COMPACT and STANDARD tiers + FourBlockCompiledPrompt.apply_to_messages edge cases
    c_ws = compile_four_block_prompt(
        domain_profile="coding",
        role_directive="",
        dynamic_context="V1",
        core_memory="S1",
        extra_static_sections=["", "EXT"],
        capacity_tier=PromptCapacityTier.COMPACT,
        workspace_cwd=tmp_path,
        include_workspace_instructions=True,
        include_skills_index=True,
    )
    assert c_ws.apply_to_messages(messages=[], task_text="")[0]["role"] == "user"
    assert (
        c_ws.apply_to_messages(messages=[{"role": "assistant", "content": "hi"}], task_text="next")[-1]["role"]
        == "user"
    )
    assert (
        c_ws.apply_to_messages(messages=[{"role": "assistant", "content": "only_asst"}], task_text="")[-1]["role"]
        == "user"
    )
    assert (
        c_ws.apply_to_messages(
            messages=[{"role": "user", "content": [{"type": "text", "text": "hello"}]}], task_text=""
        )[-1]["role"]
        == "user"
    )
    assert (
        c_ws.apply_to_messages(
            messages=[{"role": "user", "content": [{"type": "image_url", "url": "x"}]}], task_text=""
        )[-1]["role"]
        == "user"
    )

    # Non-empty dynamic_context & empty negative_constraints & anchored role_directive & workspace instructions across tiers
    from monika.domain.ports.runtime_ports import get_cache_breakpoint_manager

    c_b3_only = compile_four_block_prompt(
        role_directive=get_cache_breakpoint_manager().CANONICAL_TIER0_ANCHOR,
        inject_cache_anchor=True,
        negative_constraints=["   "],
        dynamic_context="VOL_ONLY",
        include_workspace_instructions=False,
        include_skills_index=False,
    )
    assert c_b3_only.system_prompt
    b3_applied = c_b3_only.apply_to_messages(messages=[], task_text="", include_block3=True, include_block4=False)
    assert "VOL_ONLY" in b3_applied[0]["content"]
    assert c_b3_only.apply_to_messages(
        messages=[
            {"role": "assistant", "content": "a"},
            {"role": "user", "content": "existing"},
            {"role": "assistant", "content": "b"},
        ],
        task_text="",
    )
    assert c_b3_only.apply_to_messages(messages=[{"role": "user", "content": 123}], task_text="")[-1]["role"] == "user"

    instr_item = SimpleNamespace(path=tmp_path / "INSTRUCTIONS.md", content="Always verify.")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.skills.instruction_loader.load_workspace_instructions", lambda cwd=None: [instr_item]
        )
        mp.setattr(
            "monika.application.skills.unified_runtime.get_skills_runtime",
            lambda: SimpleNamespace(get_compact_prompt_index=lambda **k: ""),
        )
        for cap_tier in (PromptCapacityTier.COMPACT, PromptCapacityTier.STANDARD, PromptCapacityTier.FULL):
            c_tiers = compile_four_block_prompt(
                domain_profile="coding",
                task_prompt="run",
                capacity_tier=cap_tier,
                workspace_cwd=tmp_path,
                include_workspace_instructions=True,
                include_skills_index=True,
            )
            assert c_tiers.included_workspace_instructions is True and c_tiers.skills_index_included is False

    # Already-anchored raw_block1 branch (147) & empty rendered workspace instructions branch (171->177)
    anchor_str = get_cache_breakpoint_manager().CANONICAL_TIER0_ANCHOR.strip()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.prompt.prompt_compiler.get_canonical_constitution", lambda *a, **k: anchor_str
        )
        mp.setattr(
            "monika.application.skills.instruction_loader.load_workspace_instructions", lambda cwd=None: [instr_item]
        )
        mp.setattr(
            "monika.application.analysis.prompt.prompt_compiler.get_instruction_budgeter_cls",
            lambda: SimpleNamespace(render_budgeted_instructions=lambda *a, **k: "   "),
        )
        c_anch = compile_four_block_prompt(
            domain_profile="trading",
            task_prompt="run",
            inject_cache_anchor=True,
            include_workspace_instructions=True,
            include_skills_index=False,
        )
        assert c_anch.system_prompt.startswith(anchor_str[:60]) and not c_anch.included_workspace_instructions
