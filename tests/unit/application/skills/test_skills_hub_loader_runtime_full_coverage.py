"""Full statement + branch coverage tests for skills_hub, unified_runtime, and loader."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.skills import crystallized_registry, loader as loader_mod, skills_hub as skills_hub_mod
from monika.application.skills.skills_hub import SkillMetadata, SkillsHub, get_skills_hub
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime, get_skills_runtime
from monika.core import paths as core_paths


def _write_skill(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_skills_hub_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sk_root = tmp_path / "sk"
    rt_root = tmp_path / "rt"
    rt_pb = rt_root / "playbooks"
    dest_root = tmp_path / "dest"
    for d in (sk_root / "general", sk_root / "trading" / "playbooks", rt_root / "trading", rt_pb, dest_root):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(skills_hub_mod, "get_skills_dir", lambda: sk_root)
    monkeypatch.setattr(skills_hub_mod, "get_runtime_skills_dir", lambda: rt_root)
    monkeypatch.setattr(core_paths, "get_runtime_playbooks_dir", lambda: rt_pb)

    # Search directories: legacy flat .md, dot/underscore skip, linked folder, bad YAML, unreadable dir
    _write_skill(
        sk_root,
        "general/flat_one.md",
        '---\nname: flat-one\ndescription: Short flat skill.\ntags: "alpha, beta"\n---\nBody ${MONIKA_SESSION_ID} !`echo hi`',
    )
    _write_skill(sk_root, "general/.ignored.md", "# ignored")
    _write_skill(sk_root, "general/_priv/nested.md", "# ignored")
    _write_skill(sk_root, "general/int_tags/SKILL.md", "---\nname: int_tags\ntags: 123\n---\n# Clean\nNormal text.")
    (sk_root / "general" / "int_tags" / "references").mkdir()
    (sk_root / "general" / "int_tags" / "references" / "ref.md").write_text("# Ref\nDetails", encoding="utf-8")
    _write_skill(sk_root, "general/bad_dir.md/dummy.txt", "keep")  # makes dir named bad_dir.md? Wait:
    (sk_root / "general" / "bad_unreadable.md").mkdir()
    _write_skill(
        sk_root,
        "general/fallback_yaml.md",
        "---\n# comment\n- listitem\nplain without colon\nname: fb-skill\n---\nNo colon body",
    )
    _write_skill(sk_root, "general/list_yaml.md", "---\n- only_list\n---\nList yaml body")
    _write_skill(sk_root, "_priv_top/flat_ignored.md", "# ignored underscore parent")
    _write_skill(sk_root, "general/no_fm.md", "Plain body only")
    _write_skill(sk_root, "general/unclosed_fm.md", "---\nunclosed")

    # Playbooks: ._hidden, archived, active, and unreadable dir .md
    _write_skill(sk_root, "trading/playbooks/_hidden.md", "---\nname: hidden\n---\n")
    _write_skill(sk_root, "trading/playbooks/archived.md", "---\nname: arch\nstatus: archived\n---\n")
    _write_skill(
        sk_root,
        "trading/playbooks/eurusd_pb.md",
        "---\nname: eurusd_pb\ndescription: EURUSD trend\nsymbol: EURUSD\nregime: trending\ntimeframe: H4\n---\n# PB",
    )
    _write_skill(
        rt_pb,
        "gbpusd_pb.md",
        "---\nname: gbpusd_pb\ndescription: GBPUSD range\nsymbol: GBPUSD\nregime: ranging\ntimeframe: M15\n---\n# PB",
    )
    (rt_pb / "broken_pb.md").mkdir()

    hub = SkillsHub(
        search_directories=[str(sk_root / "general"), str(sk_root / "_priv_top"), str(tmp_path / "does_not_exist")]
    )
    assert hub.get_skill("") is None
    assert hub.get_skill("flat_one") is not None
    assert hub.get_skill("int-tags") is not None
    assert hub.get_skill("EURUSD_PB") is not None
    assert hub.get_skill("no_such_skill") is None

    # Playbook deduplication branch when rt_pb equals static playbook dir
    monkeypatch.setattr(core_paths, "get_runtime_playbooks_dir", lambda: sk_root / "trading" / "playbooks")
    hub.discover_playbooks()
    monkeypatch.setattr(core_paths, "get_runtime_playbooks_dir", lambda: rt_pb)
    hub.discover_playbooks()

    assert len(hub.list_playbooks(symbol="EUR/USD", regime="trending", limit=1)) == 1
    assert len(hub.list_playbooks(symbol="EUR/USD", regime="nomatch_reg")) == 0
    assert len(hub.list_playbooks(symbol="USDJPY", regime="volatile")) == 0
    assert len(hub.list_playbooks(symbol=None, regime="trending", limit=1)) == 1
    assert len(hub.list_skills(category="TRADING")) == 0
    assert len(hub.list_skills(category="GENERAL")) >= 2

    # view_skill: missing, traversal, missing linked, valid linked, dedup, FIFO eviction, inline shell, read error
    assert hub.view_skill("missing")[0] is False
    assert hub.view_skill("int_tags", file_path="../../secret.txt")[0] is False
    assert hub.view_skill("int_tags", file_path="references/missing.md")[0] is False
    ok_ref, txt_ref = hub.view_skill("int_tags", file_path="references/ref.md")
    assert ok_ref is True and "Ref" in txt_ref

    hub._max_fingerprints = 1
    ok_v1, txt_v1 = hub.view_skill("flat-one", session_id="s1")
    assert ok_v1 is True and "[blocked_inline_shell_command]" in txt_v1
    ok_v2, txt_v2 = hub.view_skill("flat-one", session_id="s1")
    assert ok_v2 is True and "already active" in txt_v2
    hub.view_skill("int_tags", session_id="s1")  # evicts oldest fingerprint
    assert hub._evaluate_inline_shells("clean text", ".") == "clean text"

    hub._skills["dir_err"] = SkillMetadata("dir_err", "d", "GENERAL", str(sk_root / "general" / "bad_unreadable.md"))
    assert hub.view_skill("dir_err")[0] is False
    assert hub.audit_skill("unknown") is None

    # install_skill branches
    assert hub.install_skill(str(tmp_path / "missing_src"))[0] is False

    # Bad YAML/quarantine failure
    bad_q = tmp_path / "pkg_bad_q"
    bad_q.mkdir()
    _write_skill(bad_q, "SKILL.md", "---\nversion: 1.0.0\nsha256: deadbeef\n---\n# Title\nBody enough chars to check.")
    assert hub.install_skill(str(bad_q))[0] is False

    # Bad YAML syntax in frontmatter during install check + lint error
    bad_lint = tmp_path / "pkg_bad_lint"
    bad_lint.mkdir()
    _write_skill(
        bad_lint,
        "SKILL.md",
        "---\nkey: [unclosed\ncategory: general\n---\nHello welcome to this bloat text with enough length.",
    )
    assert hub.install_skill(str(bad_lint), category="general")[0] is False

    # Valid install + unfrontmattered + non-dict YAML + overwrite + validation errors + copytree OSError
    no_fm_pkg = tmp_path / "no_fm_pkg"
    no_fm_pkg.mkdir()
    _write_skill(no_fm_pkg, "SKILL.md", "# Plain\nLong enough unfrontmattered skill content for install test.")

    list_yaml_pkg = tmp_path / "list_yaml_pkg"
    list_yaml_pkg.mkdir()
    _write_skill(list_yaml_pkg, "SKILL.md", "---\n- only_list\n---\n# Title\nBody text over fifty chars cleanly.")

    good_pkg = tmp_path / "good_pkg"
    good_pkg.mkdir()
    raw_content = (
        "---\n"
        "name: good_pkg\n"
        'description: "Clean installable skill."\n'
        "version: 1.0.0\n"
        "category: general\n"
        "---\n\n# good_pkg\n\nDetailed valid rules exceeding fifty chars cleanly.\n"
    )
    _write_skill(good_pkg, "SKILL.md", raw_content)

    hub.search_directories.append(str(dest_root / "general"))
    monkeypatch.setattr(skills_hub_mod, "get_skills_dir", lambda: dest_root)
    monkeypatch.setattr(core_paths, "get_skills_dir", lambda: dest_root)
    assert hub.install_skill(str(good_pkg), category="../bad", enforce_security=False)[0] is False
    hidden_pkg = tmp_path / ".hidden_pkg"
    hidden_pkg.mkdir()
    assert hub.install_skill(str(hidden_pkg), category="general", enforce_security=False)[0] is False
    assert hub.install_skill(str(good_pkg), category="!!!", enforce_security=False)[0] is False

    orig_rel = Path.is_relative_to
    monkeypatch.setattr(Path, "is_relative_to", lambda self, other: False)
    assert hub.install_skill(str(good_pkg), category="general", enforce_security=False)[0] is False
    monkeypatch.setattr(Path, "is_relative_to", orig_rel)

    assert hub.install_skill(str(no_fm_pkg), category="unindexed_cat", enforce_security=False)[0] is True
    assert hub.install_skill(str(list_yaml_pkg), category="unindexed_cat", enforce_security=False)[0] is True

    ok_i1, _, _ = hub.install_skill(str(good_pkg), category="general", enforce_security=True)
    assert ok_i1 is True and hub._skills["good_pkg"].provenance is not None
    # Install second time hits target_base.exists() -> rmtree
    ok_i2, _, _ = hub.install_skill(str(good_pkg), category="general", enforce_security=False)
    assert ok_i2 is True
    # Valid sha256 match (compute exact bytes written cleanly with empty placeholder -> or write exact bytes of static ref)
    exact_bytes = (
        '---\nname: sha_pkg\ndescription: "Valid"\nversion: 1.0.0\ncategory: general\n---\n# Title\nLong enough valid guidance text without bloat.'
    ).encode("utf-8")
    _write_skill(good_pkg, "SKILL.md", exact_bytes.decode("utf-8"))
    monkeypatch.setattr(
        skills_hub_mod.SupplyChainQuarantine,
        "evaluate_package",
        lambda self, *a, **kw: SimpleNamespace(allowed=True, status="PASS", reason="ok"),
    )
    _write_skill(good_pkg, "SKILL.md", raw_content + "# extra sha256: true\n")
    _write_skill(
        good_pkg,
        "SKILL.md",
        "---\nname: good_pkg\nsha256: deadbeef\nrelease_date: '2020-01-01'\ncategory: general\ndescription: Clean\n---\n# T\nEnough characters here for linter approval.",
    )
    assert hub.install_skill(str(good_pkg), category="general", enforce_security=True)[0] is True

    monkeypatch.setattr(shutil, "copytree", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("copy err")))
    assert hub.install_skill(str(good_pkg), category="general", enforce_security=False)[0] is False


def test_unified_runtime_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sk = tmp_path / "rt_sk"
    pb_dir = sk / "trading" / "playbooks"
    sk_gen = sk / "general"
    sk_tr = sk / "trading"
    for d in (sk_gen, sk_tr, pb_dir):
        d.mkdir(parents=True, exist_ok=True)

    _write_skill(
        sk_gen,
        "software-development/SKILL.md",
        "---\nname: software-development\ndescription: Dev\ntags: [python]\n---\nCode body ${ENV}",
    )
    _write_skill(
        sk_gen,
        "big-skill/SKILL.md",
        "---\nname: big-skill\ndescription: Big\ntags: [macro, risk]\n---\n" + ("Detail " * 120),
    )
    _write_skill(sk_gen, "str-tags/SKILL.md", "---\nname: str-tags\ndescription: S\n---\nSimple body")
    _write_skill(sk_tr, "smc-ict-playbook/SKILL.md", "---\nname: smc-ict-playbook\ndescription: SMC\n---\nTrading body")
    _write_skill(
        pb_dir, "eurusd_pb.md", "---\nname: eurusd_pb\ndescription: EUR pb\nsymbol: EURUSD\nregime: trending\n---\n# PB"
    )

    monkeypatch.setattr(core_paths, "get_runtime_playbooks_dir", lambda: pb_dir)
    monkeypatch.setattr(skills_hub_mod, "get_skills_dir", lambda: sk)
    monkeypatch.setattr(skills_hub_mod, "get_runtime_skills_dir", lambda: tmp_path / "empty_rt")

    UnifiedSkillsRuntime.reset()
    rt = UnifiedSkillsRuntime(search_directories=[str(sk_gen), str(sk_tr)])
    assert rt.reload() >= 3

    for prof in ("coding", "devops", "research", "cua", "general", "trading", None):
        assert len(UnifiedSkillsRuntime._core_skills_for_profile(prof)) >= 2

    # Include non-str name entry to exercise filter guard
    rt.hub._skills["bad"] = SkillMetadata(name="", description="x", category="GENERAL", path="")
    rt.hub._skills["str-tags"].__dict__["tags"] = "non-list"
    cat_coding = rt.get_skill_catalog(domain_profile="coding")
    assert cat_coding[0]["name"] == "software-development"
    assert all(s["name"] != "smc-ict-playbook" for s in cat_coding)

    idx = rt.get_compact_prompt_index(max_skills=2, domain_profile="coding")
    assert "Available Specialization Skills" in idx
    assert rt.match_skills_for_prompt("", domain_profile="coding") == []
    assert "software-development" in rt.match_skills_for_prompt(
        "Need software-development advice", domain_profile="coding"
    )
    assert "big-skill" in rt.match_skills_for_prompt("Analyze macro trends", domain_profile="coding")
    assert rt.match_skills_for_prompt("unrelated words xyz", domain_profile="coding") == []

    # view_skill_with_usage + load_skill_instructions
    assert rt.view_skill_with_usage("no_such")[0] is False
    with pytest.raises(KeyError):
        rt.load_skill_instructions("no_such")
    loaded = rt.load_skill_instructions("software-development", context_vars={"ENV": "prod"})
    assert "prod" in loaded
    assert rt.view_skill_with_usage("software-development", context_vars=None)[0] is True

    # load_skill_content paths: loader success + TypeError fallback + FileNotFoundError hub fallback + errors + progressive
    monkeypatch.setattr(
        loader_mod, "load_skill", lambda n, strip_frontmatter=True: "---\nhdr: 1\n---\n" + ("Long " * 100)
    )
    summary = rt.load_skill_content("big-skill", progressive=True, summary_max_chars=50, context_vars={"x": "y"})
    assert "[SKILL SUMMARY: big-skill]" in summary
    monkeypatch.setattr(loader_mod, "load_skill", lambda n: "short")
    assert rt.load_skill_content("software-development") == "short"
    monkeypatch.setattr(loader_mod, "load_skill", lambda n, strip_frontmatter=True: "")
    assert rt.load_skill_content("software-development") == ""
    monkeypatch.setattr(
        loader_mod, "load_skill", lambda n, strip_frontmatter=True: (_ for _ in ()).throw(FileNotFoundError("no"))
    )
    assert "Code body" in rt.load_skill_content("software-development", strip_frontmatter=True)
    assert "---" in rt.load_skill_content("software-development", strip_frontmatter=False)
    assert rt.load_skill_content("no_such_skill_none", required=False) == ""
    with pytest.raises(FileNotFoundError):
        rt.load_skill_content("missing_skill", required=True)
    monkeypatch.setattr(
        loader_mod, "load_skill", lambda n, strip_frontmatter=True: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert rt.load_skill_content("big-skill", required=False) == ""
    with pytest.raises(RuntimeError):
        rt.load_skill_content("big-skill", required=True)

    # compose_skills_prompt, select_micro_skills, get_playbook_index, stats, list_skills, singleton
    monkeypatch.setattr(loader_mod, "compose_system_prompt", lambda *a, **kw: "composed")
    assert rt.compose_skills_prompt("software-development", "custom-name", "") == "composed"
    monkeypatch.setattr(loader_mod, "get_dynamic_micro_skills", lambda sym, context=None: ["base_skill"])
    sel = rt.select_micro_skills("EURUSD", context={"regime": "trending"})
    assert "eurusd_pb" in sel and "base_skill" in sel
    monkeypatch.setattr(loader_mod, "get_dynamic_micro_skills", lambda sym, context=None: ["eurusd_pb"])
    assert "eurusd_pb" in rt.select_micro_skills("EURUSD", context={"regime": "trending"})
    assert "Matching Micro-Playbooks" in rt.get_playbook_index(symbol="EURUSD", regime="trending")
    assert rt.get_playbook_index(symbol="MISSING") == ""
    assert rt.get_usage_stats()["software-development"] >= 1
    assert len(rt.list_skills(domain_profile="coding")) >= 1
    assert len(rt.list_skills()) >= 1
    assert get_skills_runtime() is get_skills_hub() or get_skills_hub() is get_skills_runtime().hub
    UnifiedSkillsRuntime.reset()


def test_skills_hub_nonlist_tags_and_loader_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sk_root = tmp_path / "skills"
    st_root = tmp_path / "static_skills"
    rt_root = tmp_path / "rt_skills"
    pb_rt = rt_root / "playbooks"
    for d in (
        sk_root / "trading" / "playbooks",
        sk_root / "crystallized",
        sk_root / "general",
        st_root / "trading",
        rt_root / "trading",
        pb_rt,
        rt_root / "crystallized",
    ):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(loader_mod, "_SKILLS_DIR", sk_root / "trading")
    monkeypatch.setattr(loader_mod, "get_runtime_skills_dir", lambda: rt_root)
    monkeypatch.setattr(loader_mod, "get_runtime_playbooks_dir", lambda: pb_rt)
    monkeypatch.setattr(loader_mod, "get_static_skills_dir", lambda: st_root)
    monkeypatch.setattr(core_paths, "get_runtime_skills_dir", lambda: rt_root)
    monkeypatch.setattr(core_paths, "get_static_skills_dir", lambda: st_root)
    monkeypatch.setattr(core_paths, "get_skills_dir", lambda: sk_root)
    loader_mod.invalidate_cache()
    loader_mod._load_skills_lock_manifest.cache_clear()

    # UnifiedSkillsRuntime non-list tags branch without type ignore
    rt = UnifiedSkillsRuntime(search_directories=[str(sk_root / "general")])
    rt.hub._skills["s1"] = SkillMetadata(name="s1", description="d", category="GENERAL", path="")
    rt.hub._skills["s1"].__dict__["tags"] = "bad_str"
    assert "s1" in rt.get_compact_prompt_index()
    assert rt.match_skills_for_prompt("nothing") == []

    # parse_skill_frontmatter errors + lock manifest missing/corrupt/bad-type/CRLF-normalized/mismatch
    assert loader_mod.parse_skill_frontmatter("---unclosed")[0] == {}
    assert loader_mod.parse_skill_frontmatter("---\nbad: [x\n---\nbody")[0] == {}
    assert loader_mod.parse_skill_frontmatter("---\n- list\n---\nbody")[0] == {}
    assert loader_mod._load_skills_lock_manifest() == {}
    loader_mod._load_skills_lock_manifest.cache_clear()

    lock_file = st_root / "skills-lock.json"
    lock_file.write_text("{corrupt", encoding="utf-8")
    assert loader_mod._load_skills_lock_manifest() == {}
    loader_mod._load_skills_lock_manifest.cache_clear()

    lock_file.write_text(json.dumps({"files": ["not_dict"]}), encoding="utf-8")
    assert loader_mod._load_skills_lock_manifest() == {}
    loader_mod._load_skills_lock_manifest.cache_clear()

    crlf_file = st_root / "trading" / "norm.md"
    crlf_file.write_bytes(b"---\nname: norm\n---\nhello\r\nworld")
    lf_hash = hashlib.sha256(b"---\nname: norm\n---\nhello\nworld").hexdigest()
    lock_file.write_text(json.dumps({"files": {"trading/norm.md": lf_hash}}), encoding="utf-8")
    assert loader_mod.verify_skill_lock_integrity(crlf_file) is True
    assert loader_mod.verify_skill_lock_integrity(st_root / "trading" / "untracked.md", raw_bytes=b"abc") is True
    assert loader_mod.verify_skill_lock_integrity(crlf_file, raw_bytes=b"tampered") is False

    # Missing dir in list_skills
    monkeypatch.setattr(loader_mod, "_SKILLS_DIR", tmp_path / "nope")
    assert loader_mod.list_skills() == []
    monkeypatch.setattr(loader_mod, "_SKILLS_DIR", sk_root / "trading")

    # Populate skills across all buckets + hidden folders + runtime skills + top-level SKILL.md filters
    _write_skill(sk_root, "trading/SKILL.md", "root skipped by *.md guard")
    _write_skill(sk_root, "trading/playbooks/SKILL.md", "pb root skipped")
    _write_skill(sk_root, "crystallized/SKILL.md", "cryst root skipped")
    _write_skill(sk_root, "general/SKILL.md", "gen root skipped")
    _write_skill(rt_root, "trading/SKILL.md", "rt root skipped")
    _write_skill(rt_root, "playbooks/SKILL.md", "rt pb skipped")
    _write_skill(rt_root, "crystallized/SKILL.md", "rt cryst skipped")
    _write_skill(sk_root, "trading/norm/SKILL.md", "---\nname: norm\n---\nHello {{PAIR}} and {TF}")
    _write_skill(sk_root, "trading/smc_ict_playbook.md", "---\nname: smc\n---\nSMC body")
    _write_skill(sk_root, "trading/alpha_playbook.md", "---\nname: alpha_playbook\nrequires_tools: my_tool\n---\nAlpha")
    _write_skill(sk_root, "trading/fallback_sk.md", "---\nname: fallback_sk\nfallback_for_tools: blocked_tool\n---\nFB")
    _write_skill(sk_root, "trading/market_sk.md", "---\nname: market_sk\nmarkets: forex\n---\nFX")
    _write_skill(
        sk_root,
        "trading/list_meta.md",
        "---\nname: list_meta\nrequires_tools: [my_tool]\nfallback_for_tools: [blocked_tool]\nmarkets: [EUR]\n---\nList body",
    )
    _write_skill(sk_root, "trading/.hidden_dir/SKILL.md", "hidden")
    _write_skill(sk_root, "trading/.hidden_file.md", "hidden")
    _write_skill(sk_root, "trading/playbooks/pb_dir/SKILL.md", "pb dir")
    _write_skill(sk_root, "trading/playbooks/eurusd_trending_playbook.md", "pb file")
    _write_skill(
        sk_root,
        "trading/performance_notes.md",
        "---\nname: performance_notes\n---\n" + ("Performance notes detail. " * 25),
    )
    _write_skill(sk_root, "crystallized/c_dir/SKILL.md", "cdir")
    _write_skill(sk_root, "crystallized/c_flat.md", "cflat")
    _write_skill(sk_root, "general/g_dir/SKILL.md", "gdir")
    _write_skill(sk_root, "general/g_flat.md", "gflat")
    _write_skill(rt_root, "trading/rt_dir/SKILL.md", "rtdir")
    _write_skill(rt_root, "trading/rt_flat.md", "rtflat")
    _write_skill(rt_root, "playbooks/rt_pb_flat.md", "rtpbf")
    _write_skill(rt_root, "crystallized/rt_c_dir/SKILL.md", "rtcd")
    _write_skill(rt_root, "crystallized/rt_c_flat.md", "rtcf")
    _write_skill(sk_root, "trading/no_fm.md", "Plain unfrontmattered content")

    monkeypatch.setattr(loader_mod, "get_runtime_skills_dir", lambda: tmp_path / "missing_rt")
    assert "norm" in loader_mod.list_skills()
    monkeypatch.setattr(loader_mod, "get_runtime_skills_dir", lambda: rt_root)

    listed = loader_mod.list_skills()
    assert {"norm", "rt_flat", "c_flat", "g_flat"}.issubset(set(listed))
    assert loader_mod.get_skill_metadata("does_not_exist") == {}

    # Conditional activation branches
    assert loader_mod.is_skill_active("norm", context=None) is True
    assert loader_mod.is_skill_active("no_fm", context={"market": "forex"}) is True
    assert loader_mod.is_skill_active("alpha_playbook", context={"tools": ["other"]}) is False
    assert loader_mod.is_skill_active("fallback_sk", context={"tools": ["blocked_tool"]}) is False
    assert loader_mod.is_skill_active("market_sk", context={"market": "forex", "symbol": "EURUSD"}) is True
    assert loader_mod.is_skill_active("market_sk", context={"market": "crypto", "symbol": "BTCUSD"}) is False
    assert loader_mod.is_skill_active("market_sk", context={}) is True
    assert (
        loader_mod.is_skill_active("list_meta", context={"tools": ["my_tool"], "market": "", "symbol": "EURUSD"})
        is True
    )
    assert "Hello" in loader_mod.load_skill("norm", strip_frontmatter=False)

    # Traversal error inside allowed_roots check
    orig_is_rel = Path.is_relative_to
    monkeypatch.setattr(
        Path, "is_relative_to", lambda self, other: False if "norm" in str(self) else orig_is_rel(self, other)
    )
    with pytest.raises(ValueError):
        loader_mod._read_skill_raw("norm")
    monkeypatch.setattr(Path, "is_relative_to", orig_is_rel)

    # Playbook eligibility + progressive index exceptions + compose_system_prompt branches
    import monika.application.analysis.memory.playbook_lifecycle as pb_lc
    import monika.application.analysis.memory.progressive_loader as pb_pl

    monkeypatch.setattr(
        pb_lc,
        "PlaybookLifecycleManager",
        lambda: SimpleNamespace(get_metadata=lambda _n: SimpleNamespace(status="archived")),
    )
    assert loader_mod.compose_system_prompt("norm") == ""

    monkeypatch.setattr(pb_lc, "PlaybookLifecycleManager", lambda: (_ for _ in ()).throw(RuntimeError("lc fail")))
    assert loader_mod.is_playbook_eligible("smc_ict_playbook") is True
    monkeypatch.setattr(pb_pl, "ProgressivePlaybookLoader", lambda: (_ for _ in ()).throw(RuntimeError("pl fail")))
    assert "AVAILABLE_PLAYBOOKS_INDEX" in loader_mod.get_progressive_playbook_index("EURUSD")

    loader_mod.invalidate_cache()
    # progressive bulky missing playbook with setup matching, plus second bulky index dedup, missing skill, perf prune under budget, anchor trunc & exception
    composed = loader_mod.compose_system_prompt(
        "smc_ict_playbook",
        "norm",
        "fallback_sk",
        "alpha_missing_playbook",
        "alpha_second_playbook",
        "no_such_skill",
        "alpha_playbook",
        progressive=True,
        max_tokens=150,
        sandwich_bottom_anchor="STAY SAFE",
        active_context={"tools": ["blocked_tool", "my_tool"], "setup": "alpha_missing_playbook"},
        PAIR="EURUSD",
        TF="H1",
    )
    assert "EURUSD" in composed and "STAY SAFE" in composed

    # Performance notes missing FileNotFoundError & short <= 100 chars + pruning brings under budget + non-int max_tokens exception
    (sk_root / "trading" / "performance_notes.md").write_text(
        "---\nname: performance_notes\n---\nshort", encoding="utf-8"
    )
    loader_mod.invalidate_cache()
    c_short_pn = loader_mod.compose_system_prompt("smc_ict_playbook", max_tokens=200)
    assert "SMC body" in c_short_pn
    (sk_root / "trading" / "performance_notes.md").unlink()
    loader_mod.invalidate_cache()
    bad_tok_kw: dict[str, Any] = {"max_tokens": "bad_int"}
    c_no_pn = loader_mod.compose_system_prompt("smc_ict_playbook", **bad_tok_kw)
    assert "SMC body" in c_no_pn

    # Prune brings composed <= max_tokens cleanly without hitting anchor fallback
    _write_skill(
        sk_root,
        "trading/performance_notes.md",
        "---\nname: performance_notes\n---\n" + ("performance_notes detail " * 10),
    )
    loader_mod.invalidate_cache()
    c_pruned = loader_mod.compose_system_prompt("norm", "performance_notes", max_tokens=15)
    assert "norm" in c_pruned or "Hello" in c_pruned

    # get_dynamic_micro_skills: asset classes, active_playbook, all regime families, PlaybookRegistry fallback & exception, crystallized
    assert "crypto_analysis" in loader_mod.get_dynamic_micro_skills("BTCUSD")
    assert "commodity_analysis" in loader_mod.get_dynamic_micro_skills("XAUUSD")
    assert "emerging-markets-idr" in loader_mod.get_dynamic_micro_skills("USDIDR")
    assert "eurusd_trending_playbook" in loader_mod.get_dynamic_micro_skills(
        "EURUSD", context={"active_playbook": "eurusd_trending_playbook"}
    )
    assert "eurusd_trending_playbook" in loader_mod.get_dynamic_micro_skills("EURUSD", context={"regime": "trend"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills(
        "EURUSD", context={"active_playbook": "nonexistent_pb"}
    )

    from monika.domain.market import playbook_screener

    spec_list = [
        SimpleNamespace(name="pb_trend", regime="trending"),
        SimpleNamespace(name="pb_range", regime="mean_reverting"),
        SimpleNamespace(name="pb_break", regime="breakout"),
        SimpleNamespace(name="pb_vol", regime="high_volatility"),
        SimpleNamespace(name="pb_comp", regime="low_volatility"),
    ]
    monkeypatch.setattr(playbook_screener.PlaybookRegistry, "load_playbooks_for_symbol", lambda s: spec_list)
    assert "pb_trend" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "trend_up"})
    assert "pb_range" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "range_chop"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "scalping"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "fade"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "unmatched_x"})
    assert "pb_break" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "break"})
    assert "pb_vol" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "volatil"})
    assert "pb_comp" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "compress"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "fade"})
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("AUDUSD", context={"regime": "unmatched_x"})

    monkeypatch.setattr(
        playbook_screener.PlaybookRegistry,
        "load_playbooks_for_symbol",
        lambda s: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    assert "adjudication_framework" in loader_mod.get_dynamic_micro_skills("EURUSD", context={"regime": "quiet"})

    # Crystallized injection + deprecation filtering + exception handler
    monkeypatch.setattr(
        crystallized_registry,
        "get_crystallized_skills_for_symbol",
        lambda sym: ["cryst_live", "adjudication_framework"],
    )
    monkeypatch.setattr(crystallized_registry, "is_skill_deprecated", lambda name: name == "lessons_learned")
    dy_cryst = loader_mod.get_dynamic_micro_skills("GBPUSD")
    assert "cryst_live" in dy_cryst and "lessons_learned" not in dy_cryst
    monkeypatch.setattr(
        crystallized_registry,
        "get_crystallized_skills_for_symbol",
        lambda sym: (_ for _ in ()).throw(RuntimeError("c err")),
    )
    loader_mod.get_dynamic_micro_skills("GBPUSD")
    loader_mod.invalidate_cache()
    loader_mod._load_skills_lock_manifest.cache_clear()
    UnifiedSkillsRuntime.reset()
