# ==============================================================================
# File: infrastructure/database/webhook_nonce_store.py
# ==============================================================================

"""Durable SQLAlchemy store for webhook replay-protection nonces."""

from __future__ import annotations

import logging
from pathlib import Path
import threading
from typing import Optional, Union

from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from monika.infrastructure.database.models import WebhookNonce
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Database.WebhookNonceStore")

_NONCE_TABLES = ("webhook_nonces",)


class SqliteWebhookNonceStore:
    """Thread-safe SQLAlchemy webhook nonce store supporting canonical DB or isolated path."""

    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._engine: Optional[Engine] = None
        self._factory: Optional[sessionmaker[Session]] = None

    def _get_factory(self) -> sessionmaker[Session]:
        with self._lock:
            if self._factory is None:
                is_isolated = self._db_path is not None
                eng = get_sync_engine(self._db_path, isolated=is_isolated)
                ensure_tables_sync(eng, _NONCE_TABLES)
                self._engine = eng
                self._factory = create_sync_session_factory(eng)
            return self._factory

    def check_and_record(self, nonce: str, now: float, cutoff: float) -> bool:
        """Return True if nonce is fresh and newly recorded; False if duplicate."""
        with self._lock:
            factory = self._get_factory()
            with factory() as sess:
                sess.execute(delete(WebhookNonce).where(WebhookNonce.seen_at < float(cutoff)))
                existing = sess.get(WebhookNonce, nonce)
                if existing is not None:
                    sess.commit()
                    return False
                try:
                    sess.add(WebhookNonce(nonce=nonce, seen_at=float(now)))
                    sess.commit()
                    return True
                except IntegrityError:
                    sess.rollback()
                    return False

    def close(self) -> None:
        with self._lock:
            if self._engine is not None and self._db_path is not None:
                try:
                    self._engine.dispose()
                except Exception as exc:
                    logger.debug("WebhookNonceStore dispose skipped: %s", exc)
            self._engine = None
            self._factory = None


__all__ = ["SqliteWebhookNonceStore"]
