# ==============================================================================
# File: security/credential_vault.py
# ==============================================================================

"""
Secure Credential Vault & Sensitive Output Masking for Monika Trading Agent.
Integrates with:
  1. Windows Credential Manager via ctypes for plaintext-free storage on Windows.
  2. Encrypted File Vault (Fernet AES-128-CBC + HMAC-SHA256 or secure stdlib fallback)
     for headless Linux/VPS deployments (data/vault/vault.enc, permissions 0600).
  3. Model-Blind Opaque Handles: Exposes abstract references to LLMs (e.g. vault_item_*)
     to prevent prompt credential leakage.
  4. Exact-Byte Dynamic Redaction Buffer: Automatically scrubs any secret value
     fetched or written from logs and telemetry outputs.
"""

import collections
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("monika.core.security.credential_vault")

# Immutable freeze flag evaluated at import time to prevent prompt injection manipulation
_REDACT_ENABLED: bool = True

# Exact-byte FIFO redaction buffer for dynamic credential scrubbing (protected by _REDACTION_LOCK)
_REDACTION_LOCK = threading.RLock()
_VAULT_REDACTION_VALUES: collections.deque[str] = collections.deque(maxlen=1000)
_GLOBAL_REDACTION_VERSION: int = 0

_REDACTED_MARKER_RE = re.compile(r"\*\*\*\[REDACTED\]\*\*\*|\[REDACTED(?:_[A-Z0-9_]+)?\]")

# Common API key and credential patterns
SECRET_PATTERNS = [
    re.compile(r"(?<![A-Za-z0-9_])sk-ant-[a-zA-Z0-9_\-]{20,}"),  # Anthropic
    re.compile(r"(?<![A-Za-z0-9_])sk-[a-f0-9]{32}"),  # DeepSeek 32-hex
    re.compile(r"(?<![A-Za-z0-9_])sk-[a-zA-Z0-9_\-]{20,}"),  # OpenAI
    re.compile(r"oc_sk_[A-Za-z0-9_\-]{12,}"),  # OpenCode Console / Go / Zen
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),  # JWTs
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),  # Google Gemini
    re.compile(r"gsk_[a-zA-Z0-9_\-]{20,}"),  # Groq
    re.compile(r"tvly-[a-zA-Z0-9_\-]{20,}|\btvly-key-[a-zA-Z0-9_\-]{16,}"),  # Tavily
    re.compile(r"(?:(?<=bot)|\b)[0-9]{8,10}:[a-zA-Z0-9_\-]{35}\b"),  # Telegram Bot Token
    re.compile(
        r"(password|passwd|pwd|token|api_key|secret)\s*[:=]\s*['\"]?(?!\[REDACTED|%(?:\([^)]+\))?[#0\- +]*(?:\d+|\*)?(?:\.\d+)?[hlL]?[diouxXeEfFgGcrs](?=['\"\r\n\s,}&]|$))([^'\"\s,}&]+)",
        re.IGNORECASE,
    ),
]


class VaultDecryptionError(Exception):
    """Raised when vault ciphertext cannot be decrypted or authenticated."""

    pass


class _WindowsCredManager:
    """Internal ctypes wrapper for advapi32 Windows Credential Manager."""

    CREDENTIALW: Any = None
    ctypes: Any = None
    wintypes: Any = None
    CredWriteW: Any = None
    CredReadW: Any = None
    CredDeleteW: Any = None
    CredFree: Any = None

    def __init__(self):
        self.available = False
        if sys.platform != "win32":
            return

        try:
            import ctypes
            from ctypes import wintypes

            class CREDENTIALW(ctypes.Structure):
                _fields_ = [
                    ("Flags", wintypes.DWORD),
                    ("Type", wintypes.DWORD),
                    ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR),
                    ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD),
                    ("CredentialBlob", ctypes.c_void_p),
                    ("Persist", wintypes.DWORD),
                    ("AttributeCount", wintypes.DWORD),
                    ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR),
                    ("UserName", wintypes.LPWSTR),
                ]

            self.CREDENTIALW = CREDENTIALW
            self.ctypes = ctypes
            self.wintypes = wintypes

            advapi32 = ctypes.windll.advapi32
            self.CredWriteW = advapi32.CredWriteW
            self.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
            self.CredWriteW.restype = wintypes.BOOL

            self.CredReadW = advapi32.CredReadW
            self.CredReadW.argtypes = [
                wintypes.LPWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
            ]
            self.CredReadW.restype = wintypes.BOOL

            self.CredDeleteW = advapi32.CredDeleteW
            self.CredDeleteW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
            self.CredDeleteW.restype = wintypes.BOOL

            self.CredFree = advapi32.CredFree
            self.CredFree.argtypes = [ctypes.c_void_p]

            self.available = True
        except Exception as e:
            logger.debug(f"Windows Credential Manager initialization skipped: {e}")
            self.available = False

    def write_credential(self, target: str, secret: str, user_name: str = "MonikaAgent") -> bool:
        if not self.available:
            return False
        try:
            secret_bytes = secret.encode("utf-8")
            cred = self.CREDENTIALW()
            cred.Type = 1  # CRED_TYPE_GENERIC
            cred.TargetName = target
            cred.CredentialBlobSize = len(secret_bytes)
            cred.CredentialBlob = self.ctypes.cast(self.ctypes.c_char_p(secret_bytes), self.ctypes.c_void_p)
            cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
            cred.UserName = user_name
            return bool(self.CredWriteW(self.ctypes.byref(cred), 0))
        except Exception as e:
            logger.debug(f"Failed to write credential to Windows Credential Manager: {e}")
            return False

    def read_credential(self, target: str) -> str | None:
        if not self.available:
            return None
        try:
            p_cred = self.ctypes.POINTER(self.CREDENTIALW)()
            res = self.CredReadW(target, 1, 0, self.ctypes.byref(p_cred))
            if res and p_cred:
                try:
                    raw_bytes = self.ctypes.string_at(
                        p_cred.contents.CredentialBlob, p_cred.contents.CredentialBlobSize
                    )
                    return raw_bytes.decode("utf-8")
                finally:
                    self.CredFree(p_cred)
            return None
        except Exception as e:
            logger.debug(f"Failed to read credential from Windows Credential Manager: {e}")
            return None

    def delete_credential(self, target: str) -> bool:
        if not self.available:
            return False
        try:
            return bool(self.CredDeleteW(target, 1, 0))
        except Exception as e:
            logger.debug(f"Failed to delete credential from Windows Credential Manager: {e}")
            return False


class _EncryptedFileVault:
    """
    Encrypted file storage for Linux VPS or headless environments.
    Stored at data/vault/vault.enc with file permissions 0600.
    Uses Fernet (AES-128-CBC + HMAC) if cryptography is available,
    otherwise uses authenticated SHA256 keystream encryption with HMAC.
    """

    def __init__(self, vault_path: Path | None = None):
        self._explicit_vault_path: Path | None = vault_path
        self._explicit_key_path: Path | None = vault_path.with_suffix(".key") if vault_path is not None else None
        self._fernet = None
        self._raw_key: bytes | None = None
        self._initialized: bool = False
        self._initialized_path: Path | None = None
        self._lock = threading.RLock()

    @property
    def vault_path(self) -> Path:
        if self._explicit_vault_path is not None:
            return self._explicit_vault_path
        from monika.core.paths import get_data_dir

        return get_data_dir() / "vault" / "vault.enc"

    @vault_path.setter
    def vault_path(self, value: Path | None) -> None:
        self._explicit_vault_path = value

    @property
    def key_path(self) -> Path:
        if self._explicit_key_path is not None:
            return self._explicit_key_path
        if self._explicit_vault_path is not None:
            return self._explicit_vault_path.with_suffix(".key")
        from monika.core.paths import get_data_dir

        return get_data_dir() / "vault" / "vault.key"

    @key_path.setter
    def key_path(self, value: Path | None) -> None:
        self._explicit_key_path = value

    def _ensure_initialized(self) -> None:
        with self._lock:
            current_path = self.vault_path
            if not self._initialized or self._initialized_path != current_path:
                self._fernet = None
                self._raw_key = None
                self._init_backend()
                self._initialized = True
                self._initialized_path = current_path

    @staticmethod
    def _restrict_file_permissions(path: Path) -> None:
        """Restrict secret file permissions to current user on POSIX and Win32."""
        try:
            if sys.platform != "win32":
                os.chmod(path, 0o600)
                return
            import getpass
            import subprocess

            user = os.environ.get("USERNAME") or getpass.getuser()
            if user:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
        except Exception as exc:
            logger.debug("Windows icacls ACL restriction failed for vault file %s: %s", path, exc)

    def _init_backend(self) -> None:
        try:
            self.vault_path.parent.mkdir(parents=True, exist_ok=True)
            # Ensure permissions on POSIX
            if sys.platform != "win32":
                try:
                    os.chmod(self.vault_path.parent, 0o700)
                except Exception as exc:
                    logger.debug("POSIX chmod 0700 failed on vault parent directory: %s", exc)

            # Resolve key from env or keyfile
            env_key = os.environ.get("MONIKA_VAULT_KEY")
            if env_key:
                self._raw_key = env_key.encode("utf-8")
            elif self.key_path.exists():
                self._raw_key = self.key_path.read_bytes()
            else:
                # Generate new 32-byte key
                import secrets

                self._raw_key = secrets.token_bytes(32)
                try:
                    self.key_path.write_bytes(self._raw_key)
                    self._restrict_file_permissions(self.key_path)
                except Exception as e:
                    logger.debug(f"Could not write vault key file: {e}")

            # Try initializing Fernet if library installed
            try:
                import base64
                import importlib

                Fernet = importlib.import_module("cryptography.fernet").Fernet
                b64_key = base64.urlsafe_b64encode(hashlib.sha256(self._raw_key).digest())
                self._fernet = Fernet(b64_key)
            except ImportError, Exception:
                self._fernet = None
        except Exception as e:
            logger.debug(f"EncryptedFileVault init skipped: {e}")

    def _derive_v2_subkeys(self) -> tuple[bytes, bytes]:
        assert self._raw_key is not None
        enc_key = hmac.new(self._raw_key, b"v2:enc", hashlib.sha256).digest()
        mac_key = hmac.new(self._raw_key, b"v2:mac", hashlib.sha256).digest()
        return enc_key, mac_key

    def _encrypt(self, plaintext: str) -> bytes:
        self._ensure_initialized()
        data = plaintext.encode("utf-8")
        if self._fernet is not None:
            return self._fernet.encrypt(data)

        if not self._raw_key:
            return b""

        # Authenticated CTR-Mode Keystream Fallback (domain-separated HKDF-like subkeys)
        import secrets

        enc_key, mac_key = self._derive_v2_subkeys()
        nonce = secrets.token_bytes(16)
        keystream = bytearray()
        counter = 0
        while len(keystream) < len(data):
            keystream.extend(hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
            counter += 1
        cipher = bytes(b ^ keystream[i] for i, b in enumerate(data))
        tag = hmac.new(mac_key, b"v2:" + nonce + cipher, hashlib.sha256).digest()
        return b"v2:" + nonce + tag + cipher

    def _decrypt(self, ciphertext: bytes) -> str | None:
        self._ensure_initialized()
        if not ciphertext or not self._raw_key:
            return None

        # Fernet ciphertexts always begin with base64-encoded version byte 0x80 ("gAAAAA"):
        # never silently downgrade a failed Fernet payload to legacy keystream fallback.
        if ciphertext.startswith(b"gAAAAA"):
            if self._fernet is None:
                logger.error("Fernet ciphertext encountered but Fernet backend is unavailable.")
                return None
            try:
                return self._fernet.decrypt(ciphertext).decode("utf-8")
            except Exception:
                logger.error("Fernet vault ciphertext failed authentication/decryption!")
                return None

        if ciphertext.startswith(b"v2:"):
            if len(ciphertext) < 51:
                return None
            enc_key, mac_key = self._derive_v2_subkeys()
            nonce = ciphertext[3:19]
            tag = ciphertext[19:51]
            cipher = ciphertext[51:]
            expected_tag = hmac.new(mac_key, b"v2:" + nonce + cipher, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected_tag):
                logger.error("Vault v2 ciphertext authentication tag mismatch!")
                return None
            keystream = bytearray()
            counter = 0
            while len(keystream) < len(cipher):
                keystream.extend(hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
                counter += 1
            plain = bytes(b ^ keystream[i] for i, b in enumerate(cipher))
            try:
                return plain.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                return None

        if self._fernet is not None:
            try:
                return self._fernet.decrypt(ciphertext).decode("utf-8")
            except Exception as exc:
                logger.debug("Fernet decryption failed; attempting legacy cipher check: %s", exc)

        # Legacy non-Fernet CTR-Mode Keystream Decrypt (backward compatibility)
        if len(ciphertext) < 48:
            # Check legacy 32-byte tag format
            if len(ciphertext) >= 32:
                legacy_tag = ciphertext[:32]
                legacy_cipher = ciphertext[32:]
                legacy_exp = hmac.new(self._raw_key, legacy_cipher, hashlib.sha256).digest()
                if hmac.compare_digest(legacy_tag, legacy_exp):
                    legacy_stream = hashlib.sha256(self._raw_key + b":keystream").digest()
                    legacy_plain = bytes(b ^ legacy_stream[i % len(legacy_stream)] for i, b in enumerate(legacy_cipher))
                    return legacy_plain.decode("utf-8", errors="replace")
            return None

        nonce = ciphertext[:16]
        tag = ciphertext[16:48]
        cipher = ciphertext[48:]
        expected_tag = hmac.new(self._raw_key, nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            # Check legacy 32-byte tag fallback
            legacy_tag = ciphertext[:32]
            legacy_cipher = ciphertext[32:]
            legacy_exp = hmac.new(self._raw_key, legacy_cipher, hashlib.sha256).digest()
            if hmac.compare_digest(legacy_tag, legacy_exp):
                legacy_stream = hashlib.sha256(self._raw_key + b":keystream").digest()
                legacy_plain = bytes(b ^ legacy_stream[i % len(legacy_stream)] for i, b in enumerate(legacy_cipher))
                return legacy_plain.decode("utf-8", errors="replace")
            logger.error("Vault ciphertext authentication tag mismatch!")
            return None

        keystream = bytearray()
        counter = 0
        while len(keystream) < len(cipher):
            keystream.extend(hmac.new(self._raw_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
            counter += 1
        plain = bytes(b ^ keystream[i] for i, b in enumerate(cipher))
        return plain.decode("utf-8", errors="replace")

    def load_store(self) -> dict[str, str]:
        self._ensure_initialized()
        if not self.vault_path.exists():
            return {}
        try:
            cipher = self.vault_path.read_bytes()
            if not cipher:
                return {}
            decrypted = self._decrypt(cipher)
            if decrypted is not None:
                return json.loads(decrypted)
            raise VaultDecryptionError(
                f"Failed to decrypt vault file '{self.vault_path}': key mismatch or data corrupted."
            )
        except VaultDecryptionError:
            raise
        except Exception as e:
            logger.error(f"Failed to read vault file: {e}")
            raise VaultDecryptionError(f"Failed to read vault file '{self.vault_path}': {e}") from e

    def save_store(self, data: dict[str, str]) -> bool:
        self._ensure_initialized()
        tmp_path: Path | None = None
        try:
            payload = json.dumps(data)
            encrypted = self._encrypt(payload)
            # Atomic file write using PID/UUID-unique temp file and os.replace
            tmp_path = self.vault_path.with_name(f"{self.vault_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            tmp_path.write_bytes(encrypted)
            self._restrict_file_permissions(tmp_path)
            try:
                os.replace(tmp_path, self.vault_path)
            except PermissionError:
                self._restrict_file_permissions(self.vault_path)
                os.replace(tmp_path, self.vault_path)
            return True
        except Exception as e:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception as exc:
                    logger.debug("Non-fatal temp vault file unlink failed: %s", exc)
            logger.error(f"Failed to save vault file: {e}")
            return False


class CredentialVault:
    """
    Centralized credential vault managing access to sensitive tokens, keys, and passwords.
    Provides OS-level vault integration, encrypted local files, in-memory isolation,
    model-blind opaque handles, and dynamic exact-byte string redacting.
    """

    TARGET_PREFIX = "MonikaTradingAgent:"

    def __init__(self, target_prefix: str | None = None):
        self.target_prefix = target_prefix or self.TARGET_PREFIX
        self._lock = threading.RLock()
        self._mem_store: dict[str, str] = {}
        self._registered_secrets: set[str] = set()
        self._opaque_handles: dict[str, str] = {}  # handle -> key
        self._exact_cache_key: tuple[int, int] | None = None
        self._exact_cache_re: re.Pattern[str] | None = None
        self._local_redaction_version: int = 0
        self._win_mgr = _WindowsCredManager()
        self._file_vault = _EncryptedFileVault()

    def get_secret(self, key: str, default: str | None = None) -> str | None:
        """
        Retrieve a secret by key.
        Checks:
        1. In-memory cache
        2. Windows Credential Manager (if on Windows)
        3. Encrypted File Vault (Linux/VPS)
        4. OS Environment variables
        """
        is_mutable_oauth = key.startswith("OAUTH_")

        # 1. In-memory cache (bypass for mutable OAuth keys so cross-process refreshes stay visible)
        if not is_mutable_oauth:
            with self._lock:
                if key in self._mem_store:
                    val = self._mem_store[key]
                    self.register_secret(val)
                    return val

        # 2. Windows Credential Manager
        if self._win_mgr.available:
            target = f"{self.target_prefix}{key}"
            val = self._win_mgr.read_credential(target)
            if val is not None:
                with self._lock:
                    self._mem_store[key] = val
                    self.register_secret(val)
                return val

        # 3. Encrypted File Vault
        file_store = self._file_vault.load_store()
        if key in file_store:
            val = file_store[key]
            with self._lock:
                self._mem_store[key] = val
                self.register_secret(val)
            return val

        # 3b. In-memory fallback for mutable OAuth keys (e.g., persist_to_os=False in tests)
        if is_mutable_oauth:
            with self._lock:
                if key in self._mem_store:
                    val = self._mem_store[key]
                    self.register_secret(val)
                    return val

        # 4. Environment variables
        env_val = os.environ.get(key)
        if env_val is not None:
            self.register_secret(env_val)
            return env_val

        return default

    def set_secret(self, key: str, value: str, persist_to_os: bool = False) -> bool:
        """
        Store a secret in the vault.
        If persist_to_os=True and on Windows, writes to Windows Credential Manager.
        Otherwise writes to Encrypted File Vault if requested.
        Always updates in-memory store and registration for masking.
        """
        if not key or value is None:
            return False

        with self._lock:
            self._mem_store[key] = value
            self.register_secret(value)

        success = True
        if persist_to_os:
            if self._win_mgr.available:
                target = f"{self.target_prefix}{key}"
                success = self._win_mgr.write_credential(target, value)
            else:
                store = self._file_vault.load_store()
                store[key] = value
                success = self._file_vault.save_store(store)

        return success

    def delete_secret(self, key: str) -> bool:
        """Remove a secret from memory and OS/file vaults, plus unreferenced redaction cache."""
        removed = False
        removed_values: list[str] = []

        with self._lock:
            if key in self._mem_store:
                val = self._mem_store.pop(key)
                removed_values.append(val)
                removed = True

        if self._win_mgr.available:
            target = f"{self.target_prefix}{key}"
            if self._win_mgr.delete_credential(target):
                removed = True

        store = self._file_vault.load_store()
        if key in store:
            removed_val = store.pop(key)
            if removed_val:
                removed_values.append(removed_val)
            self._file_vault.save_store(store)
            removed = True

        if removed_values:
            global _GLOBAL_REDACTION_VERSION
            with self._lock, _REDACTION_LOCK:
                remaining_mem = set(self._mem_store.values())
                for val in removed_values:
                    if val and val not in remaining_mem:
                        self._registered_secrets.discard(val)
                        while val in _VAULT_REDACTION_VALUES:
                            _VAULT_REDACTION_VALUES.remove(val)
                self._local_redaction_version += 1
                _GLOBAL_REDACTION_VERSION += 1
                self._exact_cache_key = None
                self._exact_cache_re = None

        return removed

    def create_opaque_handle(self, key: str) -> str:
        """
        Create a model-blind opaque handle for a secret key.
        The LLM only sees e.g. 'vault_item_a1b2c3d4' instead of the credential itself.
        """
        h = hashlib.sha256(f"{self.target_prefix}:{key}".encode("utf-8")).hexdigest()[:12]
        handle = f"vault_handle_{h}"
        with self._lock:
            self._opaque_handles[handle] = key
        return handle

    def resolve_opaque_handle(self, handle: str) -> str | None:
        """Resolve an opaque handle back to its secret value server-side."""
        with self._lock:
            key = self._opaque_handles.get(handle)
        if key is not None:
            return self.get_secret(key)
        return None

    def clear_redaction_cache(self) -> None:
        """Clear registered redaction strings for this vault instance."""
        with self._lock:
            self._registered_secrets.clear()
            self._local_redaction_version += 1
            self._exact_cache_key = None
            self._exact_cache_re = None

    def register_secret(self, value: str) -> None:
        """Register a secret string in exact-byte and pattern masking buffers."""
        if value and len(value) >= 4:
            global _GLOBAL_REDACTION_VERSION
            with self._lock, _REDACTION_LOCK:
                self._registered_secrets.add(value)
                _VAULT_REDACTION_VALUES.append(value)
                self._local_redaction_version += 1
                _GLOBAL_REDACTION_VERSION += 1
                self._exact_cache_key = None
                self._exact_cache_re = None

    def _get_exact_redaction_regex(self) -> re.Pattern[str] | None:
        with self._lock, _REDACTION_LOCK:
            cache_key = (self._local_redaction_version, _GLOBAL_REDACTION_VERSION)
            if self._exact_cache_key == cache_key:
                return self._exact_cache_re
            all_secrets = sorted(
                set(self._registered_secrets) | set(_VAULT_REDACTION_VALUES),
                key=len,
                reverse=True,
            )
            compiled = re.compile("|".join(re.escape(s) for s in all_secrets)) if all_secrets else None
            self._exact_cache_key = cache_key
            self._exact_cache_re = compiled
            return compiled

    def mask_sensitive(self, text: str) -> str:
        """Mask structured regex patterns first, then exact registered secrets outside markers."""
        if not _REDACT_ENABLED or not text:
            return text

        masked = str(text)

        # 1. Mask known structured regex key patterns FIRST so short exact-byte secrets
        #    do not tear long tokens (e.g. Telegram bot tokens) before pattern matching.
        for pattern in SECRET_PATTERNS:

            def _replace_match(m: re.Match[str]) -> str:
                full_m = m.group(0)
                if "[REDACTED" in full_m or "***[REDACTED]***" in full_m:
                    return full_m
                if len(m.groups()) >= 2:
                    k = m.group(1)
                    return f"{k}=***[REDACTED]***"
                return "***[REDACTED]***"

            masked = pattern.sub(_replace_match, masked)

        # 2. Mask exact registered secrets in non-redacted segments using a single compiled regex pass
        exact_re = self._get_exact_redaction_regex()
        if exact_re is not None:
            parts: list[str] = []
            pos = 0
            for marker_match in _REDACTED_MARKER_RE.finditer(masked):
                if marker_match.start() > pos:
                    parts.append(exact_re.sub("***[REDACTED]***", masked[pos : marker_match.start()]))
                parts.append(marker_match.group(0))
                pos = marker_match.end()
            if pos < len(masked):
                parts.append(exact_re.sub("***[REDACTED]***", masked[pos:]))
            masked = "".join(parts)

        return masked

    def redact(self, text: str) -> str:
        """Alias for mask_sensitive to redact sensitive text."""
        return self.mask_sensitive(text)


class SensitiveMaskingFilter(logging.Filter):
    """Logging filter to automatically redact passwords and tokens from log records."""

    def __init__(self, vault_instance: CredentialVault | None = None):
        super().__init__()
        self.vault = vault_instance or vault

    def filter(self, record: logging.LogRecord) -> bool:
        from monika.core.security.log_redactor import redact_value_with

        try:
            if isinstance(record.msg, str):
                record.msg = self.vault.mask_sensitive(record.msg)
            if record.args:
                record.args = redact_value_with(record.args, self.vault.mask_sensitive)
            if isinstance(record.exc_text, str):
                record.exc_text = self.vault.mask_sensitive(record.exc_text)
            if isinstance(record.stack_info, str):
                record.stack_info = self.vault.mask_sensitive(record.stack_info)
        except Exception:
            record.msg = "[REDACTED: log masking error]"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


# Global default singleton instance
vault = CredentialVault()


def get_secret(key: str, default: str | None = None) -> str | None:
    """Retrieve secret from global vault."""
    return vault.get_secret(key, default)


def set_secret(key: str, value: str, persist_to_os: bool = False) -> bool:
    """Store secret in global vault."""
    return vault.set_secret(key, value, persist_to_os)


def delete_secret(key: str) -> bool:
    """Delete secret from global vault."""
    return vault.delete_secret(key)


def mask_sensitive(text: str) -> str:
    """Mask secrets and tokens in string."""
    return vault.mask_sensitive(text)


def create_opaque_handle(key: str) -> str:
    """Create a model-blind opaque handle."""
    return vault.create_opaque_handle(key)


def resolve_opaque_handle(handle: str) -> str | None:
    """Resolve opaque handle to plaintext secret."""
    return vault.resolve_opaque_handle(handle)


def reset_redaction_state_for_testing(*, clear_mem_store: bool = True) -> None:
    """Reset volatile global/vault redaction state cleanly between tests."""
    global _GLOBAL_REDACTION_VERSION
    with vault._lock, _REDACTION_LOCK:
        _VAULT_REDACTION_VALUES.clear()
        vault._registered_secrets.clear()
        vault._opaque_handles.clear()
        if clear_mem_store:
            vault._mem_store.clear()
        vault._local_redaction_version += 1
        _GLOBAL_REDACTION_VERSION += 1
        vault._exact_cache_key = None
        vault._exact_cache_re = None
