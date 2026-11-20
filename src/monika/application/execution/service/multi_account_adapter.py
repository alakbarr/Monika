# ==============================================================================
# File: execution/service/multi_account_adapter.py
# ==============================================================================

"""
Multi-Account Composite Broker Adapter & Trade Copier (Async).
Enables 1-to-N trade copying across multiple broker accounts (e.g. Master MT5 + Slave MT5/IBKR)
with proportional equity lot-sizing and parallel order dispatch.
"""

import asyncio
import copy
from decimal import Decimal, ROUND_DOWN
import logging
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.domain.execution.broker_plugin import OrderRequest, normalize_order_request
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter

logger = logging.getLogger("TradingAgent.MultiAccountAdapter")


class MultiAccountBrokerAdapter(BrokerAdapter):
    """
    Composite broker adapter implementing 1-to-N multi-account trade replication.
    Orders sent to the master account are automatically mirrored proportionally
    to all registered slave accounts based on equity ratios.
    """

    def __init__(
        self,
        master_adapter: Optional[BrokerAdapter] = None,
        slaves: Optional[Dict[str, BrokerAdapter]] = None,
        min_lot: float = 0.01,
        max_lot: float = 50.0,
        **kwargs,
    ):
        self.master_adapter = master_adapter
        self.slaves: Dict[str, BrokerAdapter] = slaves or {}
        self.min_lot = min_lot
        self.max_lot = max_lot
        self.risk_gate = kwargs.get("risk_gate")
        self._ticket_correlations: Dict[int, Dict[str, int]] = {}

    def add_slave(self, account_id: str, adapter: BrokerAdapter) -> None:
        """Register a new slave copier account adapter."""
        self.slaves[account_id] = adapter
        logger.info(f"[MultiAccount] Registered slave account: {account_id}")

    def remove_slave(self, account_id: str) -> None:
        """Remove a slave copier account adapter."""
        if account_id in self.slaves:
            del self.slaves[account_id]
            logger.info(f"[MultiAccount] Removed slave account: {account_id}")

    def _ensure_master(self) -> BrokerAdapter:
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
        master_res = await master.submit_order(req, **kwargs)
        if not master_res.get("success"):
            logger.warning(
                f"[MultiAccount] Master order failed: {master_res.get('error')}. Skipping slave replication."
            )
            return master_res

        # If no slaves configured, return master response directly
        if not self.slaves:
            return master_res

        # 2. Compute proportional sizing and replicate to Slaves concurrently
        master_info = await master.get_account_info()
        raw_master_eq = master_info.get("equity") or master_info.get("balance")
        if raw_master_eq is None or float(raw_master_eq) <= 0:
            logger.error("[MultiAccount] Master equity invalid/<=0; skipping slave replication (fail-closed)")
            return master_res
        master_equity_d = Decimal(str(raw_master_eq))
        master_ticket = master_res.get("ticket")
        lot_step_d = Decimal("0.01")
        min_lot_d = Decimal(str(self.min_lot))
        max_lot_d = Decimal(str(self.max_lot))

        replication_results: Dict[str, Any] = {}

        async def _replicate_to_slave(acc_id: str, slave_adapter: BrokerAdapter):
            try:
                slave_info = await slave_adapter.get_account_info()
                raw_slave_eq = slave_info.get("equity") or slave_info.get("balance")
                if raw_slave_eq is None or float(raw_slave_eq) <= 0:
                    return acc_id, {"success": False, "error": "Slave equity invalid/<=0 (fail-closed)"}
                free_margin = slave_info.get("free_margin")
                if free_margin is not None and float(free_margin) <= 0:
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

                if self.risk_gate is not None and hasattr(self.risk_gate, "check_slave_limits"):
                    allowed, reason = await self.risk_gate.check_slave_limits(
                        account_id=acc_id,
                        symbol=req.symbol,
                        volume=slave_lot,
                        slave_info=slave_info,
                    )
                    if not allowed:
                        return acc_id, {"success": False, "error": f"Slave RiskGate rejected: {reason}"}

                slave_req = copy.deepcopy(req)
                slave_req.volume = slave_lot
                tag = f"Copy:{master_ticket}" if master_ticket is not None else f"Copy:{req.comment or 'Monika'}"
                slave_req.comment = tag[:31]

                res = await slave_adapter.submit_order(slave_req, **kwargs)
                slave_ticket = res.get("ticket")
                if res.get("success") and master_ticket is not None and slave_ticket is not None:
                    if len(self._ticket_correlations) > 1000:
                        for old_k in list(self._ticket_correlations.keys())[:500]:
                            self._ticket_correlations.pop(old_k, None)
                    self._ticket_correlations.setdefault(int(master_ticket), {})[acc_id] = int(slave_ticket)
                return acc_id, {
                    "success": res.get("success", False),
                    "ticket": slave_ticket,
                    "allocated_lot": slave_lot,
                    "price": res.get("price"),
                    "error": res.get("error"),
                }
            except Exception as e:
                logger.error(f"[MultiAccount] Error copying to slave {acc_id}: {e}")
                return acc_id, {"success": False, "error": str(e)}

        tasks = [_replicate_to_slave(acc_id, adapter) for acc_id, adapter in self.slaves.items()]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        for acc_id, res in results:
            replication_results[acc_id] = res

        master_res["slaves_replicated"] = replication_results
        return master_res

    async def cancel_order(self, client_order_id: str) -> bool:
        """Cancel order across master and all slave accounts."""
        master = self._ensure_master()
        results = [await master.cancel_order(client_order_id)]
        for slave in self.slaves.values():
            results.append(await slave.cancel_order(client_order_id))
        return any(results)

    async def get_orders(self, symbol: Optional[str] = None) -> List[dict]:
        """Return aggregated active orders across all accounts."""
        master = self._ensure_master()
        all_orders = []
        master_orders = await master.get_orders(symbol)
        for o in master_orders:
            o_tagged = dict(o)
            o_tagged["account_role"] = "master"
            all_orders.append(o_tagged)

        for acc_id, slave in self.slaves.items():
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

        for acc_id, slave in self.slaves.items():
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

        for acc_id, slave in self.slaves.items():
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
            "total_accounts": 1 + len(self.slaves),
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
        for acc_id, slave in self.slaves.items():

            async def _close_slave(slv: BrokerAdapter, aid: str) -> None:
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
        for slave in self.slaves.values():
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
