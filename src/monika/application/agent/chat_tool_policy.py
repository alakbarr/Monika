# ==============================================================================
# Package: monika.application.agent
# File: chat_tool_policy.py
# ==============================================================================

"""Routing policy tables, compiled intent regexes, and tool-group budgets for ChatToolRouter."""

from __future__ import annotations

import re
from typing import Dict, FrozenSet

from monika.application.agent.routing.capability_packs import CapabilityPackRegistry


class ChatToolPolicy:
    """Declarative intent-matching regexes, domain tool lists, and safety budgets."""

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
        r"\b(hari ini ada berita apa|penggerak pasar|peluang.*(?:bagus|jelas|hari ini)|pair.*peluang|"
        r"fokus trading hari ini|playbook.*hari ini|katalis.*hari ini|"
        r"prediksi.*(?:terbaik|hari ini)|prospek.*hari ini|setup\s+terbaik)\b",
        re.IGNORECASE,
    )

    SCRIPTING_PATTERNS = re.compile(
        r"\b(script|python|sandbox|code|kode\s+(?:python|script|program|indikator|backtest|monika|sumber|source)|rumus|hurst|kelly|custom\s*indicator|otomatisasi|automation|tulis\s+kode|buatkan\s+script|jalankan\s+script|simpan\s+script|save_script|list_saved_scripts|run_saved_script|list\s+script|daftar\s+script|run\s+script|saved\s+script|script\s+tersimpan)\b",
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
        r"systemd|systemctl|journalctl|ci/cd|github\s+actions|(?:ci/?cd|deploy(?:ment)?|build|github\s+actions)\s+pipeline|deploy|deployment|"
        r"container|pod|service\s+logs|server\s+logs|reverse\s+proxy|ssl\s+cert|port\s+listening|"
        r"cron\s*job|health\s*check|uvicorn|gunicorn|supervisor)\b",
        re.IGNORECASE,
    )

    DEVOPS_TOOL_NAMES = (
        "get_server_telemetry",
        "get_system_health",
        "read_system_logs",
        "read_file",
        "terminal",
        "apply_file_patch",
        "write_file",
        "search_files",
        "process_manage",
        "search_tools",
        "load_tool_category",
        "describe_tool",
    )

    UNIVERSAL_CORE_TOOLS = (
        "search_tools",
        "describe_tool",
        "get_market_quote",
        "get_portfolio_state",
        "web_search",
        "read_url",
        "read_file",
        "search_files",
        "skill_view",
        "memory",
    )

    PACK_TRADING_DEEP = (
        "get_verified_market_snapshot",
        "get_technical_indicators",
        "get_economic_calendar",
        "get_news_items",
    )

    PACK_TRADING_PROPOSAL = (
        "calculate_position_size",
        "propose_action",
    )

    PACK_CODING_OPS = (
        "execute_code",
        "terminal",
        "get_system_health",
        "get_mt5_broker_logs",
        "get_mt5_deal_history",
        "get_mt5_order_history",
        "get_mt5_terminal_info",
    )

    PACK_DELIVERABLES = (
        "generate_docx_report",
        "export_trades_to_excel",
        "present_deliverables",
    )

    PACK_POWER_TOOLS = (
        "session_search",
        "manage_cron",
        "delegate_task",
        "clarify_with_user",
        "computer_use",
        "browser_session_navigate",
    )

    PACK_MISSIONS = CapabilityPackRegistry.get_tools("autonomous_missions")

    PACK_STRATEGY_LAB = CapabilityPackRegistry.get_tools("strategy_lab")

    PACK_MT5_TOOLKIT = CapabilityPackRegistry.get_tools("mt5_toolkit")

    PACK_MACRO_AND_CALENDAR = CapabilityPackRegistry.get_tools("macro_and_calendar")

    PACK_SYSTEM_SELF_AWARENESS = CapabilityPackRegistry.get_tools("system_self_awareness")

    PACK_UI_CONTROL_AND_CONFIG = CapabilityPackRegistry.get_tools("ui_control_and_config")

    PACK_MODEL_CATALOG_MANAGEMENT = CapabilityPackRegistry.get_tools("model_catalog_management")

    PACK_SKILL_LIFECYCLE = CapabilityPackRegistry.get_tools("skill_lifecycle")

    PACK_CHART_VISUAL_REVIEW = CapabilityPackRegistry.get_tools("chart_visual_review")

    POWER_TOOL_PATTERNS = re.compile(
        r"\b((?:obrolan|chat|percakapan|diskusi)\s+(?:sebelumnya|kemarin|tadi|lalu|terdahulu|terakhir)|"
        r"cari\s+(?:obrolan|chat|percakapan|diskusi|riwayat)|"
        r"daftar\s+sesi|sesi\s+(?:percakapan|obrolan|chat)|"
        r"kemarin\s+kita\s+(?:bahas|diskusi|obrol\w*)|"
        r"riwayat\s+(?:percakapan|obrolan|chat|sesi)|(?:previous|past)\s+(?:conversation|chat)|conversation\s+history|session[_ ]?search|"
        r"cron|jadwalkan|schedule\s+job|setiap\s+(?:pagi|jam|hari|minggu)|manage_cron|"
        r"subagent|paralel|parallel\s+research|delegasi\w*|delegate(?:_task)?|"
        r"klarifikasi|clarify(?:_with_user)?|pilihan\s+opsi|tanyakan\s+preferensi|opsi\s+pilihan|"
        r"manage_todo|daftar\s+todo|checklist\s+(?:mingguan|persiapan|tugas)|"
        r"exit_plan_mode|enter_plan_mode|(?:keluar|masuk)\s+(?:dari\s+|ke\s+)?plan\s+mode|"
        r"buka\s+browser|browser\s+session|buka\s+halaman\s+web)\b",
        re.IGNORECASE,
    )

    MEMORY_PATTERNS = re.compile(
        r"\b(ingat\s+(?:baik-?baik|preferensi|bahwa|ya)|tolong\s+ingat|"
        r"(?:simpan|perbarui|ubah|hapus|tampilkan|daftar|cek)\s+(?:di\s+|ke\s+|catatan\s+|pengingat\s+(?:di\s+)?)?memori|"
        r"catatan\s+memori|kode\s+panggilan|preferensi\s+saya|favorit\s+saya|"
        r"remember\s+(?:my|that)|save\s+to\s+memory|update\s+memory|forget\s+memory)\b",
        re.IGNORECASE,
    )

    MODEL_CATALOG_PATTERNS = re.compile(
        r"(?:"
        r"\b(?:katalog\s*model|model\s*catalog|model_catalog|provider\s*(?:ai|llm)|"
        r"(?:ai|llm)\s*(?:model|provider|router|harness)|openrouter|9router|ninerouter|opencode|antigravity)\b|"
        r"\b(?:tambah|tambahkan|daftarkan|register|add|hapus|delete|remove|deprecate|ganti|ubah|switch|"
        r"sync|sinkron\w*|probe|ground|cek|list|daftar|lihat|inspect)\s+(?:\w+\s+){0,2}"
        r"(?:model(?:\s+(?:ai|llm|baru|usang|deprecated|gratis|free|chat|agent|agen|primary|fallback|role))?\b|"
        r"provider\b|router\b|harness\b)|"
        r"\b(?:inspect_ai_catalog|ground_ai_model|sync_provider_models|register_ai_model|"
        r"remove_ai_model|manage_ai_provider|switch_agent_model)\b|"
        r"^\s*/(?:model|provider)\b"
        r")",
        re.IGNORECASE,
    )

    GENERAL_TOOL_NAMES = (
        "search_tools",
        "describe_tool",
        "web_search",
        "read_url",
        "read_file",
        "search_files",
        "skill_view",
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
        "capture_terminal_screenshot",
        "terminal",
        "browser",
        "read_url",
        "read_file",
        "search_tools",
        "load_tool_category",
        "describe_tool",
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

    BROWSER_SESSION_TOOLS = tuple(
        "browser_session_navigate browser_session_snapshot browser_session_click browser_session_type browser_session_close".split()
    )
    CODING_EXCLUSIVE_TOOLS: FrozenSet[str] = frozenset(
        "apply_file_patch edit_file patch lsp_query compile_mql5_ea".split()
    )
    CUA_EXCLUSIVE_TOOLS: FrozenSet[str] = frozenset(
        {"computer_use", "capture_terminal_screenshot", *BROWSER_SESSION_TOOLS}
    )
    RESEARCH_EXCLUSIVE_TOOLS: FrozenSet[str] = frozenset(
        "search_academic search_social_sentiment web_search read_url".split()
    )
    TRADING_EXCLUSIVE_TOOLS: FrozenSet[str] = frozenset(
        "get_market_quote get_verified_market_snapshot get_asset_analysis get_smc_zones "
        "get_technical_indicators get_open_positions get_portfolio_state get_account_info "
        "get_risk_state propose_action calculate_position_size run_strategy_backtest "
        "get_economic_calendar get_fundamental_brief get_pnl_summary".split()
    )

    MAX_ROUTED_TOOLS = 16

    DOMAIN_BASELINES: Dict[str, tuple[str, ...]] = {
        "trading": (
            "search_tools",
            "describe_tool",
            "get_market_quote",
        ),
        "coding": ("search_tools", "load_tool_category", "describe_tool"),
        "devops": ("search_tools", "load_tool_category", "describe_tool", "get_system_health"),
        "cua": ("search_tools", "load_tool_category", "describe_tool"),
        "research": ("search_tools", "load_tool_category", "describe_tool"),
        "general": GENERAL_TOOL_NAMES,
        "workspace": ("search_tools", "load_tool_category", "describe_tool", "present_deliverables"),
        "skill": ("search_tools", "load_tool_category", "describe_tool", "present_deliverables"),
    }

    GREETING_PATTERNS = re.compile(
        r"^(halo|hai|hi|hello|hey|selamat\s+(pagi|siang|sore|malam)|assalamualaikum|tes|test|ping|p|siapa\s+kamu|terima\s*kasih|makasih|thanks|thank\s*you)\b",
        re.IGNORECASE,
    )

    PORTFOLIO_PATTERNS = re.compile(
        r"\b(posisi|position|saldo(?!\s+akhir)|balance|equity|pnl|profit|rugi|loss|minus|untung|margin|kinerja|performance|paper|history|riwayat|perdagangan|trigger|drawdown|korelasi|correlation|akun|kondisi\s*akun|rekap|floating|unrealized|modal|deposit|komisi|commission|swap|fee|biaya\s*broker|tick|tick\s*flow|delta\s*tick|export\s*tick|raw\s*tick)\b|(?:(?:minggu|hari)\s*ini.*(?:pnl|profit|rugi|transaksi|saldo|posisi|trade))|(?:(?:pnl|profit|rugi|transaksi|saldo|posisi|trade).*(?:minggu|hari)\s*ini)",
        re.IGNORECASE,
    )

    MACRO_PATTERNS = re.compile(
        r"\b(makro|macro|fundamental|berita|news|fomc|cpi|nfp|fed|fedwatch|kalender|calendar|dxy|dollar|dolar|greenback|vix|yield|treasury|suku\s*bunga|interest\s*rate|cot|sesi\s+(?:asia|tokyo|london|ny|new\s*york|eropa|amerika|pasar|market|trading|overlap)|market\s*session|eia|inventory|cadangan\s*minyak|dot\s*plot|sep|rate\s*cut|rate\s*hike|inflasi|inflation|pce|gdp|ppi|pmi|pengangguran|unemployment|payroll|hawkish|dovish|press\s*conference|konferensi\s*pers|bank\s*sentral|central\s*bank|kebijakan\s*moneter|monetary\s*policy|statement|minutes|notulen|redline|diff|market|pasar|kondisi\s*pasar|situasi\s*pasar|keadaan\s*pasar|event|events|agenda|volatil\w*|powell|lagarde|ueda|bailey|bi_rate|bank\s*indonesia|idr|usdidr|rupiah|jisdor|bps|earnings|laba\s*perusahaan|corporate\s*earnings|eps|polymarket|prediction\s*market)\b|\b(kenapa|mengapa|alasan|penyebab)\b.*\b(naik|turun|rally|drop|lonjak|anjlok|menguat|melemah)\b",
        re.IGNORECASE,
    )

    TECHNICAL_PATTERNS = re.compile(
        r"\b(chart|grafik|teknikal|technical|indikator|indicator|rsi|macd|ema|sma|smc|ict|fvg|order\s*block|ob|swing|support|resistance|bos|choch|fibonacci|fibo|adr|range|level|regime|trend|trending|ranging|momentum|harga|price|quote|(?:exchange\s*rate|rate\s*of\s*change|roc)|spread|candle|setup|sinyal|signal|sweep|liquidity\s*sweep|pattern|pattern\s*similarity|pola|smt|smt\s*divergence|divergence|divergensi|pivot|camarilla|woodie|ichimoku|tenkan|kijun|cloud|awan|harmoni|harmonic|gartley|bat|butterfly|crab|double\s*top|double\s*bottom|head\s*and\s*shoulders|h&s|ih&s|stochastic|seasonality|musiman)\b",
        re.IGNORECASE,
    )

    SYMBOL_PATTERNS = re.compile(
        r"\b(eurusd|gbpusd|usdjpy|audusd|usdcad|usdchf|nzdusd|eurgbp|euraud|gbpjpy|eurjpy|cadjpy|chfjpy|audnzd|audjpy|eurchf|gbpaud|gbpcad|gbpchf|nzdjpy|xauusd|gold|emas|xagusd|silver|perak|btcusd|btc|bitcoin|xtiusd|usoil|wti|oil|minyak|xbrusd|ukoil|brent|ethusd|eth|eu|gu|uj|gj|au|uc|nu|ej|eg|us500|spx500|spx|us100|nas100|nasdaq|ustec|us30|dow|ger40|de40|uk100|jp225|dxy|vix|usdidr)\b",
        re.IGNORECASE,
    )

    SYSTEM_PATTERNS = re.compile(
        r"\b(status|health|server|token|biaya|cost|usage|log|aktivitas|activity|audit|koneksi|konek|restart|uptime|risk|resiko|circuit\s*breaker|doctor|diagnostik|cron|tiap|setiap|jadwal|schedule|rutin|remind|ingat\w*|ingetin|ingatkan|notif\w*|konfigurasi|setting\w*|settings|atur\w*|screenshot|layar|tangkap\s*layar|cpu|ram|memory|memori|disk|resource|resources|telemetri|telemetry|terminal|cmd|powershell|bash|shell|gui|mouse|klik|click|ketik|type|latency|latensi|rtt|backup|ngapain|lagi\s*apa|sedang\s*apa|compile|mql5|expert\s*advisor|\bea\b|broker\s*logs?|algo\s*trading|commands?|slash\s*commands?|perintah|fitur\s*telegram|menu\s*telegram|pesan\s*(?:tadi|terakhir|sebelumnya)|laporan\s*(?:itu|tadi|terakhir|harian|desk))\b|\b(?:cek\s+)?ping\s+(?:server|bot|host|ip|jaringan|koneksi)\b",
        re.IGNORECASE,
    )

    RESEARCH_PATTERNS = re.compile(
        r"\b(deep-research|deep\s*research|riset\s*mendalam|investigasi|konsensus|whisper|saturasi|ekspektasi|skenario|intel|intelijen|pre-event|breaking|geopolitik|event\s*makro|macro\s*event|probabilitas\s*event|event\s*probability|web[- ]?search|search|cari(?!\s*setup)|browsing|(?:academic\s*paper|paper\s*akademik|research\s*paper|whitepaper)|akademik|academic|arxiv|browser|drission|cloudflare|paywall|twitter|tweet|reddit|forum|social\s*sentiment)\b|^\s*/research\b",
        re.IGNORECASE,
    )

    INTEL_PATTERNS = re.compile(
        r"\b(ingat(?:kan)?\s+bahwa|catat\s+bahwa|simpan\s+(?:info|intel|informasi|catatan)|intelijen\s+pasar|market\s+intel(?:ligence)?|"
        r"(?:arsipkan|nonaktifkan|daftar|lihat)\s+(?:catatan\s+)?(?:market\s+)?intel(?:ijen|ligence)?)\b",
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

    MISSION_START_PATTERNS = re.compile(
        r"\b(?:start\s+autonomous\s+mission|autonomous\s+mission|mulai\s+misi|jalankan\s+misi|misi\s+otonom|"
        r"jangan\s+berhenti\s+sampai|iterasi\s+riset|backtest\s+otonom|continuous\s+research|"
        r"riset\s+(?:strategi\s+)?(?:mendalam|otonom)|audit\s+menyeluruh|"
        r"comprehensive\s+(?:audit|research|investigation|refactor)|"
        r"(?:kerjakan|eksekusi|refactor\w*)\s+.*\b(?:otonom|menyeluruh|komprehensif|end[- ]?to[- ]?end|sampai\s+(?:tuntas|selesai\s+semua|sempurna))|"
        r"cari\s+strategi\s+terbaik)\b",
        re.IGNORECASE,
    )

    MISSION_STATUS_PATTERNS = re.compile(
        r"\b(?:status\s+misi|progress\s+misi|progres\s+misi|cek\s+misi|daftar\s+misi|list\s+missions?|"
        r"mission\s+status|mission\s+progress|check\s+mission|get_mission_status|list_missions)\b",
        re.IGNORECASE,
    )

    MISSION_CONTROL_PATTERNS = re.compile(
        r"\b(?:pause|jeda|resume|lanjutkan|cancel|batalkan|hentikan|stop|extend|perpanjang|steer|arahkan)\s+(?:budget\s+)?(?:misi|mission)\b|"
        r"\b(?:pause_mission|resume_mission|cancel_mission|steer_mission|extend_mission_budget)\b",
        re.IGNORECASE,
    )

    STRATEGY_LAB_PATTERNS = re.compile(
        r"\b(?:custom\s+strateg(?:y|ies)|strategi\s+kustom|buat\s+strategi|simpan\s+strategi|"
        r"daftar\s+strategi|list_custom_strategies|list_strategy_profiles|list_strategy_indicators|"
        r"strategy\s+profile|strategy\s+indicator|indikator\s+strategi|"
        r"evaluate_strategy_portfolio|evaluasi\s+portofolio\s+strategi|portfolio\s+strategi|"
        r"sealed\s+holdout|audit_candidate_on_sealed_holdout|walk[- ]?forward(?:\s+validation|\s+analysis|\s+optimization)?|"
        r"run_walk_forward_analysis|run_walk_forward_optimization|sync_historical_data|inspect_historical_data_coverage|"
        r"cakupan\s+data\s+historis|data\s+historis\s+backtest)\b",
        re.IGNORECASE,
    )

    ROLLBACK_PROFILE_PATTERNS = re.compile(
        r"\b(?:rollback\s+(?:strateg(?:y|i)|profile|profil|champion)|kembalikan\s+(?:profil|strategi)|"
        r"revert\s+(?:strategy|profile)|rollback_strategy_profile)\b",
        re.IGNORECASE,
    )

    STOP_ORDER_PATTERNS = re.compile(
        r"\b(?:buy\s+stop|sell\s+stop|stop\s+order|pending\s+stop|limit\s+order|"
        r"batalkan\s+(?:pending\s+)?order|cancel\s+pending\s+order|cancel_stale_pending_orders)\b",
        re.IGNORECASE,
    )

    ALERT_WATCH_PATTERNS = re.compile(
        r"\b(?:kabari\s+(?:aku|saya)|ingatkan\s+(?:aku|saya)|ingetin\s+(?:aku|saya)|"
        r"pantau\s+.{0,40}(?:kabari|kalau|jika|menyentuh|tembus)|"
        r"(?:price|indicator|rsi|ema|sma|macd|atr|behavioral)\s+alert|create_price_alert|create_indicator_alert|create_behavioral_alert|"
        r"alert\s+.{0,35}(?:tembus|cross_above|cross_below|cross|rsi|ema|macd|custom:)|"
        r"notify\s+me\s+(?:when|if)|alert\s+(?:me\s+)?(?:when|if))\b",
        re.IGNORECASE,
    )

    QUARANTINE_PATTERNS = re.compile(
        r"\b(?:karantina|quarantine|isolasi\s+(?:pair|symbol|simbol|strategi)|"
        r"nonaktifkan\s+(?:sementara\s+)?(?:pair|symbol|simbol)|blacklist\s+(?:pair|symbol)|"
        r"unquarantine|lepas\s+karantina)\b",
        re.IGNORECASE,
    )

    MT5_EXEC_AUDIT_PATTERNS = re.compile(
        r"\b(?:audit\s+(?:eksekusi|execution|slippage|fill|mt5)|kualitas\s+eksekusi|"
        r"execution\s+quality|slippage\s+audit|requote|audit_mt5_execution_quality)\b",
        re.IGNORECASE,
    )

    MT5_DISCIPLINE_PATTERNS = re.compile(
        r"\b(?:disiplin\s+(?:trading|trader)?|discipline\s+audit|behavioral\s+(?:audit|discipline)|"
        r"revenge\s+trading|overtrading|fomo|run_behavioral_discipline_audit|audit\s+perilaku)\b",
        re.IGNORECASE,
    )

    MT5_PROP_FIRM_PATTERNS = re.compile(
        r"\b(?:prop\s*firm|ftmo|funded\s+account|challenge\s+(?:rules?|readiness)|"
        r"evaluasi\s+prop|siap\s+prop\s*firm|evaluate_prop_firm_readiness)\b",
        re.IGNORECASE,
    )

    MT5_WATCHLIST_SCAN_PATTERNS = re.compile(
        r"\b(?:scan\s+watchlist|watchlist\s+(?:scan|setups?)|pindai\s+watchlist|"
        r"cek\s+setup\s+(?:semua\s+)?watchlist|scan_watchlist_setups)\b",
        re.IGNORECASE,
    )

    MT5_PRE_NEWS_SHIELD_PATTERNS = re.compile(
        r"\b(?:pre[- ]?news\s+shield|perisai\s+(?:berita|news)|lindungi\s+posisi\s+sebelum\s+(?:news|berita|nfp|cpi|fomc)|"
        r"news\s+shield|proteksi\s+news|schedule_pre_news_shield|pre_news_shield|"
        r"schedule_event_rule|event\s+rule|block\s+(?:new\s+)?entr(?:y|ies)|tighten\s+sl|close\s+exposed)\b",
        re.IGNORECASE,
    )

    QUOTE_PRICE_PATTERNS = re.compile(
        r"\b(?:harga\s+.{1,25}\s*(?:sekarang|saat\s+ini|berapa)|berapa\s+harga|"
        r"current\s+price|live\s+quote|cek\s+harga|quote\s+(?:sekarang|live)|get_market_quote)\b",
        re.IGNORECASE,
    )

    TIMESFM_PATTERNS = re.compile(r"\b(proyeksi|forecast|timesfm|kuantil|quantile)\b", re.IGNORECASE)

    SENTIMENT_PATTERNS = re.compile(
        r"\b(sentimen|sentiment|mood|fear|greed|funding\s*rate|funding|retail|fxssi)\b", re.IGNORECASE
    )

    REPORT_PATTERNS = re.compile(
        r"\b(tearsheet|laporan|report|kinerja|performa|performance|equity\s*curve|drawdown|stats|statistik|sharpe|sortino|expectancy|excel|xlsx|docx|word|pptx|powerpoint|slide|deck|presentasi|pitch|pdf|export.*data|export.*transaksi|parquet|win\s*rate|pnl\s*per\s*pair|evaluasi\s*rugi)\b",
        re.IGNORECASE,
    )

    DATABASE_PATTERNS = re.compile(
        r"\b(sql|postgres(?:ql)?|sqlite|tabel|table|tables|schema|skema|kolom|column|columns|"
        r"baris\s+(?:tabel|data|db)|mutasi\s+(?:db|database|tabel)|debate\s*transcripts?)\b"
        r"|\bquery\s+(?:database|db|sql)\b"
        r"|\bdatabase\s+(?:sql|schema|table|tabel|passwords?)\b"
        r"|\bselect\b[^\n]{0,60}\bfrom\b"
        r"|\b(?:insert\s+into|delete\s+from|update\s+\w+\s+set)\b",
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
            "web_search",
            "save_market_intelligence",
            "get_dxy",
            "get_vix",
            "get_news_digest",
            "get_cot_report",
            "get_market_session",
            "get_news_items",
            "get_spread_snapshot",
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

    STOPWORDS: FrozenSet[str] = frozenset(
        {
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
    )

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
            "switch_agent_model",
            "register_ai_model",
            "remove_ai_model",
            "manage_ai_provider",
            "sync_provider_models",
            "update_config",
        }
    )
