# ==============================================================================
# File: tests/utils/test_instrument_identity.py
# ==============================================================================

from monika.domain.market.instrument_identity import resolve_instrument_identity


def test_resolve_instrument_identity_known_commodities():
    """Verify alias mapping and canonical resolution for commodities."""
    gold1 = resolve_instrument_identity("GOLD")
    gold2 = resolve_instrument_identity("XAUUSD")
    gold3 = resolve_instrument_identity("xau/usd")

    assert gold1.canonical_symbol == "XAUUSD"
    assert gold2.canonical_symbol == "XAUUSD"
    assert gold3.canonical_symbol == "XAUUSD"
    assert gold1.asset_class == "COMMODITY"
    assert gold1.cot_code == "088691"
    assert gold1.pip_size == 0.01

    oil = resolve_instrument_identity("WTI")
    assert oil.canonical_symbol == "XTIUSD"
    assert oil.asset_class == "COMMODITY"
    assert oil.cot_code == "067651"


def test_resolve_instrument_identity_forex():
    """Verify forex pairs resolution, base/quote extraction, and pip sizes."""
    eur = resolve_instrument_identity("EURUSD")
    assert eur.canonical_symbol == "EURUSD"
    assert eur.asset_class == "FOREX"
    assert eur.base_currency == "EUR"
    assert eur.quote_currency == "USD"
    assert eur.pip_size == 0.0001

    jpy = resolve_instrument_identity("USDJPY")
    assert jpy.canonical_symbol == "USDJPY"
    assert jpy.pip_size == 0.01


def test_resolve_instrument_identity_crypto():
    """Verify crypto identity, 24/7 session flag, and CME COT code."""
    btc = resolve_instrument_identity("btc")
    assert btc.canonical_symbol == "BTCUSD"
    assert btc.asset_class == "CRYPTO"
    assert btc.is_24_7 is True
    assert btc.cot_code == "133741"


def test_cot_code_helpers_and_mappings():
    """Verify single-source-of-truth COT code helpers and alias mappings."""
    from monika.domain.market.instrument_identity import (
        COT_CODE_TO_SYMBOL_MAP,
        SYMBOL_TO_COT_MAP,
        get_cot_code_for_symbol,
        get_symbol_for_cot_code,
    )

    assert get_cot_code_for_symbol("GOLD") == "088691"
    assert get_cot_code_for_symbol("XAUUSD") == "088691"
    assert get_cot_code_for_symbol("WTI") == "067651"
    assert get_cot_code_for_symbol("UKOIL") == "067651"
    assert get_cot_code_for_symbol("BTC") == "133741"
    assert get_cot_code_for_symbol("BTCUSD") == "133741"
    assert get_cot_code_for_symbol("UNKNOWN_COIN") is None

    assert get_symbol_for_cot_code("088691") == "XAUUSD"
    assert get_symbol_for_cot_code("067651") == "XTIUSD"
    assert get_symbol_for_cot_code("133741") == "BTCUSD"
    assert get_symbol_for_cot_code("099741") == "EURUSD"

    assert SYMBOL_TO_COT_MAP["BTCUSD"] == "133741"
    assert SYMBOL_TO_COT_MAP["XBRUSD"] == "067651"
    assert COT_CODE_TO_SYMBOL_MAP["133741"] == "BTCUSD"


def test_us_equity_cfd_identity_and_no_fx_or_commodity_collisions():
    """Verify curated 303 US equity CFDs and #affix normalization prevent FX/XTI/Crypto collisions."""
    import json
    from pathlib import Path
    from monika.domain.market.currency_utils import get_symbol_currencies
    from monika.domain.market.instrument_identity import (
        is_equity_cfd_symbol,
        strip_broker_affixes,
    )

    universe_path = Path("config/universes/us_equities_303.json")
    raw = json.loads(universe_path.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else raw.get("symbols", raw.get("instruments", []))
    assert len(items) == 303

    banned_anomalies = {"#ALGN", "#CNC", "#DXCM", "#FISV", "#NWS", "#SNOW", "#SNPS", "#TEAM", "#TTD", "ORACLE", "#ORCL"}
    seen_canonical = set()
    for item in items:
        sym = item["symbol"] if isinstance(item, dict) else item
        canon = strip_broker_affixes(sym)
        seen_canonical.add(canon)
        if isinstance(item, dict) and "contract_size" in item:
            assert float(item["contract_size"]) == 100.0
    assert len(seen_canonical) == 303
    assert seen_canonical.isdisjoint({strip_broker_affixes(b) for b in banned_anomalies})

    # Crucial collision cases: short tickers, len==6 tickers, oil/crypto lookalikes, suffixes
    for eq_sym in (
        "#A",
        "#CL",
        "#CLX",
        "#ECL",
        "CCL",
        "RCL",
        "AMAZON",
        "GOOGLE",
        "NVIDIA",
        "DISNEY",
        "#ADM.US",
        "#ADP.US",
        "#SOLV",
        "#ABBV",
    ):
        assert is_equity_cfd_symbol(eq_sym) is True, f"{eq_sym} not recognized as EQUITY_CFD"
        ident = resolve_instrument_identity(eq_sym)
        assert ident.asset_class == "EQUITY_CFD", f"{eq_sym} misclassified as {ident.asset_class}"
        assert ident.pip_size == 0.01
        assert ident.point_size == 0.01
        assert get_symbol_currencies(eq_sym) == ("USD",)

    assert resolve_instrument_identity("#CL").canonical_symbol != "XTIUSD"
    assert resolve_instrument_identity("CL").canonical_symbol != "XTIUSD"
    assert resolve_instrument_identity("GOOGLE").asset_class == "EQUITY_CFD"
    assert resolve_instrument_identity("AMAZON").asset_class == "EQUITY_CFD"
    assert resolve_instrument_identity("NVIDIA").asset_class == "EQUITY_CFD"
    assert resolve_instrument_identity("#ORACLE").asset_class == "EQUITY_CFD"
    assert strip_broker_affixes("#AAPL.US") == "AAPL"
    assert strip_broker_affixes("#ABBV.raw") == "ABBV"
    assert resolve_instrument_identity("XAUUSD").asset_class == "COMMODITY"
    assert resolve_instrument_identity("EURUSD").asset_class == "FOREX"


def test_equity_yahoo_ticker_mapping_and_bidirectional_lookup_aliases() -> None:
    from monika.domain.market.instrument_identity import (
        EQUITY_YAHOO_TICKER_MAP,
        equity_lookup_aliases,
        is_equity_cfd_symbol,
        to_yfinance_equity_ticker,
    )

    assert is_equity_cfd_symbol("COCA-COLA") is True
    assert is_equity_cfd_symbol("COCACOLA") is True
    assert to_yfinance_equity_ticker("") == ""
    assert to_yfinance_equity_ticker("#AAPL.US") == "AAPL"
    assert to_yfinance_equity_ticker("COCA-COLA") == "KO"
    assert to_yfinance_equity_ticker("#BRKB") == "BRK-B"
    assert to_yfinance_equity_ticker("BK") == "BNY"
    assert to_yfinance_equity_ticker("#BGNE") == "ONC"
    assert to_yfinance_equity_ticker("#MMC") == "MRSH"
    assert to_yfinance_equity_ticker("#SQ") == "XYZ"
    assert to_yfinance_equity_ticker("#YY") == "JOYY"
    assert to_yfinance_equity_ticker("#IAC") == "PPLI"
    assert to_yfinance_equity_ticker("HP") == "HPQ"
    assert to_yfinance_equity_ticker("GOOGLE") == "GOOGL"
    assert len(EQUITY_YAHOO_TICKER_MAP) == 25

    assert equity_lookup_aliases("") == frozenset()
    assert equity_lookup_aliases("APPLE") == frozenset({"APPLE", "AAPL"})
    assert equity_lookup_aliases("AAPL") == frozenset({"AAPL", "APPLE"})
    assert equity_lookup_aliases("#BRKB") == frozenset({"BRKB", "BRK-B"})
    assert equity_lookup_aliases("BRK-B") == frozenset({"BRKB", "BRK-B"})
    assert equity_lookup_aliases("#MSFT.US") == frozenset({"MSFT", "MICROSOFT"})
