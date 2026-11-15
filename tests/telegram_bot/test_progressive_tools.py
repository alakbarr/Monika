import pytest
from monika.interfaces.telegram.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS


def test_chat_tool_router_progressive_loading():
    """Memastikan ChatToolRouter memuat tool secara progresif tanpa membakar token."""
    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    total_tools_count = len(OPERATOR_INTERACTIVE_TOOLS)
    assert total_tools_count >= 30, f"Total tools seharusnya >= 30, terdeteksi: {total_tools_count}"

    # 1. Kueri portofolio tunggal -> hanya tool portofolio (< 10 tools)
    tools_balance = router.route_tools_for_query("Berapa balance dan equity akun saya sekarang?")
    assert 1 <= len(tools_balance) <= 10
    tool_names_balance = [t["name"] for t in tools_balance]
    assert "get_account_info" in tool_names_balance
    assert "get_open_positions" in tool_names_balance

    # 2. Kueri trading -> memuat propose_action & account tools
    tools_trade = router.route_tools_for_query("Beli 0.1 lot EURUSD pasang SL di 1.0850")
    tool_names_trade = [t["name"] for t in tools_trade]
    assert "propose_action" in tool_names_trade
    assert len(tools_trade) < total_tools_count

    # 3. Kueri sapaan murni -> Zero-Tool mode (hemat 100% token)
    tools_greet = router.route_tools_for_query("Halo selamat pagi")
    assert len(tools_greet) == 0

    # 4a. Kueri ambigu domain-netral -> Domain-neutral General Primitives (7 tools), BUKAN trading bias!
    tools_ambiguous = router.route_tools_for_query("Menurutmu bagaimana kondisi sekarang?")
    assert len(tools_ambiguous) == len(router.GENERAL_TOOL_NAMES)
    tool_names_ambiguous = {t["name"] for t in tools_ambiguous}
    assert {"web_search", "read_url", "read_file", "search_tools", "get_system_health"} <= tool_names_ambiguous
    assert "propose_action" not in tool_names_ambiguous

    # 4b. Kueri ambigu dengan explicit domain='trading' -> Trading Core Primitives (terbatas, bukan 36+ tools)
    tools_ambiguous_trading = router.route_tools_for_query("Menurutmu bagaimana kondisi sekarang?", domain="trading")
    assert 6 <= len(tools_ambiguous_trading) <= router.MAX_ROUTED_TOOLS
    tool_names_trading_fb = {t["name"] for t in tools_ambiguous_trading}
    assert {"get_account_info", "propose_action", "get_market_session"} <= tool_names_trading_fb

    # 5. Kueri kompleks multi-domain (>= 3 domain) -> bounded union, bukan full catalog
    complex_query = (
        "Cek balance portofolio saya, bagaimana teknikal chart EURUSD dan RSI-nya, "
        "serta bagaimana berita makro CPI dan sentimen VIX hari ini?"
    )
    tools_complex = router.route_tools_for_query(complex_query)
    assert 1 < len(tools_complex) < total_tools_count
    assert {"get_account_info", "get_chart", "get_fedwatch_probabilities"} <= {t["name"] for t in tools_complex}
