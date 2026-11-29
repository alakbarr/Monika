"""Domain port for episodic memory, decision reflections, and chronicle persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class MemoryStorePort(Protocol):
    """Pure domain port for DecisionReflection, MarketChronicle, and learned rule persistence."""

    async def get_recent_reflections(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_market_chronicles(
        self,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_playbook_rule_attributions(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def upsert_playbook_rule_attribution(self, payload: Dict[str, Any]) -> None: ...

    async def save_candidate_lesson(self, payload: Dict[str, Any]) -> Optional[int]: ...

    async def create_decision_reflection(self, payload: Dict[str, Any]) -> Optional[int]: ...

    async def get_aged_activity_logs(self, cutoff: datetime) -> List[Dict[str, Any]]: ...

    async def finalize_compressed_activity_logs(
        self,
        *,
        cutoff: datetime,
        compressed_entries: List[Dict[str, Any]],
        succeeded_categories: List[str],
        succeeded_ids: List[int],
        delete_raw: bool,
    ) -> None: ...

    async def get_candidate_lessons(
        self, statuses: Optional[List[str]] = None, limit: int = 200
    ) -> List[Dict[str, Any]]: ...

    async def curate_playbook_rules(self, now: datetime, similarity_fn: Any) -> Dict[str, int]: ...

    async def log_activity(self, payload: Dict[str, Any]) -> None: ...

    async def get_chronicle_curation_inputs(self, cutoff_date: datetime) -> Dict[str, List[Dict[str, Any]]]: ...

    async def apply_chronicle_curation(
        self,
        *,
        merges: List[Dict[str, Any]],
        creates: List[Dict[str, Any]],
        retire_ids: List[int],
        now: datetime,
    ) -> Dict[str, int]: ...

    async def list_chronicles(
        self,
        *,
        since: Optional[datetime] = None,
        category: Optional[str] = None,
        ongoing_only: bool = False,
        include_ongoing: bool = True,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]: ...

    async def create_chronicle_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]: ...

    async def auto_resolve_tactical_chronicles(
        self,
        *,
        now: datetime,
        tactical_cutoff: datetime,
        policy_cutoff: Optional[datetime] = None,
    ) -> None: ...

    async def get_recent_regime_shift_headline(self, since: datetime) -> Optional[str]: ...

    async def upsert_verified_regimes(self, regimes: List[Dict[str, Any]], now: datetime) -> int: ...

    async def seed_historical_chronicles(self, items: List[Dict[str, Any]], now: datetime) -> int: ...

    async def count_chronicles(self) -> int: ...

    async def update_candidate_lesson(self, cand_id: int, updates: Dict[str, Any]) -> None: ...

    async def record_playbook_rule_outcome_db(
        self,
        *,
        rule_hash: str,
        symbol: str,
        rule_text: str,
        was_profitable: bool,
        pnl: float,
        now: datetime,
        min_eval_deprecate: int,
        deprecation_win_rate: float,
        golden_win_rate: float,
    ) -> Dict[str, Any]: ...

    async def get_reflection_by_id(self, reflection_id: int) -> Optional[Dict[str, Any]]: ...

    async def update_reflection(
        self, reflection_id: int, updates: Dict[str, Any], label: str = "update_reflection"
    ) -> None: ...

    async def get_pending_reflection_by_analysis(self, analysis_id: int) -> Optional[Dict[str, Any]]: ...

    async def get_pending_whatifs(self, cutoff: datetime) -> List[Dict[str, Any]]: ...

    async def get_resolved_reflections_with_regime(
        self, symbol: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]: ...

    def is_postgres_session(self) -> bool: ...

    async def detect_pgvector(self) -> bool: ...

    async def query_symbol_precedents(
        self,
        clean_sym: str,
        limit: int,
        regime: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def query_search_sparse_and_dense(
        self,
        query: str,
        limit: int,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]: ...

    async def query_symbol_precedents_candidates(
        self,
        clean_sym: str,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]: ...

    async def index_reflection_fts(self, reflection_id: int, custom_text: Optional[str] = None) -> bool: ...

    async def update_reflection_outcome_db(self, reflection_id: int, outcome_data: Dict[str, Any]) -> bool: ...

    async def get_activity_logs_by_category(self, category: str, limit: int = 3) -> List[Dict[str, Any]]: ...

    async def list_settled_council_precedents(
        self,
        asset_class: str,
        archetype: str,
        closed_before_utc: datetime,
        limit: int = 60,
    ) -> List[Dict[str, Any]]: ...


_MEMORY_STORE_PORT_FACTORY: Any = None


def register_memory_store_port_factory(factory: Any) -> None:
    global _MEMORY_STORE_PORT_FACTORY
    _MEMORY_STORE_PORT_FACTORY = factory


def get_memory_store_port(session: Any = None) -> Optional[MemoryStorePort]:
    if _MEMORY_STORE_PORT_FACTORY is None:
        return None
    return _MEMORY_STORE_PORT_FACTORY(session)
