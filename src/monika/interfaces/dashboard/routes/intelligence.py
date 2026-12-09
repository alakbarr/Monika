# ==============================================================================
# File: logging_observability/dashboard/routes/intelligence.py
# Description: Market Intelligence, Calendar, COT, Skills, Plugins & Tearsheet API
# ==============================================================================

import logging
import re
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from monika.core.serialization import coerce_str_list
from monika.application.services.brief_data_hub_service import (
    BriefDataHubService,
    NewsFetchRateLimitError,
)
from monika.application.services.intelligence_query_service import IntelligenceQueryService
from monika.application.services.skill_workspace_service import (
    SkillWorkspaceError,
    SkillWorkspaceService,
)
from monika.application.skills.consumer_cache import get_skill_consumer_cache
from monika.application.skills.loader import get_skill_metadata, list_skills
from monika.application.skills.skill_manager import PROTECTED_SKILLS
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    CrystallizeSkillRequest,
    DeprecateSkillRequest,
    HarnessCycleRequest,
    broadcast_live_event,
)
from monika.interfaces.dashboard.schemas import (
    AggregatedSentimentResponse,
    CalendarEventItem,
    ClassifiedNewsItem,
    COTReportItem,
    CrystallizedSkillsResponse,
    FearGreedResponse,
    FedWatchResponse,
    HarnessCycleResponse,
    HarnessLibraryResponse,
    HarnessTreeResponse,
    NewsFeedResponse,
    NewsFetchFullResponse,
    QuantTearsheetResponse,
    SentimentCompositeResponse,
    SkillActionResponse,
    SkillConsumersResponse,
    SkillConsumersUpdateRequest,
    SkillCreateRequest,
    SkillDetailResponse,
    SkillsCatalogResponse,
    SkillStatsResponse,
    SkillUpdateRequest,
    TwitterFeedResponse,
    YieldsResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Intelligence")

_VALID_SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")

intelligence_router = APIRouter(
    prefix="/api/v1",
    tags=["Intelligence & Market Data"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@intelligence_router.get("/calendar/events", response_model=List[CalendarEventItem], tags=["Calendar"])
@require_role(Role.VIEWER)
async def get_calendar_events(
    currency: Optional[str] = Query(default=None, description="Currency filter, e.g. USD, EUR, XAU"),
    impact: Optional[str] = Query(default=None, description="Impact filter: high, medium, low"),
    days_ahead: int = Query(default=7, ge=1, le=30, description="Window in days ahead"),
    limit: int = Query(default=50, ge=1, le=200, description="Max items to return"),
):
    """Retrieve scheduled macroeconomic calendar events."""
    return await IntelligenceQueryService.get_calendar_events(
        currency=currency, impact=impact, days_ahead=days_ahead, limit=limit
    )


@intelligence_router.get("/calendar/upcoming", response_model=List[CalendarEventItem], tags=["Calendar"])
@require_role(Role.VIEWER)
async def get_upcoming_high_impact_events():
    """Retrieve high impact macroeconomic events scheduled within next 24 hours."""
    return await IntelligenceQueryService.get_upcoming_events()


@intelligence_router.get("/market/cot", response_model=List[COTReportItem], tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_cot_reports(
    market_code: Optional[str] = Query(default=None, description="CFTC market code, e.g. 099741 (EUR)"),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Retrieve historical CFTC Commitments of Traders (COT) institutional positioning."""
    return await IntelligenceQueryService.get_cot_reports(market_code=market_code, limit=limit)


@intelligence_router.get("/news/classified", response_model=List[ClassifiedNewsItem], tags=["News"])
@require_role(Role.VIEWER)
async def get_classified_news(
    symbol: Optional[str] = Query(default=None, description="Currency or asset tag, e.g. USD, EUR, XAU"),
    sentiment: Optional[str] = Query(default=None, description="Sentiment filter, e.g. bullish, bearish, neutral"),
    impact: Optional[str] = Query(default=None, description="Impact filter: BREAKING, HIGH, MEDIUM, LOW"),
    hours: int = Query(default=24, ge=1, le=168, description="Time window in hours"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Retrieve intelligence-classified news items with sentiment and impact tags."""
    return await IntelligenceQueryService.get_classified_news(
        symbol=symbol, sentiment=sentiment, impact=impact, hours=hours, limit=limit
    )


@intelligence_router.get("/news/sentiment", response_model=AggregatedSentimentResponse, tags=["News"])
@require_role(Role.VIEWER)
async def get_aggregated_sentiment():
    """Aggregate 24-hour sentiment scores across tracked currencies."""
    return await IntelligenceQueryService.get_aggregated_sentiment()


@intelligence_router.get("/news/feed", response_model=NewsFeedResponse, tags=["News"])
@require_role(Role.VIEWER)
async def get_news_feed(
    request: Request,
    source: Optional[str] = Query(default=None, description="Optional RSS/source filter"),
    exclude_twitter: bool = Query(default=True, description="Exclude twitter items from the news feed"),
    symbol: Optional[str] = Query(default=None, description="Currency or asset tag, e.g. USD, EUR, XAU"),
    impact: Optional[str] = Query(default=None, description="Impact filter: BREAKING, HIGH, MEDIUM, LOW"),
    sentiment: Optional[str] = Query(default=None, description="Sentiment filter"),
    search: Optional[str] = Query(default=None, description="Substring query over headline or summary"),
    hours: int = Query(default=72, ge=1, le=720),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=5000),
):
    """Retrieve paginated RSS and financial news items with full feed body when available."""
    return await BriefDataHubService.get_news_feed(
        source=source,
        exclude_twitter=exclude_twitter,
        symbol=symbol,
        impact=impact,
        sentiment=sentiment,
        search=search,
        hours=hours,
        limit=limit,
        offset=offset,
    )


@intelligence_router.post("/news/{news_id}/fetch-full", response_model=NewsFetchFullResponse, tags=["News"])
@require_role(Role.OPERATOR)
async def fetch_news_full_article(
    news_id: int,
    request: Request,
    force: bool = Query(default=False, description="Bypass cached full_content and re-fetch"),
):
    """Rate-limited, SSRF-guarded on-demand article body fetcher that caches clean text to NewsItem.full_content."""
    try:
        res = await BriefDataHubService.fetch_news_full_content(news_id, force=force)
    except NewsFetchRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail=f"News item #{news_id} not found")
    return res


@intelligence_router.get("/twitter/feed", response_model=TwitterFeedResponse, tags=["News"])
@require_role(Role.VIEWER)
async def get_twitter_feed(
    request: Request,
    handle: Optional[str] = Query(default=None, description="Filter by Twitter/X handle"),
    symbol: Optional[str] = Query(default=None, description="Currency/asset tag filter"),
    search: Optional[str] = Query(default=None, description="Keyword search filter"),
    hours: int = Query(default=72, ge=1, le=720),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=5000),
):
    """Retrieve scraped X/Twitter posts with structured metadata and cookie pool health."""
    return await BriefDataHubService.get_twitter_feed(
        handle=handle,
        symbol=symbol,
        search=search,
        hours=hours,
        limit=limit,
        offset=offset,
    )


@intelligence_router.get("/skills", response_model=SkillsCatalogResponse, tags=["Skills"])
@require_role(Role.VIEWER)
async def get_skills_catalog():
    """List all registered autonomous skills and playbooks with frontmatter metadata and consumer bindings."""
    try:
        await SkillWorkspaceService.hydrate_consumer_cache()
    except Exception:
        logger.debug("Skill consumer cache DB hydration skipped; serving cached/default consumers.")

    cache = get_skill_consumer_cache()
    skills_names = list_skills()
    skills_list = []
    for s in skills_names:
        meta = get_skill_metadata(s)
        clean_norm = s.strip().lower().replace("-", "_")
        skills_list.append(
            {
                "name": s,
                "description": str(meta.get("description") or ""),
                "category": str(meta.get("category") or "trading").lower(),
                "tags": coerce_str_list(meta.get("tags")),
                "markets": coerce_str_list(meta.get("markets")),
                "requires_tools": coerce_str_list(meta.get("requires_tools")),
                "fallback_for_tools": coerce_str_list(meta.get("fallback_for_tools")),
                "is_playbook": "playbook" in s.lower(),
                "is_protected": s.strip().lower() in PROTECTED_SKILLS or clean_norm in PROTECTED_SKILLS,
                "is_runtime": SkillWorkspaceService.is_runtime_skill(s),
                "consumers": coerce_str_list(cache.get_consumers(s)),
            }
        )
    return {"skills": skills_list, "total": len(skills_list)}


@intelligence_router.get("/reports/tearsheet/latest", response_model=QuantTearsheetResponse, tags=["Observability"])
@require_role(Role.VIEWER)
async def get_latest_tearsheet():
    """Generate institutional quant tearsheet metrics from closed trading performance."""
    return await IntelligenceQueryService.get_latest_tearsheet()


@intelligence_router.get("/market/fedwatch", response_model=FedWatchResponse, tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_fedwatch():
    """Retrieve CME FedWatch probabilities and central bank rate expectations."""
    return await IntelligenceQueryService.get_market_fedwatch()


@intelligence_router.get("/market/yields", response_model=YieldsResponse, tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_yields():
    """Retrieve US Treasury yields, 2s10s yield curve spread, and international sovereign bond yields."""
    return await IntelligenceQueryService.get_market_yields()


@intelligence_router.get("/market/fear-greed", response_model=FearGreedResponse, tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_fear_greed():
    """Retrieve market Fear & Greed index."""
    return await IntelligenceQueryService.get_market_fear_greed()


@intelligence_router.get("/market/sentiment-composite", response_model=SentimentCompositeResponse, tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_sentiment_composite():
    """Retrieve multi-asset sentiment composite (Crypto, Forex, and Institutional COT)."""
    return await IntelligenceQueryService.get_market_sentiment_composite()


@intelligence_router.get("/skills/crystallized", response_model=CrystallizedSkillsResponse, tags=["Skills"])
@require_role(Role.VIEWER)
async def get_crystallized_skills():
    """Retrieve all autonomously crystallized skills with attribution & win-rate metrics."""
    return await IntelligenceQueryService.get_crystallized_skills()


@intelligence_router.get("/skills/{name}/stats", response_model=SkillStatsResponse, tags=["Skills"])
@require_role(Role.VIEWER)
async def get_skill_stats(name: str, request: Request):
    """Retrieve live empirical attribution statistics for a crystallized skill."""
    raw_clean = re.sub(r"\.md$", "", name.strip())
    if not _VALID_SKILL_NAME_RE.match(raw_clean):
        raise HTTPException(status_code=400, detail="Invalid skill name")
    return await IntelligenceQueryService.get_skill_stats(raw_clean.lower())


@intelligence_router.post("/skills/curate", response_model=SkillActionResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def curate_crystallized_skills(request: Request):
    """Evaluate and prune degraded crystallized skills whose win rate dropped below threshold."""
    return await IntelligenceQueryService.curate_crystallized_skills()


@intelligence_router.post("/skills/{name}/deprecate", response_model=SkillActionResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def deprecate_crystallized_skill(name: str, payload: DeprecateSkillRequest, request: Request):
    """Manually deprecate an underperforming or stale crystallized skill."""
    raw_clean = re.sub(r"\.md$", "", name.strip())
    if not _VALID_SKILL_NAME_RE.match(raw_clean):
        raise HTTPException(status_code=400, detail="Invalid skill name")
    return await IntelligenceQueryService.deprecate_crystallized_skill(
        raw_clean.lower(),
        payload.reason or "Operator manual deprecation",
    )


@intelligence_router.post("/skills/crystallize", response_model=SkillActionResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def crystallize_skills_now(request: Request, payload: Optional[CrystallizeSkillRequest] = None):
    """Trigger on-demand skill crystallization for a symbol or all resolved profitable setups."""
    sym = payload.symbol if payload else None
    return await IntelligenceQueryService.crystallize_skills_now(symbol=sym)


@intelligence_router.post("/skills", response_model=SkillDetailResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def create_runtime_skill(payload: SkillCreateRequest, request: Request):
    """Create a dynamic user skill in runtime_skills/ validated by SkillsGuard & TradingSkillLinter."""
    role_val = getattr(request.state, "role", Role.OPERATOR)
    actor = role_val.value if isinstance(role_val, Role) else str(role_val)
    try:
        return await SkillWorkspaceService.create_skill(
            slug=payload.slug,
            content=payload.content,
            category=payload.category,
            description=payload.description,
            tags=payload.tags,
            consumers=payload.consumers,
            updated_by=actor,
        )
    except SkillWorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@intelligence_router.get("/skills/{slug}", response_model=SkillDetailResponse, tags=["Skills"])
@require_role(Role.VIEWER)
async def get_skill_detail(slug: str, request: Request):
    """Retrieve full markdown source, metadata, and agent consumer bindings for a skill."""
    try:
        return await SkillWorkspaceService.get_skill_detail(slug=slug)
    except SkillWorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@intelligence_router.put("/skills/{slug}", response_model=SkillDetailResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def update_runtime_skill(slug: str, payload: SkillUpdateRequest, request: Request):
    """Update an existing dynamic runtime skill (protected core skills return HTTP 403)."""
    try:
        return await SkillWorkspaceService.update_skill(
            slug=slug,
            content=payload.content,
            category=payload.category,
            description=payload.description,
            tags=payload.tags,
        )
    except SkillWorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@intelligence_router.delete("/skills/{slug}", response_model=SkillActionResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def delete_runtime_skill(slug: str, request: Request):
    """Delete a dynamic runtime skill and clean up its consumer bindings (protected core skills return HTTP 403)."""
    try:
        return await SkillWorkspaceService.delete_skill(slug=slug)
    except SkillWorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@intelligence_router.put("/skills/{slug}/consumers", response_model=SkillConsumersResponse, tags=["Skills"])
@require_role(Role.OPERATOR)
async def update_skill_consumers(slug: str, payload: SkillConsumersUpdateRequest, request: Request):
    """Assign which canonical agent roles consume this skill (updates DB and synchronous PromptCompiler cache)."""
    role_val = getattr(request.state, "role", Role.OPERATOR)
    actor = role_val.value if isinstance(role_val, Role) else str(role_val)
    try:
        return await SkillWorkspaceService.update_consumers(
            slug=slug,
            agent_roles=payload.agent_roles,
            updated_by=actor,
        )
    except SkillWorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@intelligence_router.get("/harness/tree", response_model=HarnessTreeResponse, tags=["Harness"])
@require_role(Role.VIEWER)
async def get_harness_tree():
    """Retrieve the current 8-component Monika agent harness tree and invariant telemetry."""
    from monika.application.analysis.recursive_harness.surface import MONIKA_SURFACE
    from monika.application.analysis.recursive_harness.tree import HarnessTree

    tree = HarnessTree.build_baseline_tree()
    tree_dict = tree.to_dict()
    always_on_chars = sum(len(tree_dict.get(k, "")) for k in MONIKA_SURFACE.always_on)

    return {
        "status": "healthy",
        "surface_name": MONIKA_SURFACE.name,
        "total_components": len(tree.components),
        "always_on_chars": always_on_chars,
        "always_on_max_chars": MONIKA_SURFACE.always_on_max_chars,
        "components": [
            {
                "rel_path": c.rel_path,
                "type": c.component_type.value,
                "checksum": c.checksum,
                "length": len(c.content),
            }
            for c in tree.components.values()
        ],
    }


@intelligence_router.get("/harness/library", response_model=HarnessLibraryResponse, tags=["Harness"])
@require_role(Role.VIEWER)
async def get_harness_library():
    """Retrieve all registered domain experience catalogs from the Domain Experience Library."""
    from monika.application.analysis.recursive_harness.service import get_harness_service

    lib = get_harness_service().library
    domains = await lib.list_domains_async()
    summary = []
    for d in domains:
        entries = await lib.list_entries_async(d)
        summary.append(
            {
                "domain": d,
                "total_runs": len(entries),
                "recent_runs": entries[-5:],
            }
        )

    return {
        "total_domains": len(domains),
        "domains": summary,
    }


@intelligence_router.post("/harness/cycle", response_model=HarnessCycleResponse, tags=["Harness"])
@require_role(Role.OPERATOR)
async def trigger_harness_cycle(request: Request, payload: Optional[HarnessCycleRequest] = None):
    """Trigger an autonomous recursive harnessing cycle (Propose -> Probe -> Contrastive Select -> Compose)."""
    from monika.application.analysis.recursive_harness.service import get_harness_service

    svc = get_harness_service()
    dom = payload.domain if payload and payload.domain else "METALS__VOLATILITY_EXPANSION"
    k = payload.k_candidates if payload else 2

    res = await svc.run_recursion_cycle_async(domain=dom, k_candidates=k)
    await broadcast_live_event(
        "harness_cycle_completed",
        {
            "run_id": res.run_id,
            "domain": res.domain,
            "chosen_candidate": res.selection.chosen_candidate_id,
            "was_modified": res.composition.was_modified,
            "composite_score": res.selection.composite_score,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "run_id": res.run_id,
        "domain": res.domain,
        "chosen_candidate": res.selection.chosen_candidate_id,
        "chosen_is_base": res.selection.chosen_is_base,
        "composite_score": res.selection.composite_score,
        "why": res.selection.why,
        "was_modified": res.composition.was_modified,
        "experience_recorded": res.experience_recorded,
        "summary": res.summary,
    }
