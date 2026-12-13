"""
LangGraph DAG Topology & Cycle Span Graph Builder for Dashboard Observability Routes.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def build_graph_state_for_cycle(cycle_id: Optional[str] = None, symbol: Optional[str] = None) -> Dict[str, Any]:
    """
    Construct the LangGraph DAG topology state with node statuses, execution durations,
    token consumption, inputs, and payloads for the frontend visualizer.
    """
    from monika.core.telemetry.tracing.exporters import global_trace_store

    discovered_cycles: List[str] = []
    seen: set[str] = set()
    for s in reversed(global_trace_store._spans):
        cid = s.attributes.get("cycle_id") or (
            s.name.split("cycle:")[-1] if s.kind == "cycle" and ":" in s.name else None
        )
        if cid and cid not in seen:
            seen.add(cid)
            discovered_cycles.append(cid)

    target_cycle = cycle_id if cycle_id else (discovered_cycles[0] if discovered_cycles else "cycle-standby")

    cycle_spans = [
        s
        for s in global_trace_store._spans
        if s.attributes.get("cycle_id") == target_cycle
        or s.trace_id == target_cycle
        or (s.kind == "cycle" and target_cycle in s.name)
    ]

    available_cycles = [
        {"cycle_id": cid, "label": f"Cycle #{cid.split('-')[-1] if '-' in cid else cid[:12]}", "status": "completed"}
        for cid in discovered_cycles
    ]
    if not available_cycles:
        available_cycles = [{"cycle_id": "cycle-standby", "label": "Pipeline Standby (Ready)", "status": "idle"}]

    def find_span(aliases: List[str]) -> Any:
        for s in cycle_spans:
            if s.kind == "node":
                node_name = s.attributes.get("node_name") or s.name.replace("node:", "")
                if node_name in aliases or s.name in aliases or any(s.name == f"node:{a}" for a in aliases):
                    return s
        for s in cycle_spans:
            node_name = s.attributes.get("node_name") or s.name.replace("node:", "")
            if node_name in aliases or s.name in aliases or any(s.name == f"node:{a}" for a in aliases):
                return s
        return None

    s_prefetch = find_span(["node:data_gathering", "data_gathering", "node:prefetch_data", "prefetch_data"])
    s_fund = find_span(
        ["node:fundamental_analysis", "fundamental_analysis", "node:fundamental_brief", "fundamental_brief"]
    )
    s_asset = find_span(["node:per_asset_analysis", "per_asset_analysis"])
    s_bull = find_span(["node:bull_advocate", "bull_advocate", "bull_thesis"])
    s_bear = find_span(["node:bear_dissent", "bear_dissent", "bear_thesis"])
    s_judge = find_span(["node:debate_judge", "debate_judge", "adjudicator", "node:debate", "debate"])
    s_reflect = find_span(["node:reflection", "reflection", "reflection_node"])
    s_risk = find_span(["node:risk_gate", "risk_gate"])
    s_exec = find_span(["node:execution", "execution"])

    span_map = {
        "prefetch_data": s_prefetch,
        "fundamental_brief": s_fund,
        "per_asset_analysis": s_asset,
        "bull_advocate": s_bull,
        "bear_dissent": s_bear,
        "debate_judge": s_judge,
        "reflection": s_reflect,
        "risk_gate": s_risk,
        "execution": s_exec,
    }

    symbol_set: set[str] = set()
    if s_asset and s_asset.attributes.get("output_payload"):
        payload = s_asset.attributes.get("output_payload")
        if isinstance(payload, dict):
            if "per_asset" in payload and isinstance(payload["per_asset"], dict):
                symbol_set.update(payload["per_asset"].keys())
            if "decisions" in payload and isinstance(payload["decisions"], dict):
                symbol_set.update(payload["decisions"].keys())
            if "symbols" in payload and isinstance(payload["symbols"], list):
                symbol_set.update(payload["symbols"])
    for s in cycle_spans:
        sym = s.attributes.get("symbol")
        if sym and isinstance(sym, str):
            symbol_set.add(sym.strip().upper())
        syms = s.attributes.get("symbols")
        if syms and isinstance(syms, list):
            for item in syms:
                if isinstance(item, str):
                    symbol_set.add(item.strip().upper())

    if not symbol_set:
        symbol_set.update(["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"])

    available_symbols = sorted(list(symbol_set))
    filter_sym = symbol.strip().upper() if symbol and symbol.strip().upper() in available_symbols else None

    node_sequence = [
        "prefetch_data",
        "fundamental_brief",
        "per_asset_analysis",
        "bull_advocate",
        "bear_dissent",
        "debate_judge",
        "reflection",
        "risk_gate",
        "execution",
    ]
    has_downstream_ran: Dict[str, bool] = {}
    downstream_active = False
    for nid in reversed(node_sequence):
        has_downstream_ran[nid] = downstream_active
        sp = span_map.get(nid)
        if sp is not None and sp.end_time:
            downstream_active = True

    has_running_node = any(s.kind in ("node", "cycle") and not s.end_time for s in cycle_spans)
    cycle_finished = (not has_running_node) and (
        any(s.kind == "cycle" and s.end_time for s in cycle_spans)
        or (s_exec is not None and bool(s_exec.end_time))
        or (s_risk is not None and s_risk.status == "ERROR" and bool(s_risk.end_time))
    )

    def get_node_tokens(node_id: str, node_span_obj: Any, filter_sym_val: Optional[str] = None) -> Dict[str, Any]:
        in_tok = node_span_obj.attributes.get("input_tokens", 0)
        out_tok = node_span_obj.attributes.get("output_tokens", 0)
        cost = node_span_obj.attributes.get("cost_usd", 0.0)
        child_llm_spans = [s for s in cycle_spans if s.parent_span_id == node_span_obj.span_id and s.kind == "llm"]

        if filter_sym_val and node_id in ("per_asset_analysis", "bull_advocate", "bear_dissent", "debate_judge"):
            payload = node_span_obj.attributes.get("output_payload")
            if isinstance(payload, dict):
                per_asset_info = payload.get("per_asset", {}).get(filter_sym_val)
                if isinstance(per_asset_info, dict) and "token_usage" in per_asset_info:
                    tu = per_asset_info["token_usage"]
                    if isinstance(tu, dict):
                        in_tok = int(tu.get("input_tokens", 0) or 0)
                        out_tok = int(tu.get("output_tokens", 0) or 0)
                        cost = float(tu.get("cost_usd", 0.0) or 0.0)
            sym_child = [s for s in child_llm_spans if s.attributes.get("symbol") == filter_sym_val]
            if sym_child:
                child_llm_spans = sym_child

        if child_llm_spans:
            child_in = sum(s.attributes.get("input_tokens", 0) for s in child_llm_spans)
            child_out = sum(s.attributes.get("output_tokens", 0) for s in child_llm_spans)
            child_cost = sum(s.attributes.get("cost_usd", 0.0) for s in child_llm_spans)
            if in_tok == 0 and out_tok == 0:
                in_tok, out_tok, cost = child_in, child_out, child_cost
            else:
                in_tok = max(in_tok, child_in)
                out_tok = max(out_tok, child_out)
                cost = max(cost, child_cost)

        return {"input": in_tok, "output": out_tok, "total": in_tok + out_tok, "cost_usd": round(cost, 6)}

    def resolve_node(node_id: str, name: str, stage: str, span_obj: Any) -> Dict[str, Any]:
        if not span_obj:
            if cycle_finished and (has_downstream_ran.get(node_id, False) or node_id in ("execution", "risk_gate")):
                skip_reason = f"Skipped in this cycle ({name})"
                if node_id in ("bull_advocate", "bear_dissent", "debate_judge"):
                    skip_reason = "Skipped: No actionable trades qualified for dialectic debate"
                elif node_id == "execution":
                    skip_reason = "Skipped: No trade proposals approved by Risk Gate"
                return {
                    "id": node_id,
                    "name": name,
                    "stage": stage,
                    "status": "skipped",
                    "duration_ms": 0.0,
                    "tokens": {"input": 0, "output": 0, "total": 0, "cost_usd": 0.0},
                    "input_summary": skip_reason,
                    "output_payload": {"status": "skipped", "reason": skip_reason},
                    "started_at": None,
                    "completed_at": None,
                    "error": None,
                }
            return {
                "id": node_id,
                "name": name,
                "stage": stage,
                "status": "pending",
                "duration_ms": 0.0,
                "tokens": {"input": 0, "output": 0, "total": 0, "cost_usd": 0.0},
                "input_summary": f"Pending {name} execution",
                "output_payload": None,
                "started_at": None,
                "completed_at": None,
                "error": None,
            }

        if span_obj.attributes.get("is_skipped") is True:
            status = "skipped"
        elif span_obj.status == "ERROR" or span_obj.error:
            status = "failed"
        elif not span_obj.end_time:
            status = "running"
        else:
            status = "done"

        duration = round(span_obj.duration_ms, 1) if span_obj.duration_ms else 0.0
        tokens = get_node_tokens(node_id, span_obj, filter_sym_val=filter_sym)
        input_sum = span_obj.attributes.get("input_summary") or f"{name} execution ({status})"
        output_data = span_obj.attributes.get("output_payload")

        if filter_sym and status == "done":
            if node_id == "per_asset_analysis" and isinstance(output_data, dict):
                per_asset_map = output_data.get("per_asset", {})
                decisions_map = output_data.get("decisions", {})
                if isinstance(per_asset_map, dict) and filter_sym in per_asset_map:
                    output_data = {
                        "symbol": filter_sym,
                        "data": per_asset_map[filter_sym],
                        "total_evaluated_assets": len(per_asset_map),
                    }
                elif isinstance(decisions_map, dict) and filter_sym in decisions_map:
                    output_data = {
                        "symbol": filter_sym,
                        "data": {"decision": decisions_map[filter_sym]},
                        "total_evaluated_assets": len(decisions_map),
                    }
            elif node_id in ("bull_advocate", "bear_dissent", "debate_judge") and isinstance(output_data, dict):
                trades = output_data.get("actionable_trades", [])
                theses = output_data.get("asset_theses", {})
                deb_states = output_data.get("debate_states", {})
                sym_list = output_data.get("symbols", [])
                sym_debated = (
                    any(
                        (isinstance(t, dict) and t.get("symbol") == filter_sym)
                        or (isinstance(t, (list, tuple)) and len(t) > 0 and t[0] == filter_sym)
                        for t in trades
                    )
                    or (isinstance(theses, dict) and filter_sym in theses)
                    or (isinstance(deb_states, dict) and filter_sym in deb_states)
                    or (isinstance(sym_list, list) and filter_sym in sym_list)
                )
                if not sym_debated:
                    status = "skipped"
                    input_sum = f"Skipped: {filter_sym} did not meet confidence threshold for debate"
                    output_data = {"status": "skipped", "symbol": filter_sym, "reason": input_sum}
            elif node_id == "risk_gate" and isinstance(output_data, dict):
                evals = output_data.get("evaluated_trades", [])
                app_syms = output_data.get("approved_symbols", [])
                sym_evals = [t for t in evals if isinstance(t, dict) and t.get("symbol") == filter_sym]
                if sym_evals:
                    output_data = {"symbol": filter_sym, "evaluated_trades": sym_evals}
                elif isinstance(app_syms, list) and filter_sym in app_syms:
                    output_data = {"symbol": filter_sym, "evaluated_trades": [{"symbol": filter_sym, "approved": True}]}
                elif evals or app_syms:
                    status = "skipped"
                    input_sum = f"Skipped: No trades evaluated for {filter_sym}"
                    output_data = {"status": "skipped", "symbol": filter_sym, "reason": input_sum}
            elif node_id == "execution" and isinstance(output_data, dict):
                execs = output_data.get("executed_orders", [])
                sym_execs = [o for o in execs if o.get("symbol") == filter_sym]
                if sym_execs:
                    output_data = {"symbol": filter_sym, "executed_orders": sym_execs}
                else:
                    status = "skipped"
                    input_sum = f"Skipped: No orders executed for {filter_sym}"
                    output_data = {"status": "skipped", "symbol": filter_sym, "reason": input_sum}

        if not output_data and status == "done":
            output_data = {"status": "completed", "node": node_id}

        return {
            "id": node_id,
            "name": name,
            "stage": stage,
            "status": status,
            "duration_ms": duration,
            "tokens": tokens,
            "input_summary": input_sum,
            "output_payload": output_data,
            "started_at": span_obj.start_time,
            "completed_at": span_obj.end_time,
            "error": span_obj.error,
        }

    nodes = [
        resolve_node("prefetch_data", "Prefetch Data", "prefetch", s_prefetch),
        resolve_node("fundamental_brief", "Fundamental Brief", "stage1", s_fund),
        resolve_node("per_asset_analysis", "Per-Asset Analysis", "stage2", s_asset),
        resolve_node("bull_advocate", "Bull Advocate", "debate", s_bull),
        resolve_node("bear_dissent", "Bear Dissent", "debate", s_bear),
        resolve_node("debate_judge", "Debate Judge", "debate", s_judge),
        resolve_node("reflection", "Reflection & Learning", "reflection", s_reflect),
        resolve_node("risk_gate", "Risk Gate", "risk", s_risk),
        resolve_node("execution", "Execution Service", "execution", s_exec),
    ]
    edges = [
        {"from": "prefetch_data", "to": "fundamental_brief"},
        {"from": "fundamental_brief", "to": "per_asset_analysis"},
        {"from": "per_asset_analysis", "to": "bull_advocate"},
        {"from": "per_asset_analysis", "to": "bear_dissent"},
        {"from": "bull_advocate", "to": "debate_judge"},
        {"from": "bear_dissent", "to": "debate_judge"},
        {"from": "debate_judge", "to": "reflection"},
        {"from": "reflection", "to": "risk_gate"},
        {"from": "risk_gate", "to": "execution"},
    ]

    total_duration = sum(n["duration_ms"] for n in nodes)
    total_tokens_in = sum(n["tokens"]["input"] for n in nodes)
    total_tokens_out = sum(n["tokens"]["output"] for n in nodes)
    total_cost = sum(n["tokens"]["cost_usd"] for n in nodes)

    statuses = [n["status"] for n in nodes]
    if "failed" in statuses:
        overall_status = "failed"
    elif "running" in statuses:
        overall_status = "running"
    elif all(st in ("done", "skipped") for st in statuses):
        overall_status = "completed"
    elif all(st == "pending" for st in statuses):
        overall_status = "idle" if target_cycle == "cycle-standby" else "pending"
    else:
        overall_status = "completed" if cycle_finished else "running"

    started_nodes = [n["started_at"] for n in nodes if n.get("started_at")]
    completed_nodes = [n["completed_at"] for n in nodes if n.get("completed_at")]
    started_at = started_nodes[0] if started_nodes else None
    completed_at = completed_nodes[-1] if (overall_status in ("completed", "failed") and completed_nodes) else None

    if target_cycle and not any(c["cycle_id"] == target_cycle for c in available_cycles):
        available_cycles.insert(
            0,
            {
                "cycle_id": target_cycle,
                "label": f"Cycle #{target_cycle.split('-')[-1] if '-' in target_cycle else target_cycle[:12]}",
                "status": overall_status,
            },
        )

    return {
        "cycle_id": target_cycle,
        "status": overall_status,
        "started_at": started_at,
        "completed_at": completed_at,
        "total_duration_ms": round(total_duration, 1),
        "total_tokens": {
            "input": total_tokens_in,
            "output": total_tokens_out,
            "total": total_tokens_in + total_tokens_out,
            "cost_usd": round(total_cost, 6),
        },
        "available_cycles": available_cycles,
        "available_symbols": available_symbols,
        "selected_symbol": filter_sym,
        "nodes": nodes,
        "edges": edges,
    }
