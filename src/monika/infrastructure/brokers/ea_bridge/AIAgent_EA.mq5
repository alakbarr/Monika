//+------------------------------------------------------------------+
//|  AIAgent_EA.mq5                                                  |
//|  Dead-Man's Switch + SL/TP Guardian EA for AI Trading Agent      |
//|                                                                  |
//|  Per spec §10:                                                   |
//|  "EA memantau 'heartbeat' dari backend. Kalau heartbeat berhenti |
//|   dalam durasi tertentu, EA otomatis menutup semua posisi atau   |
//|   menghentikan trading baru."                                    |
//|                                                                  |
//|  Roles of this EA (NOT a decision-maker):                        |
//|  1. Dead-man's switch: reads heartbeat file written by Python    |
//|     backend. If heartbeat is stale > HEARTBEAT_TIMEOUT_SECONDS,  |
//|     closes all AI-managed positions.                             |
//|  2. SL/TP Guardian: ensures every AI-managed position (magic     |
//|     number 20250101) always has SL set. If SL is missing (e.g.   |
//|     due to broker rejection), EA re-applies it from position     |
//|     comment data.                                                |
//|  3. Heartbeat writer: writes its own heartbeat file so the       |
//|     Python backend knows the EA is alive.                        |
//+------------------------------------------------------------------+
#property copyright   "AIAgent"
#property version     "1.00"
#property strict

//--- EA Parameters
input int    HEARTBEAT_TIMEOUT_SECONDS = 240;   // 240 seconds dead-man's switch per PRD FR-5.2
input int    CHECK_INTERVAL_SECONDS    = 15;    // How often EA checks heartbeat & SL
input int    MAX_FUTURE_SKEW_SECONDS   = 120;   // Reject heartbeat timestamps absurdly in the future
input string HEARTBEAT_FILE_PYTHON     = "ai_agent_heartbeat.txt";      // Written by Python
input string HEARTBEAT_FILE_EA         = "ea_heartbeat.txt";            // Written by this EA
input int    AI_MAGIC_NUMBER           = 20250101;  // Magic number used by Python's place_order
input bool   ENABLE_DEAD_MANS_SWITCH   = true;
input bool   ENABLE_SL_GUARDIAN        = true;

#define CLAUDE_MAGIC_NUMBER AI_MAGIC_NUMBER

//--- State variables
datetime eaInitTime        = 0;
datetime lastHeartbeatTime = 0;
datetime lastCheckTime     = 0;
bool     emergencyClosed   = false;
ulong    slMissTickets[];
datetime slMissFirstSeenGMT[];
string   EA_COMMAND_FILE   = "monika_ea_cmd.json";
string   EA_ACK_FILE       = "monika_ea_cmd_ack.json";

//+------------------------------------------------------------------+
//| Expert initialization function                                    |
//+------------------------------------------------------------------+
int OnInit()
{
    eaInitTime = TimeGMT();
    Print("[AIAgent EA] Initialized at GMT ", TimeToString(eaInitTime));
    Print("[AIAgent EA] Heartbeat timeout: ", HEARTBEAT_TIMEOUT_SECONDS, "s");
    Print("[AIAgent EA] Magic number: ", AI_MAGIC_NUMBER);
    Print("[AIAgent EA] Dead-man switch: ", ENABLE_DEAD_MANS_SWITCH ? "ON" : "OFF");

    // Write initial EA heartbeat
    WriteEAHeartbeat();

    // Initial chart object snapshot (chart updates handled by OnChartEvent outside safety watchdog)
    ExportActiveChartObjects();

    // Set timer for periodic checks
    EventSetTimer(CHECK_INTERVAL_SECONDS);
    return(INIT_SUCCEEDED);
}

//+------------------------------------------------------------------+
//| Expert deinitialization function                                  |
//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
    EventKillTimer();
    Print("[AIAgent EA] Deinitialized. Reason: ", reason);
}

//+------------------------------------------------------------------+
//| Timer event — primary safety loop (heartbeat & SL guardian only)  |
//+------------------------------------------------------------------+
void OnTimer()
{
    datetime now = TimeGMT();

    // Write EA heartbeat to confirm EA is running
    WriteEAHeartbeat();

    // Check Python backend heartbeat
    if(ENABLE_DEAD_MANS_SWITCH)
    {
        CheckPythonHeartbeat(now);
    }

    // SL Guardian check
    if(ENABLE_SL_GUARDIAN)
    {
        EnforceSLOnAIPositions();
    }

    // Non-blocking remote EA command execution runs strictly AFTER safety checks
    ProcessEACommandsNonBlocking();
}

//+------------------------------------------------------------------+
//| Chart event — reactive chart object export outside watchdog timer |
//+------------------------------------------------------------------+
void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
    if(id == CHARTEVENT_OBJECT_CREATE || id == CHARTEVENT_OBJECT_CHANGE ||
       id == CHARTEVENT_OBJECT_DELETE || id == CHARTEVENT_CHART_CHANGE)
    {
        ExportActiveChartObjects();
    }
}

//+------------------------------------------------------------------+
//| Count remaining open AI positions + pending AI orders             |
//+------------------------------------------------------------------+
int CountRemainingAIPositionsAndOrders()
{
    int count = 0;
    int posTotal = PositionsTotal();
    for(int i = posTotal - 1; i >= 0; i--)
    {
        ulong ticket = PositionGetTicket(i);
        if(PositionSelectByTicket(ticket) && (int)PositionGetInteger(POSITION_MAGIC) == AI_MAGIC_NUMBER)
            count++;
    }
    int ordTotal = OrdersTotal();
    for(int j = ordTotal - 1; j >= 0; j--)
    {
        ulong orderTicket = OrderGetTicket(j);
        if(orderTicket != 0 && (int)OrderGetInteger(ORDER_MAGIC) == AI_MAGIC_NUMBER)
            count++;
    }
    return count;
}

//+------------------------------------------------------------------+
//| Execute emergency close and latch emergencyClosed iff 0 remain   |
//+------------------------------------------------------------------+
void TriggerEmergencyCloseAndLatch(const string reasonTag)
{
    if(emergencyClosed)
        return;

    int remainingFailed = EmergencyCloseAllAIPositions();
    int stillRemaining = CountRemainingAIPositionsAndOrders();
    if(remainingFailed == 0 && stillRemaining == 0)
    {
        emergencyClosed = true;
    }
    else
    {
        Print("[AIAgent EA] ", reasonTag, ": remainingFailed=", remainingFailed,
              " stillRemaining=", stillRemaining, ". Will retry on next timer tick.");
    }
}

//+------------------------------------------------------------------+
//| Check Python backend heartbeat file                               |
//+------------------------------------------------------------------+
void CheckPythonHeartbeat(datetime now)
{
    datetime refTime = (lastHeartbeatTime > 0) ? lastHeartbeatTime : eaInitTime;

    if(!FileIsExist(HEARTBEAT_FILE_PYTHON, FILE_COMMON))
    {
        Print("[AIAgent EA] Heartbeat file not found: ", HEARTBEAT_FILE_PYTHON);
        if(refTime > 0 && (long)(now - refTime) > HEARTBEAT_TIMEOUT_SECONDS)
        {
            Print("[AIAgent EA] HEARTBEAT FILE MISSING BEYOND TIMEOUT (", (long)(now - refTime), "s)! CLOSING ALL AI POSITIONS");
            TriggerEmergencyCloseAndLatch("MissingHeartbeatFile");
        }
        return;
    }

    int handle = FileOpen(HEARTBEAT_FILE_PYTHON, FILE_READ | FILE_TXT | FILE_COMMON | FILE_ANSI | FILE_SHARE_READ | FILE_SHARE_WRITE);
    if(handle == INVALID_HANDLE)
    {
        Print("[AIAgent EA] Cannot open heartbeat file.");
        if(refTime > 0 && (long)(now - refTime) > HEARTBEAT_TIMEOUT_SECONDS)
        {
            Print("[AIAgent EA] HEARTBEAT READ TIMEOUT! CLOSING ALL AI POSITIONS");
            TriggerEmergencyCloseAndLatch("UnreadableHeartbeatFile");
        }
        return;
    }

    string content = FileReadString(handle);
    FileClose(handle);

    // Parse Unix timestamp from file content (Python writes: "1722900000")
    StringTrimRight(content);
    StringTrimLeft(content);
    datetime heartbeatTs = (datetime)StringToInteger(content);

    if(heartbeatTs <= 0)
    {
        Print("[AIAgent EA] Invalid heartbeat timestamp: ", content);
        if(refTime > 0 && (long)(now - refTime) > HEARTBEAT_TIMEOUT_SECONDS)
        {
            Print("[AIAgent EA] HEARTBEAT INVALID CONTENT TIMEOUT! CLOSING ALL AI POSITIONS");
            TriggerEmergencyCloseAndLatch("InvalidHeartbeatTimestamp");
        }
        return;
    }

    long staleSeconds = (long)(now - heartbeatTs);
    if(staleSeconds < -MAX_FUTURE_SKEW_SECONDS)
    {
        Print("[AIAgent EA] CRITICAL clock skew: Python heartbeat ", -staleSeconds,
              "s in the future (> MAX_FUTURE_SKEW_SECONDS). Rejecting timestamp & falling back to refTime.");
        if(refTime > 0 && (long)(now - refTime) > HEARTBEAT_TIMEOUT_SECONDS)
        {
            TriggerEmergencyCloseAndLatch("FutureSkewedHeartbeatTimeout");
        }
        return;
    }
    if(staleSeconds < -30)
    {
        Print("[AIAgent EA] WARNING minor clock skew: Python heartbeat ", -staleSeconds, "s ahead of terminal TimeGMT().");
    }

    if(staleSeconds > HEARTBEAT_TIMEOUT_SECONDS)
    {
        Print("[AIAgent EA] HEARTBEAT TIMEOUT! Last beat: ", TimeToString(heartbeatTs),
              " | Stale for: ", staleSeconds, "s | CLOSING ALL AI POSITIONS");
        TriggerEmergencyCloseAndLatch("HeartbeatTimeout");
    }
    else
    {
        lastHeartbeatTime = heartbeatTs;
        if(emergencyClosed)
        {
            Print("[AIAgent EA] Heartbeat restored. Resetting emergency closed flag.");
            emergencyClosed = false;
        }
    }
}

//+------------------------------------------------------------------+
//| Get symbol filling mode supported by broker                       |
//+------------------------------------------------------------------+
ENUM_ORDER_TYPE_FILLING GetSymbolFilling(const string sym)
{
    long filling = SymbolInfoInteger(sym, SYMBOL_FILLING_MODE);
    if((filling & SYMBOL_FILLING_FOK) != 0)
        return ORDER_FILLING_FOK;
    if((filling & SYMBOL_FILLING_IOC) != 0)
        return ORDER_FILLING_IOC;
    return ORDER_FILLING_RETURN;
}

//+------------------------------------------------------------------+
//| Emergency close all AI-managed positions                          |
//+------------------------------------------------------------------+
int EmergencyCloseAllAIPositions()
{
    int closedCount = 0;
    int failedCount = 0;
    int maxRetries = 3;

    for(int attempt = 1; attempt <= maxRetries; attempt++)
    {
        failedCount = 0;
        bool allMarketClosed = true;
        bool anyMarketClosed = false;
        int total = PositionsTotal();

        for(int i = total - 1; i >= 0; i--)
        {
            ulong ticket = PositionGetTicket(i);
            if(!PositionSelectByTicket(ticket)) continue;

            // Only close positions with our magic number
            if((int)PositionGetInteger(POSITION_MAGIC) != AI_MAGIC_NUMBER) continue;

            string sym = PositionGetString(POSITION_SYMBOL);
            double vol = PositionGetDouble(POSITION_VOLUME);
            ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

            MqlTradeRequest  req  = {};
            MqlTradeResult   res  = {};
            req.action   = TRADE_ACTION_DEAL;
            req.symbol   = sym;
            req.volume   = vol;
            req.type     = (posType == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
            req.position = ticket;

            SymbolSelect(sym, true);
            double bid = SymbolInfoDouble(sym, SYMBOL_BID);
            double ask = SymbolInfoDouble(sym, SYMBOL_ASK);
            if(bid == 0.0 || ask == 0.0)
            {
                MqlTick tick;
                if(SymbolInfoTick(sym, tick))
                {
                    bid = tick.bid;
                    ask = tick.ask;
                }
            }
            // Do not use synthetic iClose bar prices as market quotes

            double targetPrice = (posType == POSITION_TYPE_BUY) ? bid : ask;
            if(targetPrice <= 0.0)
            {
                Print("[AIAgent EA] Market quote unavailable for ", sym, " (market closed?). Skipping close.");
                failedCount++;
                allMarketClosed = false;
                continue;
            }

            req.price        = targetPrice;
            req.deviation    = 50;
            req.type_filling = GetSymbolFilling(sym);
            req.comment      = "DeadManSwitch";
            req.magic        = AI_MAGIC_NUMBER;

            if(OrderSend(req, res) && (res.retcode == TRADE_RETCODE_DONE || res.retcode == 10009))
            {
                Print("[AIAgent EA] Emergency closed ticket=", ticket, " sym=", sym);
                closedCount++;
                allMarketClosed = false;
            }
            else if(res.retcode == 10010)
            {
                Print("[AIAgent EA] Partial emergency close (10010) for ticket=", ticket,
                      " sym=", sym, " remaining vol=", res.volume);
                failedCount++;
                allMarketClosed = false;
            }
            else
            {
                if(res.retcode == 10018)
                {
                    anyMarketClosed = true;
                    if(attempt == 1)
                        Print("[AIAgent EA] Market closed (10018) for ", sym, "; skipping Sleep retry.");
                }
                else
                {
                    allMarketClosed = false;
                    Print("[AIAgent EA] FAILED to close ticket=", ticket,
                          " retcode=", res.retcode, " comment=", res.comment);
                }
                failedCount++;
            }
        }

        if(failedCount == 0 || (anyMarketClosed && allMarketClosed)) break;

        if(attempt < maxRetries)
        {
            Print("[AIAgent EA] Retrying emergency close in 1s. Remaining failed: ", failedCount);
            Sleep(1000);
        }
    }

    // Cancel all pending AI orders to prevent rogue executions while backend is down
    int cancelledOrders = 0;
    int ordersTotal = OrdersTotal();
    for(int i = ordersTotal - 1; i >= 0; i--)
    {
        ulong orderTicket = OrderGetTicket(i);
        if(orderTicket == 0) continue;
        if((int)OrderGetInteger(ORDER_MAGIC) != AI_MAGIC_NUMBER) continue;

        MqlTradeRequest oReq = {};
        MqlTradeResult  oRes = {};
        oReq.action = TRADE_ACTION_REMOVE;
        oReq.order  = orderTicket;
        if(OrderSend(oReq, oRes) && (oRes.retcode == TRADE_RETCODE_DONE || oRes.retcode == 10009))
        {
            Print("[AIAgent EA] Emergency cancelled pending order ticket=", orderTicket);
            cancelledOrders++;
        }
        else
        {
            failedCount++;
            Print("[AIAgent EA] FAILED to cancel pending order ticket=", orderTicket,
                  " retcode=", oRes.retcode, " comment=", oRes.comment);
        }
    }

    Print("[AIAgent EA] Emergency close done: closed=", closedCount,
          " failed=", failedCount, " cancelled_pending=", cancelledOrders);
    return failedCount;
}

//+------------------------------------------------------------------+
//| Track per-ticket missing-SL observation time in GMT (immune to broker DST/offset) |
//+------------------------------------------------------------------+
datetime GetOrTrackSLMissingGMT(const ulong ticket, const datetime nowGMT)
{
    int sz = ArraySize(slMissTickets);
    for(int i = 0; i < sz; i++)
    {
        if(slMissTickets[i] == ticket)
            return slMissFirstSeenGMT[i];
    }
    ArrayResize(slMissTickets, sz + 1);
    ArrayResize(slMissFirstSeenGMT, sz + 1);
    slMissTickets[sz] = ticket;
    slMissFirstSeenGMT[sz] = nowGMT;
    return nowGMT;
}

void ClearSLMissingTrack(const ulong ticket)
{
    int sz = ArraySize(slMissTickets);
    for(int i = sz - 1; i >= 0; i--)
    {
        if(slMissTickets[i] == ticket)
        {
            for(int j = i; j < sz - 1; j++)
            {
                slMissTickets[j] = slMissTickets[j + 1];
                slMissFirstSeenGMT[j] = slMissFirstSeenGMT[j + 1];
            }
            ArrayResize(slMissTickets, sz - 1);
            ArrayResize(slMissFirstSeenGMT, sz - 1);
            return;
        }
    }
}

bool TryReapplySLFromSidecar(const ulong ticket, const string sym)
{
    string sidecar = "sl_guard_" + IntegerToString((long)ticket) + ".txt";
    if(!FileIsExist(sidecar, FILE_COMMON))
        return false;

    int handle = FileOpen(sidecar, FILE_READ | FILE_TXT | FILE_COMMON | FILE_ANSI | FILE_SHARE_READ);
    if(handle == INVALID_HANDLE)
        return false;

    string rawContent = "";
    while(!FileIsEnding(handle))
        rawContent += FileReadString(handle);
    FileClose(handle);
    FileDelete(sidecar, FILE_COMMON);  // Single-attempt guarantee

    double targetSL = StringToDouble(rawContent);
    if(targetSL <= 0.0)
        return false;

    double currentTP = PositionGetDouble(POSITION_TP);
    MqlTradeRequest modReq = {};
    MqlTradeResult  modRes = {};
    modReq.action   = TRADE_ACTION_SLTP;
    modReq.symbol   = sym;
    modReq.position = ticket;
    modReq.sl       = targetSL;
    modReq.tp       = currentTP;
    modReq.magic    = AI_MAGIC_NUMBER;

    if(OrderSend(modReq, modRes) && (modRes.retcode == TRADE_RETCODE_DONE || modRes.retcode == 10009))
    {
        Print("[AIAgent EA] Re-applied emergency SL from sidecar ", sidecar, " for ticket=", ticket, " sl=", targetSL);
        return true;
    }
    return false;
}

//+------------------------------------------------------------------+
//| Ensure every AI position has a valid SL set (GMT-clock anchored)  |
//+------------------------------------------------------------------+
void EnforceSLOnAIPositions()
{
    datetime nowGMT = TimeGMT();
    int total = PositionsTotal();
    for(int i = total - 1; i >= 0; i--)
    {
        ulong ticket = PositionGetTicket(i);
        if(!PositionSelectByTicket(ticket)) continue;
        if((int)PositionGetInteger(POSITION_MAGIC) != AI_MAGIC_NUMBER) continue;

        double sl = PositionGetDouble(POSITION_SL);
        if(sl > 0.0)
        {
            ClearSLMissingTrack(ticket);
            continue;
        }

        // Track first-seen missing-SL timestamp strictly in TimeGMT() to prevent broker timezone drift false-closes
        datetime firstMissingGMT = GetOrTrackSLMissingGMT(ticket, nowGMT);
        if((nowGMT - firstMissingGMT) >= 10)
        {
            string sym = PositionGetString(POSITION_SYMBOL);
            if(TryReapplySLFromSidecar(ticket, sym))
            {
                if(PositionSelectByTicket(ticket) && PositionGetDouble(POSITION_SL) > 0.0)
                {
                    ClearSLMissingTrack(ticket);
                    continue;
                }
            }

            Print("[AIAgent EA] CRITICAL: Position ", ticket, " (", sym,
                  ") has NO stop loss! CLOSING POSITION IMMEDIATELY.");

            double vol = PositionGetDouble(POSITION_VOLUME);
            ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);

            MqlTradeRequest  req  = {};
            MqlTradeResult   res  = {};
            req.action   = TRADE_ACTION_DEAL;
            req.symbol   = sym;
            req.volume   = vol;
            req.type     = (posType == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
            req.position = ticket;

            double bid = SymbolInfoDouble(sym, SYMBOL_BID);
            double ask = SymbolInfoDouble(sym, SYMBOL_ASK);
            if(bid == 0.0 || ask == 0.0)
            {
                SymbolSelect(sym, true);
                MqlTick tick;
                if(SymbolInfoTick(sym, tick))
                {
                    bid = tick.bid;
                    ask = tick.ask;
                }
            }

            double targetPrice = (posType == POSITION_TYPE_BUY) ? bid : ask;
            if(targetPrice <= 0.0)
            {
                Print("[AIAgent EA] Invalid market quote (<= 0) for ", sym, " - retrying next tick.");
                continue;
            }

            req.price        = targetPrice;
            req.deviation    = 30;
            req.type_filling = GetSymbolFilling(sym);
            req.comment      = "GuardianClose";
            req.magic        = AI_MAGIC_NUMBER;

            if(!OrderSend(req, res))
            {
                Print("[AIAgent EA] FAILED to guardian close ticket=", ticket,
                      " retcode=", res.retcode);
            }
            else if(res.retcode == 10010)
            {
                Print("[AIAgent EA] Partial guardian close (10010) for ticket=", ticket,
                      " sym=", sym, " remaining vol=", res.volume, " — retrying remaining next tick.");
            }
            else if(res.retcode != TRADE_RETCODE_DONE && res.retcode != 10009)
            {
                Print("[AIAgent EA] FAILED to emergency close ticket=", ticket,
                      " retcode=", res.retcode);
            }
        }
    }
}

// Backward-compatible function aliases
int EmergencyCloseAllClaudePositions() { return EmergencyCloseAllAIPositions(); }
void EnforceSLOnClaudePositions() { EnforceSLOnAIPositions(); }

//+------------------------------------------------------------------+
//| Escape special JSON characters for MQL5 string serialization      |
//+------------------------------------------------------------------+
string JsonEscape(string s)
{
    StringReplace(s, "\\", "\\\\");
    StringReplace(s, "\"", "\\\"");
    StringReplace(s, "\r", "\\r");
    StringReplace(s, "\n", "\\n");
    StringReplace(s, "\t", "\\t");
    return s;
}

//+------------------------------------------------------------------+
//| Atomic FILE_COMMON text file writer via temp + FileMove rewrite   |
//+------------------------------------------------------------------+
bool AtomicWriteCommonText(const string dstFile, const string payload)
{
    string tmpFile = dstFile + ".tmp";
    if(FileIsExist(tmpFile, FILE_COMMON))
        FileDelete(tmpFile, FILE_COMMON);

    int handle = FileOpen(tmpFile, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI | FILE_SHARE_READ);
    if(handle == INVALID_HANDLE)
        return false;

    FileWriteString(handle, payload);
    FileClose(handle);

    for(int attempt = 0; attempt < 3; attempt++)
    {
        if(FileMove(tmpFile, FILE_COMMON, dstFile, FILE_COMMON | FILE_REWRITE))
            return true;
        Sleep(50);
    }
    if(FileIsExist(tmpFile, FILE_COMMON))
        FileDelete(tmpFile, FILE_COMMON);
    return false;
}

//+------------------------------------------------------------------+
//| Write EA's own heartbeat file                                     |
//+------------------------------------------------------------------+
void WriteEAHeartbeat()
{
    // Check terminal connection status before updating heartbeat
    if(!TerminalInfoInteger(TERMINAL_CONNECTED))
    {
        Print("[AIAgent EA] Terminal disconnected from broker server. Heartbeat suppressed.");
        return;
    }

    string payload = IntegerToString((long)TimeGMT()) + "|magic=" + IntegerToString(AI_MAGIC_NUMBER);
    if(!AtomicWriteCommonText(HEARTBEAT_FILE_EA, payload))
    {
        Print("[AIAgent EA] Cannot write EA heartbeat file.");
    }
}

//+------------------------------------------------------------------+
//| Tick event — not used for trading decisions                       |
//+------------------------------------------------------------------+
void OnTick()
{
    // EA does not make trading decisions on ticks.
    // All decisions come from the Python backend.
}

//+------------------------------------------------------------------+
//| Minimal JSON string/integer extractors for EA command file        |
//+------------------------------------------------------------------+
string ExtractJsonStringValue(const string rawJson, const string key)
{
    string needle = "\"" + key + "\"";
    int kPos = StringFind(rawJson, needle);
    if(kPos < 0) return "";
    int colonPos = StringFind(rawJson, ":", kPos + StringLen(needle));
    if(colonPos < 0) return "";
    int qStart = StringFind(rawJson, "\"", colonPos + 1);
    if(qStart < 0) return "";
    int qEnd = StringFind(rawJson, "\"", qStart + 1);
    if(qEnd <= qStart) return "";
    return StringSubstr(rawJson, qStart + 1, qEnd - qStart - 1);
}

int ExtractJsonIntValue(const string rawJson, const string key, const int fallback)
{
    string needle = "\"" + key + "\"";
    int kPos = StringFind(rawJson, needle);
    if(kPos < 0) return fallback;
    int colonPos = StringFind(rawJson, ":", kPos + StringLen(needle));
    if(colonPos < 0) return fallback;
    string tail = StringSubstr(rawJson, colonPos + 1, 24);
    StringTrimLeft(tail);
    int parsed = (int)StringToInteger(tail);
    return parsed > 0 ? parsed : fallback;
}

//+------------------------------------------------------------------+
//| Non-blocking command processor executed AFTER safety watchdog     |
//+------------------------------------------------------------------+
void ProcessEACommandsNonBlocking()
{
    if(!FileIsExist(EA_COMMAND_FILE, FILE_COMMON))
        return;

    int handle = FileOpen(EA_COMMAND_FILE, FILE_READ | FILE_TXT | FILE_COMMON | FILE_ANSI | FILE_SHARE_READ);
    if(handle == INVALID_HANDLE)
        return;

    string raw = "";
    while(!FileIsEnding(handle))
        raw += FileReadString(handle);
    FileClose(handle);
    FileDelete(EA_COMMAND_FILE, FILE_COMMON);  // Consume atomically so command never replays

    string cmd = ExtractJsonStringValue(raw, "command");
    if(cmd == "CAPTURE_SCREENSHOT")
    {
        string sym = ExtractJsonStringValue(raw, "symbol");
        if(StringLen(sym) == 0) sym = _Symbol;
        int width = ExtractJsonIntValue(raw, "width", 1280);
        int height = ExtractJsonIntValue(raw, "height", 720);
        string outPath = ExtractJsonStringValue(raw, "filepath");
        if(StringLen(outPath) == 0)
            outPath = "ea_screenshot_" + sym + ".png";

        long targetCid = -1;
        long scanCid = ChartFirst();
        while(scanCid >= 0)
        {
            if(ChartSymbol(scanCid) == sym)
            {
                targetCid = scanCid;
                break;
            }
            scanCid = ChartNext(scanCid);
        }
        if(targetCid < 0)
            targetCid = ChartOpen(sym, _Period);

        bool ok = (targetCid >= 0) ? ChartScreenShot(targetCid, outPath, width, height, ALIGN_RIGHT) : false;
        string ackJson = "{\n  \"command\": \"CAPTURE_SCREENSHOT\",\n  \"symbol\": \"" + JsonEscape(sym)
            + "\",\n  \"success\": " + (ok ? "true" : "false")
            + ",\n  \"filepath\": \"" + JsonEscape(outPath)
            + "\",\n  \"timestamp\": " + IntegerToString((long)TimeGMT()) + "\n}";
        AtomicWriteCommonText(EA_ACK_FILE, ackJson);
    }
}

//+------------------------------------------------------------------+
//| Export all open chart graphical objects + indicators (multi-chart)|
//+------------------------------------------------------------------+
void ExportActiveChartObjects()
{
    long cid = ChartFirst();
    if(cid < 0) cid = 0;

    while(cid >= 0)
    {
        string sym = ChartSymbol(cid);
        if(StringLen(sym) == 0) sym = _Symbol;
        ENUM_TIMEFRAMES tf = ChartPeriod(cid);
        int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
        if(digits <= 0) digits = _Digits;
        string fileName = "chart_objects_" + sym + ".json";

        string json = "{\n";
        json += "  \"symbol\": \"" + JsonEscape(sym) + "\",\n";
        json += "  \"timeframe\": \"" + EnumToString(tf) + "\",\n";
        json += "  \"timestamp\": " + IntegerToString((long)TimeGMT()) + ",\n";
        json += "  \"objects\": [\n";

        int total = ObjectsTotal(cid, -1, -1);
        bool first = true;
        for(int i = 0; i < total; i++)
        {
            string name = ObjectName(cid, i, -1, -1);
            ENUM_OBJECT type = (ENUM_OBJECT)ObjectGetInteger(cid, name, OBJPROP_TYPE);

            if(type == OBJ_HLINE || type == OBJ_TREND || type == OBJ_FIBO || type == OBJ_RECTANGLE ||
               type == OBJ_CHANNEL || type == OBJ_VLINE || type == OBJ_TEXT || type == OBJ_LABEL)
            {
                if(!first) json += ",\n";
                first = false;

                double p1 = ObjectGetDouble(cid, name, OBJPROP_PRICE, 0);
                double p2 = ObjectGetDouble(cid, name, OBJPROP_PRICE, 1);
                datetime t1 = (datetime)ObjectGetInteger(cid, name, OBJPROP_TIME, 0);
                datetime t2 = (datetime)ObjectGetInteger(cid, name, OBJPROP_TIME, 1);
                color clr = (color)ObjectGetInteger(cid, name, OBJPROP_COLOR);

                json += "    {\n";
                json += "      \"name\": \"" + JsonEscape(name) + "\",\n";
                json += "      \"type\": \"" + EnumToString(type) + "\",\n";
                json += "      \"price1\": " + DoubleToString(p1, digits) + ",\n";
                json += "      \"price2\": " + DoubleToString(p2, digits) + ",\n";
                json += "      \"time1\": " + IntegerToString((long)t1) + ",\n";
                json += "      \"time2\": " + IntegerToString((long)t2) + ",\n";
                json += "      \"color\": \"" + ColorToString(clr, true) + "\"\n";
                json += "    }";
            }
        }
        json += "\n  ],\n";
        json += "  \"indicators\": [\n";

        bool firstInd = true;
        int winTotal = (int)ChartGetInteger(cid, CHART_WINDOWS_TOTAL);
        if(winTotal < 1) winTotal = 1;
        for(int w = 0; w < winTotal; w++)
        {
            int indCount = ChartIndicatorsTotal(cid, w);
            for(int k = 0; k < indCount; k++)
            {
                string indName = ChartIndicatorName(cid, w, k);
                if(!firstInd) json += ",\n";
                firstInd = false;
                json += "    {\"window\": " + IntegerToString(w) + ", \"name\": \"" + JsonEscape(indName) + "\"}";
            }
        }
        json += "\n  ]\n}";

        AtomicWriteCommonText(fileName, json);
        if(cid == 0 && ChartFirst() < 0) break;
        cid = ChartNext(cid);
    }
}
