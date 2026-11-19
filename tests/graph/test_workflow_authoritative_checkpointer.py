from unittest.mock import MagicMock, patch
from langgraph.checkpoint.base import BaseCheckpointSaver
from monika.application.graph.workflow import build_trading_graph


def test_build_trading_graph_memory_saver_when_no_db():
    """Verify that build_trading_graph without db_url uses MemorySaver fallback cleanly."""
    graph = build_trading_graph(db_url=None)
    assert getattr(graph, "checkpointer", None) is not None


def test_build_trading_graph_authoritative_postgres():
    """Verify that build_trading_graph with postgres url attaches direct postgres checkpointer."""
    with (
        patch("psycopg_pool.AsyncConnectionPool"),
        patch("langgraph.checkpoint.postgres.aio.AsyncPostgresSaver") as mock_saver,
    ):
        mock_pg_instance = MagicMock(spec=BaseCheckpointSaver)
        mock_saver.return_value = mock_pg_instance

        graph = build_trading_graph(db_url="postgresql+asyncpg://user:pass@localhost:5432/trading")
        assert getattr(graph, "checkpointer", None) is mock_pg_instance
        assert getattr(mock_pg_instance, "_needs_setup", False) is True
