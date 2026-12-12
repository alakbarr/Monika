//! Fail-closed `rustls` transport supporting ECDSA DER SHA-256 certificate pinning,
//! WebPKI HTTPS (`*.ts.net`, Cloudflare), and WireGuard `100.64.0.0/10` tunnels (G21, G38).

use base64::{
    engine::general_purpose::{STANDARD as BASE64_STANDARD, URL_SAFE_NO_PAD},
    Engine as _,
};
use http::{HeaderMap, HeaderName, HeaderValue, Method};
use reqwest::redirect::Policy;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::crypto::{
    verify_tls12_signature, verify_tls13_signature, WebPkiSupportedAlgorithms,
};
use rustls::{CertificateError, DigitallySignedStruct, Error as RustlsError, RootCertStore, SignatureScheme};
use rustls_pki_types::{CertificateDer, ServerName, UnixTime};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fmt;
use std::net::IpAddr;
use std::sync::{Arc, OnceLock};
use std::time::Duration;
use subtle::ConstantTimeEq;
use url::Url;

pub const PIN_B64URL_LEN: usize = 43;
pub const MAX_RESPONSE_BYTES: usize = 16 * 1024 * 1024;
const CONNECT_TIMEOUT_SECS: u64 = 10;
const REQUEST_TIMEOUT_SECS: u64 = 30;

static CRYPTO_INIT: OnceLock<()> = OnceLock::new();

/// Return the `*ring*` TLS crypto provider (chosen deliberately over `aws-lc-rs` to
/// avoid CMake/NASM build toolchain requirements on clean Windows & Android NDK hosts).
#[allow(deprecated)]
pub fn ring_crypto_provider() -> CryptoProvider {
    rustls::crypto::ring::default_provider()
}

/// Install `rustls` `ring` crypto provider idempotently before building TLS clients/servers.
pub fn ensure_crypto_provider_installed() {
    CRYPTO_INIT.get_or_init(|| {
        let _ = ring_crypto_provider().install_default();
    });
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TransportError {
    InvalidUrl(String),
    UnsafeEndpoint(String),
    InvalidPinFormat(String),
    MissingPin(String),
    PinMismatch(String),
    InvalidMethod(String),
    InvalidHeader(String),
    TlsConfig(String),
    HttpClient(String),
    ResponseTooLarge(String),
}

impl fmt::Display for TransportError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidUrl(msg) => write!(f, "Invalid URL: {msg}"),
            Self::UnsafeEndpoint(msg) => write!(f, "Unsafe endpoint rejected (fail-closed): {msg}"),
            Self::InvalidPinFormat(msg) => write!(f, "Invalid SHA-256 cert pin format: {msg}"),
            Self::MissingPin(msg) => write!(f, "Missing required SHA-256 cert pin: {msg}"),
            Self::PinMismatch(msg) => write!(f, "TLS certificate SHA-256 pin mismatch: {msg}"),
            Self::InvalidMethod(msg) => write!(f, "Unsupported HTTP method: {msg}"),
            Self::InvalidHeader(msg) => write!(f, "Invalid HTTP header: {msg}"),
            Self::TlsConfig(msg) => write!(f, "TLS configuration failure: {msg}"),
            Self::HttpClient(msg) => write!(f, "HTTP transport failure: {msg}"),
            Self::ResponseTooLarge(msg) => write!(f, "HTTP response exceeded byte limit: {msg}"),
        }
    }
}

impl std::error::Error for TransportError {}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TransportPolicy {
    PinnedSelfSigned,
    WebPkiStrict,
    AllowedPlaintextTunnel,
}

#[derive(Debug, Clone, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct PinnedFetchRequest {
    pub url: String,
    #[serde(default = "default_method")]
    pub method: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    #[serde(default)]
    pub body: Option<String>,
    #[serde(default)]
    pub body_base64: Option<String>,
    #[serde(default)]
    pub cert_pin_sha256: Option<String>,
}

fn default_method() -> String {
    "GET".to_string()
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct PinnedFetchResponse {
    pub status: u16,
    pub headers: HashMap<String, String>,
    pub body: String,
}

/// Compute 43-character unpadded Base64URL SHA-256 digest of a DER X.509 certificate,
/// matching Python `remote_tunnel_manager.compute_cert_pin_b64url`.
pub fn compute_der_cert_pin_b64url(cert_der: &[u8]) -> String {
    let digest = Sha256::digest(cert_der);
    URL_SAFE_NO_PAD.encode(digest)
}

pub fn validate_pin_format(pin: &str) -> Result<(), TransportError> {
    let trimmed = pin.trim();
    if trimmed.len() != PIN_B64URL_LEN {
        return Err(TransportError::InvalidPinFormat(format!(
            "Expected {PIN_B64URL_LEN}-char Base64URL SHA-256 pin, got {}",
            trimmed.len()
        )));
    }
    let decoded = URL_SAFE_NO_PAD.decode(trimmed.as_bytes()).map_err(|err| {
        TransportError::InvalidPinFormat(format!("Invalid Base64URL encoding: {err}"))
    })?;
    if decoded.len() != 32 {
        return Err(TransportError::InvalidPinFormat(
            "Decoded SHA-256 digest must be exactly 32 bytes".to_string(),
        ));
    }
    Ok(())
}

pub fn constant_time_pin_eq(expected: &str, actual: &str) -> bool {
    let a = expected.trim().as_bytes();
    let b = actual.trim().as_bytes();
    a.len() == b.len() && bool::from(a.ct_eq(b))
}

/// Return true for Tailscale WireGuard CGNAT (`100.64.0.0/10`) or Tailscale IPv6 (`fd7a:115c:a1e0::/48`).
pub fn is_tailscale_wireguard_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let octets = v4.octets();
            octets[0] == 100 && (octets[1] & 0b1100_0000) == 64
        }
        IpAddr::V6(v6) => {
            let segs = v6.segments();
            segs[0] == 0xfd7a && segs[1] == 0x115c && segs[2] == 0xa1e0
        }
    }
}

fn parse_host_ip(host: &str) -> Option<IpAddr> {
    let stripped = host.trim_start_matches('[').trim_end_matches(']');
    stripped.parse::<IpAddr>().ok()
}

fn is_loopback_host(host: &str) -> bool {
    if host.eq_ignore_ascii_case("localhost") {
        return true;
    }
    parse_host_ip(host).is_some_and(|ip| ip.is_loopback())
}

pub fn classify_endpoint(url: &Url) -> Result<TransportPolicy, TransportError> {
    let scheme = url.scheme();
    if !matches!(scheme, "http" | "https") {
        return Err(TransportError::UnsafeEndpoint(format!(
            "Unsupported URL scheme: {scheme}"
        )));
    }

    let host = url
        .host_str()
        .map(str::trim)
        .filter(|h| !h.is_empty())
        .ok_or_else(|| TransportError::InvalidUrl("URL must specify a host".to_string()))?;

    match scheme {
        "https" => {
            let lower = host.to_ascii_lowercase();
            let is_local_or_ip =
                parse_host_ip(host).is_some() || lower == "localhost" || lower.ends_with(".local");
            if is_local_or_ip {
                Ok(TransportPolicy::PinnedSelfSigned)
            } else {
                Ok(TransportPolicy::WebPkiStrict)
            }
        }
        "http" => {
            let is_wg_ip = parse_host_ip(host).is_some_and(is_tailscale_wireguard_ip);
            if is_loopback_host(host) || is_wg_ip {
                Ok(TransportPolicy::AllowedPlaintextTunnel)
            } else {
                Err(TransportError::UnsafeEndpoint(format!(
                    "Plaintext HTTP is restricted to loopback or Tailscale WireGuard 100.64.0.0/10 (got {host})"
                )))
            }
        }
        _ => unreachable!(),
    }
}

/// Custom `rustls` verifier enforcing exact leaf DER SHA-256 pin AND cryptographic handshake signatures.
#[derive(Debug)]
pub struct PinnedSha256CertVerifier {
    expected_pin: String,
    algs: WebPkiSupportedAlgorithms,
}

impl PinnedSha256CertVerifier {
    pub fn new(expected_pin: &str) -> Result<Self, TransportError> {
        validate_pin_format(expected_pin)?;
        Ok(Self {
            expected_pin: expected_pin.trim().to_string(),
            algs: ring_crypto_provider().signature_verification_algorithms,
        })
    }
}

impl ServerCertVerifier for PinnedSha256CertVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, RustlsError> {
        let actual_pin = compute_der_cert_pin_b64url(end_entity.as_ref());
        if constant_time_pin_eq(&self.expected_pin, &actual_pin) {
            Ok(ServerCertVerified::assertion())
        } else {
            Err(RustlsError::InvalidCertificate(
                CertificateError::ApplicationVerificationFailure,
            ))
        }
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        verify_tls12_signature(message, cert, dss, &self.algs)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RustlsError> {
        verify_tls13_signature(message, cert, dss, &self.algs)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.algs.supported_schemes()
    }
}

fn validate_and_build_method(raw: &str) -> Result<Method, TransportError> {
    let normalized = raw.trim().to_ascii_uppercase();
    match normalized.as_str() {
        "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD" | "OPTIONS" => {
            Method::from_bytes(normalized.as_bytes())
                .map_err(|err| TransportError::InvalidMethod(err.to_string()))
        }
        other => Err(TransportError::InvalidMethod(other.to_string())),
    }
}

fn validate_and_build_headers(raw: &HashMap<String, String>) -> Result<HeaderMap, TransportError> {
    let mut out = HeaderMap::new();
    for (k, v) in raw {
        let trimmed_k = k.trim();
        if trimmed_k.is_empty() {
            return Err(TransportError::InvalidHeader(
                "Header name cannot be empty".to_string(),
            ));
        }
        let lower_k = trimmed_k.to_ascii_lowercase();
        if matches!(lower_k.as_str(), "host" | "content-length" | "connection") {
            return Err(TransportError::InvalidHeader(format!(
                "Header '{trimmed_k}' is managed by transport"
            )));
        }
        if v.contains('\r') || v.contains('\n') {
            return Err(TransportError::InvalidHeader(format!(
                "Header '{trimmed_k}' contains illegal CR/LF characters"
            )));
        }
        let name = HeaderName::from_bytes(trimmed_k.as_bytes())
            .map_err(|err| TransportError::InvalidHeader(err.to_string()))?;
        let val = HeaderValue::from_str(v)
            .map_err(|err| TransportError::InvalidHeader(err.to_string()))?;
        out.insert(name, val);
    }
    Ok(out)
}

pub fn build_rustls_client_config(
    policy: TransportPolicy,
    cert_pin_sha256: Option<&str>,
    alpn_protocols: Vec<Vec<u8>>,
) -> Result<Option<rustls::ClientConfig>, TransportError> {
    ensure_crypto_provider_installed();
    let provider = Arc::new(ring_crypto_provider());
    match policy {
        TransportPolicy::PinnedSelfSigned => {
            let pin = cert_pin_sha256
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| {
                    TransportError::MissingPin(
                        "Direct IP or .local HTTPS/WSS endpoints require a 43-char certPinSha256"
                            .to_string(),
                    )
                })?;
            let verifier = Arc::new(PinnedSha256CertVerifier::new(pin)?);
            let mut tls_cfg = rustls::ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|err| TransportError::TlsConfig(err.to_string()))?
                .dangerous()
                .with_custom_certificate_verifier(verifier)
                .with_no_client_auth();
            tls_cfg.alpn_protocols = alpn_protocols;
            Ok(Some(tls_cfg))
        }
        TransportPolicy::WebPkiStrict => {
            let mut root_store = RootCertStore::empty();
            root_store.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
            let mut tls_cfg = rustls::ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|err| TransportError::TlsConfig(err.to_string()))?
                .with_root_certificates(root_store)
                .with_no_client_auth();
            tls_cfg.alpn_protocols = alpn_protocols;
            Ok(Some(tls_cfg))
        }
        TransportPolicy::AllowedPlaintextTunnel => Ok(None),
    }
}

fn build_client(
    policy: TransportPolicy,
    cert_pin_sha256: Option<&str>,
) -> Result<reqwest::Client, TransportError> {
    let builder = reqwest::Client::builder()
        .redirect(Policy::none())
        .connect_timeout(Duration::from_secs(CONNECT_TIMEOUT_SECS))
        .timeout(Duration::from_secs(REQUEST_TIMEOUT_SECS));

    let alpn = match policy {
        TransportPolicy::PinnedSelfSigned => vec![b"http/1.1".to_vec()],
        TransportPolicy::WebPkiStrict => vec![b"h2".to_vec(), b"http/1.1".to_vec()],
        TransportPolicy::AllowedPlaintextTunnel => Vec::new(),
    };

    match build_rustls_client_config(policy, cert_pin_sha256, alpn)? {
        Some(tls_cfg) => builder
            .use_preconfigured_tls(tls_cfg)
            .build()
            .map_err(|err| TransportError::HttpClient(err.to_string())),
        None => builder
            .build()
            .map_err(|err| TransportError::HttpClient(err.to_string())),
    }
}

pub async fn execute_pinned_fetch(
    req: PinnedFetchRequest,
) -> Result<PinnedFetchResponse, TransportError> {
    let parsed_url = Url::parse(req.url.trim())
        .map_err(|err| TransportError::InvalidUrl(err.to_string()))?;
    let policy = classify_endpoint(&parsed_url)?;
    let method = validate_and_build_method(&req.method)?;
    let headers = validate_and_build_headers(&req.headers)?;
    let client = build_client(policy, req.cert_pin_sha256.as_deref())?;

    let mut request_builder = client.request(method, parsed_url).headers(headers);
    if let Some(b64) = req.body_base64 {
        let raw_bytes = BASE64_STANDARD
            .decode(b64.as_bytes())
            .map_err(|err| TransportError::HttpClient(format!("Invalid bodyBase64: {err}")))?;
        if raw_bytes.len() > MAX_RESPONSE_BYTES {
            return Err(TransportError::ResponseTooLarge(format!(
                "Request body {} exceeds {MAX_RESPONSE_BYTES} bytes",
                raw_bytes.len()
            )));
        }
        request_builder = request_builder.body(raw_bytes);
    } else if let Some(body) = req.body {
        request_builder = request_builder.body(body);
    }

    let mut resp = request_builder.send().await.map_err(|err| {
        let msg = err.to_string();
        if msg.contains("ApplicationVerificationFailure") || msg.contains("InvalidCertificate") {
            TransportError::PinMismatch(msg)
        } else {
            TransportError::HttpClient(msg)
        }
    })?;

    if let Some(len) = resp.content_length() {
        if len as usize > MAX_RESPONSE_BYTES {
            return Err(TransportError::ResponseTooLarge(format!(
                "Content-Length {len} exceeds {MAX_RESPONSE_BYTES} bytes"
            )));
        }
    }

    let status = resp.status().as_u16();
    let mut resp_headers = HashMap::new();
    for (name, val) in resp.headers() {
        if let Ok(val_str) = val.to_str() {
            resp_headers.insert(name.as_str().to_string(), val_str.to_string());
        }
    }

    let mut collected: Vec<u8> = Vec::new();
    while let Some(chunk) = resp
        .chunk()
        .await
        .map_err(|err| TransportError::HttpClient(err.to_string()))?
    {
        if collected.len().saturating_add(chunk.len()) > MAX_RESPONSE_BYTES {
            return Err(TransportError::ResponseTooLarge(format!(
                "Response body exceeded {MAX_RESPONSE_BYTES} bytes"
            )));
        }
        collected.extend_from_slice(&chunk);
    }

    let body = String::from_utf8_lossy(&collected).into_owned();
    Ok(PinnedFetchResponse {
        status,
        headers: resp_headers,
        body,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use rcgen::generate_simple_self_signed;
    use rustls_pki_types::PrivateKeyDer;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;
    use tokio_rustls::TlsAcceptor;

    fn make_ecdsa_test_identity(sans: Vec<String>) -> (Vec<CertificateDer<'static>>, PrivateKeyDer<'static>, String) {
        let certified = generate_simple_self_signed(sans).expect("rcgen cert");
        let cert_der = certified.cert.der().clone();
        let pin = compute_der_cert_pin_b64url(cert_der.as_ref());
        let key_der = PrivateKeyDer::try_from(certified.key_pair.serialize_der())
            .expect("valid PKCS8 private key");
        (vec![cert_der], key_der, pin)
    }

    #[test]
    fn cert_pin_computation_and_validation_match_contract() {
        let (_, _, pin) = make_ecdsa_test_identity(vec!["127.0.0.1".to_string()]);
        assert_eq!(pin.len(), PIN_B64URL_LEN);
        assert!(validate_pin_format(&pin).is_ok());
        assert!(constant_time_pin_eq(&pin, &pin));

        let mut tampered = pin.clone();
        let last = tampered.pop().unwrap();
        tampered.push(if last == 'A' { 'B' } else { 'A' });
        assert!(!constant_time_pin_eq(&pin, &tampered));

        assert!(matches!(
            validate_pin_format("too-short"),
            Err(TransportError::InvalidPinFormat(_))
        ));
        assert!(matches!(
            validate_pin_format(&"!".repeat(PIN_B64URL_LEN)),
            Err(TransportError::InvalidPinFormat(_))
        ));
    }

    #[test]
    fn wireguard_cgnat_and_endpoint_policies_enforce_fail_closed_rules() {
        assert!(is_tailscale_wireguard_ip("100.64.0.1".parse().unwrap()));
        assert!(is_tailscale_wireguard_ip("100.127.255.254".parse().unwrap()));
        assert!(!is_tailscale_wireguard_ip("100.63.255.255".parse().unwrap()));
        assert!(!is_tailscale_wireguard_ip("100.128.0.1".parse().unwrap()));
        assert!(!is_tailscale_wireguard_ip("192.168.1.50".parse().unwrap()));
        assert!(is_tailscale_wireguard_ip(
            "fd7a:115c:a1e0::1".parse().unwrap()
        ));
        assert!(!is_tailscale_wireguard_ip(
            "fe80::1".parse().unwrap()
        ));

        assert_eq!(
            classify_endpoint(&Url::parse("https://192.168.1.10:8443/api/v1/ping").unwrap())
                .unwrap(),
            TransportPolicy::PinnedSelfSigned
        );
        assert_eq!(
            classify_endpoint(&Url::parse("https://monika.local:8443/api/v1/ping").unwrap())
                .unwrap(),
            TransportPolicy::PinnedSelfSigned
        );
        assert_eq!(
            classify_endpoint(&Url::parse("https://desk.tail1234.ts.net/api/v1/ping").unwrap())
                .unwrap(),
            TransportPolicy::WebPkiStrict
        );
        assert_eq!(
            classify_endpoint(&Url::parse("http://100.88.12.5:8000/api/v1/ping").unwrap())
                .unwrap(),
            TransportPolicy::AllowedPlaintextTunnel
        );
        assert_eq!(
            classify_endpoint(&Url::parse("http://127.0.0.1:8000/api/v1/ping").unwrap())
                .unwrap(),
            TransportPolicy::AllowedPlaintextTunnel
        );

        for forbidden in [
            "http://192.168.1.50:8000/api/v1/ping",
            "http://example.com/api/v1/ping",
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "ftp://100.64.0.1/file",
        ] {
            assert!(matches!(
                classify_endpoint(&Url::parse(forbidden).unwrap()),
                Err(TransportError::UnsafeEndpoint(_))
            ));
        }
    }

    #[tokio::test]
    async fn real_loopback_tls_pin_verification_and_no_redirect_work_end_to_end() {
        ensure_crypto_provider_installed();
        let (certs, key, valid_pin) =
            make_ecdsa_test_identity(vec!["127.0.0.1".to_string(), "localhost".to_string()]);
        let server_cfg =
            rustls::ServerConfig::builder_with_provider(Arc::new(ring_crypto_provider()))
                .with_safe_default_protocol_versions()
                .unwrap()
                .with_no_client_auth()
                .with_single_cert(certs, key)
                .unwrap();
        let acceptor = TlsAcceptor::from(Arc::new(server_cfg));

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server_task = tokio::spawn(async move {
            let ok_idx = Arc::new(std::sync::atomic::AtomicUsize::new(0));
            for _ in 0..3 {
                let Ok((tcp, _)) = listener.accept().await else {
                    break;
                };
                let acceptor_clone = acceptor.clone();
                let ok_idx_clone = ok_idx.clone();
                tokio::spawn(async move {
                    if let Ok(mut tls_stream) = acceptor_clone.accept(tcp).await {
                        let mut buf = [0u8; 2048];
                        let _ = tls_stream.read(&mut buf).await;
                        let req_num = ok_idx_clone.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                        let body = if req_num == 0 {
                            r#"{"status":"ok"}"#
                        } else {
                            "redirecting"
                        };
                        let resp = if req_num == 0 {
                            format!(
                                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                                body.len(),
                                body
                            )
                        } else {
                            format!(
                                "HTTP/1.1 302 Found\r\nLocation: https://evil.example/steal\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                                body.len(),
                                body
                            )
                        };
                        let _ = tls_stream.write_all(resp.as_bytes()).await;
                        let _ = tls_stream.shutdown().await;
                    }
                });
            }
        });

        let url = format!("https://127.0.0.1:{}/api/v1/ping", addr.port());

        // 1. Missing pin -> fail closed before network dial
        let missing_pin = execute_pinned_fetch(PinnedFetchRequest {
            url: url.clone(),
            method: "GET".to_string(),
            headers: HashMap::new(),
            body: None,
            cert_pin_sha256: None,
            ..Default::default()
        })
        .await;
        assert!(matches!(missing_pin, Err(TransportError::MissingPin(_))));

        // 2. Wrong pin -> fail closed during TLS handshake
        let wrong_pin = "A".repeat(PIN_B64URL_LEN);
        let rejected = execute_pinned_fetch(PinnedFetchRequest {
            url: url.clone(),
            method: "GET".to_string(),
            headers: HashMap::new(),
            body: None,
            cert_pin_sha256: Some(wrong_pin),
            ..Default::default()
        })
        .await;
        assert!(rejected.is_err());

        // 3. Matching pin -> 200 OK + exact payload
        let mut req_headers = HashMap::new();
        req_headers.insert("X-Device-Token".to_string(), "mkd_test_123".to_string());
        let ok_resp = execute_pinned_fetch(PinnedFetchRequest {
            url: url.clone(),
            method: "GET".to_string(),
            headers: req_headers,
            body: None,
            cert_pin_sha256: Some(valid_pin.clone()),
            ..Default::default()
        })
        .await
        .expect("matching pin should succeed");
        assert_eq!(ok_resp.status, 200);
        assert_eq!(ok_resp.body, r#"{"status":"ok"}"#);

        // 4. Redirect is NOT followed automatically
        let redir_resp = execute_pinned_fetch(PinnedFetchRequest {
            url,
            method: "GET".to_string(),
            headers: HashMap::new(),
            body: None,
            cert_pin_sha256: Some(valid_pin),
            ..Default::default()
        })
        .await
        .expect("302 should return directly without following");
        assert_eq!(redir_resp.status, 302);
        assert_eq!(
            redir_resp.headers.get("location").map(String::as_str),
            Some("https://evil.example/steal")
        );

        let _ = server_task.await;
    }
}
