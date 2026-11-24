# ==============================================================================
# File: tests/analysis/providers/test_phase6_llm_and_streaming.py
# ==============================================================================

import asyncio
import time
import pytest

from monika.core.streaming.streaming_lease import (
    StreamWriterLeaseCoordinator,
    StreamWriterLeaseHandle,
    LeaseAcquisitionTimeoutError,
    LeaseExpiredOrInvalidError,
)
from monika.infrastructure.credentials.credential_pool import KeyHealth, CredentialPool


@pytest.mark.asyncio
async def test_stream_writer_lease_single_writer_exclusion():
    coordinator = StreamWriterLeaseCoordinator(default_duration_sec=2.0)
    surface = "telegram:chat:9999"
    chunks_written = []

    async def writer_one():
        async with coordinator.acquire_lease(surface, owner="task_one", timeout_sec=1.0) as lease:
            await lease.write("chunk_1", writer_fn=lambda c: chunks_written.append(c))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await lease.write("chunk_2", writer_fn=lambda c: chunks_written.append(c))

    async def writer_two():
        # Will wait until writer_one completes because of exclusive surface lock
        async with coordinator.acquire_lease(surface, owner="task_two", timeout_sec=2.0) as lease:
            await lease.write("chunk_3", writer_fn=lambda c: chunks_written.append(c))

    await asyncio.gather(writer_one(), writer_two())
    assert chunks_written == ["chunk_1", "chunk_2", "chunk_3"]


@pytest.mark.asyncio
async def test_stream_writer_lease_timeout():
    coordinator = StreamWriterLeaseCoordinator(default_duration_sec=5.0)
    surface = "terminal:stdout"

    async with coordinator.acquire_lease(surface, owner="holder", timeout_sec=1.0):
        # Second acquire should timeout because timeout_sec is 0.1s and holder holds lock
        with pytest.raises(LeaseAcquisitionTimeoutError):
            async with coordinator.acquire_lease(surface, owner="contender", timeout_sec=0.1):
                pass


def test_credential_pool_proactive_header_rate_limiting():
    pool = CredentialPool(auto_init_env=False)
    pool.add_key("openai", "sk-proj-test12345678901234567890")

    key_health = pool._pools["openai"][0]
    assert key_health.is_available is True

    # 1. Provide response headers indicating remaining requests = 0, retry-after = 15s
    headers = {
        "x-ratelimit-remaining-requests": "0",
        "retry-after": "15",
    }
    pool.record_response_headers("openai", "sk-proj-test12345678901234567890", headers)

    # Key should now be in cooldown proactively BEFORE any 429 error!
    assert key_health.is_in_cooldown is True
    assert key_health.is_available is False
    assert key_health.cooldown_until > time.time()
