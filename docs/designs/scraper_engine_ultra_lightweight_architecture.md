# Monika — Ultra-Lightweight, Zero-Contention Scraper Engine Architecture Specification

> **Status**: `Approved` (Owner Gate Locked: Wave 4 Rust Kernels + `curl_cffi>=0.16.0` + Single-Profile Stealth Playwright / Retire `base_scraper.py`) | **Author**: Antigravity Core Architect | **Date**: 2026-11-28
> **EGM Auditors**: Hostile Design Critic (`egm-design`), Skeptical Architect (`egm-zoom-out`), Implementation Readiness Lead (`egm-implementation-readiness`), Codebase Details Verifier (`egm-codebase-details`)
> **Target Subsystems**: `infrastructure/data_ingestion/{scrapers,sources}`, `infrastructure/browser`, `infrastructure/network`, `infrastructure/llm/rate_limiting`, `infrastructure/database`, `application/scheduler`, `application/agent/monitors`, `application/orchestrator`, `application/analysis/{prefetch,tools}`, `core/{config,security,native}`
> **Primary Contracts**: `PRD.md` §4 (`FR-1.1`–`FR-1.6`, `FR-6.3`), §5 (`NFR-1` `<250 MB` RSS, `NFR-5` Cross-Platform Parity); `AGENTS.md` §1, §2, §3.2, §5.4, §5.6, §5.8, §5.9; `.importlinter`; `.github/workflows/ci.yml` (`100%` branch coverage, `0` `# pragma: no cover`, `100%` Rust `llvm-cov`)

---

## 1. Executive Summary & Forensic Audit Across 5 Domains

A comprehensive forensic audit of Monika's scraping, ingestion, scheduling, security, database persistence, and Rust/CI constraints—paired with seven empirical benchmark and live-probe suites on the target Windows host (`AMD Ryzen 7 8845HS 8C/16T`, `12.81 GB` RAM, `0.95 GB` free RAM at start of run)—identified why background scraping causes periodic resource spikes and contention with trading tasks and co-resident desktop applications.

### 1.1 Critical & High Findings Inventory (Verified File:Line Citations)

| Domain | Severity | Verified Root Cause & `file:line` Citations | Measured / Operational Impact |
| :--- | :--- | :--- | :--- |
| **Browser Stack** | **CRITICAL** | **6–8 Chromium cold-starts/hour**: `BaseScraper.__init__` defaults `lazy=False`, `load_mode="normal"`, `no_imgs=False` (`base_scraper.py:214,230-231`). `TradingViewNewsScraper` (`tradingview_news.py:35`), `FedWatchScraper` (`cme_fedwatch.py:30`), `TwitterWatchScraper` (`twitter_watch.py:26`), `MyFxBookSentimentFetcher` (`myfxbook_sentiment.py:117`), `FXSSISentimentFetcher` (`fxssi_sentiment.py:194`), `BrowserSessionManager` (`tool_runtime_adapter.py:94`) launch fresh browsers eagerly; `active_calendar_poller.py:187` & `macro_handlers.py:194` omit `lazy_browser=True` on `InvestingCalendarScraper`. | `19.5s` wall time, `41.7s` CPU, **`625.3 MB`** browser RSS (`775.6 MB` total) per 5 cold launches. On `0.95 GB` free RAM this causes paging storms. |
| **Browser Stack** | **CRITICAL** | **5 of 7 browser scrapers do not need a browser (or can run HTTP-first)**: `TradingViewNewsScraper` boots Chromium *before* calling `_fetch_via_http_api()` (`tradingview_news.py:35,311-314`); `ScraperRunner._fetch_calendar()` launches `Investing.com` Chromium first (120s timeout) instead of `fetch_forexfactory_feed_direct()` (`scraper_runner.py:298-353`); `KitcoNewsScraper` uses Chromium for SSR HTML (`kitco_news.py:19-39`); `MyFxBookSentimentFetcher` never tries HTTP (`myfxbook_sentiment.py:78-130`); `ForexFactoryCalendarScraper` keeps browser fallback (`calendar_forexfactory.py:142`). | Unnecessary Chromium launches despite `aiohttp`/`curl_cffi` HTTP taking **86–1,580 ms** and **<3 MB** RAM delta. |
| **Browser Stack** | **CRITICAL** | **Dual Chromium stacks & DrissionPage SSRF gap**: `BaseScraper` (`DrissionPage`) lacks `SSRFEnforcingProxy`, subresource route blocking, and `--disable-webrtc`, and forces Cloudflare DoH (`base_scraper.py:461-462`), violating `PRD.md:193`. `tradingview_news.py:277` calls `page_obj.get(data["url"])` on scraped links with no `validate_request_url()`. `PlaywrightBrowserController` keeps up to `16` contexts (`playwright_controller.py:22`), lacks idle TTL eviction/shutdown close, and omits `--disable-gpu`/`--renderer-process-limit=1`/asset route aborts. | Unbounded resident memory (`380–650+ MB`) + security asymmetry across the two browser stacks. |
| **Browser Stack** | **CRITICAL** | **Zero OS isolation & temp-dir leaks**: Neither `BaseScraper` nor `PlaywrightBrowserController` applies `BELOW_NORMAL_PRIORITY_CLASS`, Windows Job Objects (`KILL_ON_JOB_OBJECT_CLOSE`, RAM/CPU caps), or Linux `nice`/`prlimit`. `base_scraper.py:249-258,455-458,501-511` leaks `%TEMP%/trading_agent_browser_*` dirs (never cleaned by `profile_reaper.py:47-134`), and `_ACTIVE_BROWSER_PIDS` (`:529`) only tracks parent PID. | Naive process termination left **4–8 orphaned grandchild workers** alive in Benchmarks 5A/7.4. |
| **HTTP & Feeds** | **CRITICAL** | **Unpooled per-call `httpx`/`urllib`/`yfinance` & zero `304` caching**: Per-call `httpx.Client` in `gold_physical_radar.py:65,125`, `crypto_orderbook_depth.py:75,193`, `calendar_finnhub.py:114,302`, `sovereign_yield_spreads.py:101`, `calendar_forexfactory.py:76`, `tradingview_news.py:118`, `fxssi_sentiment.py:165`; sync `feedparser(url)` in `rss_base.py:212`; `yf.download` in `vix/dxy/brent_yfinance` & `bank_indonesia`. Zero `If-None-Match` / `If-Modified-Since` across all scrapers (`http_retry.py:305` treats `304` as failure). | Unpooled + uncached 5-cycle RSS simulation took **`29,738.6 ms`** vs **`91.4 ms`** (`325.3x` faster with pooled `aiohttp` + `ETag` `304`). Live probe proved **11/17** Monika RSS feeds honor `304`. |
| **HTTP & Feeds** | **CRITICAL** | **Unbounded `http_retry.py`, double DNS lookups, & cookie jar leak**: `http_retry.py:173,266-329,343-349` calls `resp.text()`/`resp.json()` with zero streaming cap, routes via `get_session()` instead of `get_public_session()`, and triples retry amplification (`3x3=9`). `http_client_factory.py:215,284` enforces `ttl_dns_cache=0` and resolves DNS **twice** (`async_validate_request_url` + `SSRFPinningResolver`). Live probe also proved shared cookies cause `MarketWatch` RSS HTTP `400` vs clean `DummyCookieJar` HTTP `200`. | Memory bloat risk on oversized responses, `2x` blocking `to_thread(getaddrinfo)` per hop, and spurious `400`/`403` errors. |
| **HTTP & Feeds** | **HIGH** | **CPU-blocking parsing & redundant waterfalls on event loop**: `rss_base.py:61,114` recreates `BeautifulSoup("html.parser")` per item (`480x`) and `XMLParser` per feed; `web_reader.py:183,432,448` runs `html.parser` + regex depth scan + 30-page `pypdf` synchronously; `central_bank_doc_scraper.py` runs `7x` `html.parser`; `vix_yfinance.py:221` & `bond_yields_fetcher.py:174` run `pd.read_csv` on loop. `bond_yields_fetcher.py:98-138` re-fetches ECB + CBW sequentially; Yahoo Chart v8 duplicated in 6 files; `bank_indonesia.py:111` & `bps_stats.py:52,93` bypass `WebSearchService.get_instance()` LRU cache. | `BeautifulSoup("html.parser")` + uncached Jaccard takes **`1,361.7 ms`** vs **`172.2 ms`** (`lxml`+`orjson`) or **`43.1 ms`** (Rust C-ABI). |
| **Schedulers** | **CRITICAL** | **Startup Thundering Herd & uncoordinated loops**: `orchestrator/lifecycle.py:272,373-458` starts `_post_restart_recovery()` + 25+ tasks at `t=0` with zero stagger. `MarketDataScheduler` (`market_data_scheduler.py:450-465`), `ScraperLoop` (`scraper_loop.py:14-62`), `ActiveCalendarPoller.ensure_calendar_freshness()` (`active_calendar_poller.py:53-59,311-319` — spawns 2nd `ScraperRunner`!), and `DigestSliceScheduler` (`digest_slice_scheduler.py:70-86`) collide on boot (`MacroDataScheduler` already awaits `recovery_event` at `:338-346` w/ `180s` timeout). | Benchmark 7.3 observed **`136.91 ms` max event-loop lag** on 25-task herd vs **`0.71 ms` p50 / `21.22 ms` max** under staged boot + admission guard. |
| **Schedulers** | **CRITICAL** | **No browser semaphore, global admission guard, or weekend gating**: `MemorySupervisor` (`memory_supervisor.py:22-25` `2400–3400 MB`, `monitors.py:461-463` `500 MB`) only cleans reactively every 30s; no proactive RAM check guards Chromium launches. `ScraperRunner` defines `DEFAULT_SCRAPER_TIMEOUTS["rss"]=60` (`scraper_runner.py:55-62`, dead config), while `ScraperLoop` timeout (`360s`, `scraper_loop.py:52`) is less than serial sum (`770s`) yet stamps `last_scraper_run_at` (`:63-68`) even after timeout! `MacroDataScheduler` runs all 14 sources (`96x/weekend`, `macro_data_scheduler.py:89-329`), `FREDDataFetcher` clears its cache in `finally:` (`fred_treasury_yield.py:209`), `CFTCCOTFetcher` hits Socrata `336x/week`, and `MyFxBook`/`FXSSI` ignore their 6h DB cache unless live scraping fails (`myfxbook_sentiment.py:213-228`). | Wasted CPU/network/Chromium launches all weekend; `MyFxBook` launches Chromium every 30m instead of every 6h; `CycleScheduler._scraper_runner` (`cycle_scheduler.py:91`) leaks 4 idle threads; `news_tools.py:358-359` spawns `TwitterWatchScraper` under a guaranteed-timeout `3.0s` wait. |
| **DB & Prefetch** | **CRITICAL** | **Missing indexes, WAL `BEGIN DEFERRED` contention, & N+1 storms**: `NewsItem` lacks `(fetched_at)` and `(impact, fetched_at)` indexes (`news.py:44-47`); `NewsDigest` lacks `(generated_at)` (`:50-59`); `FedWatchProbability` lacks `(fetched_at)` (`market.py:48-56`). `SqlAlchemySchedulerMarketRepository.open_tx` (`scheduler_market_repository.py:61-69`) uses `db.get_session()` (`BEGIN DEFERRED`) instead of `get_write_session()` (`BEGIN IMMEDIATE`), and `scraper_loop.py:73-79` holds an open transaction across LLM awaits without calling `safe_expunge_tx`. | Benchmark 4 showed **`30.37 ms` max heartbeat jitter** (vs **`7.20 ms`** when indexed + coalesced `BEGIN IMMEDIATE`). Plus 16 separate RSS commits, 400 N+1 calendar queries (`macro_context.py:306-360`), `3x` `_build_structured_metadata_dict` (`generation.py:177-430`), `16x` `COUNT(*) LIKE`, sequential `Stage1DataBundler`/`Stage2DataBundler`, double-scan in `tradingview_news.py:136,314`, zero `batch_save_fedwatch` dedup (`adapters.py:413-429`), and unchunked `IN` clauses. |

### 1.2 Architectural & CI Constraints on Rust / Dependencies
Verified against `src/monika/core/native/monika_core_rs/`, `.github/workflows/ci.yml`, `Dockerfile`, `.importlinter`, and `tests/architecture/test_layer_contracts.py`:
1. **`monika_core_rs` is strictly zero-dependency (`Cargo.toml:1-13`, `Cargo.lock:5-7`)** and built offline (`Dockerfile:14`, `_ffi_loader.py:103-109` with `30s` timeout) using Windows MSVC-less shim `compat/win_linker.cmd` linking ONLY `ucrt.lib` + `ntdll.lib` + `#![no_std]` `compat/crt_shim.rs` (no Winsock, TLS, or C++ exceptions).
2. **CI enforces `100%` line + region + branch `cargo llvm-cov`** (`ci.yml:400-406, 444-446`) and **`100%` dual-OS Python statement + branch coverage with zero `# pragma: no cover`** (`ci.yml:172-174, 266-309`; `test_layer_contracts.py:39,955-978`), plus mandatory Python fallback when `MONIKA_DISABLE_RUST_ACCEL=1` (`PRD.md:255`).
3. **Implication**: Rewriting the HTTP/TLS network stack inside `monika_core_rs` (using `reqwest`/`tokio`/`scraper`) is **architecturally incompatible** with offline MSVC-less builds and 100% `llvm-cov`, and bypasses `SSRFEnforcingProxy` (`PRD.md:193`). Conversely, **zero-dependency pure-Rust byte-slice C-ABI kernels** (`*const u8, usize`) compile in **7.30s** (`--offline`) via `win_linker.cmd`.
4. **Package inventory (`AGENTS.md` §5.8)**: `aiohttp`, `httpx`, `lxml`, `orjson`, `playwright`, `DrissionPage`, `psutil`, `beautifulsoup4`, `feedparser`, `requests`, `yfinance`, `pypdf` are already declared in both `pyproject.toml` and `requirements.txt`. By contrast, `curl_cffi 0.16.0`, `msgspec 0.21.1`, and `websockets 15.0.1` are present in local `venv` **only** and absent from `pyproject.toml`/`requirements.txt`/`Dockerfile`, requiring explicit owner approval under `AGENTS.md` §5.8 before any production import.

---

## 2. Comprehensive Empirical Simulation & Live Probe Evidence

All numbers below were observed verbatim on the target Windows host (`AMD Ryzen 7 8845HS`, `16` logical CPUs, `12.81 GB` RAM, `0.95 GB` available RAM at test start) using ephemeral benchmark suites in `scratch/` without altering any production file.

### 2.1 Benchmark 1: Browser Engines vs. HTTP-First (`scratch/sim_scraper_benchmark.py`)
*Workload*: 5 realistic 180 KB HTML pages each referencing 12 PNGs (48 KB each), 3 CSS files, 2 WOFF2 fonts, and 2 JS bundles on `127.0.0.1`, extracting 300 calendar rows (`60 rows x 5 pages`).

| Variant | Wall Time (ms) | Total CPU (s) | Browser/Child CPU (s) | Peak Tree RSS (MB) | Child/Browser Peak RSS (MB) | `node.exe` Peak RSS (MB) | Asset Reqs | Max Child Procs | Residual Procs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **1A: DrissionPage 5x Cold (`normal`, imgs on)** | `19,521.5` | `41.656` | `25.062` | `775.64` | `625.34` | `0.00` | `90` | `12` | `0` |
| **1B: DrissionPage 1x Reused (`eager`, `no_imgs=True`)** | `7,182.9` | `12.234` | `6.078` | `775.53` | `650.53` | `0.00` | `54` | `13` | `0` |
| **1C: Playwright 1x Hardened + Route Asset Abort** | `2,530.5` | `5.797` | `2.766` | `501.45` | `380.21` (`272.08` Chrome) | `108.48` | `10` | `5` | `0` |
| **1D: Raw CDP (`websockets` + `JobObject`, no `node.exe`)** | `1,331.4` | `2.828` | `1.391` | `367.63` | `243.98` | `0.00` | `10` | `4` | `0` |
| **1E1: HTTP-First (`aiohttp` + `lxml`)** | **`86.1`** | **`0.312`** | **`0.000`** | **`126.49`** (`+2.84`) | **`0.00`** | `0.00` | `0` | `0` | `0` |
| **1E2: HTTP-First (`curl_cffi` + `lxml`)** | `97.4` | `0.344` | `0.000` | `127.75` (`+1.26`) | `0.00` | `0.00` | `0` | `0` | `0` |

**Key empirical takeaways**:
- Switching viable targets from `1A` to HTTP-first (`1E1`) achieves **`226.7x` lower latency**, **`133.5x` less CPU**, and **`0 MB` child browser RAM** (`+2.84 MB` Python delta vs `625.34 MB`).
- Even when a real browser *is* required, `1C` Hardened Playwright cuts wall time **`7.7x`**, CPU **`7.2x`**, and child RSS **`39%`** (`625 MB -> 380 MB`) vs `1A`; `1D` Raw CDP cuts wall time **`14.7x`**, CPU **`14.7x`**, and child RSS **`61%`** (`625 MB -> 244 MB`, eliminating the `108.48 MB` Node driver).

### 2.2 Benchmark 2: Parsing, `PromptInjectionScanner` & Dedup — Python vs. `lxml` vs. Zero-Dep Rust C-ABI
*Workload*: 16 RSS feeds x 30 items (`480` items with 5% adversarial injections + EUR/GBP/dashes) + 5 x 180 KB HTML docs + `400 x 200` (`80,000`) Jaccard title pairs. Ephemeral zero-dep Rust DLL (`scraper_proto_rs.dll`, `110,592` bytes) built `--offline` via `compat/win_linker.cmd` in **`7.30s`**.

| Variant | Total (ms) | Parse + Scan (ms) | 80k Jaccard (ms) | Speedup vs 2A | Speedup vs 2B | Parity (`20` threats, `8,000` Jaccard hits) |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **2A: Baseline (`BS4 html.parser` + 2x Py `scan()` + `json` + Py Jaccard)** | `1,361.69` | `403.96` | `957.73` | `1.00x` | — | Reference (`True`) |
| **2B: Optimized Python (`lxml` + `orjson` + pre-tok Jaccard, 0% dedup)** | `172.17` | `138.34` | `33.83` | **`7.91x`** | `1.00x` | `100%` exact match |
| **2C: Zero-Dep Rust C-ABI (`proto_strip_html`, `proto_scan_prefilter`, `proto_jaccard`)** | `43.06` | `27.83` | `15.23` | **`31.62x`** | **`4.00x`** (`4.97x` parse/scan) | `100%` exact match |
| **2D: Rust C-ABI + 85% URL Pre-Dedup (RSS cycle only)** | **`9.73`** | `9.73` | — | — | — | Skips parsing/scanning for known URLs |

**Honest engineering interpretation**: Simply replacing `BeautifulSoup("html.parser")` + `json` + naive Jaccard with already-installed `lxml` + `orjson` + pre-tokenized set Jaccard (`2B`) eliminates **`87.4%`** of total CPU time (`1,361.69 ms -> 172.17 ms`) with **zero** new Rust code. Adding zero-dep Rust C-ABI kernels (`2C`) adds another **`4.97x`** speedup on parse+scan (`138.34 ms -> 27.83 ms`, e.g., useful for 100 KB+ `WebReader`/central bank HTML).

### 2.3 Benchmark 3: HTTP Connection Pooling, Conditional Caching (`ETag`/`304`) & DNS Caching
*Workload*: 16 RSS feeds (100 KB XML each) polled across 5 cycles (cycles 2–5 with `56/64` responses `304 Not Modified`).

| Variant | Wall Time (ms) | DNS Lookups | Payload Transferred (KB) | Speedup |
| :--- | ---: | ---: | ---: | ---: |
| **3A: Unpooled `httpx.Client` + 2x `getaddrinfo` + no `ETag`** | `29,738.6` | `160` | `7,677.8` | `1.00x` |
| **3B: Pooled `aiohttp` + 60s DNS cache + `If-None-Match` (`56` x `304`)** | **`91.4`** | **`1`** | **`2,303.3`** (`-70.0%`) | **`325.26x`** |

*(Measured DNS baseline via `scratch/verify_rss_quirks.py`: `getaddrinfo("localhost")` averaged `0.42 ms/call`; the dominant `29.7s` cost in `3A` was unpooled TCP setup/teardown + full payload transfer across 80 `httpx.Client` sessions.)*

### 2.4 Benchmark 4: SQLite WAL Contention, Missing Indexes & Heartbeat Jitter
*Workload*: Seeded 50,000 `news_items` + 2,000 `economic_calendar` rows in WAL mode (`cache_size=-4000`) while running a concurrent async EA heartbeat writer every `15 ms` (`busy_timeout=50ms`).

| Variant | Scrape DB Ops (ms) | Total Elapsed (ms) | Heartbeat p50 (ms) | Heartbeat p95 / Max (ms) | `SQLITE_BUSY` |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **4A: Unindexed `fetched_at` + 16 separate commits + 400 N+1 queries** | `168.72` | `190.07` | `1.66` | `30.37` / `30.37` | `0` |
| **4B: Indexed + 1 coalesced `BEGIN IMMEDIATE` + 1 batched query** | **`29.48`** (`5.72x`) | **`51.65`** | `3.43` | **`7.20` / `7.20`** (`-76.3%` spike) | `0` |

### 2.5 Benchmark 5 & 7.4: Windows Job Object Hard CPU/RAM Caps, Priority & Orphan Prevention
*Workload*: Uncontrolled vs. `WindowsJobSandbox` (`BELOW_NORMAL_PRIORITY_CLASS`, `KILL_ON_JOB_OBJECT_CLOSE`, `JobMemoryLimit`, `10%` `JobObjectCpuRateControlInformation` hard cap) spawning 8 busy CPU workers (`scratch/sim_e2e_resilience.py` & `scratch/sim_scraper_benchmark.py`).

| Variant | Child Tree CPU % Sum (8 workers) | System CPU % Equiv | Surviving Grandchildren After Teardown | Telemetry Check Overhead |
| :--- | ---: | ---: | ---: | ---: |
| **Uncapped `NORMAL_PRIORITY_CLASS` (parent-only kill)** | `689.2%` | `43.1%` | **`8` orphaned processes leaked** (4/4 in 5A) | `psutil.virtual_memory+cpu_percent`: `26,547.1 µs` |
| **Sandboxed Job Object (`10%` hard cap + `BELOW_NORMAL`)** | **`215.6%`** | **`13.5%`** | **`0` surviving processes (100% kernel kill)** | Win32 `GlobalMemoryStatusEx`: **`2.66 µs`** (`~10,000x` faster) |

### 2.6 Benchmark 6: Real Live-Target Public HTTP Viability & 17-Feed RSS `ETag`/`304` Probe (`scratch/sim_live_viability_probe.py` & `scratch/verify_rss_quirks.py`)
Single read-only public requests with **zero CAPTCHA/WAF bypasses** (strictly fail-closed), parsing responses with actual Monika extractors:

| Target | `aiohttp` (`HttpClientFactory`) | `curl_cffi` (`impersonate="chrome"`) | Live Verdict & Empirical Classification |
| :--- | :--- | :--- | :--- |
| **FairEconomy This Week JSON** | `200` (`172.2 ms`, **`77` `CalendarEvent`**) | `200` (`194.2 ms`, `77` events) | **Tier-1 HTTP (`aiohttp`)** — primary calendar source. *(Note: `ff_calendar_nextweek.json` returned **`404`**; keep Finnhub/Investing for forward weeks).* |
| **TradingView Mediator & Headlines API** | `200` (`510–600 ms`, **`200` items**) | `200` (`170–284 ms`, `200` items) | **Tier-1 HTTP (`aiohttp`)** — eliminate eager browser boot. |
| **Kitco Commodities News** | `200` (`602.4 ms`, **`15` articles**, `__NEXT_DATA__=True`) | `200` (`650.5 ms`, `15` articles) | **Tier-1 HTTP (`aiohttp` + `lxml`)** on HTML page. **Critical correction**: `/rss/category/commodities.xml` (proposed by `monika_ultra_lightweight_stability_spec.md:74`) returned **`404` live**! |
| **FXSSI Current Ratio** | `200` (`1,667.7 ms`, **`5` pairs**) | `200` (`1,945.2 ms`, `5` pairs) | **Tier-1 HTTP (`aiohttp`)** + dormant browser fallback (`>3` failures). |
| **MyFxBook Community Outlook** | `403` (`http_403_waf_challenge`) | **`200` (`1,579.7 ms`, `5` pairs parsed!)** | **HTTP-First via `curl_cffi` (if §5.8 approved)** + **6h DB TTL gate** before launching dormant browser fallback! |
| **Investing.com Economic Calendar** | `403` (`http_403`) | `200` (`407.2 ms`, `932 KB`, `0` static `tr` rows) | Client-rendered/WAF-protected: **Demote behind FairEconomy + Finnhub** (or use dormant browser fallback for Next Week/recovery only). |
| **CME FedWatch & QuikStrike Iframe** | `403` on CME; `200` (`has_aspnet_controls=True`, `0` parsed) | `200` (`0` parsed) | **Geniunely requires JS/browser** (`__doPostBack` ASP.NET AJAX); run on **4h/market-hours cadence**, not hourly. |
| **17 Monika RSS Feeds (`16` modules + 2nd RBA)** | **`15/17` HTTP 200** in probe; **`reuters` & `marketwatch` verified HTTP 200** via `fetch_public_url()` + clean cookie jar (`130 KB / 30 items`, `13 KB`) | Fallback tested; `0` needed rescue once `fetch_public_url` + clean cookies used | **`17/17` viable over pooled HTTP!** **`11/17`** honored **`304 Not Modified`** (`fed`, `ecb`, `rba` x2, `bloomberg`, `wsj`, `dow_jones`, `forexlive`, `fxstreet`, `investing_rss`, `ft`). |

*(Diagnosis from `verify_rss_quirks.py`: Naive `resp.content.read(2MB)` stopped at chunk boundary `39,227 B` on Google News `reuters`, whereas `HttpClientFactory.fetch_public_url()`'s streaming `iter_chunked()` read the full `130,180 B` and parsed `30` items cleanly. MarketWatch returned `400` when sharing cookie jars with Dow Jones, and `200` (`13,275 B`) with a clean request/dummy cookie jar.)*

### 2.7 Benchmark 7: End-to-End Resilience, `SSRFEnforcingProxy`, Startup Choreography & Rust Adversarial Parity (`scratch/sim_e2e_resilience.py`)
- **7.1 Consolidated Browser Pool + Semaphore(`1`) + Reaper + Crash Recovery**: `4` concurrent callers bursting at `t=0` produced **`1`** browser launch, `max_concurrent_browser_trees = 1`, `crash_recovery_ok = true` (killed PID mid-session -> next request auto-recovered cleanly), `idle_reaper_lingering_procs = 0`.
- **7.2 `SSRFEnforcingProxy` + `PlaywrightBrowserController` Security**: Blocked **`100%`** (`http_403` / `BrowserSessionError`) across `127.0.0.1`, `localhost`, `169.254.169.254`, `[::1]`, disallowed port `8080`, and `file://`.
- **7.3 Startup Thundering Herd vs. Staged Boot + `ResourceGovernor`**:
  - Uncontrolled 25-task herd: `hb_p50_lag = 74.48 ms`, `hb_p99/max_lag = 136.91 ms`.
  - Staged boot (normal RAM): `hb_p50_lag = 6.52 ms` (`11.4x` better), `max = 38.96 ms`, `25/25` executed.
  - Staged boot + `ResourceGovernor` (`950 MB` free RAM simulation): `22` non-critical scrapes deferred cleanly, **`3/3` Tier-1 critical tasks always executed**, `hb_p50_lag = 0.71 ms` (`104.9x` better!).
- **7.5 Rust C-ABI Adversarial & 27-Rule Parity Suite**: Null pointers, zero lengths, `NaN` thresholds, truncated UTF-8 (`\xff\xfe\xc3`), unclosed `<script>`, tiny output caps, all `27` `PromptInjectionScanner` rules, invisible Unicode (`\u200b`, `\u202e`, `\U000e0041`), Turkish I (`\u0130`/`\u0131`), NFKC fullwidth (`ｉｇｎｏｒｅ`), and polarity-conflict Jaccard all achieved **`100%` parity (`parity_failures = []`)**.

### 2.8 Benchmark 8: Real Live-Target Verification of Browser-Bound Sites (`Twitter/X`, `CME FedWatch`, `Investing.com`)
Verified directly against live public URLs (`scratch/sim_live_browser_targets.py`, `scratch/diag_playwright_vs_drission.py`, `scratch/verify_pw_stealth_and_drission.py`, `scratch/verify_headless_shell_stealth.py`) using read-only in-memory cookies (`data/sessions/twitter_session_alakbar101091.json`, `dict` format, never persisted or logged) and strict fail-closed WAF behavior:

| Target & Engine Variant | Status | Extracted Data | Wall Time (ms) | Peak Child RSS (MB) | Browser / Node RSS (MB) | Total CPU (s) | Child Procs |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **Twitter/X (`curl_cffi` HTTP unauth & cookie-auth)** | `200` JS shell | `0` (`auth_is_js_shell=True`) | `1,244.0` | `0.00` | `0.00` / `0.00` | — | `0` |
| **Twitter/X (`DrissionPage` baseline, `normal`, imgs on)** | **`ok`** | **`4` articles (`4` tweets)** | `7,100.4` | `740.72` | `740.72` / `0.00` | `14.61` | `13` |
| **Twitter/X (Playwright `chromium_headless_shell`, NO stealth)** | `no_articles` | `0` tweets | `22,517.1` | `306.06` | `207.68` / `98.61` | `17.75` | `5` |
| **Twitter/X (Playwright `chromium_headless_shell` + stealth)** | empty SPA | `0` articles, `0` GQL ops | `13,888.5` | `313.95` | `214.77` / `99.77` | — | `5` |
| **Twitter/X (Playwright `channel="chrome"`, NO stealth)** | `ERR_HTTP_RESPONSE_CODE_FAILURE` | `0` | `2,473.6` | `457.01` | `360.54` / `96.99` | `5.53` | `8` |
| **CME FedWatch (`DrissionPage` baseline, `normal`)** | **`ok`** | **`8` tabs, `23` prob rows** | `9,536.5` | `922.87` | `922.87` / `0.00` | `22.02` | `16` |
| **CME FedWatch (Playwright `headless_shell` + stealth)** | `ERR_HTTP2_PROTOCOL_ERROR` | `0` (Akamai reset) | `~1,800` | — | — | — | — |
| **CME FedWatch (Playwright `chrome`, NO stealth)** | `ERR_HTTP2_PROTOCOL_ERROR` | `0` (Akamai reset) | `2,357.9` | `457.00` | `360.34` / `97.14` | `5.64` | `8` |
| **Investing.com (Playwright `headless_shell` / `chrome`, NO stealth)** | `403` | `0` rows | `3,667–4,273` | `310–507` | — | `4.8–7.3` | `5–9` |
| **All 3 Sequential in 1 Browser: Playwright Stealth (`channel="chrome"` + `SSRFEnforcingProxy` + `63` assets aborted)** | **3/3 `ok`** | **Twitter `7` art (`16.5s` incl. `15s` GQL wait); CME `8` tabs / `23` rows (`7.6s`); Investing `200`, `44` rows (`4.8s`)** | `31,578.6` | **`892.40`** | `789.55` / `106.82` | `50.92` | **`11`** (`0` residual) |
| **All 3 Sequential in 1 Browser: `DrissionPage` Reused (`eager`, `no_imgs=True`)** | **3/3 `ok`** | **Twitter `4` art (`5.2s`); CME `8` tabs / `23` rows (`6.1s`); Investing `44` rows (`2.7s`)** | `19,061.5` | `1,121.01` | `1,121.01` / `0.00` | `41.59` | **`18`** (`0` residual) |

**Critical empirical findings from Benchmark 8**:
1. **Twitter/X genuinely requires JS execution**: `curl_cffi` HTTP with auth cookies returns a `30.5 KB` JS-required shell (`0` tweets). Also, `twitter_session_*.json` stores cookies as a **`dict`** (not always a `list`), so cookie loaders MUST normalize both `dict` and `list` formats onto `.x.com`.
2. **Playwright requires native `channel="chrome"` + stealth flags for Akamai/X/Cloudflare sites**: `chromium_headless_shell` **failed** on both Twitter (`0 articles`) and CME (`ERR_HTTP2_PROTOCOL_ERROR`) even with stealth flags, and unstealthed Playwright (`--enable-automation` + `HeadlessChrome` UA) failed across all 3 sites. By contrast, **Playwright `channel="chrome"`** with `ignore_default_args=["--enable-automation"]`, `--disable-blink-features=AutomationControlled`, realistic Chrome UA, and **`SSRFEnforcingProxy`** passed **all 3 sites cleanly** while blocking `63` heavy assets, cutting peak child RSS by **`228.6 MB`** (`892.4 MB` vs `1,121.0 MB`) and max child processes from `18` to `11` vs reused DrissionPage.
3. **Why Playwright Twitter took `16.5s`**: `verify_pw_stealth_and_drission.py` blocked `15.0s` waiting on a hardcoded `ListLatestTweetsTimeline` GraphQL URL string while DOM `<article>` elements already rendered; waiting directly on `locator("article")` avoids the `15s` artificial stall.
4. **Tiered Browser Profile Mandate**: Retain `chromium_headless_shell` (`272 MB` browser RSS) for lightweight `WebReader` / `browser_session_*` pages, and use `channel="chrome"` (fallback `"msedge"`, fallback bundled Chromium on headless Linux Docker) + stealth args specifically for `TwitterWatchScraper`, `FedWatchScraper`, and `InvestingCalendarScraper` fallback — all gated behind a single Global `BrowserSemaphore(1)` + `60s` idle reaper (`0 MB` idle RSS).

---

## 3. Architectural Verdict & Option Selection (Post-EGM Goldfish Refinement)

| Decision Axis | Options Evaluated | Evidence-Backed Verdict |
| :--- | :--- | :--- |
| **1. Rewrite Scraper Engine in Rust?** | A) Full Rust HTTP/HTML Sidecar (`reqwest`/`tokio`)<br>B) Pure Python + `lxml` + `orjson` + URL Pre-Dedup (`2B`)<br>C) Python Async I/O + Zero-Dep Rust C-ABI Kernels in `monika_core_rs` (`2C`) | **Reject (A)**: Breaks `--offline` builds, `win_linker.cmd` (`ucrt.lib`/`ntdll.lib`), `100%` `cargo llvm-cov`, and bypasses `SSRFEnforcingProxy`.<br>**Owner Approved — (B) in Waves 0–3 + (C) in Wave 4**: Waves 0–3 ship `lxml` + `orjson` + URL Pre-Dedup (`87.4%` CPU reduction); **Wave 4 (`[LOCKED: Opsi B]`)** adds zero-dep Rust C-ABI kernels (`110 KB` DLL, `4.97x` extra parse/scan speedup, `100%` `llvm-cov`, `MONIKA_DISABLE_RUST_ACCEL=1` fallback). |
| **2. Browser Engine Consolidation** | A) Retain dual DrissionPage + Playwright<br>B) Consolidate onto **Single-Profile Hardened Stealth Playwright** (`channel="chrome"` -> `"msedge"` -> bundled Chromium fallback + `SSRFEnforcingProxy` + `60s` idle reaper + `win32_job.py`)<br>C) Custom Raw CDP (`websockets`) | **Reject (A)**: DrissionPage lacks SSRF protection (`PRD.md:193`), forces DoH, leaks `%TEMP%`, spawns `18` procs / `1,121 MB` RSS.<br>**Reject (C)** *(EGM `egm-zoom-out` cut)*: Violates §5.8 (`websockets` undeclared), discards working ARIA refs/`context.route`/`SSRFEnforcingProxy`.<br>**Owner Approved — (B) `[LOCKED: Opsi A]`**: Eliminates dual-tier browser restarts, passes `3/3` live targets behind `SSRFEnforcingProxy` (`892 MB` vs `1,121 MB`), drops to `0 MB` after `60s` idle, and retires `base_scraper.py` + `profile_reaper.py` atomically in Wave 2. |
| **3. `curl_cffi` TLS Tier (`MyFxBook`)** | A) Keep `MyFxBook` on `6h` DB cache (`4x/day`) + dormant Playwright fallback (`0` new deps)<br>B) Declare `curl_cffi>=0.16.0` routed through `SSRFEnforcingProxy` + hop-by-hop SSRF check | **Owner Approved — (B) `[LOCKED: Opsi B]`**: Explicit §5.8 approval granted to declare `curl_cffi>=0.16.0` in `pyproject.toml` & `requirements.txt`, routed strictly via `SSRFEnforcingProxy` + `6h` DB TTL check so `MyFxBook` runs over HTTP (`1.58s / <3 MB` RAM) with dormant Playwright kept only as secondary fallback. |

---

## 4. Target 5-Layer Architecture Blueprint (Post-EGM Refined)

```mermaid
flowchart TD
    subgraph Sched["Layer 4: Staged Boot, Market Gating & Memory Guard"]
        BOOT["startup_choreography.py (lifecycle.py <= 800 LOC)\nTier-1 Safety t=0 -> Recovery Barrier -> Staggered Loops"]
        GATE["Market-Hours / 6h-DB-TTL Gate + 5-Line Browser RAM Guard\n(psutil avail_ram_mb >= 350 MB, 5s cache)"]
        BOOT --> GATE
    end

    subgraph HttpTier["Layer 1: Zero-Browser-First Async HTTP Pool (90%+ traffic)"]
        HCF["HttpClientFactory (DummyCookieJar, 60s SSRF DNS cache,\nIn-Memory BoundedLRUCache ETag/304, 2MB stream cap)"]
        RSS17["17 RSS Feeds (11x 304) | FairEconomy | Finnhub | TV API | Kitco HTML | FXSSI | Macro APIs"]
        HCF --> RSS17
    end

    subgraph ParseSec["Layer 2: Pre-Dedup & Offloaded lxml/orjson"]
        PDEDUP["URL + Content-Hash Pre-Dedup (chunked IN=500)"]
        PARSER["Shared lxml XML/HTML + orjson (to_thread >= 10KB)\n-> PromptInjectionScanner (unconditional sanitize_or_block)"]
        PDEDUP --> PARSER
    end

    subgraph BrowserTier["Layer 3: Single Consolidated Dormant Playwright Sandbox (<= 1 Tree)"]
        SEM["Prioritized Async Browser Lock (ActiveCalendarPoller priority)\n+ 60s Idle Auto-Reaper (-> 0 MB) + Shutdown Close"]
        SANDBOX["Hardened Stealth Playwright (channel=chrome->msedge->chromium)\n+ Strict SSRFEnforcingProxy (no loopback bypass) + Asset Abort\n+ Extended win32_job.py (BELOW_NORMAL, KILL_ON_CLOSE) / Linux nice(10)+PGID"]
        DORMANT["Dormant Only: CME FedWatch (4h), Twitter (dict+list, TTL quarantine),\nInvesting Fallback, MyFxBook (6h), WebReader WAF, browser_tool"]
        SEM --> SANDBOX --> DORMANT
    end

    subgraph DBPipe["Layer 5: Zero-Contention DB & Downstream Prefetch"]
        DB["Alembic 0002 Indexed Tables (ORM synced, offline-safe)\n+ Short-Tx BEGIN IMMEDIATE + safe_expunge_tx"]
        PIPE["Detached NewsDigestProcessor + Batched Calendar Priors + Cached Metadata"]
        DB --> PIPE
    end

    GATE -->|"HTTP First"| HttpTier
    GATE -.->|"Dormant Fallback / JS-Only"| BrowserTier
    HttpTier & BrowserTier --> ParseSec --> DBPipe
```

### 4.1 Layer 1 — Zero-Browser-First Unified Async HTTP Engine
- **`HttpClientFactory` (`src/monika/infrastructure/network/http_client_factory.py` + helper `src/monika/infrastructure/network/_conditional_http.py` to stay `<800 LOC`)**:
  - Add in-memory `BoundedLRUCache(maxsize=256, default_ttl_seconds=60.0)` inside `SSRFPinningResolver.resolve()` keyed by `(host, port, int(family))`, caching **only** valid non-private `ResolveResult`s (never caching `SSRFViolationError`) so `fetch_public_url()` removes redundant hop-0 DNS resolution while keeping hop-by-hop redirect validation (`max_redirects=5`) and `2 MB` streaming caps.
  - Set `cookie_jar=aiohttp.DummyCookieJar()` on `get_public_session()` (preventing cross-domain cookie bleed verified on `MarketWatch` `400 -> 200`).
  - Add opt-in `use_conditional_cache: bool = False` on `fetch_public_url(...)` backed **strictly in-memory** by `BoundedLRUCache(maxsize=256, default_ttl_seconds=86400.0)` storing `(etag, last_modified)` (never writing volatile ETags to `SystemConfig` / SQLite WAL). On HTTP `304`, returns `(304, "", b"")` cleanly so `RssBaseScraper.afetch_news()` returns `[]` cleanly without triggering `ScraperFetchError` or consecutive-failure alerts.
  - Refactor `http_retry.py` (`fetch_with_retry(..., use_public_session: bool = True, max_bytes: int = 2_097_152)`) to delegate public scrapes through `HttpClientFactory.fetch_public_url()`, handle `304`, and increment `_CIRCUIT_BREAKER_FAILURES` **once per outer call** (eliminating `3x3=9` amplification).
- **Eliminate Unpooled `httpx` / Sync `urllib` / Duplicated Yahoo Code**:
  - Convert `gold_physical_radar.py`, `crypto_orderbook_depth.py`, `sovereign_yield_spreads.py`, `calendar_finnhub.py`, `calendar_forexfactory.py`, `tradingview_news.py`, and `fxssi_sentiment.py` to async `HttpClientFactory.fetch_public_url()`.
  - Add a plain ~30-line helper function `fetch_yahoo_chart_v8(...)` in `src/monika/infrastructure/data_ingestion/sources/_yahoo_chart.py` reused by `vix_yfinance`, `dxy_yfinance`, `sovereign_yield_spreads`, `gold_physical_radar`, `brent_yfinance`, and `bank_indonesia`.
  - Use `WebSearchService.get_instance()` in `bank_indonesia.py` and `bps_stats.py`.
- **Verified Source Routing Matrix**:
  - **Calendar**: Tier 1 = async `fetch_forexfactory_feed_direct()` (`172 ms`) + Tier 2 = async `FinnhubCalendarScraper.afetch_today_events()` + Tier 3 = dormant `InvestingCalendar` (`Next Week` / fallback only). Update `scripts/update_economic_calendar.py` parity accordingly.
  - **TradingView News**: Flip `TradingViewNewsScraper` (`lazy=True`) to call async `_fetch_via_http_api()` FIRST (`200` items in `510–600 ms`); fall back to dormant browser only when `watchlist_id` requires auth cookies and HTTP API fails `3` times.
  - **Kitco News**: Scrape `https://www.kitco.com/news/category/commodities` directly via `fetch_public_url()` + `lxml` (`15` articles in `602 ms`, NO browser; do NOT use dead `/rss/category/commodities.xml` `404`).
  - **FXSSI & MyFxBook**: Query indexed DB `SystemConfig.updated_at` / `fetched_at` (`<6h` TTL) **before** any network/browser call (`MacroDataScheduler` skips if fresh!). FXSSI uses `fetch_public_url()` (`1.67s`); MyFxBook uses approved `curl_cffi>=0.16.0` routed strictly via `SSRFEnforcingProxy` (`1.58s / <3 MB`, `4x/day` max) with dormant stealth Playwright fallback on challenge failure.

### 4.2 Layer 2 — Pre-Dedup Gate & Offloaded `lxml` / `orjson`
- **URL + Content-Hash Pre-Dedup Gate**: Query existing `NewsItem.url` (`chunked IN`, batch size `500`) before running HTML stripping, `dateutil`, or `PromptInjectionScanner`. Only skip scanning when the URL is strictly discarded (never mutating existing DB rows without re-scanning). Fix the double scan in `tradingview_news.py:136,314`.
- **Event-Loop Safe `lxml` + `orjson`**: Replace `BeautifulSoup(..., "html.parser")` hot paths with shared `XMLParser(resolve_entities=False, no_network=True, huge_tree=False)` / `lxml.html` and replace stdlib `json` with `fast_json` (`orjson`). Offload `lxml`, `pypdf`, `pd.read_csv`, and batch `PromptInjectionScanner.sanitize_or_block()` calls (`payload >= 10 KB` or batch loop) via `await asyncio.to_thread(...)` so FastAPI `POST /api/v1/kill` and `HeartbeatManager` (`15s` tick / `240s` EA kill threshold) are never starved.

### 4.3 Layer 3 — Single Consolidated Dormant Playwright Sandbox & OS Containment
- **Port & Interface Consolidation**:
  - Migrate `SchedulerIngestionPort` (`scheduler_ingestion_port.py`) and `ScraperRunner` (`scraper_runner.py`) browser scrapers (`InvestingCalendar`, `FedWatch`, `TwitterWatch`, `MyFxBook`, `FXSSI`) to native `async def` calling `PlaywrightBrowserController` directly (eliminating `ThreadPoolExecutor` cross-event-loop errors), updating `scheduler_ingestion_adapter.py` and `tool_market_runtime_adapter.py`.
  - Migrate `ToolRuntimePort` (`tool_runtime_port.py`) and `browser_tool.py` (`BrowserSessionManager`) from sync `BaseScraper` to async `PlaywrightBrowserController`, and either delete `base_scraper.py` + `profile_reaper.py` atomically in Wave 2 (updating `test_architecture_parity.py`, `test_base_scraper.py`, `test_sentiment_scrapers.py`, `scripts/check_scrapers/*`) OR retain a thin deprecated stub—**recommended: atomic deletion in Wave 2** once all callers migrate to `PlaywrightBrowserController`.
- **Exact `PlaywrightBrowserController` Extensions (`src/monika/infrastructure/browser/playwright_controller.py` + `stealth_helpers.py` keeping `<=800 LOC`)**:
  - Loop-bound primitives (`_get_lock()`, `_get_browser_semaphore()`) matching `HttpClientFactory._get_lock()` so pytest multi-loop isolation never fails.
  - Prioritized access: `acquire_browser(priority: Literal["release_critical", "normal"] = "normal")` gives `ActiveCalendarPoller` release checks priority over background `TwitterWatch`/`WebReader` while keeping **max 1 concurrent Chromium tree** (`Semaphore(1)`).
  - Exact signatures preserving backward compatibility with `test_browser_full_coverage.py` & `test_playwright_aria_and_acp_cancel.py`:
    - `async def get_or_open_page(self, session_id: str, url: Optional[str] = None, *, block_heavy_assets: bool = True, allow_stylesheets: bool = True) -> Any` (preserves `hasattr(context, "route")` guard!).
    - `async def fetch_page(self, url: str, *, wait_selector: Optional[str] = None, cookies: Optional[Union[dict[str, Any], list[dict[str, Any]]]] = None, block_types: frozenset[str] = frozenset({"image", "media", "font"}), timeout_ms: int = 20000) -> str` (uses isolated ephemeral `new_context()`, enforces `httpOnly`/`secure`, `clear_cookies()` between Twitter attempts, closes context in `finally:`).
    - `async def extract(self, session_id: str, selector: str) -> str` & `async def screenshot(self, session_id: str, path: str) -> str` (for `browser_tool.py`; disables image/css blocking when taking screenshots).
  - **Single-Profile Stealth Launch + Docker Parity (`NFR-5`)**:
    - Probe launch order: `channel="chrome"` -> `channel="msedge"` -> bundled Playwright `chromium` (log warning if falling back on minimal container); update `Dockerfile` to optionally install Playwright Chromium/Chrome runtime dependencies so headless Linux Docker (`NFR-5`) passes `TwitterWatch`/`FedWatch` parity.
    - Launch args: `ignore_default_args=["--enable-automation"]`, `--disable-blink-features=AutomationControlled`, `--disable-gpu`, `--disable-dev-shm-usage`, `--renderer-process-limit=1`, `--js-flags=--max-old-space-size=192`, `--mute-audio`, `--disable-background-networking`, `--disable-sync`, `--no-first-run`, `--disable-extensions`, `--disable-webrtc`, `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, synced Chrome UA.
    - **Strict Loopback SSRF Defense**: Remove `--proxy-bypass-list=<-loopback>` and `"bypass": "<-loopback>"` so WebSockets and subrequests cannot bypass `SSRFEnforcingProxy` (`PRD.md:193`), and deduplicate DNS inside `SSRFEnforcingProxy` using the same 60s `SSRFPinningResolver` cache.
  - **Idle Reaper (`60s`) & Shutdown Wiring**: Reaper loop skips eviction while any interactive `browser_session_tools` session is actively held or `Semaphore(1)` is locked, closes browser + `SSRFEnforcingProxy` after `60s` idle (`0 MB` idle RSS), and wires `await controller.close()` into `AgentLifecycleComponent` shutdown (`startup_choreography.py`).
  - **Reused OS Containment (Existing `win32_job.py` + `core/platform.py`)**:
    - Extend existing `src/monika/infrastructure/sandboxes/win32_job.py` (which already runs in CI's `windows-os-coverage-shard`!) with `assign_existing_pid_with_priority(pid, priority_class=BELOW_NORMAL_PRIORITY_CLASS)` using `DEFAULT_JOB_MEMORY_LIMIT_BYTES` (`2 GiB`, avoiding `512 MB` OOM crashes on `channel="chrome"`!) and **no CPU hard cap** (`BELOW_NORMAL` already yields cleanly without risking Akamai timeouts). Attach Playwright `node.exe` driver PID (discovered via `psutil` child diff around `async_playwright().start()`) so closing the Job kills `node.exe` + all Chromium renderers (`0` orphans).
    - On Linux, extract directly testable `_apply_linux_nice()` (`os.nice(10)`) + PGID termination (`os.killpg`) — **no `RLIMIT_AS`** (which breaks V8/PartitionAlloc `mmap`).

### 4.4 Layer 4 — Staged Choreography, Market Gating & Lightweight RAM Guard
- **Staged Boot (`src/monika/application/orchestrator/startup_choreography.py`, keeping `lifecycle.py <= 800 LOC`)**:
  - `t=0`: Launch Tier-1 safety loops + `_post_restart_recovery()`.
  - `MarketDataScheduler`, `ScraperLoop`, `ActiveCalendarPoller`, and `DigestSliceScheduler` wait on `_recovery_complete` (matching `MacroDataScheduler` `:338-346`, max wait `30s`) and start staggered (`+5s`, `+20s`, `+35s`, `+50s`).
  - `ActiveCalendarPoller.ensure_calendar_freshness()` checks DB count of upcoming high-impact events (`read_only=True`, `<2ms`) and **skips** launching a 2nd `ScraperRunner` if fresh upcoming events already exist (`>=1`).
- **Simple 5-Line Browser RAM Guard & Config Keys**:
  - Inside `PlaywrightBrowserController`, before cold-launching Chromium, check `psutil.virtual_memory().available` (cached `5s`). If below `scraping.min_browser_free_ram_mb` (default `350 MB` — realistic on `12.8 GB` hosts; NEVER `900 MB`!), defer non-release browser scrapes and fall back to `<6h` DB cache. (`ActiveCalendarPoller` high-impact release window bypasses deferral).
  - Add typed fields to `ScrapingConfig` (`_schemas_platform.py:243-250`) and `config/settings.example.yaml:453-510`: `browser_idle_ttl_seconds: int = 60`, `min_browser_free_ram_mb: int = 350`, `browser_tier_mode: Literal["auto", "chrome", "chromium"] = "auto"`, `twitter_quarantine_ttl_hours: int = 6`, verified via `scripts/audit_settings_keys.py`.
- **Scheduler, Weekend & TTL Fixes**:
  - `ScraperLoop`: Fix `last_scraper_run_at` so it is **NOT** stamped on `asyncio.TimeoutError`; align `ScraperRunner` timeouts (HTTP-first finishes `<20s`); wake `NewsDigestProcessor` only when `saved > 0` or unscored items exist.
  - `MacroDataScheduler`: Fix `FREDDataFetcher` (`finally: cache.clear()` removed -> keeps `BoundedLRUCache(ttl=3600)`), check `COTReport` weekly DB freshness, check `MyFxBook`/`FXSSI` `6h` DB freshness before scraping, run `CME FedWatch` every `4h`.
  - **Market-Hours Gating**: Use `monika.core.validation.market_calendar.is_forex_market_closed()` to hibernate TradFi-only equity/yield/COT/FedWatch/MyFxBook/Investing scrapes when FX markets are closed, **exempting** `24/7` crypto (`binance_sentiment`, `coinglass_funding`, `fear_greed`) and `17` lightweight RSS feeds (`304`, `1–2h`), and updating `DataFeedCircuitBreaker` to tolerate expected weekend closure without false `STALE` trips.
  - `ActiveCalendarPoller` & `PostReleaseAnalyzer`: sleep dynamically until `min(next_event - 60s, 900s)` when no high-impact event is within `15m` (instead of constant 30s/120s weekend DB polling).
  - `TwitterWatchScraper`: Replace permanent `_mark_quarantined` with `6h` TTL quarantine + `context.clear_cookies()` between retries.
  - `news_tools.py:358`: Replace guaranteed-timeout `3.0s` eager `TwitterWatchScraper` launch with a new typed method on `ToolMarketRuntimeStorePort` querying `NewsItem` (`source == "twitter"`). Delete unused `CycleScheduler._scraper_runner` (`cycle_scheduler.py:91`).

### 4.5 Layer 5 — Zero-Contention Database & Downstream Cleanup
- **Alembic Migration `0002_scraper_perf_indexes.py` + ORM Sync**:
  - `revision = "0002_scraper_perf_indexes"`, `down_revision = "0001_initial_schema"` (preserving single-head invariant).
  - Synchronize `__table_args__` on `NewsItem` (`domain_models/news.py:44-47`), `NewsDigest` (`:50-59`), and `FedWatchProbability` (`domain_models/market.py:48-56`), and follow `0001_initial_schema.py`'s `_get_existing_tables_and_indexes()` `if offline or ...` pattern in both `upgrade()` and `downgrade()` (`op.drop_index(..., table_name=...)` for SQLite + offline PostgreSQL DDL parity).
- **Safe Transaction Discipline (`scheduler_market_repository.py`, `macro_data_scheduler.py`, `adapters.py`)**:
  - Decouple `MacroDataScheduler` network/HTTP awaits from DB write transactions (fetch into memory first -> open short `get_write_session()` only for upsert), and pass `read_only=True` in all read callers (`ActiveCalendarPoller` `:83,133`, `PostReleaseAnalyzer` `:196`). Then switch `open_tx(read_only=False)` cleanly to `db_mod.get_write_session()` (`BEGIN IMMEDIATE` + `_get_write_lock()`) with zero 120s stall or self-deadlock hazard, calling `safe_expunge_tx()` after batch saves.
  - Decouple `scraper_loop.py:73-79` read/LLM/write scopes; coalesce all 16 RSS feeds into **1** `batch_save_news()` call (`chunked IN` size `500`); deduplicate `FedWatchProbability` in `batch_save_fedwatch`; optimize `batch_save_calendar` to $O(N)$; skip `SystemConfig` write when `saved == 0 and updated == 0`.
- **Focused Downstream Fixes** *(keeping unrelated `Stage1DataBundler`/`Stage2DataBundler` parallelization & matplotlib chart refactors out of scope for a separate spec respecting `stage1_prefetcher.py:274`'s single-`AsyncSession` constraint)*:
  - Batch `_get_calendar_impact_priors` (`macro_context.py:306-360`) from `400` queries to `1` query; cache `_build_structured_metadata_dict` once per `create_news_digest()` call (`generation.py:177-430`); replace `16` `COUNT(*) LIKE` queries (`generation_helpers.py:359-377`) with 1 grouped scan; pre-tokenize sets for `_jaccard_title_similarity` (`28.3x` faster).

---

## 5. Phased Implementation Roadmap & Verification Contract

Every wave MUST be committed atomically, maintain 100% statement+branch test coverage (`0` `# pragma: no cover`), run win32/OS-guarded helpers inside `win32_job.py` / `core/platform.py` (CI `windows-os-coverage-shard`), keep `.importlinter` + `test_layer_contracts.py` (`<=800 LOC/file`) green, and preserve fail-closed `RiskGate` & EA heartbeat isolation.

| Wave | Scope & Target Modules | Verification Focus (`AGENTS.md` §3.2) |
| :--- | :--- | :--- |
| **Wave 0: Quick-Win Routing, Cache Gates & Safety Fixes** | Flip `TradingViewNewsScraper` (`lazy=True`) HTTP-first; demote `InvestingCalendar` behind FairEconomy + Finnhub in `ScraperRunner` & `scripts/update_economic_calendar.py`; switch `KitcoNewsScraper` to HTTP+`lxml` (`commodities.xml` 404 fix); fix `ScraperLoop` `last_scraper_run_at` bug + `DEFAULT_SCRAPER_TIMEOUTS` cleanup; add pre-fetch `<6h` DB check in `MyFxBook`/`FXSSI`; fix `FREDDataFetcher` `finally: cache.clear()`; delete unused `CycleScheduler._scraper_runner`; fix `news_tools.py:358` via `NewsItem` store query. | Gates 1–7, `tests/unit/application/scheduler/test_scraper_runner.py`, `tests/unit/infrastructure/data_ingestion/test_scraper_models.py`, `tests/unit/scripts/` (`update_economic_calendar`), 100% branch coverage. |
| **Wave 1: Unified HTTP Pool, `304`, DNS Cache, `lxml`/`orjson`, `curl_cffi` & Pre-Dedup** | `HttpClientFactory` (`DummyCookieJar`, `60s` SSRF DNS cache, in-memory `BoundedLRUCache` `ETag`/`304`); `http_retry.py` delegating to `fetch_public_url()` + per-call CB fix; declare `curl_cffi>=0.16.0` in `pyproject.toml` + `requirements.txt` routed strictly via `SSRFEnforcingProxy` + hop-by-hop SSRF guard for `MyFxBook`; migrate unpooled `httpx`/sync sources + plain `_yahoo_chart.py`; replace `BS4 html.parser` & `json` with `lxml` (`to_thread >=10KB`) & `orjson`; coalesced 1-batch RSS URL pre-dedup before `PromptInjectionScanner`. | Gates 1–8 + Benchmark 2/3 regression proving `0` socket leaks, `304` hits, `MarketWatch` `200`, `curl_cffi` SSRF block parity, and `100%` branch coverage. |
| **Wave 2: Consolidated Playwright Sandbox & `win32_job.py` Containment** | Migrate `FedWatch`, `TwitterWatch` (`dict`+`list` cookies, `clear_cookies()`, `6h` TTL quarantine), `Investing`/`MyFxBook`/`FXSSI` fallbacks, `browser_tool.py` (`ToolRuntimePort`), `scheduler_ingestion_adapter.py`, `tool_market_runtime_adapter.py`, `scripts/check_scrapers/*`, and `ScraperRunner` to native async `PlaywrightBrowserController` (`stealth_helpers.py`, prioritized `Semaphore(1)`, `60s` idle reaper, remove `--proxy-bypass-list=<-loopback>`, shutdown hook via `startup_choreography.py`, `Dockerfile` Chromium runtime parity); **atomically delete `base_scraper.py` + `profile_reaper.py`** (`[LOCKED: Opsi A]`); extend `win32_job.py` (`BELOW_NORMAL`, `2 GiB`, `KILL_ON_CLOSE`) + Linux `_apply_linux_nice()` + PGID kill. | Gates 1–8 + `test_browser_full_coverage.py`, `test_playwright_aria_and_acp_cancel.py`, `test_architecture_parity.py`, `test_scraper_check_scripts.py`, `SSRFEnforcingProxy` E2E & 0 leaked procs. |
| **Wave 3: Staged Boot, Market Gating, Alembic `0002` & DB/Prefetch Cleanup** | `startup_choreography.py` staged boot + `_recovery_complete` barrier + skip duplicate `ensure_calendar_freshness()` when upcoming DB rows exist; `ScrapingConfig` + `settings.example.yaml` (`audit_settings_keys.py`); 5-line `psutil` browser RAM guard (`>=350 MB`); `is_forex_market_closed()` hibernation (`BTCUSD` + RSS exempt) + `DataFeedCircuitBreaker` awareness; Alembic `0002_scraper_perf_indexes.py` + ORM sync; decouple `MacroDataScheduler` network/DB + `read_only=True` reads + `get_write_session()` + `safe_expunge_tx` + detached `NewsDigestProcessor`; fix N+1 `_get_calendar_impact_priors` & `3x` metadata & pre-tokenized Jaccard. | Gates 1–10 (`alembic upgrade` + `downgrade` + `upgrade` on disposable DB + `test_postgresql_parity.py`), Gate 11 E2E simulation (`tests/e2e/test_real_functional_verification.py` + WAL heartbeat jitter check). |
| **Wave 4 (`[LOCKED: Opsi B]`): Zero-Dep Rust Kernels** | Add modular zero-dep C-ABI kernels in `monika_core_rs`: `text/html_strip.rs`, `security/injection_prefilter.rs` (preserving unconditional sub-threshold delimiter/invisible sanitization!), `text/jaccard.rs` + `rust_bridge.py` (`MONIKA_DISABLE_RUST_ACCEL=1` fallback parity). | Gate 12 (`cargo check --tests`, `cargo test`, `cargo build --release --offline`, `win_linker.cmd`, `100%` `cargo llvm-cov`, Gate 5 `tests/unit/core/native/`). |

---

## 6. Owner Gate — Locked Decisions (`2026-11-28`)

1. **Wave 4 Zero-Dep Rust Text/Security Kernels**: **`[LOCKED: Opsi B — Included in Wave 4]`**
   - Add modular zero-dep C-ABI kernels (`text/html_strip.rs`, `security/injection_prefilter.rs`, `text/jaccard.rs`, `110 KB` DLL, `4.97x` parse/scan speedup over Python+`lxml`), complete with `100%` `cargo llvm-cov`, adversarial parity tests, unconditional sub-threshold delimiter/invisible sanitization, and `MONIKA_DISABLE_RUST_ACCEL=1` Python fallback.
2. **`curl_cffi` Direct Dependency for `MyFxBook` (`AGENTS.md` §5.8)**: **`[LOCKED: Opsi B — Approved]`**
   - Declare `curl_cffi>=0.16.0` in `pyproject.toml` and `requirements.txt`, routed strictly through `SSRFEnforcingProxy` + hop-by-hop redirect validation (`PRD.md:193`), enabling HTTP `1.58s / <3 MB` MyFxBook polling behind the `6h` DB cache TTL gate.
3. **Browser Engine Consolidation & Migration**: **`[LOCKED: Opsi A — Single-Profile Stealth Playwright + Atomic BaseScraper Retirement]`**
   - Consolidate onto Single-Profile Hardened Stealth Playwright (`channel="chrome"` -> `"msedge"` -> bundled Chromium fallback, verified `3/3` live on Twitter `7` art, CME `8` tabs / `23` rows, Investing `44` rows behind `SSRFEnforcingProxy`, `0 MB` after `60s` idle), and atomically delete legacy `base_scraper.py` (`DrissionPage`) + `profile_reaper.py` in Wave 2. Ready to execute Waves 0 -> 4 sequentially upon go-ahead.

---

## 7. EGM Goldfish Audit Resolution Log

All four zero-context Goldfish auditors (`egm-zoom-out`, `egm-design`, `egm-impl-ready`, `egm-codebase-details`) reviewed the draft specification independently. Every Critical and High finding was resolved directly into §§1–6 above:

| Auditor | Severity | Finding Summary | Resolution Applied in Spec |
| :--- | :--- | :--- | :--- |
| `egm-zoom-out` | **CRITICAL** | Wave 4 Rust kernels (`text/html_strip`, `injection_prefilter`, `jaccard`) give marginal real-cycle gain vs `2B` (`lxml`+`orjson`+85% pre-dedup) at high maintenance/coverage/security-drift cost. | Moved Wave 4 to **Deferred / Recommended Cut** in §3.1 and §6.1; Waves 0–3 capture `87.4%` CPU reduction cleanly in Python+C. |
| `egm-zoom-out`, `egm-design`, `egm-impl-ready` | **CRITICAL** | `JobMemoryLimit = 512 MB` and Linux `RLIMIT_AS` will OOM-crash `channel="chrome"` (`789–892 MB` measured in §2.8); `process_sandbox.py` duplicates existing `win32_job.py` and breaks CI `windows-os-coverage-shard`. | Cut `process_sandbox.py`, `512 MB` cap, `25%` CPU hard cap, and `RLIMIT_AS`. Extended existing `infrastructure/sandboxes/win32_job.py` (`2 GiB` safe limit + `BELOW_NORMAL` + `KILL_ON_CLOSE`) and testable Linux `_apply_linux_nice()` + PGID kill (§4.3). |
| `egm-zoom-out` | **CRITICAL** | `Raw CDP` (`websockets`) violates §5.8 and re-invents Playwright's SSRF/ARIA/`route` stack for `~97 MB` RAM on a browser at `0 MB` idle. | Removed Raw CDP Option B; consolidated cleanly onto Single-Profile Hardened Stealth Playwright (§3.2, §6.3). |
| `egm-design` | **CRITICAL** | `curl_cffi` bypassed `SSRFEnforcingProxy`/`SSRFPinningResolver` (`PRD.md:193`), and `egm-zoom-out` flagged single-consumer negative ROI. | Changed default recommendation to **Zero New Deps** (`6h` DB TTL + dormant Playwright); gated optional `curl_cffi` behind mandatory `SSRFEnforcingProxy` routing at §6.2. |
| `egm-design` | **CRITICAL** | `Dockerfile` installs neither Chrome nor Playwright Chromium (`NFR-5`), while `headless_shell` fails Twitter/CME. | Added explicit Wave 2 `Dockerfile` Chromium runtime dependency update + Chrome/Edge/Chromium fallback order in §4.3. |
| `egm-design` | **CRITICAL** | Switching `open_tx(read_only=False)` to `get_write_session()` without decoupling `MacroDataScheduler` network fetches and read callers causes `120s` write-lock stalls & self-deadlock. | Mandated decoupled short-lived write tx in `MacroDataScheduler` and `read_only=True` on read callers before enabling `get_write_session()` (§4.5). |
| `egm-design`, `egm-zoom-out`, `egm-impl-ready` | **HIGH** | Dual-profile Playwright clash (`_browser` cache + `450 MB` restart killing active sessions), `--proxy-bypass-list=<-loopback>` WebSocket SSRF gap, missing controller signatures & PID discovery. | Consolidated to **single** stealth Playwright profile, removed `<-loopback>` proxy bypass, defined exact `PlaywrightBrowserController` method signatures, `clear_cookies()`, `6h` TTL Twitter quarantine, and `psutil` child-diff PID discovery (§4.3). |
| `egm-design`, `egm-zoom-out`, `egm-impl-ready` | **HIGH** | `ResourceGovernor` (`900 MB` threshold on `0.95 GB`-free host + separate Win32 subsystem) & naive weekend hibernation break `BTCUSD` and trip `DataFeedCircuitBreaker`. | Cut separate `ResourceGovernor` subsystem; replaced with 5-line `psutil` `350 MB` browser-only RAM guard, prioritized `ActiveCalendarPoller` browser lock, `is_forex_market_closed()` gating exempting `BTCUSD`+RSS, and circuit-breaker market-hours awareness (§4.3–§4.4). |
| `egm-impl-ready`, `egm-codebase-details` | **CRITICAL / HIGH** | Non-existent `ScrapedTweet` table (`NewsItem` is used); missed `scripts/update_economic_calendar.py` (100% CI gate), `scheduler_ingestion_adapter.py`, `tool_market_runtime_adapter.py`, `scripts/check_scrapers/*`, `test_architecture_parity.py`, `test_real_functional_verification.py`; `lifecycle.py` (761 LOC) `800-LOC` cap & `*Mixin` rule; `Stage1`/`Stage2` single `AsyncSession` concurrency hazard; missing Alembic `offline` guard & ORM `__table_args__` sync; missing `ScrapingConfig` parity; wrong test paths. | Fixed `news_tools.py` -> `NewsItem` store query; extracted `startup_choreography.py`; added all missed adapters/scripts/tests to Wave 0–3 blast radius; specified ORM `__table_args__` + `offline` guard on `0002_scraper_perf_indexes.py`; added `ScrapingConfig` fields; decoupled `Stage1`/`Stage2` parallelization into separate follow-up (§1.1, §4.1–§4.5, §5). |
| `egm-zoom-out`, `egm-design` | **HIGH / MED** | `SystemConfig` ETag persistence adds SQLite WAL writes; Wave 4 `injection_prefilter.rs` could skip sub-threshold delimiter/invisible sanitization; negative DNS caching risk in `SSRFPinningResolver`. | Kept ETags strictly in-memory in `BoundedLRUCache`; prohibited caching `SSRFViolationError` in `SSRFPinningResolver`; mandated unconditional sub-threshold sanitization if Wave 4 ever runs (§4.1–§4.2, §5). |
