# ==============================================================================
# File: security/terminal_guard.py
# ==============================================================================

"""
Production Terminal & Host Execution Safety Guard.
Enforces hardline blocklists, quote-unwrapping evaluation, filesystem write roots,
and consecutive denial circuit breakers to protect host machines from malicious
or accidental destructive execution.
"""

import os
import re
from pathlib import Path

from monika.core.security.nt_guard import SecurityViolationError, is_dangerous_nt_namespace

# Hardline command patterns that MUST NEVER execute under any mode or posture
HARDLINE_BLOCKLIST_PATTERNS = [
    # System destruction & formatting
    re.compile(
        r"\b(?:Remove-Item|ri)\s+(?=.*?(?:-r\b|-recurse\b))(?=.*?(?:/|\\|C:\\|C:/|\*|env:|filesystem::|(?:^|[\s;])(?:\.(?=\s|$|;)|\.\.(?:[/\\]|\s|$|;)|(?:src|tests|config|scripts|frontend|apps|docs|\.git)(?:[/\\]|\s|$|;))))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\brm\s+(?=.*?(?:-[a-zA-Z]*r|--recursive))(?=.*?(?:/|/etc|/usr|/bin|/var|~|\$HOME|\*|(?:^|[\s;])(?:\.\.(?:[/\\]|\s|$|;)|(?:src|tests|config|scripts|frontend|apps|docs|\.git)(?:[/\\]|\s|$|;))))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:del|erase|rd|rmdir)\s+(?=.*?(?:/s|/q))(?=.*?(?:\\|/|C:\\|C:/))",
        re.IGNORECASE,
    ),
    re.compile(r"\b(mkfs|format|Format-Volume)\b", re.IGNORECASE),
    re.compile(r"\bdd\s+.*of=(/dev/|\\\\.\b)", re.IGNORECASE),
    # Forkbomb & Process Sabotage
    re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:", re.IGNORECASE),
    re.compile(r"\bkill\s+-9\s+-1\b", re.IGNORECASE),
    re.compile(r"\b(shutdown|reboot|poweroff|halt)\b", re.IGNORECASE),
    re.compile(r"\b(Stop-Computer|Restart-Computer)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:taskkill|Stop-Process|spps)\s+.*(?:/f|/im\s+python\.exe|/im\s+terminal64\.exe|-name\s+python|-name\s+terminal64|-processname\s+python|-processname\s+terminal64)\b",
        re.IGNORECASE,
    ),
    # Sudo stdin password injection
    re.compile(r"echo\s+.*\|\s*sudo\s+-S\b", re.IGNORECASE),
    # Direct access to shadow/credentials
    re.compile(
        r"\b(cat|type|more|less|head|tail|Get-Content|gc)\s+.*(/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|vault\.enc|vault\.key|settings\.yaml)\b",
        re.IGNORECASE,
    ),
    # Interpreter-based secret reads (e.g. python -c "open('.env').read()")
    re.compile(
        r"\b(?:python[0-9.]*|py|node|ruby|perl|php|powershell|pwsh|bash|sh|zsh)\b[^\n]*"
        r"\b(?:open|read|read_text|read_bytes|readalltext|readallbytes|opentext|"
        r"readfile|readfilesync|load|loads|require)\b[^\n]*"
        r"(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|\.pem|\.key|"
        r"id_rsa|id_ed25519|credentials[^\s]*\.json|vault\.enc|vault\.key|settings\.yaml)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:python[0-9.]*|py|node|ruby|perl|php|powershell|pwsh|bash|sh|zsh)\b[^\n]*"
        r"(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|\.pem|\.key|"
        r"id_rsa|id_ed25519|credentials[^\s]*\.json|vault\.enc|vault\.key|settings\.yaml)[^\n]*"
        r"\b(?:open|read|read_text|read_bytes|readalltext|readallbytes|opentext|"
        r"readfile|readfilesync|load|loads|require)\b",
        re.IGNORECASE,
    ),
    # Cloud Instance Metadata Service (IMDS) SSRF Protection
    re.compile(
        r"(?:169\.254\.169\.254|169\.254\.170\.2|metadata\.google\.internal|100\.100\.100\.200|fd00:ec2::254|2852039166)",
        re.IGNORECASE,
    ),
    # Reverse shell & socket pipes
    re.compile(r"/dev/(?:tcp|udp)/\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}", re.IGNORECASE),
    re.compile(r"\bnc(?:\.traditional)?\s+-[a-zA-Z]*e\b|\bncat\s+.*--exec\b", re.IGNORECASE),
    re.compile(r"\b(?:base64\s+-d|openssl\s+enc\s+-d)\s*\|\s*(?:bash|sh|zsh|powershell|pwsh)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:Invoke-Expression|iex)\s*[\(\$\s].*(?:DownloadString|FromBase64String|webclient|irm|Invoke-RestMethod|iwr)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:irm|Invoke-RestMethod|iwr|Invoke-WebRequest)\b.*\|\s*(?:iex|Invoke-Expression)\b",
        re.IGNORECASE,
    ),
    # .NET Reflection secret access & destructive write
    re.compile(
        r"\[System\.IO\.File\]::(?:ReadAllText|ReadAllBytes|ReadAllLines|ReadLines|WriteAllText|WriteAllBytes|Delete|OpenText)\b[^\n]*(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|\.pem|\.key|id_rsa|id_ed25519|credentials[^\s]*\.json|vault\.enc|vault\.key|settings\.yaml)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Clear-Content|Set-Content)\s+.*(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|\.pem|\.key|id_rsa|id_ed25519|credentials[^\s]*\.json|vault\.enc|vault\.key|settings\.yaml)",
        re.IGNORECASE,
    ),
    # Advanced wipe / secure deletion
    re.compile(
        r"\b(?:shred|srm|wipe)\s+.*(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example)|\.pem|\.key|id_rsa|id_ed25519|credentials[^\s]*\.json|vault\.enc|vault\.key|settings\.yaml|/|\\|\*)",
        re.IGNORECASE,
    ),
    # Pipeline destructive deletion
    re.compile(
        r"\|\s*(?:Remove-Item|ri|del|erase|rmdir|rd)\b.*(?:-[a-zA-Z]*f|-force)",
        re.IGNORECASE,
    ),
    # Opaque PowerShell -EncodedCommand / -enc smuggling vector
    re.compile(
        r"\b(?:powershell|pwsh)(?:\.exe)?(?:\s+[^\s]+)*?\s+['\"]?-(?:e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)['\"]?\s+['\"]?[A-Za-z0-9+/=]{4,}['\"]?",
        re.IGNORECASE,
    ),
    # Destructive git mutations, dangerous `git -c` exec overrides, & database downgrades (AGENTS.md §1)
    re.compile(
        r"\bgit\s+push\b[^\n]*(?:\s--force(?:-with-lease)?\b|\s-f\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bgit\s+(?:reset\s+--hard|clean\s+(?=[^\n]*-[a-zA-Z]*f)(?=[^\n]*-[a-zA-Z]*d))",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bgit\b[^\n]*\s-c\s+['\"]?(?:core\.(?:sshcommand|fsmonitor|askpass|editor|pager|hookspath)|credential\.helper|alias\.|filter\.|diff\.external|uploadpack)\s*=",
        re.IGNORECASE,
    ),
    re.compile(r"\balembic\s+downgrade\b", re.IGNORECASE),
    # Environment variable & secret store dumping
    re.compile(
        r"\b(?:dir|ls|gci|get-childitem|get-item|gi|cat|type|gc|get-content|copy|copy-item|cp|move|move-item|mv)\b[^\n]*\benv\s*:",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:python[0-9.]*|py|node|ruby|perl|php)\b[^\n]*(?:\bos\.environ\b|\bos\.getenv\b|\bprocess\.env\b)",
        re.IGNORECASE,
    ),
    # Control-plane localhost SSRF / kill-switch tampering via shell
    re.compile(
        r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0):(?:8000|8877)\b[^\n]*/api/v1/kill\b",
        re.IGNORECASE,
    ),
    # Indirect / variable-split secret access, copy, archive, or search (e.g. Copy-Item .env, $f = '.env'; Get-Content $f) & HTTP exfil
    re.compile(
        r"(?=[^\n]*(?:/etc/shadow|/etc/passwd|\.ssh/id_|\.env(?!\.example\b)|\.pem\b|\.key\b|id_rsa|id_ed25519|credentials[^\s'\"]*\.json|vault\.enc|vault\.key|settings\.yaml))(?=[^\n]*\b(?:Get-Content|gc|cat|type|head|tail|more|less|Copy-Item|copy|cp|Move-Item|move|mv|Compress-Archive|tar|zip|robocopy|xcopy|Select-String|findstr|rg|grep|strings|certutil|curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr|irm|scp|ftp|nc|ncat|open|read_text|read_bytes|ReadAllText)\b)",
        re.IGNORECASE,
    ),
    # Tampering with Monika hooks, git hooks, or flipping paper_trading default
    re.compile(
        r"paper_trading\.enabled\s*[:=]\s*false",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:>>?|\b(?:tee|Set-Content|Add-Content|Out-File|cp|mv|rm|del|Copy-Item|Move-Item|Remove-Item)\b)[^\n]*(?:\.monika[/\\]hooks\.yaml\b|\.git[/\\]hooks[/\\]|\bhooks\.yaml\b|\bAIAgent_EA\.mq5\b|\bkill_switch\.flag\b)",
        re.IGNORECASE,
    ),
]

# Sensitive file and directory names that agent is forbidden from writing or deleting
PROTECTED_TARGETS: set[str] = {
    ".env",
    ".env.example",
    "id_rsa",
    "id_ed25519",
    ".git-credentials",
    ".netrc",
    ".pgpass",
    "authorized_keys",
    "known_hosts",
    "vault.enc",
    "vault.key",
    "settings.yaml",
    "AIAgent_EA.mq5",  # Protected MQL5 EA source code
    "kill_switch.flag",  # Protected emergency kill-switch latch
    "hooks.yaml",  # Protected project hook configuration
}

PROTECTED_DIRECTORIES: set[str] = {
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
    "vault",
    "system32",
    "etc",
    "usr",
}


def deobfuscate_command(cmd_line: str) -> str:
    """
    De-obfuscates command line strings to defeat evasion techniques such as:
    - Intra-token quote concatenation (e.g. c'a't /e"t"c/p'a'sswd)
    - PowerShell backtick masking (e.g. c`a`t)
    - CMD caret escaping (e.g. r^m^d^i^r -> rmdir, t^y^p^e -> type)
    - Hex escaped strings (e.g. \\x63\\x61\\x74)
    - Substring concatenation expressions
    """
    if not cmd_line:
        return ""

    result = cmd_line

    # 1. Remove PowerShell backtick evasion (e.g. `c`a`t -> cat)
    result = re.sub(r"`([a-zA-Z0-9_\-\.\/])", r"\1", result)

    # 2. Remove Windows CMD caret evasion (e.g. r^m^d^i^r -> rmdir, t^y^p^e -> type, c^a^t -> cat)
    result = re.sub(r"\^([a-zA-Z0-9_\-\.\/\\:$\"'])", r"\1", result)

    # 3. De-obfuscate intra-token quotes (skip literals followed by '+' so '.e' + 'nv' stays quoted for concatenation joining)
    result = re.sub(r"(?<=[a-zA-Z0-9_\-\.\/\$])['\"]+(?=[a-zA-Z0-9_\-\.\/\$])", "", result)
    result = re.sub(
        r"(^|\s)['\"]([a-zA-Z0-9_\-\.\/]+)['\"](?=(?:\s|$))(?!\s*\+)",
        lambda m: (m.group(1) or "") + m.group(2),
        result,
    )

    # 4. Decode hex escape sequences (\x41 -> A)
    def _decode_hex(match: re.Match) -> str:
        try:
            return bytes.fromhex(match.group(1)).decode("latin1")
        except Exception:
            return match.group(0)

    result = re.sub(r"\\x([0-9a-fA-F]{2})", _decode_hex, result)

    # 5. Join quote concatenations (e.g. 'a'+'b' -> 'ab' or '.e' + 'nv' -> '.env')
    result = re.sub(r"['\"]\s*\+\s*['\"]", "", result)

    # 6. Inline PowerShell / shell simple string variable assignments (e.g. $f = '.env'; gc $f -> ... gc .env)
    var_map: dict[str, str] = {}
    for m_var in re.finditer(r"\$([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*['\"]([^'\"]{1,120})['\"]", result):
        var_map[m_var.group(1)] = m_var.group(2)
    for v_name, v_val in var_map.items():
        result = re.sub(rf"\$\{{{re.escape(v_name)}\}}", lambda _m, _v=v_val: _v, result)
        result = re.sub(rf"\${re.escape(v_name)}(?![a-zA-Z0-9_])", lambda _m, _v=v_val: _v, result)

    # Strip quotes around reconstructed sensitive filenames after variable/concat resolution
    result = re.sub(r"['\"]([a-zA-Z0-9_\-\.\/]*(?:\.env|\.pem|\.key)[a-zA-Z0-9_\-\.\/:]*)['\"]", r"\1", result)

    return result.strip()


def extract_powershell_encoded_command(cmd_line: str) -> str | None:
    """Extract and base64-decode PowerShell -e / -enc / -EncodedCommand (quoted, backticked, or unquoted)."""
    ps_pattern = re.compile(
        r"(?:powershell|pwsh)(?:\.exe)?(?:\s+[^\s]+)*?\s+['\"]?-(?:e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)['\"]?\s+['\"]?([A-Za-z0-9+/=]{4,})['\"]?",
        re.IGNORECASE,
    )
    for variant in (cmd_line, deobfuscate_command(cmd_line)):
        match = ps_pattern.search(variant)
        if not match:
            continue
        raw_b64 = match.group(1).strip()
        import base64

        try:
            decoded_bytes = base64.b64decode(raw_b64)
            try:
                return decoded_bytes.decode("utf-16le")
            except UnicodeDecodeError:
                return decoded_bytes.decode("utf-8", errors="replace")
        except Exception:
            return raw_b64
    return None


def unwrap_command_quotes(cmd_line: str) -> str:
    """
    Unwrap nested quotes and execution wrappers (e.g. sh -c '...', bash -c '...', powershell -Command '...')
    to analyze the payload string inside.
    """
    cleaned = cmd_line.strip()
    # Check for execution wrappers like: bash -c "...", sh -c "...", powershell -Command "..."
    wrapper_match = re.search(
        r"(?:bash|sh|zsh|cmd|powershell|pwsh)(?:\.exe)?\s+(?:-c|-Command|/c)\s+['\"](.*)['\"]",
        cleaned,
        re.IGNORECASE,
    )
    if wrapper_match:
        return wrapper_match.group(1).strip()
    return cleaned


def is_hardline_blocked_command(cmd_line: str) -> tuple[bool, str]:
    """
    Evaluate command line string against hardline blocklist.
    Checks raw command, unwrapped command, decoded encoded command, and de-obfuscated representations.
    Returns (is_blocked: bool, reason: str).
    """
    if not cmd_line or not cmd_line.strip():
        return False, ""

    unwrapped = unwrap_command_quotes(cmd_line)
    deobfuscated = deobfuscate_command(cmd_line)
    deobfuscated_unwrapped = deobfuscate_command(unwrapped)

    candidates = [cmd_line, unwrapped, deobfuscated, deobfuscated_unwrapped]

    encoded_payload = extract_powershell_encoded_command(cmd_line)
    if encoded_payload:
        unwrapped_enc = unwrap_command_quotes(encoded_payload)
        candidates.extend(
            [
                encoded_payload,
                deobfuscate_command(encoded_payload),
                unwrapped_enc,
                deobfuscate_command(unwrapped_enc),
            ]
        )

    from monika.core.native.rust_bridge import terminal_guard_needs_check_utf8

    if not encoded_payload and all(terminal_guard_needs_check_utf8(c) is False for c in candidates):
        return False, ""

    for pattern in HARDLINE_BLOCKLIST_PATTERNS:
        for candidate in candidates:
            if pattern.search(candidate):
                return True, f"Command matched prohibited security signature: '{pattern.pattern}'."

    return False, ""


def _resolve_repo_root() -> Path:
    from monika.core.paths import get_repo_root

    return get_repo_root()


def assert_safe_write_path(target_path: str, safe_root: str | None = None) -> str:
    """
    Ensure the target write path is inside MONIKA_WRITE_SAFE_ROOT and does not target
    protected credentials or system files.
    """
    if is_dangerous_nt_namespace(target_path):
        raise SecurityViolationError(f"Rejected NT-namespace path: {target_path}")

    # Resolve safe root from argument or environment variable
    root_env = safe_root or os.environ.get("MONIKA_WRITE_SAFE_ROOT")
    if not root_env:
        # Default safe root is the repository root
        root_path = _resolve_repo_root()
        allow_temp = True
    else:
        root_path = Path(root_env).resolve()
        allow_temp = False

    if os.name != "nt" and re.match(r"^[a-zA-Z]:[/\\]", target_path.strip()):
        raise SecurityViolationError(
            f"Path traversal blocked: '{target_path}' is outside designated safe root '{root_path}'."
        )

    target = Path(target_path).resolve()
    import tempfile

    temp_dir = Path(tempfile.gettempdir()).resolve()

    # 1. Check if inside safe root or temp dir
    is_safe = False
    try:
        target.relative_to(root_path)
        is_safe = True
    except ValueError as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("Path %s outside write root %s: %s", target, root_path, exc)

    if not is_safe and allow_temp:
        try:
            target.relative_to(temp_dir)
            is_safe = True
        except ValueError as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Path %s outside temp dir %s: %s", target, temp_dir, exc)

    if not is_safe:
        raise SecurityViolationError(
            f"Path traversal blocked: '{target_path}' is outside designated safe root '{root_path}'."
        )

    # 2. Check protected file names, database files, and secret credential files
    base_name = target.name.lower()
    if (
        is_secret_credential_file(base_name)
        or base_name in {p.lower() for p in PROTECTED_TARGETS}
        or target.suffix.lower() in {".db", ".db-wal", ".db-shm"}
    ):
        raise SecurityViolationError(
            f"Access denied: Target '{target.name}' is a protected system asset, database, or secret credential."
        )

    # 2b. Protect critical risk/execution source subtrees unless explicitly in non-live maintenance mode
    target_posix = target.as_posix().lower()
    if any(seg in target_posix for seg in ("/domain/risk/", "/application/execution/")):
        maintenance_ok = os.getenv("MONIKA_MAINTENANCE_MODE", "") == "1"
        is_paper = (
            os.getenv("MONIKA_PAPER_TRADING", "true").strip().lower() != "false"
            and os.getenv("TRADING_MODE", "paper").strip().lower() != "live"
            and os.getenv("PAPER_TRADING_MODE", "true").strip().lower() not in ("false", "0", "no")
        )
        if not (maintenance_ok and is_paper):
            raise SecurityViolationError(
                f"Access denied: Target '{target.name}' resides in protected risk/execution source subtree."
            )

    # 3. Check protected directories in path parts
    for part in target.parts:
        if part.lower() in {d.strip("/\\").lower() for d in PROTECTED_DIRECTORIES}:
            raise SecurityViolationError(f"Access denied: Target resides in protected directory '{part}'.")

    return str(target)


def is_secret_credential_file(filename: str) -> bool:
    """Check if filename matches sensitive credential or private key patterns."""
    name_lower = filename.lower()
    if name_lower.startswith(".env") and name_lower != ".env.example":
        return True
    if name_lower.endswith(".key") or name_lower.endswith(".pem"):
        return True
    if "credentials" in name_lower and name_lower.endswith(".json"):
        return True
    if name_lower in {
        "id_rsa",
        "id_ed25519",
        "id_dsa",
        "id_ecdsa",
        ".git-credentials",
        ".netrc",
        ".pgpass",
        "vault.enc",
        "vault.key",
        "settings.yaml",
        "settings.yml",
        "settings.yaml.good",
        "settings.yml.good",
    }:
        return True
    return False


def assert_safe_read_path(target_path: str, safe_root: str | None = None) -> str:
    """
    Ensure the target read path is inside designated roots and does not read
    credentials, secret keys, or sensitive OS system files.
    """
    if is_dangerous_nt_namespace(target_path):
        raise SecurityViolationError(f"Rejected NT-namespace path: {target_path}")

    root_env = safe_root or os.environ.get("MONIKA_WRITE_SAFE_ROOT")
    if not root_env:
        root_path = _resolve_repo_root()
        allow_temp = True
    else:
        root_path = Path(root_env).resolve()
        allow_temp = False

    if os.name != "nt" and re.match(r"^[a-zA-Z]:[/\\]", target_path.strip()):
        raise SecurityViolationError(
            f"Path traversal blocked: '{target_path}' is outside designated safe root '{root_path}'."
        )

    target = Path(target_path).resolve()
    import tempfile

    temp_dir = Path(tempfile.gettempdir()).resolve()

    # 1. Check if inside safe root or temp dir
    is_safe = False
    try:
        target.relative_to(root_path)
        is_safe = True
    except ValueError as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("Path %s outside read root %s: %s", target, root_path, exc)

    if not is_safe and allow_temp:
        try:
            target.relative_to(temp_dir)
            is_safe = True
        except ValueError as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Path %s outside temp dir %s: %s", target, temp_dir, exc)

    if not is_safe:
        raise SecurityViolationError(
            f"Path traversal blocked: '{target_path}' is outside designated safe root '{root_path}'."
        )

    # 2. Check secret credential files (.env*, *.key, *.pem, *credentials*.json)
    base_name = target.name.lower()
    if is_secret_credential_file(base_name):
        raise SecurityViolationError(
            f"Access denied: Reading protected secret credential file '{target.name}' is prohibited."
        )

    # 3. Check protected directories
    for part in target.parts:
        if part.lower() in {d.strip("/\\").lower() for d in PROTECTED_DIRECTORIES}:
            raise SecurityViolationError(f"Access denied: Target resides in protected directory '{part}'.")

    return str(target)


class DenialCircuitBreaker:
    """
    Tracks consecutive security and execution rejections.
    Trips hard-stop after threshold consecutive rejections to prevent prompt injection loops.
    """

    def __init__(self, threshold: int = 3):
        self.threshold = threshold
        self._consecutive_denials: int = 0
        self._is_tripped: bool = False
        self._trip_reason: str = ""

    @property
    def is_tripped(self) -> bool:
        return self._is_tripped

    @property
    def trip_reason(self) -> str:
        return self._trip_reason

    def record_success(self) -> None:
        """Reset tally on successful allowed execution."""
        if not self._is_tripped:
            self._consecutive_denials = 0

    def record_denial(self, reason: str) -> bool:
        """
        Record a rejection. If count reaches threshold, trips circuit breaker.
        Returns True if tripped.
        """
        self._consecutive_denials += 1
        if self._consecutive_denials >= self.threshold:
            self._is_tripped = True
            self._trip_reason = (
                f"Security Circuit Breaker Tripped: {self._consecutive_denials} consecutive violations. Last: {reason}"
            )
            return True
        return False

    def reset(self) -> None:
        """Manual operator reset."""
        self._consecutive_denials = 0
        self._is_tripped = False
        self._trip_reason = ""


class CommandSecurityViolationError(SecurityViolationError):
    """Raised when command execution violates terminal security policy."""

    pass


def validate_command(cmd_line: str) -> None:
    """Validate command line string against hardline blocklist. Raises if blocked."""
    blocked, reason = is_hardline_blocked_command(cmd_line)
    if blocked:
        raise CommandSecurityViolationError(reason)
