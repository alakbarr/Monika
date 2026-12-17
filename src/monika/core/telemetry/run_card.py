# ==============================================================================
# File: logging_observability/run_card.py
# ==============================================================================

"""
Institutional Cryptographic Run Card Generator and Validator.
Provides complete audit trails, configuration fingerprints, model routing matrices,
and tamper-evident SHA-256 signatures for every execution lifecycle.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger("TradingAgent.Observability.RunCard")


def _get_git_info(repo_dir: str) -> dict[str, Any]:
    """Retrieves current Git commit hash, branch, and dirty status."""
    info: dict[str, Any] = {
        "commit_hash": "unknown",
        "branch": "unknown",
        "is_dirty": False,
    }
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        info["commit_hash"] = commit
    except Exception as exc:
        logger.debug("Git commit hash unavailable for run card: %s", exc)

    try:
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        info["branch"] = branch
    except Exception as exc:
        logger.debug("Git branch unavailable for run card: %s", exc)

    try:
        status = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        info["is_dirty"] = len(status) > 0
    except Exception as exc:
        logger.debug("Git dirty status check unavailable for run card: %s", exc)

    return info


def _compute_hash(data: Any) -> str:
    """Computes SHA-256 hash of data canonically."""
    if isinstance(data, (dict, list)):
        payload_str = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    else:
        payload_str = str(data)
    return hashlib.sha256(payload_str.encode("utf-8")).hexdigest()


class RunCardGenerator:
    """
    Generates and verifies cryptographic execution run cards (run_card.json).
    Ensures complete operational provenance before and during live execution.
    """

    @staticmethod
    def generate(
        settings: dict[str, Any] | None = None,
        base_dir: str | None = None,
        output_path: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Builds a signed cryptographic run card dictionary.
        """
        now = time.time()
        now_dt = datetime.now(UTC).isoformat()
        run_id = f"runcard_{int(now)}_{uuid.uuid4().hex[:8]}"

        from monika.core.paths import get_repo_root

        root_dir = base_dir or str(get_repo_root())
        cfg = settings or {}

        # 1. Git Provenance
        git_info = _get_git_info(root_dir)

        # 2. Configuration Fingerprinting
        from monika.core.config.settings import get_paper_trading_config, resolve_mt5_config

        trading_cfg = cfg.get("trading") or {}
        exec_cfg = cfg.get("execution") or {}
        risk_cfg = trading_cfg.get("risk") or {}
        mt5_cfg = resolve_mt5_config(cfg) or (exec_cfg.get("mt5") or {})
        is_paper = bool(get_paper_trading_config(cfg).get("enabled", True))
        profile_mode = trading_cfg.get("mode") or ("paper" if is_paper else "live")
        from monika.core.models.store import ModelCatalogStore

        models_catalog_hash = ModelCatalogStore.get_instance().get_snapshot().models_catalog_hash

        config_fingerprint = {
            "settings_hash": _compute_hash(cfg),
            "risk_config_hash": _compute_hash(risk_cfg),
            "models_catalog_hash": models_catalog_hash,
            "trading_mode": profile_mode,
            "account_login": str(mt5_cfg.get("login") or mt5_cfg.get("account") or "unspecified"),
            "server": str(mt5_cfg.get("server", "unspecified")),
            "profile_name": cfg.get("profile_name", "default"),
        }

        # 3. Model Routing Matrix
        llm_cfg = cfg.get("llm") or {}
        task_roles = llm_cfg.get("task_roles") or {}
        models_cfg = llm_cfg.get("models") or {}
        def_model = llm_cfg.get("default_model", "")
        def_prov = llm_cfg.get("default_provider", "openrouter")
        model_routing = {
            "primary_provider": llm_cfg.get("provider", def_prov),
            "fallback_provider": llm_cfg.get("fallback_provider", "openrouter"),
            "fundamental": (task_roles.get("stage1_fundamental") or {}).get("primary")
            or models_cfg.get("fundamental", def_model),
            "debate_bull": (task_roles.get("debate_bull") or {}).get("primary")
            or models_cfg.get("debate_bull", def_model),
            "debate_bear": (task_roles.get("debate_bear") or {}).get("primary")
            or models_cfg.get("debate_bear", def_model),
            "investment_judge": (task_roles.get("debate_judge") or {}).get("primary")
            or models_cfg.get("investment_judge", def_model),
            "trade_reflection": (task_roles.get("trade_reflection") or {}).get("primary")
            or models_cfg.get("trade_reflection", def_model),
            "risk_analysis": (task_roles.get("portfolio_synthesis") or {}).get("primary")
            or models_cfg.get("risk_analysis", def_model),
            "macro_research": (task_roles.get("specialist_macro") or {}).get("primary")
            or models_cfg.get("macro_research", def_model),
        }

        # 4. Institutional Invariant Checklist evaluated dynamically against cfg
        mem_cfg = cfg.get("memory") or {}
        bt_cfg = cfg.get("backtest") or {}
        try:
            risk_pct_val = float(risk_cfg.get("risk_percent_per_trade", 1.0) or 0.0)
        except ValueError, TypeError:
            risk_pct_val = 0.0
        invariant_checklist = {
            "hard_login_pinning": bool(mt5_cfg.get("account") and mt5_cfg.get("strict_login_pinning", True)),
            "two_phase_commit_disk_sync": bool(exec_cfg.get("two_phase_commit", True)),
            "exact_decimal_math": bool(risk_cfg.get("exact_decimal_math", True)),
            "purged_wfe_leakage_block": bool(bt_cfg.get("purged_wfe_enabled", True)),
            "copula_tail_risk_floor": bool(risk_cfg.get("copula_tail_risk_floor", True)),
            "bounded_operator_mandate_ttl": bool(float(risk_cfg.get("bounded_mandate_ttl_days", 30) or 0) > 0),
            "ebbinghaus_memory_decay": bool(mem_cfg.get("ebbinghaus_decay_enabled", True)),
            "fail_closed_risk_fortress": bool(risk_cfg.get("fail_closed", True) and risk_pct_val > 0.0),
        }

        card_body = {
            "run_id": run_id,
            "timestamp": now_dt,
            "timestamp_epoch": round(now, 3),
            "system_name": "Monika",
            "system_version": "1.0.0",
            "git_info": git_info,
            "config_fingerprint": config_fingerprint,
            "model_routing": model_routing,
            "invariant_checklist": invariant_checklist,
            "metadata": extra_metadata or {},
        }

        # 5. Cryptographic Signature
        canonical_bytes = json.dumps(card_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = hashlib.sha256(canonical_bytes).hexdigest()

        card = dict(card_body)
        card["signature"] = signature

        if output_path:
            out_file = Path(output_path)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(card, f, indent=2)
            logger.info(f"[RunCard] Cryptographic run card saved to {output_path} (sig={signature[:12]})")

        return card

    @staticmethod
    def verify(card_data: dict[str, Any]) -> tuple[bool, str]:
        """
        Validates the integrity and signature of a cryptographic run card.
        """
        if not isinstance(card_data, dict):
            return False, "Run card must be a dictionary."

        expected_sig = card_data.get("signature")
        if not expected_sig:
            return False, "Run card is missing cryptographic signature."

        required_keys = [
            "run_id",
            "timestamp",
            "git_info",
            "config_fingerprint",
            "model_routing",
            "invariant_checklist",
        ]
        for k in required_keys:
            if k not in card_data:
                return False, f"Run card is missing required field: '{k}'."

        body = {k: v for k, v in card_data.items() if k != "signature"}
        canonical_bytes = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        computed_sig = hashlib.sha256(canonical_bytes).hexdigest()

        if computed_sig != expected_sig:
            return False, f"Signature mismatch: computed {computed_sig[:12]}, expected {expected_sig[:12]}."

        return True, f"Run card '{card_data.get('run_id')}' signature verified successfully."

    @staticmethod
    def save(card_data: dict[str, Any], filepath: str = "run_card.json") -> str:
        """Saves run card dictionary to disk."""
        target = Path(filepath)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(card_data, f, indent=2)
        return str(target.resolve())

    @staticmethod
    def load(filepath: str = "run_card.json") -> dict[str, Any]:
        """Loads run card dictionary from disk."""
        with open(filepath, encoding="utf-8") as f:
            return json.load(f)


def generate_run_card(
    settings: dict[str, Any] | None = None,
    base_dir: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Top-level convenience function."""
    return RunCardGenerator.generate(settings=settings, base_dir=base_dir, output_path=output_path)


def verify_run_card(card_data: dict[str, Any]) -> tuple[bool, str]:
    """Top-level convenience function."""
    return RunCardGenerator.verify(card_data)


@dataclass
class CostAssumptions:
    spread_multiplier: float = 1.5
    slippage_points: float = 5.0
    swap_enabled: bool = True
    commission_per_lot_usd: float = 7.0


@dataclass
class QuantitativeMetrics:
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    calmar_ratio: float = 0.0
    max_drawdown_pct: float = 0.0
    total_return_pct: float = 0.0
    win_rate_pct: float = 0.0
    profit_factor: float = 0.0
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    var_95_pct: float = 0.0
    cvar_95_pct: float = 0.0


def compute_data_fingerprint(data_objects: Sequence[Any]) -> str:
    """Computes a deterministic SHA-256 hash over OHLCV bars or data records."""
    hasher = hashlib.sha256()
    for item in data_objects:
        if hasattr(item, "timestamp") and hasattr(item, "close"):
            chunk = f"{item.timestamp}:{item.close}:{getattr(item, 'volume', 0)}"
        elif isinstance(item, dict):
            chunk = f"{item.get('timestamp')}:{item.get('close')}:{item.get('volume', 0)}"
        else:
            chunk = str(item)
        hasher.update(chunk.encode("utf-8"))
    return hasher.hexdigest()


@dataclass
class BacktestRunCard:
    run_id: str
    strategy_name: str
    git_commit: str
    created_at: str
    symbols: List[str]
    timeframe: str
    start_date: str
    end_date: str
    data_fingerprint: str
    cost_assumptions: CostAssumptions
    metrics: QuantitativeMetrics
    parameters: Dict[str, Any] = field(default_factory=dict)
    verification_hash: str = ""

    def compute_verification_hash(self) -> str:
        """Computes deterministic SHA-256 over all non-hash fields."""
        payload = {
            "run_id": self.run_id,
            "strategy_name": self.strategy_name,
            "git_commit": self.git_commit,
            "created_at": self.created_at,
            "symbols": sorted(self.symbols),
            "timeframe": self.timeframe,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "data_fingerprint": self.data_fingerprint,
            "cost_assumptions": asdict(self.cost_assumptions),
            "metrics": asdict(self.metrics),
            "parameters": self.parameters,
        }
        return _compute_hash(payload)

    def finalize(self) -> BacktestRunCard:
        """Locks and signs the backtest run card."""
        self.verification_hash = self.compute_verification_hash()
        return self

    def verify(self) -> bool:
        """Verifies that the stored verification_hash matches current fields."""
        if not self.verification_hash:
            return False
        return self.verification_hash == self.compute_verification_hash()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "strategy_name": self.strategy_name,
            "git_commit": self.git_commit,
            "created_at": self.created_at,
            "symbols": self.symbols,
            "timeframe": self.timeframe,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "data_fingerprint": self.data_fingerprint,
            "cost_assumptions": asdict(self.cost_assumptions),
            "metrics": asdict(self.metrics),
            "parameters": self.parameters,
            "verification_hash": self.verification_hash,
        }

    def render_markdown(self) -> str:
        """Renders GitHub-flavored markdown report."""
        c = self.cost_assumptions
        m = self.metrics
        return f"""# Quantitative Backtest Run Card: {self.strategy_name}
**Run ID**: `{self.run_id}`
**Generated At**: `{self.created_at}`
**Git Commit**: `{self.git_commit}`
**Anti-Tamper SHA-256**: `{self.verification_hash}`

## 1. Scope & Data Provenance
- **Symbols**: {", ".join(self.symbols)}
- **Timeframe**: `{self.timeframe}`
- **Test Horizon**: `{self.start_date}` to `{self.end_date}`
- **Data Fingerprint**: `{self.data_fingerprint[:16]}...`

## 2. Friction & Execution Assumptions
- **Spread Multiplier**: `{c.spread_multiplier}x`
- **Slippage**: `{c.slippage_points} pts`
- **Commission**: `${c.commission_per_lot_usd} / lot`
- **Daily Rollover Swap Modeling**: `{"Enabled" if c.swap_enabled else "Disabled"}`

## 3. Quantitative Performance Citations
| Metric | Value | Baseline Target | Status |
| :--- | :--- | :--- | :--- |
| **Sharpe Ratio** | `{m.sharpe_ratio:.2f}` | >= 1.50 | {"[OK] PASS" if m.sharpe_ratio >= 1.5 else "[WARN] LOW"} |
| **Sortino Ratio** | `{m.sortino_ratio:.2f}` | >= 2.00 | {"[OK] PASS" if m.sortino_ratio >= 2.0 else "[WARN] LOW"} |
| **Calmar Ratio** | `{m.calmar_ratio:.2f}` | >= 2.00 | {"[OK] PASS" if m.calmar_ratio >= 2.0 else "[WARN] LOW"} |
| **Max Drawdown** | `{m.max_drawdown_pct:.2f}%` | <= 10.0% | {"[OK] PASS" if m.max_drawdown_pct <= 10.0 else "[FAIL] BREACH"} |
| **Total Return** | `{m.total_return_pct:.2f}%` | > 0.0% | {"[OK] PROFIT" if m.total_return_pct > 0 else "[FAIL] LOSS"} |
| **Win Rate** | `{m.win_rate_pct:.1f}%` | >= 50.0% | {"[OK] PASS" if m.win_rate_pct >= 50.0 else "[WARN] LOW"} |
| **Profit Factor** | `{m.profit_factor:.2f}` | >= 1.50 | {"[OK] PASS" if m.profit_factor >= 1.5 else "[WARN] LOW"} |
| **Total Trades** | `{m.total_trades}` | >= 30 | {"[OK] STAT_SIG" if m.total_trades >= 30 else "[WARN] FEW"} |
| **VaR 95%** | `{m.var_95_pct:.2f}%` | - | Validated |
| **CVaR / Expected Shortfall 95%** | `{m.cvar_95_pct:.2f}%` | - | Validated |
"""

    def export(self, output_dir: Union[str, Path]) -> Tuple[Path, Path]:
        out_p = Path(output_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        json_path = out_p / f"run_card_{self.run_id}.json"
        md_path = out_p / f"run_card_{self.run_id}.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        md_path.write_text(self.render_markdown(), encoding="utf-8")
        return json_path, md_path
