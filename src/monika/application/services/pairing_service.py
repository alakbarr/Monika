# ==============================================================================
# File: application/services/pairing_service.py
# ==============================================================================

"""
Production Paired DM Authorization & Direct Message Security Service.
Enforces an 8-character salted SHA-256 One-Time Password (OTP) challenge
before granting administrative, execution, or financial access across channels.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Application.PairingService")

DEFAULT_PAIRED_USERS_STORE = "data/paired_users.json"


@dataclass
class PairedUserRecord:
    """Record of a verified and authorized user for a specific platform."""

    platform: str
    user_id: str
    username: Optional[str] = None
    paired_at: float = field(default_factory=time.time)
    role: str = "operator"
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ActivePairingRequest:
    """In-memory active OTP challenge waiting for user input."""

    platform: str
    user_id: str
    username: Optional[str]
    salt: str
    otp_hash: str
    created_at: float
    expires_at: float
    attempts: int = 0
    max_attempts: int = 3


class PairingManager:
    """Manages user authorization via secure out-of-band console OTP pairing."""

    _instance: Optional[PairingManager] = None

    @classmethod
    def get_instance(cls, store_path: str = DEFAULT_PAIRED_USERS_STORE) -> PairingManager:
        mod = sys.modules.get(__name__)
        if mod and getattr(mod, "_GLOBAL_PAIRING_MANAGER", None) is not None:
            return getattr(mod, "_GLOBAL_PAIRING_MANAGER")
        if cls._instance is None:
            cls._instance = cls(store_path=store_path)
            if mod:
                setattr(mod, "_GLOBAL_PAIRING_MANAGER", cls._instance)
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None
        mod = sys.modules.get(__name__)
        if mod:
            setattr(mod, "_GLOBAL_PAIRING_MANAGER", None)

    def __init__(self, store_path: str = DEFAULT_PAIRED_USERS_STORE):
        self.store_path = store_path
        self._lock = threading.RLock()
        self._paired_users: Dict[str, PairedUserRecord] = {}
        self._pending_requests: Dict[str, ActivePairingRequest] = {}
        self._lockouts: Dict[str, Tuple[int, float]] = {}
        self._load_store()

    def _make_key(self, platform: str, user_id: str) -> str:
        return f"{platform.strip().lower()}:{str(user_id).strip()}"

    def _load_store(self) -> None:
        if not os.path.exists(self.store_path):
            return
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                with self._lock:
                    self._paired_users.clear()
                    for item in data:
                        rec = PairedUserRecord(**item)
                        key = self._make_key(rec.platform, rec.user_id)
                        self._paired_users[key] = rec
            logger.info("[PairingManager] Loaded %d paired user(s) from %s", len(self._paired_users), self.store_path)
        except Exception as exc:
            logger.error("[PairingManager] Failed loading paired users store: %s", exc)

    def _save_store(self) -> None:
        try:
            store_dir = os.path.dirname(os.path.abspath(self.store_path))
            if store_dir:
                os.makedirs(store_dir, exist_ok=True)
            tmp_path = f"{self.store_path}.tmp"
            with self._lock:
                records = [asdict(r) for r in list(self._paired_users.values())]
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2)
            os.replace(tmp_path, self.store_path)
        except Exception as exc:
            logger.error("[PairingManager] Failed saving paired users: %s", exc)

    def is_user_paired(self, platform: str, user_id: str) -> bool:
        key = self._make_key(platform, user_id)
        with self._lock:
            return key in self._paired_users

    def get_paired_user(self, platform: str, user_id: str) -> Optional[PairedUserRecord]:
        key = self._make_key(platform, user_id)
        with self._lock:
            return self._paired_users.get(key)

    def generate_otp_code(self) -> str:
        alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
        p1 = "".join(secrets.choice(alphabet) for _ in range(4))
        p2 = "".join(secrets.choice(alphabet) for _ in range(4))
        return f"{p1}-{p2}"

    def _hash_otp(self, otp_code: str, salt: str) -> str:
        normalized = otp_code.replace("-", "").strip().upper()
        payload = f"{salt}:{normalized}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def create_pairing_request(
        self,
        platform: str,
        user_id: str,
        username: Optional[str] = None,
        ttl_seconds: int = 300,
    ) -> Tuple[str, str]:
        """Creates an active OTP challenge with rate limiting & out-of-band local file output."""
        key = self._make_key(platform, user_id)
        now = time.time()

        with self._lock:
            lock_entry = self._lockouts.get(key)
            if lock_entry is not None:
                _failures, locked_until = lock_entry
                if now < locked_until:
                    wait_sec = max(1, int(locked_until - now))
                    return (
                        f"[TERKUNCI] Terlalu banyak percobaan pairing gagal. Coba lagi dalam {wait_sec} detik.",
                        "",
                    )

            existing = self._pending_requests.get(key)
            if existing is not None and now < existing.expires_at:
                if existing.attempts > 0 or (now - existing.created_at) < 30.0:
                    return (
                        "[COOLDOWN] Permintaan pairing aktif masih berlaku. Gunakan kode sebelumnya atau tunggu sebelum meminta ulang.",
                        "",
                    )

            raw_otp = self.generate_otp_code()
            salt = secrets.token_hex(8)
            otp_hash = self._hash_otp(raw_otp, salt)

            req = ActivePairingRequest(
                platform=platform,
                user_id=str(user_id),
                username=username,
                salt=salt,
                otp_hash=otp_hash,
                created_at=now,
                expires_at=now + ttl_seconds,
                attempts=0,
                max_attempts=3,
            )
            self._pending_requests[key] = req

        try:
            challenge_path = Path(self.store_path).parent / "pairing_challenge.txt"
            challenge_path.parent.mkdir(parents=True, exist_ok=True)
            challenge_path.write_text(
                f"Platform: {platform.upper()} | User ID: {user_id} | Username: @{username or 'N/A'}\n"
                f"One-Time Pairing Code: {raw_otp}\n"
                f"Expires in {ttl_seconds} seconds.\n",
                encoding="utf-8",
            )
            if os.name != "nt":
                os.chmod(challenge_path, 0o600)
        except Exception as oob_err:
            logger.debug("[PairingManager] Could not write out-of-band pairing file: %s", oob_err)

        logger.info(
            "[PairingManager] Out-of-band OTP pairing challenge issued for %s (User: @%s, TTL: %ss). Check data/pairing_challenge.txt.",
            key,
            username or "N/A",
            ttl_seconds,
        )

        user_message = (
            "**[OTORISASI DIPERLUKAN] Pairing Authorization Required (Pemasangan Akun)**\n\n"
            "Sistem Monika memerlukan otorisasi sebelum memproses instruksi pada channel ini.\n"
            "Kode otorisasi (8 karakter) telah disimpan pada file out-of-band lokal server Monika.\n\n"
            "Silakan periksa konsol/file challenge server Anda dan balas dengan format:\n"
            "`/pair <KODE>`"
        )
        return user_message, raw_otp

    def verify_pairing_code(self, platform: str, user_id: str, input_code: str) -> Tuple[bool, str]:
        key = self._make_key(platform, user_id)
        now = time.time()

        with self._lock:
            lock_entry = self._lockouts.get(key)
            if lock_entry is not None and now < lock_entry[1]:
                wait_sec = max(1, int(lock_entry[1] - now))
                return False, f"[TERKUNCI] Akun terkunci sementara karena percobaan gagal berulang ({wait_sec}s)."

            req = self._pending_requests.get(key)
            if not req:
                return False, "[GAGAL] Tidak ditemukan permintaan pairing aktif. Silakan minta kode baru."

            if now > req.expires_at:
                self._pending_requests.pop(key, None)
                return False, "[KEDALUWARSA] Kode pairing telah kedaluwarsa. Silakan lakukan pairing ulang."

            req.attempts += 1
            calculated_hash = self._hash_otp(input_code, req.salt)

            if secrets.compare_digest(calculated_hash, req.otp_hash):
                record = PairedUserRecord(
                    platform=req.platform,
                    user_id=req.user_id,
                    username=req.username,
                    paired_at=now,
                    role="operator",
                )
                self._paired_users[key] = record
                self._pending_requests.pop(key, None)
                self._lockouts.pop(key, None)
                self._save_store()
                logger.info("[PairingManager] Successfully authorized user %s (User: @%s)", key, req.username)
                return True, "[BERHASIL] Pairing berhasil! Akun Anda kini telah terotorisasi sebagai operator Monika."

            remaining = req.max_attempts - req.attempts
            if remaining <= 0:
                self._pending_requests.pop(key, None)
                prev_failures = self._lockouts.get(key, (0, 0.0))[0] + 1
                backoff_sec = min(3600.0, 60.0 * (2 ** (prev_failures - 1)))
                self._lockouts[key] = (prev_failures, now + backoff_sec)
                logger.warning(
                    "[PairingManager] Max pairing attempts exceeded for %s. Locked out for %ds.",
                    key,
                    int(backoff_sec),
                )
                return False, "[GAGAL] Kode tidak valid. Batas percobaan habis. Permintaan dibatalkan."

            return False, f"[GAGAL] Kode pairing tidak valid. Tersisa {remaining} kesempatan lagi."

    def unpair_user(self, platform: str, user_id: str) -> bool:
        key = self._make_key(platform, user_id)
        with self._lock:
            if key in self._paired_users:
                self._paired_users.pop(key)
                self._save_store()
                logger.info("[PairingManager] Revoked authorization for user %s", key)
                return True
            return False

    def list_paired_users(self, platform: Optional[str] = None) -> List[PairedUserRecord]:
        with self._lock:
            records = list(self._paired_users.values())
        if platform:
            plat_clean = platform.strip().lower()
            return [r for r in records if r.platform.lower() == plat_clean]
        return records


_GLOBAL_PAIRING_MANAGER: Optional[PairingManager] = None


def get_pairing_manager(store_path: str = DEFAULT_PAIRED_USERS_STORE) -> PairingManager:
    """Returns global singleton PairingManager."""
    return PairingManager.get_instance(store_path=store_path)


def reset_pairing_manager() -> None:
    """Resets global singleton for testing purposes."""
    PairingManager.reset()
