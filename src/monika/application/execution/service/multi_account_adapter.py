# ==============================================================================
# File: execution/service/multi_account_adapter.py
# ==============================================================================

"""
Multi-Account Composite Broker Adapter & Trade Copier (Async).
Enables 1-to-N trade copying across multiple broker accounts (e.g. Master MT5 + Slave MT5/IBKR)
with proportional equity lot-sizing and parallel order dispatch.
"""

import asyncio
from collections import OrderedDict
import copy
from decimal import Decimal, ROUND_DOWN
import json
import logging
import math
from typing import Any, Dict, List, Optional

from monika.core.container import resolve_port
from monika.application.execution.effect_gate import AbortRequested
from monika.application.execution.service.submission_gateway import OrderSubmissionGateway
from monika.domain.execution.broker_plugin import OrderRequest, normalize_order_request
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution import BrokerPort
from monika.domain.ports.execution_store_port import ExecutionOrderStorePort
from monika.domain.risk.position_sizing import get_instrument_spec

logger = logging.getLogger("TradingAgent.MultiAccountAdapter")


class MultiAccountBrokerAdapter:
    """
    Composite broker adapter implementing 1-to-N multi-account trade replication.
    Orders sent to the master account are automatically mirrored proportionally
    to all registered slave accounts based on equity ratios.
    """

    def __init__(
        self,
        master_adapter: Optional[BrokerPort] = None,
        slaves: Optional[Dict[str, BrokerPort]] = None,
        min_lot: float = 0.01,
        max_lot: float = 50.0,
        **kwargs,
    ):
        self.master_adapter = master_adapter
        self.slaves: Dict[str, BrokerPort] = slaves or {}
        self.min_lot = min_lot
        self.max_lot = max_lot
        self.risk_gate = kwargs.get("risk_gate")
        self.effect_gate = kwargs.get("effect_gate")
        self.idempotency_guard = kwargs.get("idempotency_guard")
        self._ticket_correlations: OrderedDict[int, Dict[str, int]] = OrderedDict()

    def add_slave(self, account_id: str, adapter: BrokerPort) -> None:
        """Register a new slave copier account adapter."""
        self.slaves[account_id] = adapter
        logger.info(f"[MultiAccount] Registered slave account: {account_id}")

    def remove_slave(self, account_id: str) -> None:
        """Remove a slave copier account adapter."""
        if account_id in self.slaves:
            del self.slaves[account_id]
            logger.info(f"[MultiAccount] Removed slave account: {account_id}")

    def _ensure_master(self) -> BrokerPort:
        if self.master_adapter is None:
            raise RuntimeError("No master broker adapter configured in MultiAccountBrokerAdapter")
        return self.master_adapter

    async def get_tick(self, symbol: str) -> dict:
        """Fetch tick quote from the master account adapter."""
        master = self._ensure_master()
        return await master.get_tick(symbol)

    async def submit_order(self, order: Any, **kwargs) -> dict:
        """
        Execute order on master account, then replicate proportionally across all slaves.
        """
        master = self._ensure_master()
        req: OrderRequest = normalize_order_request(order)

        # 1. Execute on Master Account
        master_res = await asyncio.wait_for(master.submit_order(req, **kwargs), timeout=15.0)
        if not master_res.get("success"):
            logger.warning(
                f"[MultiAccount] Master order failed: {master_res.get('error')}. Skipping slave replication."
            )
            return master_res

        # If no slaves configured, return master response directly
        if not self.slaves:
            return master_res

        # Fail closed if ESTOP active before any slave order dispatch
        estop_err = OrderSubmissionGateway.check_estop()
        if estop_err:
            logger.error("[MultiAccount] Refusing slave replication: %s", estop_err)
            master_res["slaves_replicated"] = {
                acc_id: {"success": False, "error": f"ESTOP active (fail-closed): {estop_err}"}
                for acc_id in self.slaves
            }
            return master_res

        # 2. Compute proportional sizing and replicate to Slaves through fortress gates
        spec = get_instrument_spec(req.symbol)
        if spec is None or spec.lot_step <= 0:
            logger.error(f"[MultiAccount] Instrument spec unavailable for {req.symbol}; skipping slaves (fail-closed)")
            master_res["slaves_replicated"] = {
                acc_id: {"success": False, "error": f"Missing instrument spec for {req.symbol}"}
                for acc_id in self.slaves
            }
            return master_res

        try:
            master_info = await asyncio.wait_for(master.get_account_info(), timeout=10.0)
        except Exception as exc:
            logger.error(f"[MultiAccount] Master account query failed; skipping slave replication (fail-closed): {exc}")
            master_res["slaves_replicated"] = {
                acc_id: {"success": False, "error": f"Master account query failed: {exc}"} for acc_id in self.slaves
            }
            return master_res
        raw_master_eq = master_info.get("equity") or master_info.get("balance")
        if raw_master_eq is None or not math.isfinite(float(raw_master_eq)) or float(raw_master_eq) <= 0:
            logger.error("[MultiAccount] Master equity invalid/<=0; skipping slave replication (fail-closed)")
            return master_res
        master_equity_d = Decimal(str(raw_master_eq))
        master_ticket = master_res.get("ticket")
        lot_step_d = Decimal(str(spec.lot_step))
        min_lot_d = max(Decimal(str(self.min_lot)), Decimal(str(spec.min_lot)))
        max_lot_d = min(Decimal(str(self.max_lot)), Decimal(str(spec.max_lot)))

        guard = self.idempotency_guard or resolve_port("broker_gateway_port", BrokerGatewayPort).idempotency
        raw_entry_px = getattr(req, "price", None)
        entry_px_val = (
            float(raw_entry_px)
            if isinstance(raw_entry_px, (int, float))
            and not isinstance(raw_entry_px, bool)
            and math.isfinite(float(raw_entry_px))
            else 0.0
        )
        base_idem_key = guard.generate_key(
            symbol=req.symbol,
            direction=str(getattr(req, "direction", "") or getattr(req, "side", "")),
            entry_price=entry_px_val,
            proposal_id=f"master_{master_ticket}" if master_ticket is not None else req.comment,
        )

        replication_results: Dict[str, Any] = {}

        async def _record_slave_order_log(
            acc_id: str,
            slave_lot: float,
            res_dict: Dict[str, Any],
            approved_by: str,
        ) -> None:
            try:
                order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                await order_store.record_slave_order_log(
                    symbol=req.symbol,
                    params_json=json.dumps(
                        {
                            "account_id": acc_id,
                            "master_ticket": master_ticket,
                            "allocated_lot": slave_lot,
                            "direction": getattr(req, "direction", None) or getattr(req, "side", None),
                        }
                    ),
                    approved_by=approved_by,
                    result_json=json.dumps(res_dict),
                )
            except Exception as log_err:
                logger.debug(f"[MultiAccount] Slave OrderLog write skipped for {acc_id}: {log_err}")

        async def _replicate_to_slave(acc_id: str, slave_adapter: BrokerPort):
            slave_idem_key = f"{base_idem_key}:slave:{acc_id}"
            lock_acquired = False
            lock_settled = False
            try:
                slave_info = await asyncio.wait_for(slave_adapter.get_account_info(), timeout=10.0)
                raw_slave_eq = slave_info.get("equity") or slave_info.get("balance")
                if raw_slave_eq is None or not math.isfinite(float(raw_slave_eq)) or float(raw_slave_eq) <= 0:
                    return acc_id, {"success": False, "error": "Slave equity invalid/<=0 (fail-closed)"}
                free_margin = slave_info.get("free_margin")
                if free_margin is not None and (not math.isfinite(float(free_margin)) or float(free_margin) <= 0):
                    return acc_id, {"success": False, "error": "Slave free_margin <= 0 (fail-closed)"}

                slave_equity_d = Decimal(str(raw_slave_eq))
                ratio_d = slave_equity_d / master_equity_d
                raw_slave_lot_d = Decimal(str(req.volume)) * ratio_d
                floored_lot_d = (
                    (raw_slave_lot_d / lot_step_d).to_integral_value(rounding=ROUND_DOWN) * lot_step_d
                ).quantize(lot_step_d, rounding=ROUND_DOWN)
                if floored_lot_d < min_lot_d:
                    return acc_id, {
                        "success": False,
                        "error": f"Slave lot {floored_lot_d} < min_lot {min_lot_d} (fail-closed, no round-up)",
                    }
                slave_lot = float(min(max_lot_d, floored_lot_d))

                # RiskGate & margin checks (fail-closed when paused or margin insufficient)
                if self.risk_gate is not None:
                    if hasattr(self.risk_gate, "check_slave_limits"):
                        allowed, reason = await self.risk_gate.check_slave_limits(
                            account_id=acc_id,
                            symbol=req.symbol,
                            volume=slave_lot,
                            slave_info=slave_info,
                        )
                        if not allowed:
                            return acc_id, {"success": False, "error": f"Slave RiskGate rejected: {reason}"}
                    else:
                        if getattr(self.risk_gate, "trading_paused", False):
                            return acc_id, {
                                "success": False,
                                "error": "Slave RiskGate trading_paused=True (fail-closed)",
                            }
                        ks_cb = getattr(self.risk_gate, "_kill_switch_callback", None)
                        if callable(ks_cb) and ks_cb():
                            return acc_id, {
                                "success": False,
                                "error": "Slave RiskGate kill_switch active (fail-closed)",
                            }
                        lev_raw = slave_info.get("leverage")
                        if lev_raw is not None:
                            if not math.isfinite(float(lev_raw)) or float(lev_raw) <= 0:
                                return acc_id, {"success": False, "error": "Slave leverage <= 0 (fail-closed)"}
                            ref_px = getattr(req, "price", None) or master_res.get("price")
                            if (
                                ref_px is not None
                                and math.isfinite(float(ref_px))
                                and float(ref_px) > 0
                                and free_margin is not None
                            ):
                                est_margin = (
                                    Decimal(str(ref_px)) * Decimal(str(slave_lot)) * Decimal(str(spec.contract_size))
                                ) / Decimal(str(lev_raw))
                                if est_margin > Decimal(str(free_margin)):
                                    return acc_id, {
                                        "success": False,
                                        "error": f"Slave margin {est_margin:.2f} > free_margin {free_margin} (fail-closed)",
                                    }

                lock_acquired, reject_msg = await guard.acquire_lock(
                    key=slave_idem_key,
                    symbol=req.symbol,
                    direction=str(getattr(req, "direction", "") or getattr(req, "side", "")),
                )
                if not lock_acquired:
                    return acc_id, {"success": False, "error": f"Slave IdempotencyGuard blocked: {reject_msg}"}

                slave_req = copy.deepcopy(req)
                slave_req.volume = slave_lot
                tag = f"Copy:{master_ticket}" if master_ticket is not None else f"Copy:{req.comment or 'Monika'}"
                slave_req.comment = tag[:31]

                async def _dispatch_slave_order() -> dict:
                    return await asyncio.wait_for(slave_adapter.submit_order(slave_req, **kwargs), timeout=15.0)

                if self.effect_gate is not None:
                    res = await self.effect_gate.admit(
                        _dispatch_slave_order,
                        context_name=f"slave_copy:{acc_id}:{req.symbol}",
                    )
                else:
                    res = await _dispatch_slave_order()

                slave_ticket = res.get("ticket")
                if res.get("success") and master_ticket is not None and slave_ticket is not None:
                    m_key = int(master_ticket)
                    self._ticket_correlations.setdefault(m_key, {})[acc_id] = int(slave_ticket)
                    self._ticket_correlations.move_to_end(m_key)
                    while len(self._ticket_correlations) > 1000:
                        self._ticket_correlations.popitem(last=False)

                outcome = {
                    "success": res.get("success", False),
                    "ticket": slave_ticket,
                    "allocated_lot": slave_lot,
                    "price": res.get("price"),
                    "error": res.get("error"),
                }
                lock_settled = True
                if outcome["success"]:
                    await guard.mark_completed(
                        slave_idem_key, ticket=int(slave_ticket) if slave_ticket is not None else None
                    )
                else:
                    from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

                    if OrderSubmissionGateway.is_ambiguous_result(res):
                        await OrderSubmissionGateway.mark_idempotency_ambiguous(
                            guard, slave_idem_key, str(outcome.get("error") or "Ambiguous slave outcome")
                        )
                    else:
                        await guard.mark_failed(
                            slave_idem_key, error=str(outcome.get("error") or "Slave order rejected")
                        )
                await _record_slave_order_log(
                    acc_id,
                    slave_lot,
                    outcome,
                    "risk_gate" if self.risk_gate is not None else "multi_account_adapter",
                )
                return acc_id, outcome
            except AbortRequested as abort_err:
                lock_settled = True
                rel_fn = getattr(guard, "release_if_unsettled", None)
                if callable(rel_fn):
                    import inspect as _inspect

                    rel_res = rel_fn(slave_idem_key)
                    if _inspect.isawaitable(rel_res):
                        await rel_res
                else:
                    await guard.release_lock(slave_idem_key)
                err_outcome = {"success": False, "error": f"Slave EffectGate aborted: {abort_err}"}
                await _record_slave_order_log(acc_id, 0.0, err_outcome, "REJECTED")
                return acc_id, err_outcome
            except Exception as e:
                if lock_acquired and not lock_settled:
                    lock_settled = True
                    from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

                    await OrderSubmissionGateway.mark_idempotency_ambiguous(
                        guard, slave_idem_key, f"Slave dispatch exception: {e}"
                    )
                logger.error(f"[MultiAccount] Error copying to slave {acc_id}: {e}")
                return acc_id, {"success": False, "error": str(e)}
            finally:
                if lock_acquired and not lock_settled:
                    from monika.application.execution.service.submission_gateway import OrderSubmissionGateway

                    await OrderSubmissionGateway.mark_idempotency_ambiguous(
                        guard, slave_idem_key, "Slave dispatch cancelled or interrupted"
                    )

        tasks = [_replicate_to_slave(acc_id, adapter) for acc_id, adapter in list(self.slaves.items())]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        for acc_id, res in results:
            replication_results[acc_id] = res

        master_res["slaves_replicated"] = replication_results
        return master_res

    async def cancel_order(self, client_order_id: str) -> bool:
        """Cancel order across master and all slave accounts."""
        master = self._ensure_master()
        results = [await master.cancel_order(client_order_id)]
        for slave in list(self.slaves.values()):
            results.append(await slave.cancel_order(client_order_id))
        return any(results)

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Modify pending order on master and replicate term changes to slave accounts."""
        master = self._ensure_master()
        master_res = await master.modify_pending_order(
            ticket_or_id,
            price=price,
            sl=sl,
            tp=tp,
            expiration_utc=expiration_utc,
        )
        for slave in list(self.slaves.values()):
            await slave.modify_pending_order(
                ticket_or_id,
                price=price,
                sl=sl,
                tp=tp,
                expiration_utc=expiration_utc,
            )
        return dict(master_res)

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        """Return aggregated active orders across all accounts."""
        master = self._ensure_master()
        all_orders = []
        master_orders = await master.get_orders(symbol)
        for o in master_orders:
            o_tagged = dict(o)
            o_tagged["account_role"] = "master"
            all_orders.append(o_tagged)

        for acc_id, slave in list(self.slaves.items()):
            try:
                slave_orders = await slave.get_orders(symbol)
                for so in slave_orders:
                    so_tagged = dict(so)
                    so_tagged["account_role"] = f"slave_{acc_id}"
                    all_orders.append(so_tagged)
            except Exception as e:
                logger.debug(f"[MultiAccount] Could not fetch orders from slave {acc_id}: {e}")

        return all_orders

    async def get_positions(self) -> List[dict]:
        """Return aggregated open positions across master and slaves."""
        master = self._ensure_master()
        all_positions = []
        master_pos = await master.get_positions()
        for p in master_pos:
            p_tagged = dict(p)
            p_tagged["account_role"] = "master"
            all_positions.append(p_tagged)

        for acc_id, slave in list(self.slaves.items()):
            try:
                slave_pos = await slave.get_positions()
                for sp in slave_pos:
                    sp_tagged = dict(sp)
                    sp_tagged["account_role"] = f"slave_{acc_id}"
                    all_positions.append(sp_tagged)
            except Exception as e:
                logger.debug(f"[MultiAccount] Could not fetch positions from slave {acc_id}: {e}")

        return all_positions

    async def get_account_info(self) -> dict:
        """
        Return consolidated multi-account financial summary and per-account breakdown.
        """
        master = self._ensure_master()
        master_info = await master.get_account_info()

        total_balance = float(master_info.get("balance", 0.0))
        total_equity = float(master_info.get("equity", 0.0))
        total_margin = float(master_info.get("margin", 0.0))
        total_free_margin = float(master_info.get("free_margin", 0.0))

        accounts_detail = {
            "master": master_info,
        }

        slaves_snapshot = list(self.slaves.items())
        for acc_id, slave in slaves_snapshot:
            try:
                s_info = await slave.get_account_info()
                accounts_detail[f"slave_{acc_id}"] = s_info
                total_balance += float(s_info.get("balance", 0.0))
                total_equity += float(s_info.get("equity", 0.0))
                total_margin += float(s_info.get("margin", 0.0))
                total_free_margin += float(s_info.get("free_margin", 0.0))
            except Exception as e:
                accounts_detail[f"slave_{acc_id}"] = {"error": str(e)}

        return {
            "is_multi_account": True,
            "total_accounts": 1 + len(slaves_snapshot),
            "balance": round(total_balance, 2),
            "equity": round(total_equity, 2),
            "margin": round(total_margin, 2),
            "free_margin": round(total_free_margin, 2),
            "leverage": master_info.get("leverage", 100.0),
            "accounts": accounts_detail,
        }

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> dict:
        """Close position on master account and only its correlated slave positions."""
        master = self._ensure_master()
        master_res = await master.close_position(ticket, lots)

        correlated_map = self._ticket_correlations.get(int(ticket), {})
        copy_tag = f"Copy:{ticket}"
        slave_close_tasks = []
        for acc_id, slave in list(self.slaves.items()):

            async def _close_slave(slv: BrokerPort, aid: str) -> None:
                try:
                    mapped_ticket = correlated_map.get(aid)
                    if mapped_ticket is not None:
                        await slv.close_position(mapped_ticket, lots)
                        return
                    positions = await slv.get_positions()
                    for p in positions:
                        p_ticket = p.get("ticket")
                        p_comment = str(p.get("comment") or "")
                        if p_ticket and copy_tag in p_comment:
                            await slv.close_position(p_ticket, lots)
                except Exception as e:
                    logger.error(f"[MultiAccount] Error closing correlated slave {aid} position: {e}")

            slave_close_tasks.append(_close_slave(slave, acc_id))
        if slave_close_tasks:
            await asyncio.gather(*slave_close_tasks, return_exceptions=True)

        if master_res.get("success") and lots is None:
            self._ticket_correlations.pop(int(ticket), None)
        return master_res

    async def close_all_positions(self, comment: str = "KillSwitch") -> dict:
        """
        Emergency kill-switch: Concurrently closes all positions on master and ALL slaves.
        """
        master = self._ensure_master()
        tasks = [master.close_all_positions(comment)]
        for slave in list(self.slaves.values()):
            tasks.append(slave.close_all_positions(comment))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        total_closed = 0
        total_failed = 0
        all_errors = []

        for r in results:
            if isinstance(r, dict):
                total_closed += r.get("closed", 0)
                total_failed += r.get("failed", 0)
                all_errors.extend(r.get("errors", []))
            elif isinstance(r, Exception):
                total_failed += 1
                all_errors.append(str(r))

        return {
            "closed": total_closed,
            "failed": total_failed,
            "errors": all_errors,
            "status": "multi_account_kill_switch_completed",
        }
