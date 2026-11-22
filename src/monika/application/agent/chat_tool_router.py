# ==============================================================================
# Package: monika.application.agent
# File: chat_tool_router.py
# ==============================================================================

"""
Chat Tool Router — Progressive Tool Loading for Cognitive Chat Agent.

Reduces 70-90% input token overhead by loading only the relevant tool subset matching
the user's query intent, backed by an automated fail-safe fallback bundle.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Dict, FrozenSet, List, Optional, Set

logger = logging.getLogger("Monika.Application.ChatToolRouter")


class ChatToolRouter:
    """Routes Telegram queries to a precise tool subset."""

    TRADE_KEYWORDS = re.compile(
        r"\b(buy|sell|beli|jual|close|(?:buka|membuka)\s+(?:posisi|order|trade)|(?:tutup|menutup)\s+(?:semua\s+)?(?:posisi|order|trade)|pasang|order(?!\s*book)|eksekusi|lot|tp|take\s*profit|sizing|lot\s*size|hitung\s*lot|margin|alert|price\s*alert|(?:ingetin|ingatkan)\s*(?:soal\s*)?harga|trailing|trailing\s*stop|trigger\s*order|price\s*trigger)\b|(?<!optimasi\s)(?<!optimasi\s\s)\b(sl|stop\s*loss)\b",
        re.IGNORECASE,
    )

    DIAGNOSTIC_PATTERNS = re.compile(
        r"\b(kenapa|mengapa|alasan|kok|investigasi|audit)\b.*\b(sl|stop\s*loss|loss|rugi|minus|floating|gak\s*(?:buka|open|ambil|entry)|tidak\s*(?:buka|open|ambil|entry)|(?:di)?tolak|reject|gagal|kalah|kena|lewatkan|skip|diam(?:\s*aja)?|nganggur|tidur|pasif|bengong|buy|sell|beli|jual|entry|posisi)\b|\b(kenapa\s+(?:bot|agent|monika)\s+(?:gak|tidak|belum)\s+(?:buka|open|ambil|trading|entry))\b",
        re.IGNORECASE,
    )

    CONDITIONAL_ANALYSIS_PATTERNS = re.compile(
        r"\b(aman(?:\s*gak|\s*tidak|\s*kah)?|bisa\s+(?:buy|sell|beli|jual)|boleh\s+(?:buy|sell)|bagus(?:\s*gak|\s*an)?|apakah\s+(?:buy|sell|bagus)|rekomendasi|setup\s*(?:terbaik|bagus|hari\s*ini)|market\s*scan|peluang)\b",
        re.IGNORECASE,
    )

    PRE_EVENT_PATTERNS = re.compile(
        r"\b(beberapa jam lagi|sebelum rilis|prediksi.*(?:rilis|data|ekspektasi|konsensus|pce|cpi|nfp|gdp|suku bunga|inflasi)|nowcast|kejutan.*pasar|pra-rilis|pre-event)\b",
        re.IGNORECASE,
    )

    DAILY_PLAYBOOK_PATTERNS = re.compile(
        r"\b(hari ini ada berita apa|penggerak pasar|peluang.*(?:bagus|jelas|hari ini)|pair.*peluang|fokus trading hari ini|playbook.*hari ini|katalis.*hari ini)\b",
        re.IGNORECASE,
    )

    SCRIPTING_PATTERNS = re.compile(
        r"\b(script|python|korelasi.*rolling|sandbox|code|kode|rumus|hurst|kelly|plateau|custom\s*indicator|otomatisasi|automation|tulis\s+kode|buatkan\s+script|jalankan\s+script|simpan\s+script|save\s+script|list\s+script|daftar\s+script|run\s+script)\b",
        re.IGNORECASE,
    )

    CODING_PATTERNS = re.compile(
        r"\b(pytest|unittest|unit\s*test|integration\s*test|failing\s*test|test\s*suite|test\s*case|"
        r"traceback|stack\s*trace|refactor|codebase|repository|repo|bugfix|bug\s*fix|bug|"
        r"ruff|pyright|mypy|lint|merge\s*conflict|pull\s*request|"
        r"python\s*(?:script|file|module|test)|"
        r"git\s+(?:status|diff|log|show|commit|add|checkout|branch|stash)|"
        r"(?:review|audit|periksa|analisis|cek|debug|trace)\s+(?:kode|code|fungsi|function|modul|module|class|file|arsitektur|architecture|implementasi)|"
        r"perbaiki\s+(?:kode|code|test|pytest|error|bug|file)|"
        r"benerin\s+(?:kode|code|test|pytest|error|bug|file))\b"
        r"|(?:^|[\s(/])(?:src|tests|scripts)/|\.py\b",
        re.IGNORECASE,
    )

    CODING_TOOL_NAMES = (
        "read_file",
        "apply_file_patch",
        "write_file",
        "search_files",
        "terminal",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "execute_code",
        "lsp_query",
        "present_deliverables",
        "enter_plan_mode",
        "todo_write",
        "read_system_logs",
    )

    DEVOPS_PATTERNS = re.compile(
        r"\b(docker|compose|kubernetes|k8s|kubectl|helm|terraform|ansible|nginx|caddy|"
        r"systemd|systemctl|journalctl|ci/cd|github\s+actions|pipeline|deploy|deployment|"
        r"container|pod|service\s+logs|server\s+logs|reverse\s+proxy|ssl\s+cert|port\s+listening|"
        r"cron\s*job|health\s*check|uvicorn|gunicorn|supervisor)\b",
        re.IGNORECASE,
    )

    DEVOPS_TOOL_NAMES = (
        "read_file",
        "terminal",
        "apply_file_patch",
        "write_file",
        "search_files",
        "read_system_logs",
        "process_manage",
        "get_system_health",
        "search_tools",
        "load_tool_category",
        "describe_tool",
    )

    GENERAL_TOOL_NAMES = (
        "web_search",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "get_system_health",
    )

    CUA_PATTERNS = re.compile(
        r"\b(desktop|gui|mouse|computer_use|aplikasi\s*desktop|buka\s+aplikasi|open\s+app|"
        r"klik\s+(?:tombol|button|menu|koordinat)|click\s+(?:on|button|menu|coordinate)|"
        r"ketik(?:kan)?\s+(?:di|pada|teks)|type_text|key_press|"
        r"(?:ambil|take|capture)\s*(?:desktop|screen|layar)?\s*screenshot|screenshot\s+(?:layar|desktop|terminal|mt5)|tangkap\s+layar)\b",
        re.IGNORECASE,
    )

    CUA_TOOL_NAMES = (
        "computer_use",
        "terminal",
        "browser",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "capture_terminal_screenshot",
        "process_manage",
        "write_file",
        "present_deliverables",
    )

    GENERAL_RESEARCH_TOOL_NAMES = (
        "web_search",
        "read_url",
        "browser",
        "search_academic",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
        "search_social_sentiment",
        "write_file",
        "present_deliverables",
    )

    MAX_ROUTED_TOOLS = 16

    DOMAIN_BASELINES: Dict[str, tuple[str, ...]] = {
        "trading": (
            "search_tools",
            "load_tool_category",
            "describe_tool",
            "get_market_quote",
            "get_system_health",
            "get_account_info",
            "web_search",
        ),
        "coding": ("search_tools", "load_tool_category", "describe_tool"),
        "devops": ("search_tools", "load_tool_category", "describe_tool", "get_system_health"),
        "cua": ("search_tools", "load_tool_category", "describe_tool"),
        "research": ("search_tools", "load_tool_category", "describe_tool"),
        "general": ("search_tools", "load_tool_category", "describe_tool", "web_search", "get_system_health"),
        "workspace": ("search_tools", "load_tool_category", "describe_tool", "present_deliverables"),
        "skill": ("search_tools", "load_tool_category", "describe_tool", "present_deliverables"),
    }

    GREETING_PATTERNS = re.compile(
        r"^(halo|hai|hi|hello|hey|selamat\s+(pagi|siang|sore|malam)|assalamualaikum|tes|test|ping|p|siapa\s+kamu|terima\s*kasih|makasih|thanks|thank\s*you)\b",
        re.IGNORECASE,
    )

    PORTFOLIO_PATTERNS = re.compile(
        r"\b(posisi|position|saldo|balance|equity|pnl|profit|rugi|loss|minus|untung|margin|kinerja|performance|paper|history|riwayat|trigger|drawdown|korelasi|correlation|akun|kondisi\s*akun|rekap|floating|unrealized|modal|deposit|komisi|commission|swap|fee|biaya\s*broker|tick|tick\s*flow|delta\s*tick|export\s*tick|raw\s*tick)\b|(?:(?:minggu|hari)\s*ini.*(?:pnl|profit|rugi|transaksi|saldo|posisi|trade))|(?:(?:pnl|profit|rugi|transaksi|saldo|posisi|trade).*(?:minggu|hari)\s*ini)",
        re.IGNORECASE,
    )

    MACRO_PATTERNS = re.compile(
        r"\b(makro|macro|fundamental|berita|news|fomc|cpi|nfp|fed|fedwatch|kalender|calendar|dxy|dollar|dolar|greenback|vix|yield|treasury|suku\s*bunga|interest\s*rate|cot|sesi|session|eia|inventory|cadangan\s*minyak|dot\s*plot|sep|rate\s*cut|rate\s*hike|inflasi|inflation|pce|gdp|ppi|pengangguran|unemployment|payroll|hawkish|dovish|press\s*conference|konferensi\s*pers|bank\s*sentral|central\s*bank|kebijakan\s*moneter|monetary\s*policy|statement|minutes|notulen|redline|diff|market|pasar|kondisi\s*pasar|situasi\s*pasar|keadaan\s*pasar|event|events|agenda|volatil\w*|powell|lagarde|ueda|bailey|bi_rate|bank\s*indonesia|idr|usdidr|rupiah|jisdor|bps|earnings|laba\s*perusahaan|corporate\s*earnings|eps)\b|\b(kenapa|mengapa|alasan|penyebab)\b.*\b(naik|turun|rally|drop|lonjak|anjlok|menguat|melemah)\b",
        re.IGNORECASE,
    )

    TECHNICAL_PATTERNS = re.compile(
        r"\b(chart|grafik|teknikal|technical|indikator|indicator|rsi|macd|ema|sma|smc|ict|fvg|order\s*block|ob|swing|support|resistance|bos|choch|fibonacci|fibo|adr|range|level|regime|trend|trending|ranging|momentum|harga|price|quote|(?:exchange\s*rate|rate\s*of\s*change|roc)|spread|candle|setup|sinyal|signal|sweep|liquidity\s*sweep|pattern|pattern\s*similarity|pola|smt|smt\s*divergence|divergence|divergensi|pivot|camarilla|woodie|ichimoku|tenkan|kijun|cloud|awan|harmoni|harmonic|gartley|bat|butterfly|crab|double\s*top|double\s*bottom|head\s*and\s*shoulders|h&s|ih&s|stochastic|seasonality|musiman)\b",
        re.IGNORECASE,
    )

    SYMBOL_PATTERNS = re.compile(
        r"\b(eurusd|gbpusd|usdjpy|audusd|usdcad|usdchf|nzdusd|eurgbp|euraud|gbpjpy|cadjpy|chfjpy|audnzd|audjpy|eurchf|gbpaud|gbpcad|gbpchf|nzdjpy|xauusd|gold|emas|btcusd|btc|bitcoin|xtiusd|wti|oil|minyak|xbrusd|brent|ethusd|eth|eu|gu|uj|gj|au|uc|nu|ej|eg|us30|nasdaq|ustec|spx|dow|usdidr)\b",
        re.IGNORECASE,
    )

    SYSTEM_PATTERNS = re.compile(
        r"\b(status|health|server|token|biaya|cost|usage|log|aktivitas|activity|audit|koneksi|konek|restart|uptime|risk|resiko|circuit\s*breaker|doctor|diagnostik|cron|tiap|setiap|jadwal|schedule|rutin|remind|ingat\w*|ingetin|ingatkan|notif\w*|konfigurasi|setting\w*|settings|atur\w*|screenshot|layar|tangkap\s*layar|cpu|ram|memory|memori|disk|resource|resources|telemetri|telemetry|terminal|cmd|powershell|bash|shell|gui|mouse|klik|click|ketik|type|latency|latensi|rtt|backup|ngapain|lagi\s*apa|sedang\s*apa|compile|mql5|expert\s*advisor|\bea\b|broker\s*logs?|algo\s*trading)\b|\b(?:cek\s+)?ping\s+(?:server|bot|host|ip|jaringan|koneksi)\b",
        re.IGNORECASE,
    )

    RESEARCH_PATTERNS = re.compile(
        r"\b(deep-research|deep\s*research|riset\s*mendalam|investigasi|konsensus|whisper|saturasi|ekspektasi|skenario|intel|intelijen|pre-event|breaking|geopolitik|event\s*makro|macro\s*event|probabilitas\s*event|event\s*probability|web[- ]?search|search|cari(?!\s*setup)|browsing|(?:academic\s*paper|paper\s*akademik|research\s*paper|whitepaper)|akademik|academic|arxiv|browser|drission|cloudflare|paywall|twitter|tweet|reddit|forum|social\s*sentiment)\b|^\s*/research\b",
        re.IGNORECASE,
    )

    INTEL_PATTERNS = re.compile(
        r"\b(ingat(?:kan)?\s+bahwa|catat\s+bahwa|simpan\s+(?:info|intel|informasi|catatan)|intelijen\s+pasar|market\s+intel)\b",
        re.IGNORECASE,
    )

    SKILL_PATTERNS = re.compile(
        r"\b(buat\s+skill|tambah\s+skill|create\s+skill|generate\s+skill|bikin\s+skill|skill\s+baru|skill|plugin)\b",
        re.IGNORECASE,
    )

    LEARNING_PATTERNS = re.compile(
        r"\b(belajar|learn|learning|refleksi|reflection|negative\s*constraint|lesson|crystalliz(?:e|er)|kesalahan)\b|\b(evaluasi|eval)\b(?!\s+(?:breakout|chart|setup|pair|indikator|teknikal|harga|candle|level|fvg|ob|sweep))",
        re.IGNORECASE,
    )

    BACKTEST_PATTERNS = re.compile(
        r"\b(backtest|simulasi|monte\s*carlo|walk[- ]?forward|wfa|forward\s*test|harness|arena|plateau|curve[- ]?fitting|overfitting|optimasi\s*parameter)\b",
        re.IGNORECASE,
    )

    TIMESFM_PATTERNS = re.compile(r"\b(proyeksi|forecast|timesfm|prediksi|kuantil|quantile)\b", re.IGNORECASE)

    SENTIMENT_PATTERNS = re.compile(
        r"\b(sentimen|sentiment|mood|fear|greed|funding\s*rate|funding|retail|fxssi)\b", re.IGNORECASE
    )

    REPORT_PATTERNS = re.compile(
        r"\b(tearsheet|laporan|report|kinerja|performa|performance|equity\s*curve|drawdown|stats|statistik|sharpe|sortino|expectancy|excel|xlsx|docx|word|pptx|powerpoint|slide|deck|presentasi|pitch|pdf|export.*data|export.*transaksi|parquet|win\s*rate|pnl\s*per\s*pair|evaluasi\s*rugi)\b",
        re.IGNORECASE,
    )

    DATABASE_PATTERNS = re.compile(
        r"\b(database|db|tabel|table|schema|skema|kolom|record|records|baris|row|rows|query|select|insert|update|delete|mutasi|mutation|debate\s*transcripts?)\b",
        re.IGNORECASE,
    )

    WORKSPACE_PATTERNS = re.compile(
        r"\b(obsidian|notion|google|gdrive|drive|gsheet|gsheets|gdoc|gdocs|catatan|jurnal|journal|note|notes|excel|spreadsheet|sheet|sheets|csv|xlsx|xls|dokumen|doc|docx|vault|tulis|baca\s*file|simpan\s*ke|folder|direktori|directory|file)\b",
        re.IGNORECASE,
    )

    COMMAND_PATTERNS = {
        re.compile(
            r"^/(note|notes|catatan|jurnal|journal|excel|sheet|doc|workspace|file|drive|gdrive|gsheet)\b", re.IGNORECASE
        ): [
            "mcp_filesystem_workspace_fs_read_file",
            "mcp_filesystem_workspace_fs_write_file",
            "mcp_filesystem_workspace_fs_list_directory",
            "mcp_filesystem_workspace_fs_search_files",
            "mcp_excel_tabular_excel_read_sheet",
            "mcp_excel_tabular_excel_append_row",
            "mcp_excel_tabular_excel_list_sheets",
            "mcp_excel_tabular_excel_create_sheet",
        ],
        re.compile(r"^/(database|db|schema|tables|tabel|sql)\b", re.IGNORECASE): [
            "inspect_database_schema",
            "read_database_records",
            "query_database_sql",
            "propose_action",
        ],
        re.compile(r"^/(trade|buy|sell|order|close|beli|jual|buka|tutup)\b", re.IGNORECASE): [
            "propose_action",
            "get_account_info",
            "get_open_positions",
            "get_spread_snapshot",
            "get_risk_state",
            "get_market_session",
            "get_price_history",
            "get_technical_indicators",
            "get_chart",
            "calculate_position_size",
            "calculate_margin",
            "get_broker_expenses_summary",
        ],
        re.compile(r"^/(status|health|ping|system|telemetry)\b", re.IGNORECASE): [
            "get_system_health",
            "get_token_usage_and_costs",
            "get_recent_activity",
            "get_risk_state",
            "get_server_telemetry",
            "capture_terminal_screenshot",
            "read_system_logs",
        ],
        re.compile(r"^/(positions|posisi|balance|saldo|equity|pnl|portfolio)\b", re.IGNORECASE): [
            "get_account_info",
            "get_open_positions",
            "get_paper_trading_performance",
            "get_trade_history",
            "get_active_triggers",
            "get_trade_details",
            "get_risk_state",
            "get_broker_expenses_summary",
            "simulate_price_shock",
        ],
        re.compile(r"^/(chart|grafik|analisis|analysis|ta|teknikal)\b", re.IGNORECASE): [
            "get_chart",
            "get_price_history",
            "get_technical_indicators",
            "get_multi_timeframe_summary",
            "get_atr",
            "get_swing_points",
            "get_structure_breaks",
            "get_smc_zones",
            "get_fibonacci_levels",
            "get_price_momentum",
            "get_daily_range_context",
            "get_optimal_intraday_levels",
            "get_market_regime",
            "get_asset_analysis",
            "get_spread_snapshot",
            "get_timesfm_forecast",
        ],
        re.compile(r"^/(macro|makro|brief|calendar|kalender|news|berita|vix|dxy)\b", re.IGNORECASE): [
            "get_fedwatch_probabilities",
            "get_central_bank_expectations",
            "get_treasury_yields",
            "get_interest_rates",
            "get_eia_oil_inventory",
            "diff_central_bank_documents",
            "get_bond_yield_spreads",
            "get_economic_calendar",
            "get_fundamental_brief",
            "get_dxy",
            "get_vix",
            "get_news_digest",
            "get_cot_report",
            "get_market_session",
            "get_news_items",
            "get_spread_snapshot",
            "web_search",
            "save_market_intelligence",
            "list_active_intelligence",
        ],
        re.compile(r"^/(research|riset)\b", re.IGNORECASE): [
            "web_search",
            "read_url",
            "save_market_intelligence",
            "browser",
            "search_academic",
            "search_social_sentiment",
            "get_fedwatch_probabilities",
            "get_central_bank_expectations",
            "get_treasury_yields",
            "get_interest_rates",
            "get_eia_oil_inventory",
            "diff_central_bank_documents",
            "get_economic_calendar",
            "get_news_digest",
            "get_cot_report",
            "propose_action",
        ],
        re.compile(r"^/(forecast|timesfm|proyeksi)\b", re.IGNORECASE): [
            "get_timesfm_forecast",
            "get_price_history",
            "get_technical_indicators",
            "get_optimal_intraday_levels",
            "get_daily_range_context",
            "get_market_regime",
            "get_atr",
            "get_chart",
        ],
        re.compile(r"^/(sentiment|sentimen|mood)\b", re.IGNORECASE): [
            "get_fear_greed_index",
            "get_funding_rate",
            "get_retail_sentiment",
            "get_forex_sentiment",
            "get_fxssi_sentiment",
            "get_structured_sentiment",
        ],
        re.compile(r"^/(report|laporan|tearsheet|stats|kinerja|performance)\b", re.IGNORECASE): [
            "get_paper_trading_performance",
            "get_trade_history",
            "get_trade_details",
            "get_edge_tracker_status",
            "get_calibration_status",
            "get_risk_state",
        ],
        re.compile(r"^/(risk|risiko|exposure)\b", re.IGNORECASE): [
            "get_risk_state",
            "get_system_health",
            "get_account_info",
            "get_open_positions",
        ],
        re.compile(r"^/(calibration|kalibrasi)\b", re.IGNORECASE): [
            "get_calibration_status",
            "get_market_correlations",
        ],
        re.compile(r"^/(edge|alpha|strategi)\b", re.IGNORECASE): [
            "get_edge_tracker_status",
            "get_market_regime",
            "get_timesfm_forecast",
        ],
    }

    _STOPWORDS = {
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "did",
        "do",
        "does",
        "doing",
        "don",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "herself",
        "him",
        "himself",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "itself",
        "just",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "ourselves",
        "out",
        "over",
        "own",
        "s",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "t",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "dan",
        "di",
        "ke",
        "dari",
        "ini",
        "itu",
        "yang",
        "untuk",
        "pada",
        "adalah",
        "saya",
        "kamu",
        "bisa",
        "tolong",
        "apa",
        "apakah",
        "bagaimana",
        "coba",
        "mohon",
    }

    DANGEROUS_DEV_TOOLS: FrozenSet[str] = frozenset(
        {
            "terminal",
            "terminal_interactive_open",
            "terminal_interactive_send",
            "terminal_interactive_signal",
            "terminal_interactive_close",
            "computer_use",
            "execute_code",
            "write_file",
            "apply_file_patch",
            "patch",
            "manage_cron",
            "compile_mql5_ea",
            "process_manage",
            "restart_mt5_service",
            "restart_service",
            "update_config_parameter",
            "update_config",
        }
    )

    def __init__(self, all_tools: List[Dict[str, Any]]):
        self.all_tools = all_tools
        self.tool_map: Dict[str, Dict[str, Any]] = {t.get("name", ""): t for t in all_tools if t.get("name")}
        self._idf: Dict[str, float] = {}
        self._semantic_index: Dict[str, Dict[str, float]] = self._build_semantic_index()

    def _tokenize(self, text: str) -> List[str]:
        if not text:
            return []
        tokens = re.findall(r"[a-zA-Z0-9_\-]+", text.lower())
        return [t for t in tokens if len(t) >= 2 and t not in self._STOPWORDS]

    def _build_semantic_index(self) -> Dict[str, Dict[str, float]]:
        """Membangun indeks vektor TF-IDF yang dinormalisasi untuk setiap tool."""
        raw_tool_tokens: Dict[str, List[str]] = {}
        df: Dict[str, int] = {}

        for tool in self.all_tools:
            name = tool.get("name", "")
            if not name:
                continue

            doc_text = f"{name} {name.replace('_', ' ')} "
            doc_text += f"{tool.get('description', '')} "

            schema = tool.get("input_schema", {})
            props = schema.get("properties", {})
            for p_name, p_meta in props.items():
                doc_text += f"{p_name} {p_name.replace('_', ' ')} {p_meta.get('description', '')} "
                enums = p_meta.get("enum", [])
                if enums:
                    doc_text += " ".join(str(e) for e in enums) + " "

            tokens = self._tokenize(doc_text)
            raw_tool_tokens[name] = tokens
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1

        num_docs = len(raw_tool_tokens)
        self._idf = {tok: math.log((num_docs + 1.0) / (cnt + 0.5)) + 1.0 for tok, cnt in df.items()}

        index: Dict[str, Dict[str, float]] = {}
        for name, tokens in raw_tool_tokens.items():
            tf: Dict[str, float] = {}
            for tok in tokens:
                weight = 3.0 if tok in name.lower() else 1.0
                tf[tok] = tf.get(tok, 0.0) + weight

            tfidf: Dict[str, float] = {}
            for tok, count in tf.items():
                tfidf[tok] = (1.0 + math.log(count)) * self._idf.get(tok, 1.0)

            norm = sum(w * w for w in tfidf.values()) ** 0.5
            if norm > 0:
                index[name] = {tok: w / norm for tok, w in tfidf.items()}
            else:
                index[name] = tfidf

        return index

    def _semantic_vector_search(self, query: str, top_k: int = 10, min_score: float = 0.04) -> List[str]:
        """
        Melakukan pencarian semantic vector / TF-IDF matching antara kueri dan profil tool.
        Mengembalikan list nama tool yang paling relevan secara semantik.
        """
        q_tokens = self._tokenize(query)
        if not q_tokens:
            return []

        q_tf: Dict[str, float] = {}
        for t in q_tokens:
            q_tf[t] = q_tf.get(t, 0.0) + 1.0

        q_tfidf: Dict[str, float] = {}
        for t, count in q_tf.items():
            q_tfidf[t] = (1.0 + math.log(count)) * self._idf.get(t, 2.0)

        q_norm = sum(v * v for v in q_tfidf.values()) ** 0.5
        if q_norm == 0:
            return []
        q_vec = {t: v / q_norm for t, v in q_tfidf.items()}

        has_workspace_intent = bool(self.WORKSPACE_PATTERNS.search(query))
        scores: Dict[str, float] = {}
        for name, doc_vec in self._semantic_index.items():
            if name.startswith("mcp_") and not has_workspace_intent:
                continue
            sim = 0.0
            for tok, q_val in q_vec.items():
                if tok in doc_vec:
                    sim += q_val * doc_vec[tok]
                elif len(tok) >= 4:
                    for d_tok, d_val in doc_vec.items():
                        if tok in d_tok or d_tok in tok:
                            sim += q_val * d_val * 0.75
                            break
            if sim >= min_score:
                scores[name] = sim

        sorted_tools = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return [t[0] for t in sorted_tools[:top_k]]

    def update_tools(self, tools: List[Dict[str, Any]]) -> None:
        """Update or add new tools (e.g. dynamically loaded MCP tools) to the router."""
        changed = False
        for t in tools:
            name = t.get("name")
            if name and name not in self.tool_map:
                self.all_tools.append(t)
                self.tool_map[name] = t
                changed = True
        if changed:
            self._semantic_index = self._build_semantic_index()

    def _resolve_tool_entry(self, name: str) -> Optional[Dict[str, Any]]:
        """Resolve a tool name directly or via canonical aliases against `self.tool_map`."""
        if name in self.tool_map:
            return self.tool_map[name]
        alias_map = {
            "tool_search": "search_tools",
            "search_tools": "tool_search",
        }
        alt = alias_map.get(name)
        if alt and alt in self.tool_map:
            return self.tool_map[alt]
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            canonical = unified_tool_registry.resolve_name(name)
            if canonical and canonical in self.tool_map:
                return self.tool_map[canonical]
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return None

    def _get_tools_by_names(self, names: List[str]) -> List[Dict[str, Any]]:
        result = []
        missing: List[str] = []
        for n in names:
            entry = self._resolve_tool_entry(n)
            if entry is not None:
                result.append(entry)
            else:
                missing.append(n)
        if missing:
            logger.warning(f"ChatToolRouter: requested tool(s) not found in router catalog (no silent drop): {missing}")
        return result

    def find_missing_referenced_tools(self) -> List[str]:
        """Audit static tool name lists on this router and return any unmapped names."""
        candidates: List[str] = [
            *self.CODING_TOOL_NAMES,
            *self.CUA_TOOL_NAMES,
            *self.GENERAL_RESEARCH_TOOL_NAMES,
        ]
        for group in self.DOMAIN_BASELINES.values():
            candidates.extend(group)
        missing: List[str] = []
        seen: set[str] = set()
        for name in candidates:
            if name in seen:
                continue
            seen.add(name)
            if self._resolve_tool_entry(name) is None:
                missing.append(name)
        return missing

    def _finalize_selected(
        self,
        selected: List[Dict[str, Any]],
        *,
        intent_domain: str = "trading",
        max_tools: int = MAX_ROUTED_TOOLS,
    ) -> List[Dict[str, Any]]:
        """Deduplicate, inject domain-appropriate progressive baseline, and enforce hard cap <= 16 tools."""
        if not selected:
            return []

        cap = max(1, min(int(max_tools or self.MAX_ROUTED_TOOLS), self.MAX_ROUTED_TOOLS))
        domain_key = (intent_domain or "trading").strip().lower()
        baseline_names = self.DOMAIN_BASELINES.get(domain_key, self.DOMAIN_BASELINES["general"])

        # Order-preserving dedup of caller-selected tools + canonical alias suppression
        deduped: List[Dict[str, Any]] = []
        seen: set[str] = set()
        raw_names = {str(td.get("name") or "") for td in selected if isinstance(td, dict) and td.get("name")}
        suppressed_aliases: set[str] = set()
        if "execute_code" in raw_names:
            suppressed_aliases.add("execute_analysis_code")
        if "search_tools" in raw_names or "search_tools" in baseline_names:
            suppressed_aliases.add("tool_search")
        if "apply_file_patch" in raw_names:
            suppressed_aliases.add("patch")
        if "todo_write" in raw_names:
            suppressed_aliases.add("manage_todo")

        for tool_def in selected:
            if not isinstance(tool_def, dict):
                continue
            name = tool_def.get("name")
            if not name or name in seen or name in suppressed_aliases:
                continue
            deduped.append(tool_def)
            seen.add(name)

        baseline_present = [self.tool_map[inj] for inj in baseline_names if inj in self.tool_map]
        baseline_set = {t.get("name") for t in baseline_present if t.get("name")}
        missing_baseline = [t for t in baseline_present if t.get("name") not in seen]
        if len(deduped) + len(missing_baseline) <= cap:
            return deduped + missing_baseline

        # Reserve exact slots for every baseline tool first so mandatory baselines
        # (including search_tools/web_search) are never dropped when primary exceeds budget.
        non_baseline = [t for t in deduped if t.get("name") not in baseline_set]
        primary_budget = max(0, cap - len(baseline_present))
        return (non_baseline[:primary_budget] + baseline_present)[:cap]

    def _infer_intent_domain(self, tools: List[Dict[str, Any]], explicit_domain: Optional[str] = None) -> str:
        if explicit_domain and explicit_domain.strip():
            return explicit_domain.strip().lower()
        names = {t.get("name") for t in tools if isinstance(t, dict) and t.get("name")}
        if names & set(self.CODING_TOOL_NAMES):
            return "coding"
        if names & set(self.CUA_TOOL_NAMES):
            return "cua"
        if names & set(self.GENERAL_RESEARCH_TOOL_NAMES):
            return "research"
        return "trading"

    def route_tools_for_query(
        self,
        query: str,
        *,
        domain: Optional[str] = None,
        model_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        max_tools: Optional[int] = None,
        is_admin: Optional[bool] = None,
        allow_developer_tools: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """
        Hybrid Semantic Router with strict domain isolation and adaptive tool budget
        (<=16 default; <=8 for small/local/Ollama/:free/flash-lite COMPACT models).
        Option A Security: Non-admin sessions (is_admin=False or allow_developer_tools=False)
        are restricted from dangerous dev/OS tools.
        """
        strip_dangerous_tools = (is_admin is False) or (allow_developer_tools is False)
        effective_domain = domain
        if strip_dangerous_tools:
            if effective_domain in ("coding", "devops", "cua"):
                effective_domain = "trading"

        selected = self._route_tools_core(query, domain=effective_domain)
        if not selected:
            return selected

        if strip_dangerous_tools:
            selected = [
                td for td in selected if isinstance(td, dict) and td.get("name") not in self.DANGEROUS_DEV_TOOLS
            ]
            if not selected:
                return []

        adaptive_cap: Optional[int] = max(1, int(max_tools)) if max_tools is not None else None
        if adaptive_cap is None and (model_name or provider_name):
            from monika.infrastructure.llm.prompt_tiers import (
                PromptCapacityTier,
                _STRICT_EIGHT_TOOL_TAG_RE,
                resolve_adaptive_compact_tool_budget,
                resolve_prompt_capacity_tier,
            )

            settings_obj = getattr(self, "settings", None)
            clean_mod = str(model_name or "").strip().lower()
            tier = resolve_prompt_capacity_tier(
                model_name=model_name or "",
                provider_name=provider_name or "",
                settings=settings_obj,
            )
            if tier == PromptCapacityTier.COMPACT or bool(_STRICT_EIGHT_TOOL_TAG_RE.search(clean_mod)):
                adaptive_cap = resolve_adaptive_compact_tool_budget(
                    model_name=model_name or "",
                    provider_name=provider_name or "",
                    settings=settings_obj,
                )

        if adaptive_cap is not None and len(selected) > adaptive_cap:
            eff_domain = self._infer_intent_domain(selected, explicit_domain=domain)
            return self._finalize_selected(selected, intent_domain=eff_domain, max_tools=adaptive_cap)
        return selected

    def _route_tools_core(self, query: str, *, domain: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Hybrid Semantic Router with strict domain isolation and hard <=16 schema cap:
        1. Explicit domain overrides (`coding`, `cua`, `research`, `trading`).
        2. Fast Regex Matching for explicit bot commands (/trade, /status, /macro, etc.).
        3. Greeting / translation zero-tool fast path.
        4. Intent-isolated routing for coding, CUA, skill, workspace, and research vs trading.
        5. Ordered domain + semantic vector fallback capped within per-turn tool budgets.
        """
        if domain:
            dom = domain.strip().lower()
            if dom == "coding":
                selected = self._get_tools_by_names(list(self.CODING_TOOL_NAMES))
                if selected:
                    return self._finalize_selected(selected, intent_domain="coding")
            elif dom == "devops":
                selected = self._get_tools_by_names(list(self.DEVOPS_TOOL_NAMES))
                if selected:
                    return self._finalize_selected(selected, intent_domain="devops")
            elif dom == "general":
                selected = self._get_tools_by_names(list(self.GENERAL_TOOL_NAMES))
                if selected:
                    return self._finalize_selected(selected, intent_domain="general")
            elif dom == "cua":
                cua_names = list(self.CUA_TOOL_NAMES)
                if query and isinstance(query, str) and re.search(r"\b(mt5|metatrader|chart)\b", query, re.I):
                    cua_names = [
                        "capture_mt5_chart_screenshot",
                        "get_mt5_terminal_info",
                        "get_mt5_broker_logs",
                    ] + cua_names
                selected = self._get_tools_by_names(cua_names)
                if selected:
                    return self._finalize_selected(selected, intent_domain="cua")
            elif dom == "research":
                q_str = query if isinstance(query, str) else ""
                is_market_res = bool(
                    self.MACRO_PATTERNS.search(q_str)
                    or self.SYMBOL_PATTERNS.search(q_str)
                    or self.TRADE_KEYWORDS.search(q_str)
                )
                if not is_market_res:
                    selected = self._get_tools_by_names(list(self.GENERAL_RESEARCH_TOOL_NAMES))
                    if selected:
                        return self._finalize_selected(selected, intent_domain="research")

        if not query or not isinstance(query, str) or not query.strip():
            return self.all_tools

        q_clean = query.strip()

        # 0. Translation bypass (0 tools, pure LLM turn)
        if re.search(r"^(translate|terjemahkan|artikan)\b", q_clean, re.IGNORECASE):
            if not any(
                k in q_clean.lower()
                for k in (
                    "http",
                    "www",
                    "indicator",
                    "chart",
                    "pnl",
                    "balance",
                    "gold",
                    "xau",
                    "eur",
                    "usd",
                    "code",
                    "script",
                    "def ",
                    "import ",
                )
            ):
                logger.info("ChatToolRouter: Selected ZERO-TOOL mode for translation request")
                return []

        # Config introspection check (route system health / settings instead of technical indicators)
        if re.search(
            r"\b(konfigurasi|setting|settings|parameter\s*risk|config|ubah\s+config|naikin\s+risk|turunin\s+risk)\b",
            q_clean,
            re.IGNORECASE,
        ) and not re.search(r"\b(chart|grafik|candle|indikator|indicator)\b", q_clean, re.IGNORECASE):
            config_tools = [
                "get_system_health",
                "get_risk_state",
                "run_system_doctor_check",
                "update_config_parameter",
                "propose_action",
            ]
            selected = self._get_tools_by_names(config_tools)
            if selected:
                return self._finalize_selected(selected, intent_domain="trading")

        # 1. Fast Regex Command Dispatch (0ms overhead untuk explicit commands)
        if q_clean.startswith("/"):
            for cmd_pattern, tool_names in self.COMMAND_PATTERNS.items():
                if cmd_pattern.search(q_clean):
                    selected = self._get_tools_by_names(tool_names)
                    if selected:
                        cmd_domain = (
                            "research" if re.match(r"^/(research|riset)\b", q_clean, re.IGNORECASE) else "trading"
                        )
                        logger.info(f"ChatToolRouter: Command matched ({len(selected)} tools)")
                        return self._finalize_selected(selected, intent_domain=cmd_domain)
            if re.match(r"^/help\b", q_clean, re.IGNORECASE):
                return []

        # 2. Greeting / Pure Conversational (Zero-Tool Mode: hemat 100% skema tool)
        if self.GREETING_PATTERNS.search(q_clean):
            has_functional_intent = (
                bool(self.SYMBOL_PATTERNS.search(q_clean))
                or bool(self.PORTFOLIO_PATTERNS.search(q_clean))
                or bool(self.MACRO_PATTERNS.search(q_clean))
                or bool(self.RESEARCH_PATTERNS.search(q_clean))
                or bool(self.TRADE_KEYWORDS.search(q_clean))
                or bool(self.TECHNICAL_PATTERNS.search(q_clean))
                or bool(self.SYSTEM_PATTERNS.search(q_clean))
                or bool(self.SENTIMENT_PATTERNS.search(q_clean))
                or bool(self.REPORT_PATTERNS.search(q_clean))
                or bool(self.TIMESFM_PATTERNS.search(q_clean))
                or bool(self.WORKSPACE_PATTERNS.search(q_clean))
                or bool(self.INTEL_PATTERNS.search(q_clean))
                or bool(self.SKILL_PATTERNS.search(q_clean))
                or bool(self.CODING_PATTERNS.search(q_clean))
                or bool(self.CUA_PATTERNS.search(q_clean))
            )
            if not has_functional_intent:
                logger.info("ChatToolRouter: Selected ZERO-TOOL mode for conversational query")
                return []

        # 2b. General-purpose coding, MQL5 EA authoring, debugging, and test intent (isolated BEFORE skill/workspace/system)
        if self.CODING_PATTERNS.search(q_clean) or re.search(
            r"\b(mql5|expert\s*advisor|\.mq5)\b", q_clean, re.IGNORECASE
        ):
            coding_names: List[str] = list(self.CODING_TOOL_NAMES)
            if re.search(r"\b(mql5|expert\s*advisor|\.mq5)\b", q_clean, re.IGNORECASE):
                coding_names = ["compile_mql5_ea", *coding_names]
            selected = self._get_tools_by_names(coding_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected CODING intent ({len(selected)} tools)")
                return self._finalize_selected(selected, intent_domain="coding")

        # 2c. DevOps, container, CI/CD, and infrastructure troubleshooting intent
        if self.DEVOPS_PATTERNS.search(q_clean):
            selected = self._get_tools_by_names(list(self.DEVOPS_TOOL_NAMES))
            if selected:
                logger.info(f"ChatToolRouter: Selected DEVOPS intent ({len(selected)} tools)")
                return self._finalize_selected(selected, intent_domain="devops")

        # 3. Market Intelligence Direct Intent (P5.2 / Q62)
        if self.INTEL_PATTERNS.search(q_clean):
            intel_tool_names = ["save_market_intelligence", "list_active_intelligence", "archive_market_intelligence"]
            selected = self._get_tools_by_names(intel_tool_names)
            logger.info(f"ChatToolRouter: Selected INTEL intent ({len(selected)} tools)")
            return self._finalize_selected(selected, intent_domain="trading")

        # 4. Skill Authoring & Extension Intent (P5.3 / Q63)
        if self.SKILL_PATTERNS.search(q_clean):
            skill_tool_names = ["skill_view", "skills_list", "create_skill", "skill_manage", "propose_action"]
            for t_name in self.tool_map:
                if "skill" in t_name.lower() and t_name not in skill_tool_names:
                    skill_tool_names.append(t_name)
            selected = self._get_tools_by_names(skill_tool_names)
            logger.info(f"ChatToolRouter: Selected SKILL intent ({len(selected)} tools)")
            return self._finalize_selected(selected, intent_domain="skill")

        # 4b. Desktop / Browser Computer-Use Agent (CUA) Intent
        if self.CUA_PATTERNS.search(q_clean):
            is_mt5_cua = bool(re.search(r"\b(mt5|metatrader|broker|chart|algo\s*trading)\b", q_clean, re.I))
            cua_names: List[str] = []
            if is_mt5_cua:
                cua_names.extend(["get_mt5_broker_logs", "get_mt5_terminal_info", "capture_mt5_chart_screenshot"])
            cua_names.extend(self.CUA_TOOL_NAMES)
            selected = self._get_tools_by_names(cua_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected CUA intent (mt5={is_mt5_cua}, {len(selected)} tools)")
                return self._finalize_selected(
                    selected,
                    intent_domain="trading" if is_mt5_cua else "cua",
                )

        # 5. Workspace & Second-Brain Intent (Obsidian, Excel, Notion, Files)
        if self.WORKSPACE_PATTERNS.search(q_clean):
            q_lower = q_clean.lower()
            workspace_tool_names: List[str] = []
            if any(k in q_lower for k in ("excel", "spreadsheet", "sheet", "sheets", "xlsx", "xls", "csv")):
                workspace_tool_names.extend(
                    [
                        "mcp_excel_tabular_excel_append_row",
                        "mcp_excel_tabular_excel_read_sheet",
                        "mcp_excel_tabular_excel_list_sheets",
                        "mcp_excel_tabular_excel_create_sheet",
                    ]
                )
            if any(k in q_lower for k in ("google", "gdrive", "drive", "gsheet", "gdoc")):
                workspace_tool_names.extend(
                    t_name
                    for t_name in self.tool_map
                    if t_name.startswith("mcp_google") and t_name not in workspace_tool_names
                )
            workspace_tool_names.extend(
                [
                    "mcp_filesystem_workspace_fs_read_file",
                    "mcp_filesystem_workspace_fs_write_file",
                    "mcp_filesystem_workspace_fs_list_directory",
                    "mcp_filesystem_workspace_fs_search_files",
                    "mcp_excel_tabular_excel_read_sheet",
                    "mcp_excel_tabular_excel_append_row",
                    "mcp_local_market_fs_fs_read_file",
                    "mcp_local_market_fs_fs_write_file",
                ]
            )
            has_trading_ctx = bool(
                self.TRADE_KEYWORDS.search(q_clean)
                or self.PORTFOLIO_PATTERNS.search(q_clean)
                or self.SYMBOL_PATTERNS.search(q_clean)
                or any(k in q_lower for k in ("jurnal", "journal", "trading", "posisi", "broker", "metatrader", "mt5"))
            )
            if has_trading_ctx:
                workspace_tool_names.extend(
                    [
                        "get_open_positions",
                        "get_trade_history",
                        "get_account_info",
                        "get_trade_details",
                        "get_journal_entries",
                        "propose_action",
                    ]
                )
            if any(k in q_lower for k in ("broker", "metatrader", "mt5", "log")):
                workspace_tool_names.extend(["get_mt5_broker_logs", "computer_use", "terminal", "read_system_logs"])
            if self.RESEARCH_PATTERNS.search(q_clean) or self.MACRO_PATTERNS.search(q_clean):
                workspace_tool_names.extend(
                    [
                        "web_search",
                        "read_url",
                        "get_economic_calendar",
                        "get_fundamental_brief",
                        "save_market_intelligence",
                    ]
                )
            for t_name in self.tool_map:
                if t_name.startswith("mcp_") and any(
                    k in t_name for k in ("workspace", "fs", "excel", "notion", "file", "google", "sheets", "docs")
                ):
                    if t_name not in workspace_tool_names:
                        workspace_tool_names.append(t_name)

            selected = self._get_tools_by_names(workspace_tool_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected WORKSPACE intent ({len(selected)} tools)")
                return self._finalize_selected(
                    selected,
                    intent_domain="trading" if has_trading_ctx else "workspace",
                )

        # 4. Research & Ad-Hoc Market Intelligence Intent (Diprioritaskan sebelum Trade Intent)
        if self.RESEARCH_PATTERNS.search(q_clean):
            q_lower = q_clean.lower()
            is_market_research = bool(
                self.MACRO_PATTERNS.search(q_clean)
                or self.SYMBOL_PATTERNS.search(q_clean)
                or self.TRADE_KEYWORDS.search(q_clean)
                or self.SENTIMENT_PATTERNS.search(q_clean)
                or any(k in q_lower for k in ("market", "pasar", "trading", "strategy", "strategi", "mean reversion"))
            )
            if not is_market_research:
                selected = self._get_tools_by_names(list(self.GENERAL_RESEARCH_TOOL_NAMES))
                if selected:
                    logger.info(f"ChatToolRouter: Selected GENERAL RESEARCH intent ({len(selected)} tools)")
                    return self._finalize_selected(selected, intent_domain="research")

            is_academic_or_social = bool(
                re.search(
                    r"\b(paper|jurnal|akademik|academic|arxiv|ssrn|reddit|social|sentimen|sentiment|url|link|website)\b",
                    q_lower,
                )
            )
            if is_academic_or_social:
                research_tool_names = [
                    "search_academic",
                    "search_social_sentiment",
                    "read_url",
                    "browser",
                    "web_search",
                    "get_fedwatch_probabilities",
                    "get_central_bank_expectations",
                    "get_treasury_yields",
                    "get_interest_rates",
                    "get_eia_oil_inventory",
                    "get_economic_calendar",
                    "get_news_digest",
                    "get_cot_report",
                    "diff_central_bank_documents",
                    "get_earnings_calendar",
                    "get_indonesia_macro",
                    "save_market_intelligence",
                    "propose_action",
                ]
            else:
                research_tool_names = [
                    "get_fedwatch_probabilities",
                    "get_central_bank_expectations",
                    "get_treasury_yields",
                    "get_interest_rates",
                    "get_eia_oil_inventory",
                    "get_economic_calendar",
                    "get_news_digest",
                    "get_cot_report",
                    "diff_central_bank_documents",
                    "get_vix",
                    "get_dxy",
                    "save_market_intelligence",
                    "read_url",
                    "search_social_sentiment",
                    "get_earnings_calendar",
                    "get_indonesia_macro",
                    "browser",
                    "search_academic",
                    "web_search",
                    "propose_action",
                ]
            selected = self._get_tools_by_names(research_tool_names)
            logger.info(f"ChatToolRouter: Selected MARKET RESEARCH intent ({len(selected)} tools)")
            return self._finalize_selected(selected, intent_domain="trading")

        # 4. Learning & Continuous Improvement Intent (Refleksi, Lessons, Feedback Loop)
        if self.LEARNING_PATTERNS.search(q_clean):
            learning_tool_names = [
                "trigger_learning_cycle",
                "get_active_negative_constraints",
                "get_asset_analysis",
                "get_trade_details",
                "get_trade_history",
                "get_recent_activity",
                "get_risk_state",
                "get_paper_trading_performance",
                "propose_action",
            ]
            selected = self._get_tools_by_names(learning_tool_names)
            logger.info(f"ChatToolRouter: Selected LEARNING intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 5. Diagnostic / Post-Mortem Intent (Kenapa SL, kenapa bot gak buka posisi, dsb)
        if self.DIAGNOSTIC_PATTERNS.search(q_clean):
            diagnostic_tool_names = [
                "get_rejection_history",
                "get_latest_risk_verdict",
                "get_system_health",
                "read_system_logs",
                "get_trade_details",
                "get_trade_history",
                "get_risk_state",
                "search_historical_memories",
                "get_asset_analysis",
                "get_fundamental_brief",
                "get_recent_activity",
                "get_economic_calendar",
                "get_account_info",
                "get_spread_snapshot",
            ]
            if self.SYMBOL_PATTERNS.search(q_clean):
                diagnostic_tool_names.extend(
                    ["get_chart", "get_smc_zones", "get_technical_indicators", "get_market_quote"]
                )
            selected = self._get_tools_by_names(diagnostic_tool_names)
            logger.info(f"ChatToolRouter: Selected DIAGNOSTIC intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 6. Python Scripting & Sandbox Calculation Intent
        if self.SCRIPTING_PATTERNS.search(q_clean):
            scripting_tool_names = [
                "execute_analysis_code",
                "execute_code",
                "save_script",
                "list_saved_scripts",
                "run_saved_script",
                "get_price_history",
                "get_technical_indicators",
                "get_market_quote",
                "get_spread_snapshot",
                "get_treasury_yields",
                "get_dxy",
                "get_vix",
                "get_market_correlations",
                "run_analytical_query",
            ]
            selected = self._get_tools_by_names(scripting_tool_names)
            logger.info(f"ChatToolRouter: Selected SCRIPTING intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 7. Quantitative Simulation & Backtesting Intent
        if self.BACKTEST_PATTERNS.search(q_clean):
            backtest_tool_names = [
                "run_strategy_backtest",
                "run_monte_carlo_simulation",
                "run_walk_forward_analysis",
                "run_parameter_plateau_optimization",
                "get_edge_tracker_status",
                "query_signal_performance",
                "get_active_negative_constraints",
                "export_historical_data_csv",
                "get_price_history",
                "get_technical_indicators",
                "get_market_regime",
                "get_seasonality",
                "save_script",
                "run_saved_script",
            ]
            selected = self._get_tools_by_names(backtest_tool_names)
            logger.info(f"ChatToolRouter: Selected BACKTEST intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 7.1 Pre-Event Macro Nowcasting & Transmission Intent (Q152)
        if self.PRE_EVENT_PATTERNS.search(q_clean):
            pre_event_tools = [
                "get_economic_calendar",
                "get_macro_priced_in_score",
                "get_fedwatch_probabilities",
                "get_treasury_yields",
                "get_dxy",
                "get_cot_report",
                "get_retail_sentiment",
                "get_smc_zones",
                "get_market_session",
                "get_fundamental_brief",
                "get_news_digest",
                "web_search",
                "get_market_correlations",
                "get_price_history",
            ]
            if self.SYMBOL_PATTERNS.search(q_clean):
                pre_event_tools.extend(["get_chart", "get_technical_indicators", "get_asset_analysis"])
            selected = self._get_tools_by_names(pre_event_tools)
            logger.info(f"ChatToolRouter: Selected PRE_EVENT intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 7.2 Daily Catalyst & Opportunity Playbook Intent (Q151)
        if self.DAILY_PLAYBOOK_PATTERNS.search(q_clean):
            daily_playbook_tools = [
                "get_economic_calendar",
                "get_news_digest",
                "get_news_items",
                "trigger_market_scan",
                "get_retail_sentiment",
                "get_cot_report",
                "get_market_session",
                "get_fundamental_brief",
                "get_smc_zones",
                "get_optimal_intraday_levels",
                "get_daily_range_context",
                "get_spread_snapshot",
                "get_dxy",
                "web_search",
            ]
            if self.SYMBOL_PATTERNS.search(q_clean):
                daily_playbook_tools.extend(["get_chart", "get_technical_indicators", "get_asset_analysis"])
            selected = self._get_tools_by_names(daily_playbook_tools)
            logger.info(f"ChatToolRouter: Selected DAILY_PLAYBOOK intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 8. Trade Execution / Setup Inquiry Intent
        if (self.TRADE_KEYWORDS.search(q_clean) or self.CONDITIONAL_ANALYSIS_PATTERNS.search(q_clean)) and not (
            self.MACRO_PATTERNS.search(q_clean) and not self.TRADE_KEYWORDS.search(q_clean)
        ):
            is_conditional = bool(self.CONDITIONAL_ANALYSIS_PATTERNS.search(q_clean))
            trade_tool_names: List[str] = ["propose_action", "calculate_position_size", "get_risk_state"]
            if re.search(r"\bmargin\b", q_clean, re.I):
                trade_tool_names.append("calculate_margin")
            if re.search(r"\b(alert|notifikasi|notif|ingat)\b", q_clean, re.I):
                trade_tool_names.append("create_price_alert")
            if re.search(r"\btrailing\b", q_clean, re.I):
                trade_tool_names.append("set_trailing_stop")
            if re.search(r"\b(close|tutup)\b", q_clean, re.I):
                trade_tool_names.append("close_positions_batch")
            if is_conditional or self.SYMBOL_PATTERNS.search(q_clean):
                trade_tool_names.extend(
                    ["get_smc_zones", "get_asset_analysis", "get_chart", "get_dxy", "get_atr", "get_economic_calendar"]
                )
            trade_tool_names.extend(
                [
                    "get_open_positions",
                    "get_pending_orders",
                    "get_spread_snapshot",
                    "get_price_history",
                    "calculate_margin",
                    "create_price_alert",
                    "set_trailing_stop",
                    "close_positions_batch",
                    "get_chart",
                ]
            )
            selected = self._get_tools_by_names(trade_tool_names)
            logger.info(f"ChatToolRouter: Selected TRADE/ANALYSIS intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        # 9. TimesFM Forecast & Quantitative Projection Intent (Hanya aktif jika bukan kueri makro / riset)
        if self.TIMESFM_PATTERNS.search(q_clean) and not (
            self.MACRO_PATTERNS.search(q_clean) or self.RESEARCH_PATTERNS.search(q_clean)
        ):
            timesfm_tool_names = [
                "get_timesfm_forecast",
                "get_price_history",
                "get_technical_indicators",
                "get_optimal_intraday_levels",
                "get_daily_range_context",
                "get_market_regime",
                "get_atr",
                "get_chart",
            ]
            selected = self._get_tools_by_names(timesfm_tool_names)
            logger.info(f"ChatToolRouter: Selected TIMESFM intent ({len(selected)} tools)")
            return self._finalize_selected(selected)

        has_sentiment = bool(self.SENTIMENT_PATTERNS.search(q_clean))
        has_report = bool(self.REPORT_PATTERNS.search(q_clean))
        has_portfolio = bool(self.PORTFOLIO_PATTERNS.search(q_clean))
        has_macro = bool(self.MACRO_PATTERNS.search(q_clean))
        has_symbol = bool(self.SYMBOL_PATTERNS.search(q_clean))
        has_system = bool(self.SYSTEM_PATTERNS.search(q_clean))
        has_database = bool(self.DATABASE_PATTERNS.search(q_clean))
        has_workspace = bool(self.WORKSPACE_PATTERNS.search(q_clean))
        has_generic_analysis = bool(re.search(r"\banalisis\b", q_clean, re.IGNORECASE))
        has_tech = (
            bool(self.TECHNICAL_PATTERNS.search(q_clean))
            or (has_symbol and not (has_sentiment or has_report or has_macro or has_portfolio))
            or (
                has_generic_analysis
                and not (
                    has_sentiment
                    or has_report
                    or has_macro
                    or has_portfolio
                    or has_system
                    or has_database
                    or has_workspace
                )
            )
        )

        domain_count = sum(
            [has_sentiment, has_report, has_portfolio, has_macro, has_tech, has_system, has_database, has_workspace]
        )

        # 10. Multi-domain queries deliberately continue into the bounded domain
        # union below. Returning the full catalog would burn the context budget
        # and reintroduce MT5/system tools into unrelated tasks.
        if domain_count >= 3:
            logger.info(
                f"ChatToolRouter: Multi-domain complex query detected ({domain_count} domains). "
                "Using bounded domain union."
            )

        # 11. Semantic Vector Search across all tools
        semantic_tool_names = self._semantic_vector_search(q_clean, top_k=8, min_score=0.10)

        # 12. Ordered Domain-Specific Regex Matching
        # Round 0: exact keyword triggers; Round 1: core anchors per active domain (<=3/domain);
        # Round 2: secondary depth up to budget so no domain starves another under <=16 cap.
        ordered_names: List[str] = []
        seen_names: set[str] = set()

        def _add_names(names: List[str] | tuple[str, ...]) -> None:
            for item in names:
                if item not in seen_names:
                    seen_names.add(item)
                    ordered_names.append(item)

        def _add_round1_anchors() -> None:
            if has_portfolio:
                _add_names(["get_open_positions", "get_pnl_summary"])
            if has_macro:
                _add_names(["get_fedwatch_probabilities", "get_interest_rates", "get_treasury_yields"])
            if has_tech:
                _add_names(["get_chart", "get_smc_zones", "get_technical_indicators"])
            if has_sentiment:
                _add_names(["get_fear_greed_index", "get_retail_sentiment"])
            if has_report:
                _add_names(["get_paper_trading_performance", "query_signal_performance"])
            if has_system:
                _add_names(["get_system_health", "get_token_usage_and_costs"])
            if has_database:
                _add_names(["read_database_records", "run_analytical_query"])

        if domain_count >= 3:
            _add_round1_anchors()

        # Round 0: Explicit query-specific triggers
        if has_workspace:
            _add_names(
                [
                    t_name
                    for t_name in self.tool_map
                    if t_name.startswith("mcp_")
                    and any(k in t_name for k in ("workspace", "fs", "excel", "notion", "file"))
                ][:4]
            )
        if re.search(r"\b(korelasi|correlation|cross[- ]?asset)\b", q_clean, re.I):
            _add_names(["get_market_correlations"])
        if has_database:
            _add_names(["query_database_sql", "inspect_database_schema"])
        if has_tech:
            if re.search(r"\b(smt|divergence|divergensi)\b", q_clean, re.I):
                _add_names(["get_smt_divergence", "get_divergences"])
            if re.search(r"\b(pivot|camarilla|woodie)\b", q_clean, re.I):
                _add_names(["get_pivot_points"])
            if re.search(r"\b(ichimoku|tenkan|kijun|cloud)\b", q_clean, re.I):
                _add_names(["get_ichimoku"])
            if re.search(r"\b(pattern|pola|harmonic)\b", q_clean, re.I):
                _add_names(["scan_chart_patterns", "scan_pattern_similarity"])
            if re.search(r"\b(seasonality|musiman)\b", q_clean, re.I):
                _add_names(["get_seasonality"])
            if re.search(r"\b(fibo|fibonacci|retracement|expansion)\b", q_clean, re.I):
                _add_names(["get_fibonacci_levels"])
            if re.search(r"\b(volatility|volatilitas|atr)\b", q_clean, re.I):
                _add_names(["get_volatility_regime", "get_atr"])
            if re.search(r"\b(breaker|judas|inducement|wick|equal|eqh|eql)\b", q_clean, re.I):
                _add_names(
                    [
                        "get_breaker_blocks",
                        "get_judas_swing",
                        "get_inducements",
                        "get_wick_to_wick_fvg",
                        "get_inverted_fvg",
                        "get_equal_highs_lows",
                    ]
                )
        if has_macro:
            if re.search(r"\b(berita|news|headline|breaking)\b", q_clean, re.I):
                _add_names(["get_news_items", "get_news_digest"])
            if re.search(r"\b(indonesia|bi_rate|bank\s*indonesia|rupiah|jisdor|bps)\b", q_clean, re.I):
                _add_names(["get_indonesia_macro"])
            if re.search(r"\b(earnings|laba\s*perusahaan|corporate\s*earnings|eps)\b", q_clean, re.I):
                _add_names(["get_earnings_calendar"])
            if re.search(r"\b(redline|diff|statement|minutes|notulen|bank\s*sentral|central\s*bank)\b", q_clean, re.I):
                _add_names(["diff_central_bank_documents", "get_central_bank_expectations"])
            if re.search(r"\b(cot|positioning)\b", q_clean, re.I):
                _add_names(["get_cot_report"])
            if len(q_clean) > 150 or re.search(
                r"\b(komprehensif|fedwatch|dot\s*plot|press\s*conference|hawkish|dovish|riset|save|simpan|intel)\b",
                q_clean,
                re.I,
            ):
                _add_names(["save_market_intelligence"])
        if has_report:
            if re.search(
                r"\b(statistik|stats|winrate|win\s*rate|profit\s*factor|holding\s*time|sharpe|sortino|expectancy|breakdown|analitik|analytical)\b",
                q_clean,
                re.I,
            ):
                _add_names(["run_analytical_query", "query_signal_performance"])
            if re.search(r"\b(edge|alpha|calibration|kalibrasi)\b", q_clean, re.I):
                _add_names(["get_edge_tracker_status", "get_calibration_status"])
            if re.search(r"\b(excel|xlsx)\b", q_clean, re.I):
                _add_names(["export_trades_to_excel"])
            if re.search(r"\b(docx|word)\b", q_clean, re.I):
                _add_names(["generate_docx_report"])
            if re.search(r"\b(pptx|powerpoint|deck|slide)\b", q_clean, re.I):
                _add_names(["generate_pptx_deck"])
            if re.search(r"\b(tearsheet)\b", q_clean, re.I):
                _add_names(["generate_tearsheet_report"])
        if has_portfolio:
            if re.search(r"\b(komisi|commission|fee|biaya\s*broker|swap)\b", q_clean, re.I):
                _add_names(["get_broker_expenses_summary"])
            if re.search(r"\b(tick|tick\s*flow|delta\s*tick|export\s*tick|raw\s*tick)\b", q_clean, re.I):
                _add_names(["get_recent_tick_flow", "export_tick_data"])
            if re.search(r"\b(shock|stress|simulasi)\b", q_clean, re.I):
                _add_names(["simulate_price_shock"])
            if re.search(r"\b(history|riwayat)\b", q_clean, re.I):
                _add_names(["get_trade_history"])
            if re.search(r"\b(paper)\b", q_clean, re.I):
                _add_names(["get_paper_trading_performance"])
            if re.search(r"\b(trigger)\b", q_clean, re.I):
                _add_names(["get_active_triggers"])
        if has_sentiment:
            if re.search(r"\b(fxssi|retail|order\s*book)\b", q_clean, re.I):
                _add_names(["get_fxssi_sentiment", "get_retail_sentiment"])
            if re.search(r"\b(funding|crypto|perpetual|fear|greed)\b", q_clean, re.I):
                _add_names(["get_funding_rate", "get_fear_greed_index"])
        if has_system:
            if re.search(r"\b(token|biaya|cost|usage)\b", q_clean, re.I):
                _add_names(["get_token_usage_and_costs"])
            if re.search(r"\b(latency|latensi|rtt|ping)\b", q_clean, re.I):
                _add_names(["get_latency_breakdown"])
            if re.search(r"\b(cpu|ram|memory|memori|disk|telemetri|telemetry|resource)\b", q_clean, re.I):
                _add_names(["get_server_telemetry"])
            if re.search(
                r"\b(compile|mql5|expert\s*advisor|mt5|metatrader|algo\s*trading|broker\s*logs?)\b",
                q_clean,
                re.I,
            ):
                _add_names(["compile_mql5_ea", "get_mt5_broker_logs", "get_mt5_terminal_info", "terminal"])

        # Round 1: Core domain anchors (fair 2-3 per domain)
        if domain_count < 3:
            _add_round1_anchors()

        # Round 2: Secondary domain depth (ordered to fit useful depth into remaining slots)
        if has_macro:
            _add_names(
                [
                    "get_eia_oil_inventory",
                    "get_central_bank_expectations",
                    "get_economic_calendar",
                    "get_bond_yield_spreads",
                    "get_news_digest",
                    "get_news_items",
                    "get_fundamental_brief",
                    "get_dxy",
                    "get_vix",
                    "get_market_session",
                ]
            )
        if has_tech:
            _add_names(
                [
                    "get_price_history",
                    "get_multi_timeframe_summary",
                    "get_market_regime",
                    "get_structure_breaks",
                    "get_swing_points",
                    "get_optimal_intraday_levels",
                    "get_daily_range_context",
                ]
            )
        if has_portfolio:
            _add_names(["get_account_info", "get_risk_state", "propose_action"])
        if has_report:
            _add_names(
                [
                    "get_pnl_summary",
                    "get_trade_history",
                    "get_edge_tracker_status",
                    "get_calibration_status",
                    "get_market_correlations",
                    "get_risk_state",
                ]
            )
        if has_sentiment:
            _add_names(
                [
                    "get_funding_rate",
                    "get_fxssi_sentiment",
                    "get_forex_sentiment",
                    "get_structured_sentiment",
                    "search_social_sentiment",
                ]
            )
        if has_database:
            _add_names(["query_signal_performance", "propose_action"])
        if has_system:
            _add_names(
                [
                    "get_server_telemetry",
                    "capture_terminal_screenshot",
                    "get_risk_state",
                    "run_system_doctor_check",
                    "read_system_logs",
                    "get_recent_activity",
                    "manage_cron",
                    "terminal",
                    "computer_use",
                ]
            )

        # Combine domain and high-scoring semantic tools within progressive budgets
        portfolio_only = has_portfolio and not (
            has_tech or has_macro or has_report or has_system or has_sentiment or has_database
        )
        if semantic_tool_names:
            budget = 5 if portfolio_only else 12
            for st in semantic_tool_names:
                if len(ordered_names) >= budget:
                    break
                _add_names([st])

        if ordered_names:
            selected = self._get_tools_by_names(ordered_names)
            if len(selected) >= 1:
                max_cap = 10 if portfolio_only else self.MAX_ROUTED_TOOLS
                logger.info(f"ChatToolRouter: Routed to tools ({len(selected)} tools, cap={max_cap})")
                return self._finalize_selected(selected, intent_domain="trading", max_tools=max_cap)

        # 13. Default Fallback: Trading Primitives ONLY when trading signal exists; else domain-neutral General pack
        is_trading_fallback = (
            domain == "trading"
            or has_sentiment
            or has_report
            or has_portfolio
            or has_macro
            or has_tech
            or has_symbol
            or bool(self.TRADE_KEYWORDS.search(q_clean))
        )
        fallback_names: List[str] = (
            [
                "get_account_info",
                "get_open_positions",
                "get_asset_analysis",
                "get_market_session",
                "get_system_health",
                "propose_action",
            ]
            if is_trading_fallback
            else list(self.GENERAL_TOOL_NAMES)
        )
        core_tools = self._get_tools_by_names(fallback_names)
        if core_tools:
            logger.info(f"ChatToolRouter: Defaulting to Core Primitives ({len(core_tools)} tools).")
            return self._finalize_selected(
                core_tools,
                intent_domain="trading" if is_trading_fallback else "general",
            )

        logger.info("ChatToolRouter: Defaulting to full toolset.")
        return self.all_tools
