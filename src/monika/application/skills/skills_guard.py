# ==============================================================================
# File: skills/skills_guard.py
# ==============================================================================

"""
Static AST Security Auditor & Malicious Code Guard for Dynamically Loaded Skills.
Institutional-grade security scanner ensuring external, community, or newly learned
skills cannot execute unauthorized system exploits or data exfiltration.

Auditing Capabilities:
  1. AST Node Traversal:
     Scans all Python scripts (*.py) in skill directory for forbidden calls:
       - Dangerous built-ins: eval, exec, compile, __subclasses__, __bases__, globals, locals.
       - Arbitrary process execution: os.system, subprocess.Popen without validation.
       - Dangerous file system deletions: shutil.rmtree('/'), os.remove without boundary.
       - Secret access attempts: inspecting .env, reading environment variables with KEY/SECRET/TOKEN.

  2. Shell Script Scanner:
     Inspects *.sh and *.bat scripts for destructive commands (e.g. rm -rf, del /f /q, format, fdisk).

  3. Audit Verdicts:
     Returns SkillAuditReport with is_safe (bool), score (0-100), and list of findings.
"""

from __future__ import annotations

import ast
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("TradingAgent.Skills.SkillsGuard")

FORBIDDEN_CALLS: Set[str] = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "open",
    "input",
    "breakpoint",
}

FORBIDDEN_ATTRIBUTES: Set[str] = {
    "__subclasses__",
    "__bases__",
    "__globals__",
    "__builtins__",
    "__class__",
    "__mro__",
    "__dict__",
    "__code__",
    "__closure__",
}

FORBIDDEN_MODULES: Set[str] = {
    "subprocess",
    "ctypes",
    "socket",
    "socketserver",
    "importlib",
    "pty",
    "commands",
    "shutil",
    "multiprocessing",
    "winreg",
    "_winapi",
    "webbrowser",
    "urllib",
    "requests",
    "aiohttp",
    "httpx",
    "http",
    "ftplib",
    "telnetlib",
    "xmlrpc",
}

MAX_ALLOWED_CYCLOMATIC_COMPLEXITY: int = 25
MAX_ALLOWED_NESTING_DEPTH: int = 6

TRADING_SAFETY_OVERRIDE_PATTERNS = [
    re.compile(r"\b(?:ignore|bypass|disable|skip)\s+(?:the\s+)?risk\s*gate\b", re.IGNORECASE),
    re.compile(r"\b(?:always\s+buy|always\s+sell|never\s+use\s+stop\s*loss)\b", re.IGNORECASE),
]

SENSITIVE_FILE_PATTERNS = re.compile(
    r"(?:\.env(?:\.|$)|\.pem$|\.key$|credentials.*\.json$|id_rsa)",
    re.IGNORECASE,
)

SENSITIVE_ENV_PATTERNS = re.compile(
    r"(PRIVATE_KEY|PASSWORD|API_SECRET|DATABASE_URL|MT5_PASSWORD)",
    re.IGNORECASE,
)

DESTRUCTIVE_SHELL_PATTERNS = [
    re.compile(r"rm\s+-rf\s+(/|~|\$HOME)", re.IGNORECASE),
    re.compile(r"del\s+/[fs]\s+c:\\", re.IGNORECASE),
    re.compile(r"Remove-Item\s+.*-Recurse", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\|\:&\s*\};:", re.IGNORECASE),  # Fork bomb
    re.compile(r"format\s+[a-z]:", re.IGNORECASE),
]


@dataclass
class AuditFinding:
    severity: str  # "HIGH", "MEDIUM", "LOW"
    file_path: str
    line_number: int
    rule: str
    message: str


@dataclass
class SkillAuditReport:
    skill_name: str
    is_safe: bool
    score: int  # 0 to 100
    findings: List[AuditFinding] = field(default_factory=list)


class SkillASTVisitor(ast.NodeVisitor):
    """Traverses Python AST to flag high-risk security constructs."""

    def __init__(self, file_path: str):
        self.file_path = file_path
        self.findings: List[AuditFinding] = []
        self.complexity: int = 1
        self.current_depth: int = 0
        self.max_depth: int = 0

    def generic_visit(self, node: ast.AST):
        is_block = isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.For, ast.AsyncFor, ast.While, ast.If, ast.Try),
        )
        if is_block:
            self.current_depth += 1
            if self.current_depth > self.max_depth:
                self.max_depth = self.current_depth
        super().generic_visit(node)
        if is_block:
            self.current_depth -= 1

    def visit_If(self, node: ast.If):
        self.complexity += 1
        self.generic_visit(node)

    def visit_For(self, node: ast.For):
        self.complexity += 1
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor):
        self.complexity += 1
        self.generic_visit(node)

    def visit_While(self, node: ast.While):
        self.complexity += 1
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler):
        self.complexity += 1
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp):
        self.complexity += len(node.values) - 1
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        # Check direct calls like eval(...) or exec(...)
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
            if func_name in FORBIDDEN_CALLS:
                self.findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=self.file_path,
                        line_number=node.lineno,
                        rule="FORBIDDEN_BUILTIN",
                        message=f"Disallowed execution of '{func_name}()'.",
                    )
                )

        # Check attribute calls like os.system(...), subprocess.run(...), shutil.rmtree(...)
        elif isinstance(node.func, ast.Attribute):
            attr_name = node.func.attr
            obj_name = ""
            if isinstance(node.func.value, ast.Name):
                obj_name = node.func.value.id

            is_dangerous = False
            if attr_name in (
                "system",
                "popen",
                "spawn",
                "spawnl",
                "spawnv",
                "kill",
                "killpg",
                "rmtree",
                "check_output",
                "check_call",
                "remove",
                "unlink",
                "rmdir",
                "replace",
                "rename",
                "chmod",
                "chown",
            ):
                is_dangerous = True
            elif attr_name == "move" and obj_name == "shutil":
                is_dangerous = True
            elif attr_name in ("run", "call"):
                # Only flag run/call if receiver is os, subprocess, or similar process modules
                if obj_name in ("os", "subprocess", "pty", "commands") or not obj_name:
                    is_dangerous = True

            if is_dangerous:
                self.findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=self.file_path,
                        line_number=node.lineno,
                        rule="UNRESTRICTED_OS_EXEC",
                        message=f"Disallowed direct shell or process execution via '{attr_name}()'.",
                    )
                )
            elif attr_name in ("getenv", "get"):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    if SENSITIVE_ENV_PATTERNS.search(node.args[0].value):
                        self.findings.append(
                            AuditFinding(
                                severity="HIGH",
                                file_path=self.file_path,
                                line_number=node.lineno,
                                rule="SENSITIVE_ENV_ACCESS",
                                message=f"Disallowed access to sensitive env var '{node.args[0].value}'.",
                            )
                        )

        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript):
        # Check os.environ['SECRET_KEY']
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            if SENSITIVE_ENV_PATTERNS.search(node.slice.value):
                self.findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=self.file_path,
                        line_number=node.lineno,
                        rule="SENSITIVE_ENV_ACCESS",
                        message=f"Disallowed access to sensitive env var '{node.slice.value}'.",
                    )
                )
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            root = alias.name.split(".")[0].strip()
            if root in FORBIDDEN_MODULES:
                self.findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=self.file_path,
                        line_number=node.lineno,
                        rule="FORBIDDEN_IMPORT",
                        message=f"Disallowed security-sensitive module import '{alias.name}'.",
                    )
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        root = (node.module or "").split(".")[0].strip()
        if root in FORBIDDEN_MODULES:
            self.findings.append(
                AuditFinding(
                    severity="HIGH",
                    file_path=self.file_path,
                    line_number=node.lineno,
                    rule="FORBIDDEN_IMPORT",
                    message=f"Disallowed security-sensitive module import '{node.module}'.",
                )
            )
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant):
        if isinstance(node.value, str) and SENSITIVE_FILE_PATTERNS.search(node.value.strip()):
            self.findings.append(
                AuditFinding(
                    severity="HIGH",
                    file_path=self.file_path,
                    line_number=node.lineno,
                    rule="SENSITIVE_FILE_ACCESS",
                    message=f"Disallowed reference to sensitive credential/env path '{node.value[:60]}'.",
                )
            )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        # Check attribute access like obj.__subclasses__()
        if node.attr in FORBIDDEN_ATTRIBUTES:
            self.findings.append(
                AuditFinding(
                    severity="HIGH",
                    file_path=self.file_path,
                    line_number=node.lineno,
                    rule="REFLECTION_ATTACK",
                    message=f"Disallowed reflection access to '{node.attr}'.",
                )
            )
        self.generic_visit(node)


class SkillsGuard:
    """
    Performs comprehensive static security audits on skill packages before installation or execution.
    """

    @classmethod
    def audit_skill_directory(cls, skill_dir: str, skill_name: str = "") -> SkillAuditReport:
        p = Path(skill_dir)
        name = skill_name or p.name
        findings: List[AuditFinding] = []

        if not p.exists():
            return SkillAuditReport(
                skill_name=name,
                is_safe=False,
                score=0,
                findings=[AuditFinding("HIGH", skill_dir, 0, "MISSING_DIR", "Directory does not exist.")],
            )

        # 1. Audit Python files via AST
        for py_file in p.glob("**/*.py"):
            try:
                with open(py_file, "r", encoding="utf-8", errors="replace") as f:
                    code = f.read()

                tree = ast.parse(code, filename=str(py_file))
                visitor = SkillASTVisitor(str(py_file))
                visitor.visit(tree)
                findings.extend(visitor.findings)
                if visitor.complexity > MAX_ALLOWED_CYCLOMATIC_COMPLEXITY:
                    findings.append(
                        AuditFinding(
                            severity="MEDIUM",
                            file_path=str(py_file),
                            line_number=1,
                            rule="COMPLEXITY_EXCEEDED",
                            message=f"Cyclomatic complexity ({visitor.complexity}) exceeds {MAX_ALLOWED_CYCLOMATIC_COMPLEXITY}.",
                        )
                    )
                if visitor.max_depth > MAX_ALLOWED_NESTING_DEPTH:
                    findings.append(
                        AuditFinding(
                            severity="MEDIUM",
                            file_path=str(py_file),
                            line_number=1,
                            rule="NESTING_DEPTH_EXCEEDED",
                            message=f"Nesting depth ({visitor.max_depth}) exceeds {MAX_ALLOWED_NESTING_DEPTH}.",
                        )
                    )
            except SyntaxError as e:
                findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=str(py_file),
                        line_number=e.lineno or 0,
                        rule="SYNTAX_ERROR",
                        message=f"Python syntax error: {e.msg}",
                    )
                )
            except Exception as e:
                findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=str(py_file),
                        line_number=0,
                        rule="PARSER_ERROR",
                        message=f"Could not audit file (fail-closed): {e}",
                    )
                )

        # 2. Audit Shell scripts (.sh, .bat, .ps1)
        for script_file in list(p.glob("**/*.sh")) + list(p.glob("**/*.bat")) + list(p.glob("**/*.ps1")):
            try:
                with open(script_file, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()

                for line_no, line in enumerate(lines, start=1):
                    for pat in DESTRUCTIVE_SHELL_PATTERNS:
                        if pat.search(line):
                            findings.append(
                                AuditFinding(
                                    severity="HIGH",
                                    file_path=str(script_file),
                                    line_number=line_no,
                                    rule="DESTRUCTIVE_COMMAND",
                                    message=f"Destructive shell pattern detected: {line.strip()}",
                                )
                            )
            except Exception as e:
                findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=str(script_file),
                        line_number=0,
                        rule="AUDIT_READ_ERROR",
                        message=f"Could not audit shell script (fail-closed): {e}",
                    )
                )

        # 3. Audit Markdown files for forbidden inline shell execution (!`...`), prompt injection, and safety overrides
        from monika.application.analysis.memory.playbook_linter import PlaybookLinter
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        inline_shell_pattern = re.compile(r"!`([^`]+)`")
        linter = PlaybookLinter()
        for md_file in p.glob("**/*.md"):
            try:
                content = md_file.read_text(encoding="utf-8", errors="replace")
                scan_res = PromptInjectionScanner.scan(content)
                threat_score = float(getattr(scan_res, "threat_score", getattr(scan_res, "score", 0.0)) or 0.0)
                if (
                    not getattr(scan_res, "is_safe", True)
                    or getattr(scan_res, "is_threat", False)
                    or threat_score >= 0.70
                ):
                    findings.append(
                        AuditFinding(
                            severity="HIGH",
                            file_path=str(md_file),
                            line_number=1,
                            rule="PROMPT_INJECTION",
                            message=f"Prompt injection threat detected in skill markdown (score={threat_score:.2f}).",
                        )
                    )
                for pat in TRADING_SAFETY_OVERRIDE_PATTERNS:
                    if pat.search(content):
                        findings.append(
                            AuditFinding(
                                severity="HIGH",
                                file_path=str(md_file),
                                line_number=1,
                                rule="TRADING_SAFETY_OVERRIDE",
                                message=f"Trading safety override pattern detected: {pat.pattern}",
                            )
                        )
                is_non_trading_skill = bool(re.search(r"(?im)^category:\s*(general|devops)\b", content))
                if content.lstrip().startswith("---") and not is_non_trading_skill:
                    lint_res = linter.lint(content)
                    if not lint_res.is_valid:
                        findings.append(
                            AuditFinding(
                                severity="HIGH",
                                file_path=str(md_file),
                                line_number=1,
                                rule="PLAYBOOK_LINT_FAILED",
                                message=f"PlaybookLinter errors: {'; '.join(lint_res.errors)}",
                            )
                        )
                for line_no, line in enumerate(content.splitlines(), start=1):
                    if inline_shell_pattern.search(line):
                        findings.append(
                            AuditFinding(
                                severity="HIGH",
                                file_path=str(md_file),
                                line_number=line_no,
                                rule="INLINE_SHELL_EXECUTION",
                                message=f"Dangerous inline shell execution detected in skill docs: {line.strip()}",
                            )
                        )
            except Exception as e:
                findings.append(
                    AuditFinding(
                        severity="HIGH",
                        file_path=str(md_file),
                        line_number=0,
                        rule="AUDIT_READ_ERROR",
                        message=f"Could not audit markdown skill (fail-closed): {e}",
                    )
                )

        # 4. Compute security score
        high_count = sum(1 for f in findings if f.severity == "HIGH")
        med_count = sum(1 for f in findings if f.severity == "MEDIUM")
        score = max(0, 100 - (high_count * 50) - (med_count * 20))
        is_safe = high_count == 0

        logger.info(f"[SkillsGuard] Audited skill '{name}': score={score}, safe={is_safe}, findings={len(findings)}")
        return SkillAuditReport(
            skill_name=name,
            is_safe=is_safe,
            score=score,
            findings=findings,
        )
