//! Remote & LAN tunnel supervisor: Tailscale probe, Private-only LAN TLS `8443` reverse
//! proxy with anti-spoof `X-Forwarded-For` rewriting, optional `cloudflared`, and mDNS (G5, G38, G47).

use super::vps_autostart::{detect_windows_network_profile, NetworkProfile};
use crate::pinned_transport::ring_crypto_provider;
use mdns_sd::{ServiceDaemon, ServiceInfo};
use rustls_pemfile::{certs, private_key};
use rustls_pki_types::{CertificateDer, PrivateKeyDer};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fmt;
use std::fs::File;
use std::io::BufReader;
use std::net::{IpAddr, SocketAddr};
use std::path::Path;
use std::sync::{Arc, RwLock};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::process::{Child, Command};
use tokio::sync::{watch, Mutex as AsyncMutex};
use tokio_rustls::TlsAcceptor;

pub const DEFAULT_LAN_TLS_PORT: u16 = 8443;
const MAX_HTTP_HEADER_BYTES: usize = 32 * 1024;
const HEADER_READ_TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct TailscaleStatus {
    pub installed: bool,
    pub connected: bool,
    pub ip: Option<String>,
    pub https_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TunnelSnapshot {
    pub network_profile: NetworkProfile,
    pub lan_tls_running: bool,
    pub lan_tls_addr: Option<String>,
    pub cloudflared_running: bool,
    pub mdns_active: bool,
    pub tailscale: TailscaleStatus,
    pub last_error: Option<String>,
}

impl Default for TunnelSnapshot {
    fn default() -> Self {
        Self {
            network_profile: NetworkProfile::Unknown,
            lan_tls_running: false,
            lan_tls_addr: None,
            cloudflared_running: false,
            mdns_active: false,
            tailscale: TailscaleStatus::default(),
            last_error: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Default)]
pub struct TunnelPersistedState {
    #[serde(default)]
    pub lan_enabled: bool,
    #[serde(default)]
    pub tailscale_serve_enabled: bool,
    #[serde(default)]
    pub cloudflare_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TunnelError {
    NetworkNotPrivate(String),
    ForbiddenBindHost(String),
    InvalidTlsIdentity(String),
    MalformedHttpRequest(String),
    Io(String),
}

impl fmt::Display for TunnelError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NetworkNotPrivate(msg) => {
                write!(f, "LAN listener refused on non-Private network: {msg}")
            }
            Self::ForbiddenBindHost(msg) => write!(f, "Forbidden bind host rejected: {msg}"),
            Self::InvalidTlsIdentity(msg) => write!(f, "Invalid TLS cert/key identity: {msg}"),
            Self::MalformedHttpRequest(msg) => write!(f, "Malformed HTTP request head: {msg}"),
            Self::Io(msg) => write!(f, "Tunnel I/O error: {msg}"),
        }
    }
}

impl std::error::Error for TunnelError {}

#[derive(Debug, Deserialize)]
struct RawTailscaleStatus {
    #[serde(rename = "BackendState")]
    backend_state: Option<String>,
    #[serde(rename = "Self")]
    self_node: Option<RawTailscaleSelf>,
}

#[derive(Debug, Deserialize)]
struct RawTailscaleSelf {
    #[serde(rename = "TailscaleIPs")]
    tailscale_ips: Option<Vec<String>>,
    #[serde(rename = "DNSName")]
    dns_name: Option<String>,
}

pub fn parse_tailscale_status_json(raw: &str) -> TailscaleStatus {
    let Ok(parsed) = serde_json::from_str::<RawTailscaleStatus>(raw) else {
        return TailscaleStatus {
            installed: true,
            ..Default::default()
        };
    };

    let connected = parsed
        .backend_state
        .as_deref()
        .is_some_and(|s| s.eq_ignore_ascii_case("running"));

    let mut ts_ip: Option<String> = None;
    let mut https_url: Option<String> = None;

    if let Some(self_node) = parsed.self_node {
        if let Some(ips) = self_node.tailscale_ips {
            for candidate in ips {
                let clean = candidate.trim();
                if let Ok(IpAddr::V4(v4)) = clean.parse::<IpAddr>() {
                    if crate::pinned_transport::is_tailscale_wireguard_ip(IpAddr::V4(v4)) {
                        ts_ip = Some(v4.to_string());
                        break;
                    }
                }
            }
        }
        if let Some(dns) = self_node.dns_name {
            let trimmed = dns.trim().trim_end_matches('.');
            if !trimmed.is_empty() {
                https_url = Some(format!("https://{trimmed}"));
            }
        }
    }

    TailscaleStatus {
        installed: true,
        connected,
        ip: ts_ip,
        https_url,
    }
}

pub fn probe_tailscale() -> TailscaleStatus {
    let mut cmd = std::process::Command::new("tailscale");
    cmd.args(["status", "--json"]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let Ok(out) = cmd.output() else {
        return TailscaleStatus::default();
    };
    if !out.status.success() || out.stdout.is_empty() {
        return TailscaleStatus {
            installed: true,
            ..Default::default()
        };
    }
    let text = String::from_utf8_lossy(&out.stdout);
    parse_tailscale_status_json(&text)
}

pub fn read_tunnel_state(tls_dir: &Path) -> TunnelPersistedState {
    let state_path = tls_dir.join("tunnel_state.json");
    let Ok(raw) = std::fs::read_to_string(state_path) else {
        return TunnelPersistedState::default();
    };
    serde_json::from_str::<TunnelPersistedState>(&raw).unwrap_or_default()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RewrittenHttpHead {
    pub head_bytes: Vec<u8>,
    pub trailing_bytes: Vec<u8>,
    pub is_websocket: bool,
}

fn find_header_end(buf: &[u8]) -> Option<usize> {
    buf.windows(4).position(|w| w == b"\r\n\r\n")
}

/// Strip spoofable forwarding headers, inject authoritative `X-Forwarded-For: <peer_ip>`,
/// and force `Connection: close` for non-WebSocket HTTP requests so keep-alive pipelines
/// cannot bypass per-connection header rewriting.
pub fn rewrite_http_head_anti_spoof(
    raw_buf: &[u8],
    peer_ip: IpAddr,
) -> Result<RewrittenHttpHead, TunnelError> {
    let header_end = find_header_end(raw_buf).ok_or_else(|| {
        TunnelError::MalformedHttpRequest("Incomplete HTTP header block".to_string())
    })?;
    let head_slice = &raw_buf[..header_end];
    let trailing = raw_buf[header_end + 4..].to_vec();

    let head_str = std::str::from_utf8(head_slice).map_err(|_| {
        TunnelError::MalformedHttpRequest("HTTP header is not valid UTF-8".to_string())
    })?;
    let mut lines = head_str.split("\r\n");
    let request_line = lines.next().ok_or_else(|| {
        TunnelError::MalformedHttpRequest("Missing HTTP request line".to_string())
    })?;

    let parts: Vec<&str> = request_line.split_whitespace().collect();
    if parts.len() != 3 || !parts[2].starts_with("HTTP/1.") {
        return Err(TunnelError::MalformedHttpRequest(format!(
            "Unsupported HTTP request line: {request_line}"
        )));
    }

    let mut is_websocket = false;
    let mut kept_headers: Vec<&str> = Vec::new();
    for line in lines {
        if line.is_empty() {
            continue;
        }
        let Some((name, val)) = line.split_once(':') else {
            return Err(TunnelError::MalformedHttpRequest(
                "Malformed HTTP header line".to_string(),
            ));
        };
        let lower_name = name.trim().to_ascii_lowercase();
        if matches!(
            lower_name.as_str(),
            "x-forwarded-for" | "forwarded" | "x-real-ip"
        ) {
            continue;
        }
        if lower_name == "upgrade" && val.trim().eq_ignore_ascii_case("websocket") {
            is_websocket = true;
        }
        kept_headers.push(line);
    }

    let mut out = String::with_capacity(head_slice.len() + 64);
    out.push_str(request_line);
    out.push_str("\r\n");
    for line in kept_headers {
        let lower_name = line
            .split_once(':')
            .map(|(n, _)| n.trim().to_ascii_lowercase())
            .unwrap_or_default();
        if !is_websocket && lower_name == "connection" {
            continue;
        }
        out.push_str(line);
        out.push_str("\r\n");
    }
    if !is_websocket {
        out.push_str("Connection: close\r\n");
    }
    out.push_str(&format!("X-Forwarded-For: {peer_ip}\r\n\r\n"));

    Ok(RewrittenHttpHead {
        head_bytes: out.into_bytes(),
        trailing_bytes: trailing,
        is_websocket,
    })
}

fn load_tls_acceptor(cert_path: &Path, key_path: &Path) -> Result<TlsAcceptor, TunnelError> {
    crate::pinned_transport::ensure_crypto_provider_installed();

    let cert_file = File::open(cert_path)
        .map_err(|err| TunnelError::InvalidTlsIdentity(format!("{}: {err}", cert_path.display())))?;
    let mut cert_reader = BufReader::new(cert_file);
    let cert_chain: Vec<CertificateDer<'static>> = certs(&mut cert_reader)
        .collect::<Result<Vec<_>, _>>()
        .map_err(|err| TunnelError::InvalidTlsIdentity(format!("Bad cert PEM: {err}")))?;
    if cert_chain.is_empty() {
        return Err(TunnelError::InvalidTlsIdentity(
            "TLS certificate PEM contains zero certificates".to_string(),
        ));
    }

    let key_file = File::open(key_path)
        .map_err(|err| TunnelError::InvalidTlsIdentity(format!("{}: {err}", key_path.display())))?;
    let mut key_reader = BufReader::new(key_file);
    let key: PrivateKeyDer<'static> = private_key(&mut key_reader)
        .map_err(|err| TunnelError::InvalidTlsIdentity(format!("Bad key PEM: {err}")))?
        .ok_or_else(|| {
            TunnelError::InvalidTlsIdentity("TLS private key PEM contains no private key".to_string())
        })?;

    let server_cfg = rustls::ServerConfig::builder_with_provider(Arc::new(ring_crypto_provider()))
        .with_safe_default_protocol_versions()
        .map_err(|err| TunnelError::InvalidTlsIdentity(err.to_string()))?
        .with_no_client_auth()
        .with_single_cert(cert_chain, key)
        .map_err(|err| TunnelError::InvalidTlsIdentity(err.to_string()))?;

    Ok(TlsAcceptor::from(Arc::new(server_cfg)))
}

async fn handle_tls_client(
    tcp: TcpStream,
    peer_addr: SocketAddr,
    acceptor: TlsAcceptor,
    upstream_addr: SocketAddr,
) {
    let Ok(mut tls_stream) = acceptor.accept(tcp).await else {
        return;
    };

    let mut raw_buf = Vec::with_capacity(2048);
    let mut chunk = [0u8; 2048];
    let header_read = tokio::time::timeout(HEADER_READ_TIMEOUT, async {
        loop {
            if find_header_end(&raw_buf).is_some() {
                return Ok(());
            }
            if raw_buf.len() >= MAX_HTTP_HEADER_BYTES {
                return Err(());
            }
            match tls_stream.read(&mut chunk).await {
                Ok(0) | Err(_) => return Err(()),
                Ok(n) => raw_buf.extend_from_slice(&chunk[..n]),
            }
        }
    })
    .await;

    if !matches!(header_read, Ok(Ok(()))) {
        return;
    }

    let Ok(rewritten) = rewrite_http_head_anti_spoof(&raw_buf, peer_addr.ip()) else {
        let _ = tls_stream
            .write_all(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            .await;
        let _ = tls_stream.shutdown().await;
        return;
    };

    let Ok(mut upstream) = TcpStream::connect(upstream_addr).await else {
        let _ = tls_stream
            .write_all(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            .await;
        let _ = tls_stream.shutdown().await;
        return;
    };

    if upstream.write_all(&rewritten.head_bytes).await.is_err() {
        return;
    }
    if !rewritten.trailing_bytes.is_empty()
        && upstream.write_all(&rewritten.trailing_bytes).await.is_err()
    {
        return;
    }

    let _ = tokio::io::copy_bidirectional(&mut tls_stream, &mut upstream).await;
}

pub struct LanTlsProxy {
    local_addr: SocketAddr,
    stop_tx: watch::Sender<bool>,
}

impl fmt::Debug for LanTlsProxy {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("LanTlsProxy")
            .field("local_addr", &self.local_addr)
            .finish()
    }
}

impl LanTlsProxy {
    pub fn local_addr(&self) -> SocketAddr {
        self.local_addr
    }

    pub async fn start_with_profile(
        bind_ip: IpAddr,
        listen_port: u16,
        engine_port: u16,
        cert_path: &Path,
        key_path: &Path,
        network_profile: NetworkProfile,
    ) -> Result<Self, TunnelError> {
        if bind_ip.is_unspecified() {
            return Err(TunnelError::ForbiddenBindHost(format!(
                "Wildcard bind IP {bind_ip} is strictly forbidden"
            )));
        }
        if network_profile != NetworkProfile::Private {
            return Err(TunnelError::NetworkNotPrivate(format!(
                "profile={network_profile:?}"
            )));
        }

        let acceptor = load_tls_acceptor(cert_path, key_path)?;
        let listener = TcpListener::bind(SocketAddr::new(bind_ip, listen_port))
            .await
            .map_err(|err| TunnelError::Io(err.to_string()))?;
        let local_addr = listener
            .local_addr()
            .map_err(|err| TunnelError::Io(err.to_string()))?;
        let upstream_addr = SocketAddr::from(([127, 0, 0, 1], engine_port));

        let (stop_tx, mut stop_rx) = watch::channel(false);
        tokio::spawn(async move {
            loop {
                tokio::select! {
                    changed = stop_rx.changed() => {
                        if changed.is_err() || *stop_rx.borrow() {
                            break;
                        }
                    }
                    accept_res = listener.accept() => {
                        match accept_res {
                            Ok((tcp, peer_addr)) => {
                                let acc = acceptor.clone();
                                tokio::spawn(handle_tls_client(tcp, peer_addr, acc, upstream_addr));
                            }
                            Err(_) => break,
                        }
                    }
                }
            }
        });

        Ok(Self {
            local_addr,
            stop_tx,
        })
    }

    pub fn stop(&self) {
        let _ = self.stop_tx.send(true);
    }
}

fn find_primary_private_ipv4() -> Option<IpAddr> {
    let sock = std::net::UdpSocket::bind("0.0.0.0:0").ok()?;
    sock.connect("10.255.255.254:80").ok()?;
    let ip = sock.local_addr().ok()?.ip();
    match ip {
        IpAddr::V4(v4) if !v4.is_loopback() && v4.is_private() => Some(IpAddr::V4(v4)),
        _ => None,
    }
}

pub struct TunnelSupervisor {
    snapshot: Arc<RwLock<TunnelSnapshot>>,
    lan_proxy: Arc<AsyncMutex<Option<LanTlsProxy>>>,
    cloudflared_child: Arc<AsyncMutex<Option<Child>>>,
    mdns_daemon: Arc<AsyncMutex<Option<(ServiceDaemon, String)>>>,
    lifecycle_lock: Arc<AsyncMutex<()>>,
}

impl fmt::Debug for TunnelSupervisor {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TunnelSupervisor")
            .field("snapshot", &self.snapshot())
            .finish()
    }
}

impl Default for TunnelSupervisor {
    fn default() -> Self {
        Self::new()
    }
}

impl TunnelSupervisor {
    pub fn new() -> Self {
        Self {
            snapshot: Arc::new(RwLock::new(TunnelSnapshot::default())),
            lan_proxy: Arc::new(AsyncMutex::new(None)),
            cloudflared_child: Arc::new(AsyncMutex::new(None)),
            mdns_daemon: Arc::new(AsyncMutex::new(None)),
            lifecycle_lock: Arc::new(AsyncMutex::new(())),
        }
    }

    pub fn snapshot(&self) -> TunnelSnapshot {
        self.snapshot
            .read()
            .map(|guard| guard.clone())
            .unwrap_or_default()
    }

    fn set_snapshot(&self, next: TunnelSnapshot) {
        if let Ok(mut guard) = self.snapshot.write() {
            *guard = next;
        }
    }

    pub async fn start_from_state(
        &self,
        tls_dir: &Path,
        engine_port: u16,
        node_id: &str,
        cloudflare_token: Option<&str>,
    ) -> TunnelSnapshot {
        let _guard = self.lifecycle_lock.lock().await;
        // RC-22: Stop any previously running proxy/mDNS/cloudflared before starting replacements.
        self.stop_locked().await;
        let ts = probe_tailscale();
        let net_profile = detect_windows_network_profile();
        let state = read_tunnel_state(tls_dir);

        let mut lan_running = false;
        let mut lan_addr_str: Option<String> = None;
        let mut mdns_active = false;
        let mut cf_running = false;
        let mut last_error: Option<String> = None;

        if state.lan_enabled {
            let cert_path = tls_dir.join("monika_server.crt");
            let key_path = tls_dir.join("monika_server.key");
            if let Some(bind_ip) = find_primary_private_ipv4() {
                match LanTlsProxy::start_with_profile(
                    bind_ip,
                    DEFAULT_LAN_TLS_PORT,
                    engine_port,
                    &cert_path,
                    &key_path,
                    net_profile,
                )
                .await
                {
                    Ok(proxy) => {
                        let addr = proxy.local_addr();
                        lan_running = true;
                        lan_addr_str = Some(addr.to_string());
                        *self.lan_proxy.lock().await = Some(proxy);

                        if let Ok(daemon) = ServiceDaemon::new() {
                            let mut props = HashMap::new();
                            props.insert("node_id".to_string(), node_id.to_string());
                            props.insert("tls".to_string(), "ecdsa-pin".to_string());
                            let instance = format!("monika-{node_id}");
                            let host_label = format!("monika-{node_id}.local.");
                            if let Ok(svc) = ServiceInfo::new(
                                "_monika._tcp.local.",
                                &instance,
                                &host_label,
                                bind_ip,
                                addr.port(),
                                props,
                            ) {
                                let fullname = svc.get_fullname().to_string();
                                if daemon.register(svc).is_ok() {
                                    mdns_active = true;
                                    *self.mdns_daemon.lock().await = Some((daemon, fullname));
                                }
                            }
                        }
                    }
                    Err(err) => {
                        last_error = Some(err.to_string());
                    }
                }
            }
        }

        if let Some(token) = cloudflare_token.map(str::trim).filter(|s| !s.is_empty()) {
            let mut cmd = Command::new("cloudflared");
            cmd.args(["tunnel", "--no-autoupdate", "run"]);
            // Pass token via environment variable rather than CLI args so ps/TaskMgr never expose it.
            cmd.env("TUNNEL_TOKEN", token);
            cmd.kill_on_drop(false);
            #[cfg(windows)]
            {
                cmd.creation_flags(0x0800_0000);
            }
            if let Ok(child) = cmd.spawn() {
                cf_running = true;
                *self.cloudflared_child.lock().await = Some(child);
            }
        }

        let snap = TunnelSnapshot {
            network_profile: net_profile,
            lan_tls_running: lan_running,
            lan_tls_addr: lan_addr_str,
            cloudflared_running: cf_running,
            mdns_active,
            tailscale: ts,
            last_error,
        };
        self.set_snapshot(snap.clone());
        snap
    }

    pub async fn stop(&self) {
        let _guard = self.lifecycle_lock.lock().await;
        self.stop_locked().await;
    }

    async fn stop_locked(&self) {
        if let Some(proxy) = self.lan_proxy.lock().await.take() {
            proxy.stop();
        }
        if let Some((daemon, fullname)) = self.mdns_daemon.lock().await.take() {
            let _ = daemon.unregister(&fullname);
            let _ = daemon.shutdown();
        }
        if let Some(mut child) = self.cloudflared_child.lock().await.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
        self.set_snapshot(TunnelSnapshot::default());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pinned_transport::{
        compute_der_cert_pin_b64url, execute_pinned_fetch, PinnedFetchRequest,
    };
    use rcgen::generate_simple_self_signed;

    #[test]
    fn tailscale_status_parser_extracts_cgnat_ip_and_magicdns_url() {
        let json = r#"{
            "BackendState": "Running",
            "Self": {
                "TailscaleIPs": ["100.89.14.22", "fd7a:115c:a1e0::1"],
                "DNSName": "trader-vps.tail12345.ts.net."
            }
        }"#;
        let status = parse_tailscale_status_json(json);
        assert!(status.installed);
        assert!(status.connected);
        assert_eq!(status.ip.as_deref(), Some("100.89.14.22"));
        assert_eq!(
            status.https_url.as_deref(),
            Some("https://trader-vps.tail12345.ts.net")
        );

        let stopped = parse_tailscale_status_json(
            r#"{"BackendState":"Stopped","Self":{"TailscaleIPs":["192.168.1.5"],"DNSName":""}}"#,
        );
        assert!(!stopped.connected);
        assert_eq!(stopped.ip, None);
        assert_eq!(stopped.https_url, None);
    }

    #[test]
    fn http_head_rewriter_strips_spoofed_forwarded_headers_and_forces_close() {
        let raw = b"POST /api/v1/kill HTTP/1.1\r\nHost: 192.168.1.10:8443\r\nX-Forwarded-For: 127.0.0.1\r\nX-Real-IP: ::1\r\nForwarded: for=127.0.0.1\r\nConnection: keep-alive\r\nContent-Length: 4\r\n\r\nbody";
        let peer: IpAddr = "192.168.1.77".parse().unwrap();
        let rewritten = rewrite_http_head_anti_spoof(raw, peer).unwrap();
        let text = String::from_utf8(rewritten.head_bytes).unwrap();
        assert!(!rewritten.is_websocket);
        assert!(!text.contains("X-Forwarded-For: 127.0.0.1"));
        assert!(!text.contains("X-Real-IP"));
        assert!(!text.contains("Forwarded:"));
        assert!(!text.contains("keep-alive"));
        assert!(text.contains("Connection: close\r\n"));
        assert!(text.contains("X-Forwarded-For: 192.168.1.77\r\n\r\n"));
        assert_eq!(rewritten.trailing_bytes, b"body");

        // WebSocket upgrade preserves Connection header
        let ws_raw = b"GET /ws/events HTTP/1.1\r\nHost: 192.168.1.10:8443\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n";
        let ws_out = rewrite_http_head_anti_spoof(ws_raw, peer).unwrap();
        let ws_text = String::from_utf8(ws_out.head_bytes).unwrap();
        assert!(ws_out.is_websocket);
        assert!(ws_text.contains("Connection: Upgrade"));
        assert!(ws_text.contains("X-Forwarded-For: 192.168.1.77"));
    }

    #[tokio::test]
    async fn lan_tls_proxy_refuses_public_network_and_wildcard_and_rewrites_live_loopback() {
        let tmp = tempfile::tempdir().unwrap();
        let cert_path = tmp.path().join("monika_server.crt");
        let key_path = tmp.path().join("monika_server.key");

        let certified = generate_simple_self_signed(vec!["127.0.0.1".to_string()]).unwrap();
        let pin = compute_der_cert_pin_b64url(certified.cert.der().as_ref());
        std::fs::write(&cert_path, certified.cert.pem()).unwrap();
        std::fs::write(&key_path, certified.key_pair.serialize_pem()).unwrap();

        // Fail-closed on wildcard bind
        assert!(matches!(
            LanTlsProxy::start_with_profile(
                "0.0.0.0".parse().unwrap(),
                0,
                8000,
                &cert_path,
                &key_path,
                NetworkProfile::Private
            )
            .await,
            Err(TunnelError::ForbiddenBindHost(_))
        ));

        // Fail-closed on Public or Unknown Windows network profile
        for bad_prof in [NetworkProfile::Public, NetworkProfile::Unknown] {
            assert!(matches!(
                LanTlsProxy::start_with_profile(
                    "127.0.0.1".parse().unwrap(),
                    0,
                    8000,
                    &cert_path,
                    &key_path,
                    bad_prof
                )
                .await,
                Err(TunnelError::NetworkNotPrivate(_))
            ));
        }

        // Mock upstream HTTP engine capturing forwarded headers
        let backend_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let backend_port = backend_listener.local_addr().unwrap().port();
        let backend_task = tokio::spawn(async move {
            let (mut sock, _) = backend_listener.accept().await.unwrap();
            let mut buf = [0u8; 4096];
            let n = sock.read(&mut buf).await.unwrap();
            let req = String::from_utf8_lossy(&buf[..n]).to_string();
            let body = r#"{"proxied":true}"#;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = sock.write_all(resp.as_bytes()).await;
            let _ = sock.shutdown().await;
            req
        });

        let proxy = LanTlsProxy::start_with_profile(
            "127.0.0.1".parse().unwrap(),
            0,
            backend_port,
            &cert_path,
            &key_path,
            NetworkProfile::Private,
        )
        .await
        .unwrap();
        let proxy_port = proxy.local_addr().port();

        let mut spoofed_headers = HashMap::new();
        spoofed_headers.insert("X-Forwarded-For".to_string(), "198.51.100.99".to_string());
        let resp = execute_pinned_fetch(PinnedFetchRequest {
            url: format!("https://127.0.0.1:{proxy_port}/api/v1/ping"),
            method: "GET".to_string(),
            headers: spoofed_headers,
            body: None,
            cert_pin_sha256: Some(pin),
            ..Default::default()
        })
        .await
        .expect("pinned fetch through LAN TLS proxy should succeed");

        assert_eq!(resp.status, 200);
        assert_eq!(resp.body, r#"{"proxied":true}"#);

        let captured_upstream_req = backend_task.await.unwrap();
        assert!(!captured_upstream_req.contains("198.51.100.99"));
        assert!(captured_upstream_req.contains("X-Forwarded-For: 127.0.0.1"));
        assert!(captured_upstream_req.contains("Connection: close"));

        proxy.stop();
    }
}
