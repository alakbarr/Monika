"""Full branch coverage tests for monika.application.agent.team.team_messaging."""

from __future__ import annotations

import asyncio
import pytest

from monika.application.agent.team.team_messaging import (
    TeamMessageType,
    TeamMessagingRouter,
    get_team_messaging_router,
)


@pytest.mark.asyncio
async def test_team_messaging_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    router = TeamMessagingRouter(max_inbox_size=2)
    await router.register_agent(" lead ")
    await router.register_agent("worker")

    # Fill worker inbox past capacity via direct messages (drops oldest)
    m1 = await router.send_message("lead", "worker", "one")
    assert m1.to_dict()["content"] == "one"
    await router.send_message("lead", "worker", "two")
    await router.send_message("lead", "worker", "three")

    msgs = await router.receive_messages("worker", max_messages=10)
    assert [m.content for m in msgs] == ["two", "three"]

    # Direct overflow where task_done raises ValueError / QueueEmpty
    await router.send_message("lead", "worker", "a")
    await router.send_message("lead", "worker", "b")
    worker_q = router._inboxes["worker"]
    orig_get = worker_q.get_nowait

    def boom_get():
        raise asyncio.QueueEmpty()

    monkeypatch.setattr(worker_q, "get_nowait", boom_get)
    # Use a fresh message; queue full -> get_nowait raises -> put waits unless space freed
    # Instead, test task_done raising ValueError after real get_nowait
    monkeypatch.setattr(worker_q, "get_nowait", orig_get)
    monkeypatch.setattr(worker_q, "task_done", lambda: (_ for _ in ()).throw(ValueError("bad")))
    await router.send_message("lead", "worker", "c")

    # Broadcast overflow dropping oldest & ignoring task_done ValueError
    await router.send_message("lead", "worker", "d")
    await router.send_message("lead", "*", "bcast1", message_type=TeamMessageType.BROADCAST)
    await router.send_message("lead", "all", "bcast2", message_type=TeamMessageType.BROADCAST)

    # Drain on unregister with ValueError from task_done + empty queue loop exit + idle inbox
    await router.register_agent("idle")
    await router.unregister_agent("idle")
    await router.unregister_agent("worker")
    await router.unregister_agent("never-registered")

    # Timeout receive: empty -> TimeoutError
    timed_out = await router.receive_messages("lead", timeout_seconds=0.01)
    assert timed_out == []

    # Timeout receive: message arrives while awaiting (with max_messages=1 to exit while immediately)
    async def delayed_send() -> None:
        await asyncio.sleep(0.01)
        await router.send_message("worker", "lead", "arrived")

    sender_task = asyncio.create_task(delayed_send())
    got = await router.receive_messages("lead", max_messages=1, timeout_seconds=1.0)
    await sender_task
    assert len(got) == 1
    assert got[0].content == "arrived"

    # Singleton accessor
    assert isinstance(get_team_messaging_router(), TeamMessagingRouter)
