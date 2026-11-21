import json
import logging

from typing import Any

from monika.domain.ports.runtime_ports import extract_and_parse_json

BaseLLMClient = Any

logger = logging.getLogger("TradingAgent.PortfolioManager")


async def make_portfolio_decision(
    client: BaseLLMClient, symbol: str, risk_debate_states: dict, actual_risk_state: dict | None
) -> dict:
    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    base_directive = (
        "You are a balanced Portfolio Manager focused on capturing opportunities while managing risk.\n\n"
        "MANDATORY REJECTION CRITERIA (override ALL other reasoning):\n"
        "- If portfolio_heat_pct > 4.0%: approval=false, reason='Portfolio heat exceeds 4% limit'\n"
        "- If daily_drawdown_pct > 3.0%: approval=false, reason='Daily drawdown exceeds 3% limit'\n"
        "- If open_positions >= max_concurrent_positions (default 5): approval=false, reason='Position limit reached'\n"
        "- If daily_sl_count >= 3: approval=false, reason='Daily SL limit reached'\n\n"
        "RISK MULTIPLIER RULES:\n"
        "- Default: 1.0 (full size)\n"
        "- If VIX > 30: max 0.5\n"
        "- If 2+ correlated positions already open in same direction: max 0.5\n"
        "- If symbol has 3+ consecutive SL hits recently: max 0.25\n"
        "- If 2+ risk debate personas voted veto_trade=true: max 0.5\n\n"
        "IMPORTANT: Apply these rules STRICTLY using the numerical data in Portfolio State. "
        "Do NOT override rejection criteria based on subjective reasoning.\n\n"
        'Return JSON: {"approval": boolean, "recommended_risk_multiplier": float, "reason": string}'
    )
    sys_prompt = PromptCompiler.compile_role_system_prompt(
        base_directive,
        task_role="portfolio_manager_per_trade",
        client=client,
        force_anchor_for_capable=True,
    )
    user_msg = f"Symbol: {symbol}\nRisk Debates: {json.dumps(risk_debate_states, sort_keys=True)}\nPortfolio State: {json.dumps(actual_risk_state, sort_keys=True)}"

    schema = {
        "type": "object",
        "properties": {
            "reason": {"type": "string"},
            "recommended_risk_multiplier": {"type": "number"},
            "approval": {"type": "boolean"},
        },
        "required": ["reason", "recommended_risk_multiplier", "approval"],
    }

    try:
        resp = await client.generate_content(
            system_prompt=sys_prompt,
            user_message=user_msg,
            response_schema=schema,
            task_role="portfolio_manager_per_trade",
        )
        if not resp:
            raise ValueError("Empty response from LLM")
        data = extract_and_parse_json(resp) if isinstance(resp, str) else (resp if isinstance(resp, dict) else None)
        if not isinstance(data, dict):
            raise ValueError(f"Invalid JSON response format: {resp}")
        if "approval" not in data:
            data["approval"] = False
        if "recommended_risk_multiplier" not in data:
            data["recommended_risk_multiplier"] = 0.0
        if "reason" not in data:
            data["reason"] = "LLM portfolio decision"
        return data
    except Exception as e:
        logger.error(f"Failed to parse Portfolio Manager JSON: {e}")
        return {
            "approval": False,
            "recommended_risk_multiplier": 0.0,
            "reason": f"Fallback - Parse Error: {e}",
            "parse_error": True,
        }


async def evaluate_portfolio_impact(
    client: BaseLLMClient,
    proposal: dict,
    portfolio_state: dict | None = None,
    risk_debate_states: dict | None = None,
) -> dict:
    """
    Evaluates proposed trade impact on current portfolio.
    Guarantees fail-closed institutional protection if LLM or parsing fails.
    """
    symbol = proposal.get("symbol", "UNKNOWN") if isinstance(proposal, dict) else str(proposal)
    res = await make_portfolio_decision(
        client=client,
        symbol=symbol,
        risk_debate_states=risk_debate_states or {},
        actual_risk_state=portfolio_state or {},
    )
    if res.get("parse_error"):
        return {
            "approval": False,
            "recommended_risk_multiplier": 0.0,
            "reason": f"Fail-closed institutional protection: {res.get('reason', 'Portfolio Manager parse error')}",
            "parse_error": True,
        }
    return res
