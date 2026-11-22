#!/bin/bash
# ==============================================================================
# Monika — MT5 Wine Container Entrypoint
# Initializes virtual X11 display (Xvfb) and launches terminal64.exe under Wine
# along with the authenticated, method-whitelisted MT5 RPC server on port 18812.
# ==============================================================================

set -e

echo "[MT5-Wine] Starting virtual display on :99..."
Xvfb :99 -screen 0 1024x768x16 &
XVFB_PID=$!

sleep 2

echo "[MT5-Wine] Initializing Wine prefix..."
wineboot --init || true

echo "[MT5-Wine] Shared bridge available at /shared/mt5_bridge"

# Fail closed unless MT5_RPC_SECRET (min 16 chars) or mTLS cert/key/CA is configured
MTLS_READY=false
if [ -n "${MT5_RPC_TLS_CA:-}" ] && [ -n "${MT5_RPC_TLS_CERT:-}" ] && [ -n "${MT5_RPC_TLS_KEY:-}" ]; then
    MTLS_READY=true
fi

RPC_SECRET="${MT5_RPC_SECRET:-}"
if [ "${#RPC_SECRET}" -lt 16 ] && [ "${MTLS_READY}" != "true" ]; then
    echo "[MT5-Wine] ERROR: Refusing to launch MT5 RPC server without MT5_RPC_SECRET (>=16 chars) or mutual TLS." >&2
    exit 1
fi

PYTHON_BIN="C:\\Python314\\python.exe"
RPC_BIND_HOST="${MT5_RPC_BIND_HOST:-0.0.0.0}"
RPC_PORT="${MT5_LINUX_PORT:-18812}"
if wine "$PYTHON_BIN" --version &>/dev/null; then
    echo "[MT5-Wine] Starting authenticated MT5 RPC bridge on ${RPC_BIND_HOST}:${RPC_PORT}..."
    wine "$PYTHON_BIN" /wine/mt5_rpc_bridge.py --host "$RPC_BIND_HOST" --port "$RPC_PORT" &
elif wine python --version &>/dev/null; then
    echo "[MT5-Wine] Starting authenticated MT5 RPC bridge on ${RPC_BIND_HOST}:${RPC_PORT}..."
    wine python /wine/mt5_rpc_bridge.py --host "$RPC_BIND_HOST" --port "$RPC_PORT" &
fi

# Determine terminal64.exe path (mounted /opt/mt5 or checksum-verified download)
MT5_EXE=""
if [ -f "/opt/mt5/terminal64.exe" ]; then
    MT5_EXE="/opt/mt5/terminal64.exe"
elif [ -f "${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]; then
    MT5_EXE="${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe"
elif [ "${AUTO_INSTALL_MT5:-false}" = "true" ]; then
    if [ -z "${MT5SETUP_SHA256:-}" ]; then
        echo "[MT5-Wine] ERROR: AUTO_INSTALL_MT5=true requires MT5SETUP_SHA256 for SHA-256 verification (or mount /opt/mt5)." >&2
        exit 1
    fi
    echo "[MT5-Wine] Downloading MetaTrader 5 installer with mandatory SHA-256 verification..."
    if curl -fsSL -o /tmp/mt5setup.exe https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe; then
        echo "${MT5SETUP_SHA256}  /tmp/mt5setup.exe" | sha256sum -c -
        echo "[MT5-Wine] Running verified silent installer via Wine..."
        wine /tmp/mt5setup.exe /auto || true
        sleep 5
        rm -f /tmp/mt5setup.exe
        if [ -f "${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]; then
            MT5_EXE="${WINEPREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe"
            echo "[MT5-Wine] MetaTrader 5 installed successfully at ${MT5_EXE}"
        fi
    else
        echo "[MT5-Wine] Notice: Failed to download mt5setup.exe (network offline or restricted)."
    fi
fi

# If terminal64.exe is resolved, launch it
if [ -n "$MT5_EXE" ] && [ -f "$MT5_EXE" ]; then
    echo "[MT5-Wine] Launching MetaTrader 5 terminal: ${MT5_EXE}..."
    wine "$MT5_EXE" /portable &
    MT5_PID=$!
    wait $MT5_PID
else
    echo "[MT5-Wine] Notice: MetaTrader 5 terminal executable not found. Running headless bridge standby mode."
    tail -f /dev/null
fi
