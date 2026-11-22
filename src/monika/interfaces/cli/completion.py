"""
Shell Completion Script Generators for Monika CLI.
"""

from __future__ import annotations

import sys

_COMMANDS = (
    "run status pause resume kill stop positions unsuspend tui chat config "
    "sessions logs doctor setup onboarding profile plugin benchmark "
    "stress-test backup auth daemon trading strategy simulation desks "
    "runcard mcp upgrade harness-audit acp completion"
)

_PWSH_COMMANDS = '","'.join(_COMMANDS.split())

COMPLETION_SCRIPTS: dict[str, str] = {
    "bash": f'complete -W "{_COMMANDS}" monika\n',
    "zsh": f"#compdef monika\n_monika() {{ compadd {_COMMANDS} }}\ncompdef _monika monika\n",
    "fish": f'complete -c monika -f -a "{_COMMANDS}"\n',
    "powershell": (
        "Register-ArgumentCompleter -Native -CommandName monika -ScriptBlock { "
        "param($wordToComplete, $commandAst, $cursorPosition); "
        f'@("{_PWSH_COMMANDS}") | Where-Object {{ $_ -like "$wordToComplete*" }} | '
        'ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, "ParameterValue", $_) } }\n'
    ),
}


def emit_completion_script(shell: str) -> int:
    """Write completion script for target shell to stdout."""
    sys.stdout.write(COMPLETION_SCRIPTS.get(shell, ""))
    return 0
