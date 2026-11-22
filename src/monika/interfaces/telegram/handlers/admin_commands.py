# ==============================================================================
# File: interfaces/telegram/handlers/admin_commands.py
# ==============================================================================

"""
Plugin, Knowledge, Cron, and Operator Administration Forwarding Adapter.
"""

from __future__ import annotations

from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.controllers import admin_ops, admin_plugins, admin_strategies


class TelegramAdminCommandsMixin(_TelegramBotMixinBase):
    """Thin backward-compatible forwarding mixin delegating to admin controllers."""

    _parse_cron_add_args = staticmethod(admin_ops.parse_cron_add_args)


for _mod in (admin_ops, admin_plugins, admin_strategies):
    for _name in dir(_mod):
        if _name.startswith("cmd_"):
            _fn = getattr(_mod, _name)
            if callable(_fn):
                setattr(TelegramAdminCommandsMixin, f"_{_name}", _fn)

__all__ = ["TelegramAdminCommandsMixin"]
