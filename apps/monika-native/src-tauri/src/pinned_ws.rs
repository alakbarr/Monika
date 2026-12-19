//! Fail-closed `rustls` WebSocket bridge for Android & Desktop Remote shells.
//!
//! Solves WebView blocks on self-signed LAN `wss://` (`ERR_CERT_AUTHORITY_INVALID`) and
//! Tailscale WireGuard `ws://100.64.0.0/10` (`ERR_CLEARTEXT_NOT_PERMITTED`) using the exact
//! `TransportPolicy` + ECDSA SHA-256 certificate pinning rules of `pinned_transport.rs`.

use crate::pinned_transport::{build_rustls_client_config, classify_endpoint, TransportError};
use futures_util::{SinkExt, StreamExt};
use serde::Serialize;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Runtime};
use tokio::sync::{mpsc, RwLock};
use tokio_tungstenite::{connect_async_tls_with_config, tungstenite::Message, Connector};
use url::Url;

pub const PINNED_WS_EVENT_NAME: &str = "monika://ws-event";
const MAX_ACTIVE_WS_CONNECTIONS: usize = 16;
const WS_CONNECT_TIMEOUT_SECS: u64 = 12;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PinnedWsEvent {
    pub id: u64,
    pub kind: String,
    pub data: Option<String>,
    pub code: Option<u16>,
    pub reason: Option<String>,
}

/// Map `ws://` / `wss://` to HTTP/HTTPS policy rules (`PinnedSelfSigned`, `WebPkiStrict`, `AllowedPlaintextTunnel`).
pub fn classify_ws_url(raw_url: &str) -> Result<(Url, crate::pinned_transport::TransportPolicy), TransportError> {
    let parsed = Url::parse(raw_url.trim())
        .map_err(|err| TransportError::InvalidUrl(err.to_string()))?;
    let http_equiv = match parsed.scheme() {
        "wss" => {
            let mut cloned = parsed.clone();
            let _ = cloned.set_scheme("https");
            cloned
        }
        "ws" => {
            let mut cloned = parsed.clone();
            let _ = cloned.set_scheme("http");
            cloned
        }
        other => {
            return Err(TransportError::UnsafeEndpoint(format!(
                "Unsupported WebSocket scheme: {other}"
            )));
        }
    };
    let policy = classify_endpoint(&http_equiv)?;
    Ok((parsed, policy))
}

pub struct PinnedWsManager {
    next_id: AtomicU64,
    sessions: Arc<RwLock<HashMap<u64, mpsc::UnboundedSender<WsCommand>>>>,
    conn_permits: Arc<tokio::sync::Semaphore>,
}

impl Default for PinnedWsManager {
    fn default() -> Self {
        Self {
            next_id: AtomicU64::new(0),
            sessions: Arc::new(RwLock::new(HashMap::new())),
            conn_permits: Arc::new(tokio::sync::Semaphore::new(MAX_ACTIVE_WS_CONNECTIONS)),
        }
    }
}

enum WsCommand {
    SendText(String),
    Close,
}

impl PinnedWsManager {
    pub fn new() -> Self {
        Self::default()
    }

    pub async fn connect<R: Runtime>(
        &self,
        app: AppHandle<R>,
        url: String,
        cert_pin_sha256: Option<String>,
    ) -> Result<u64, String> {
        let (parsed_url, policy) = classify_ws_url(&url).map_err(|e| e.to_string())?;
        let tls_cfg_opt = build_rustls_client_config(
            policy,
            cert_pin_sha256.as_deref(),
            vec![b"http/1.1".to_vec()],
        )
        .map_err(|e| e.to_string())?;

        // RC-23: Acquire RAII semaphore permit BEFORE awaiting network connect (zero TOCTOU/leak).
        let permit = Arc::clone(&self.conn_permits)
            .try_acquire_owned()
            .map_err(|_| "Maximum active pinned WebSocket connections reached".to_string())?;

        let connector = match tls_cfg_opt {
            Some(cfg) => Connector::Rustls(Arc::new(cfg)),
            None => Connector::Plain,
        };

        let connect_fut = connect_async_tls_with_config(
            parsed_url.as_str(),
            None,
            false,
            Some(connector),
        );
        let (ws_stream, _resp) = tokio::time::timeout(
            Duration::from_secs(WS_CONNECT_TIMEOUT_SECS),
            connect_fut,
        )
        .await
        .map_err(|_| "WebSocket connect timed out".to_string())?
        .map_err(|err| format!("WebSocket connect failed: {err}"))?;

        let id = self.next_id.fetch_add(1, Ordering::Relaxed) + 1;
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel::<WsCommand>();
        self.sessions.write().await.insert(id, cmd_tx);

        let sessions_ref = Arc::clone(&self.sessions);
        let _ = app.emit(
            PINNED_WS_EVENT_NAME,
            PinnedWsEvent {
                id,
                kind: "open".to_string(),
                data: None,
                code: None,
                reason: None,
            },
        );

        tauri::async_runtime::spawn(async move {
            let _ws_permit = permit;
            let (mut write, mut read) = ws_stream.split();
            let mut close_code: Option<u16> = None;
            let mut close_reason: Option<String> = None;

            loop {
                tokio::select! {
                    maybe_cmd = cmd_rx.recv() => {
                        match maybe_cmd {
                            Some(WsCommand::SendText(txt)) => {
                                if write.send(Message::Text(txt.into())).await.is_err() {
                                    break;
                                }
                            }
                            Some(WsCommand::Close) | None => {
                                let _ = write.close().await;
                                close_code = Some(1000);
                                break;
                            }
                        }
                    }
                    maybe_msg = read.next() => {
                        match maybe_msg {
                            Some(Ok(Message::Text(txt))) => {
                                let _ = app.emit(
                                    PINNED_WS_EVENT_NAME,
                                    PinnedWsEvent {
                                        id,
                                        kind: "message".to_string(),
                                        data: Some(txt.to_string()),
                                        code: None,
                                        reason: None,
                                    },
                                );
                            }
                            Some(Ok(Message::Binary(bin))) => {
                                if let Ok(txt) = String::from_utf8(bin.to_vec()) {
                                    let _ = app.emit(
                                        PINNED_WS_EVENT_NAME,
                                        PinnedWsEvent {
                                            id,
                                            kind: "message".to_string(),
                                            data: Some(txt),
                                            code: None,
                                            reason: None,
                                        },
                                    );
                                }
                            }
                            Some(Ok(Message::Close(frame))) => {
                                if let Some(cf) = frame {
                                    close_code = Some(cf.code.into());
                                    close_reason = Some(cf.reason.to_string());
                                } else {
                                    close_code = Some(1000);
                                }
                                break;
                            }
                            Some(Ok(Message::Ping(payload))) => {
                                let _ = write.send(Message::Pong(payload)).await;
                            }
                            Some(Ok(_)) => {}
                            Some(Err(err)) => {
                                let _ = app.emit(
                                    PINNED_WS_EVENT_NAME,
                                    PinnedWsEvent {
                                        id,
                                        kind: "error".to_string(),
                                        data: None,
                                        code: None,
                                        reason: Some(err.to_string()),
                                    },
                                );
                                close_code = Some(1006);
                                break;
                            }
                            None => {
                                close_code = close_code.or(Some(1000));
                                break;
                            }
                        }
                    }
                }
            }

            sessions_ref.write().await.remove(&id);
            let _ = app.emit(
                PINNED_WS_EVENT_NAME,
                PinnedWsEvent {
                    id,
                    kind: "close".to_string(),
                    data: None,
                    code: close_code,
                    reason: close_reason,
                },
            );
        });

        Ok(id)
    }

    pub async fn send_text(&self, id: u64, data: String) -> Result<(), String> {
        let tx = {
            let guard = self.sessions.read().await;
            guard.get(&id).cloned()
        };
        let Some(sender) = tx else {
            return Err(format!("WebSocket session {id} is not open"));
        };
        sender
            .send(WsCommand::SendText(data))
            .map_err(|_| format!("WebSocket session {id} channel closed"))
    }

    pub async fn close(&self, id: u64) -> Result<(), String> {
        let tx = self.sessions.write().await.remove(&id);
        if let Some(sender) = tx {
            let _ = sender.send(WsCommand::Close);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pinned_transport::{
        compute_der_cert_pin_b64url, ensure_crypto_provider_installed, ring_crypto_provider,
        TransportPolicy, PIN_B64URL_LEN,
    };
    use rcgen::generate_simple_self_signed;
    use rustls_pki_types::PrivateKeyDer;
    use tokio::net::TcpListener;
    use tokio_rustls::TlsAcceptor;
    use tokio_tungstenite::accept_async;

    #[test]
    fn classify_ws_url_enforces_same_policy_as_http() {
        assert_eq!(
            classify_ws_url("wss://192.168.1.50:8443/ws/live-feed")
                .unwrap()
                .1,
            TransportPolicy::PinnedSelfSigned
        );
        assert_eq!(
            classify_ws_url("ws://100.88.12.5:8000/ws/live-feed")
                .unwrap()
                .1,
            TransportPolicy::AllowedPlaintextTunnel
        );
        assert_eq!(
            classify_ws_url("wss://vps.tail123.ts.net/ws/live-feed")
                .unwrap()
                .1,
            TransportPolicy::WebPkiStrict
        );
        assert!(matches!(
            classify_ws_url("ws://192.168.1.50:8000/ws/live-feed"),
            Err(TransportError::UnsafeEndpoint(_))
        ));
        assert!(matches!(
            classify_ws_url("http://127.0.0.1:8000/ws/live-feed"),
            Err(TransportError::UnsafeEndpoint(_))
        ));
    }

    #[tokio::test]
    async fn live_pinned_wss_handshake_accepts_matching_pin_and_rejects_mismatch() {
        ensure_crypto_provider_installed();
        let certified = generate_simple_self_signed(vec!["127.0.0.1".to_string()]).unwrap();
        let cert_der = certified.cert.der().clone();
        let valid_pin = compute_der_cert_pin_b64url(cert_der.as_ref());
        let key_der = PrivateKeyDer::try_from(certified.key_pair.serialize_der()).unwrap();

        let server_cfg =
            rustls::ServerConfig::builder_with_provider(Arc::new(ring_crypto_provider()))
                .with_safe_default_protocol_versions()
                .unwrap()
                .with_no_client_auth()
                .with_single_cert(vec![cert_der], key_der)
                .unwrap();
        let acceptor = TlsAcceptor::from(Arc::new(server_cfg));
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();

        let srv = tokio::spawn(async move {
            for _ in 0..2 {
                let Ok((tcp, _)) = listener.accept().await else {
                    break;
                };
                let acc = acceptor.clone();
                tokio::spawn(async move {
                    if let Ok(tls) = acc.accept(tcp).await {
                        if let Ok(mut ws) = accept_async(tls).await {
                            if let Some(Ok(Message::Text(txt))) = ws.next().await {
                                let _ = ws.send(Message::Text(format!("echo:{txt}").into())).await;
                            }
                        }
                    }
                });
            }
        });

        let url = format!("wss://127.0.0.1:{port}/ws/live-feed");
        let (_, policy) = classify_ws_url(&url).unwrap();

        // Wrong pin fails TLS handshake
        let bad_cfg = build_rustls_client_config(
            policy,
            Some(&"A".repeat(PIN_B64URL_LEN)),
            vec![b"http/1.1".to_vec()],
        )
        .unwrap()
        .unwrap();
        let bad_res = connect_async_tls_with_config(
            url.as_str(),
            None,
            false,
            Some(Connector::Rustls(Arc::new(bad_cfg))),
        )
        .await;
        assert!(bad_res.is_err());

        // Matching pin exchanges messages cleanly
        let ok_cfg = build_rustls_client_config(
            policy,
            Some(&valid_pin),
            vec![b"http/1.1".to_vec()],
        )
        .unwrap()
        .unwrap();
        let (mut ws, _) = connect_async_tls_with_config(
            url.as_str(),
            None,
            false,
            Some(Connector::Rustls(Arc::new(ok_cfg))),
        )
        .await
        .expect("pinned WSS handshake should succeed");
        ws.send(Message::Text("ping".into())).await.unwrap();
        let reply = ws.next().await.unwrap().unwrap();
        assert_eq!(reply.into_text().unwrap(), "echo:ping");

        let _ = srv.await;
    }
}
