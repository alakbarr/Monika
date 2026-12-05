"""CI Exhaustive 3-Class Route Classification Contract Test for `monika_api` Gateway."""

from __future__ import annotations

from monika.core.security.api_route_policy import (
    API_CLASS_HARD_DENIED,
    API_CLASS_MUTATE_HITL,
    API_CLASS_READ_SAFE,
    DANGEROUS_SEGMENTS,
    classify_api_route,
)
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


def test_every_fastapi_route_is_exhaustively_classified_and_segment_safe() -> None:
    """Every OpenAPI endpoint MUST belong to HARD_DENIED, MUTATE_HITL_ALLOW, or READ_SAFE with zero UNCLASSIFIED drift."""
    app = assemble_unified_dashboard_app()
    spec = app.openapi()
    paths = spec.get("paths") or {}
    assert len(paths) >= 150, f"Expected full FastAPI route catalog, got only {len(paths)} paths"

    seen_routes: list[tuple[str, str, str]] = []
    unclassified: list[str] = []
    dangerous_leaks: list[str] = []

    for path, ops in sorted(paths.items()):
        if not isinstance(ops, dict):
            continue
        for method in sorted(ops.keys()):
            m_up = str(method).upper()
            if m_up not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue
            decision = classify_api_route(m_up, str(path))
            seen_routes.append((m_up, str(path), decision.policy_class))
            if decision.policy_class not in (API_CLASS_READ_SAFE, API_CLASS_MUTATE_HITL, API_CLASS_HARD_DENIED):
                unclassified.append(f"{m_up} {path} -> {decision.policy_class} ({decision.reason})")
            if decision.policy_class in (API_CLASS_READ_SAFE, API_CLASS_MUTATE_HITL):
                segs = {s.lower() for s in str(path).strip("/").split("/") if s}
                bad = segs & DANGEROUS_SEGMENTS
                if bad:
                    dangerous_leaks.append(
                        f"{m_up} {path} -> {decision.policy_class} has dangerous segment {sorted(bad)}"
                    )

    assert not unclassified, "Unclassified FastAPI routes detected (update api_route_policy.py):\n" + "\n".join(
        unclassified
    )
    assert not dangerous_leaks, "Dangerous route segment exposed in allowlist:\n" + "\n".join(dangerous_leaks)
    assert len(seen_routes) >= 220

    # Key segment edge-cases: /api/v1/skills MUST NOT be false-blocked as "kill"
    assert classify_api_route("GET", "/api/v1/skills").policy_class == API_CLASS_READ_SAFE
    assert classify_api_route("POST", "/api/v1/kill").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/resume").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/missions/m1/approve-profile").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/missions/m1/reject-profile").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("POST", "/api/v1/actions/approve-trade/t1").policy_class == API_CLASS_HARD_DENIED
    assert classify_api_route("GET", "/api/v1/credentials/env").policy_class == API_CLASS_HARD_DENIED
