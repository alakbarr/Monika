"""
File: cli/setup_wizard.py
Facade preserving backward-compatible SetupWizard imports while delegating to cli.wizard.
"""

from __future__ import annotations

from monika.interfaces.cli.wizard.probes import clean_terminal_input
from monika.interfaces.cli.wizard.runner import SetupWizard

__all__ = ["SetupWizard", "clean_terminal_input"]
