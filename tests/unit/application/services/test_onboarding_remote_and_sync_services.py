"""Unit tests for OnboardingWizardService, RemoteDeviceService, and NodeCoordinationService."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import yaml

from monika.application.services import (
    node_coordination_service as ncs_mod,
    onboarding_wizard_service as ows_mod,
    remote_device_service as rds_mod,
)
from monika.application.services.node_coordination_service import (
    CONFIG_SYNC_DENYLIST,
    NodeCoordinationService,
)
from monika.application.services.onboarding_wizard_service import OnboardingWizardService
from monika.application.services.remote_device_service import MAX_QR_URI_BYTES, RemoteDeviceService
from monika.core.container import get_container
from monika.core.security.device_tokens import get_pairing_ip_limiter
from monika.domain.ports.device_pairing_port import OnboardingStateDTO, PairedDeviceDTO, PairingChallengeDTO
from monika.domain.ports.node_lease_port import AccountLeaseDTO
from monika.domain.ports.onboarding_infra_port import (
    EaCompileResultDTO,
    EaInstallResultDTO,
    EaSyncResultDTO,
    TerminalCandidateDTO,
    TerminalSyncItemDTO,
    TierUpgradeResultDTO,
    TunnelStatusDTO,
)


class _StubEaPort:
    def discover_terminals(self, **_kw: object) -> tuple[TerminalCandidateDTO, ...]:
        return (
            TerminalCandidateDTO(
                data_dir="C:/MT5/DataA",
                install_dir="C:/Program Files/MT5",
                terminal_exe="C:/Program Files/MT5/terminal64.exe",
                experts_dir="C:/MT5/DataA/MQL5/Experts",
                ea_installed=True,
                ea_sha256_match=True,
            ),
        )

    def install_ea(self, *, terminal_data_dir: str, **_kw: object) -> EaInstallResultDTO:
        return EaInstallResultDTO(
            installed=bool(terminal_data_dir),
            target_path=f"{terminal_data_dir}/MQL5/Experts/AIAgent_EA.ex5",
            sha256="abc123",
            ea_heartbeat_alive=True,
            ea_magic_match=True,
            message="ok",
        )

    def check_ea_heartbeat(self, **_kw: object) -> tuple[bool, bool]:
        return True, True

    def compile_ea_if_needed(self, **_kw: object) -> EaCompileResultDTO:
        return EaCompileResultDTO(
            compiled=True,
            skipped_up_to_date=False,
            source_path="AIAgent_EA.mq5",
            output_binary="AIAgent_EA.ex5",
            binary_sha256="abc123",
            editor_path="MetaEditor64.exe",
            log="0 errors",
            message="Compiled",
        )

    def sync_and_deploy_ea(self, **kw: object) -> EaSyncResultDTO:
        comp = self.compile_ea_if_needed() if kw.get("compile_if_needed", True) else None
        return EaSyncResultDTO(
            compile_result=comp,
            terminals=(
                TerminalSyncItemDTO(
                    data_dir="C:/MT5/DataA",
                    terminal_exe="C:/Program Files/MT5/terminal64.exe",
                    ex5_updated=True,
                    mq5_updated=True,
                    sha256="abc123",
                    restarted=bool(kw.get("auto_restart", True)),
                    restart_skipped_reason="" if kw.get("auto_restart", True) else "auto_restart_disabled",
                    ea_heartbeat_alive=True,
                    ea_magic_match=True,
                    message="EA synced",
                ),
            ),
            any_updated=True,
            any_restarted=bool(kw.get("auto_restart", True)),
            message="EA sync completed cleanly",
        )


class _StubTunnelPort:
    def ensure_lan_tls_identity(self, **_kw: object) -> tuple[Path, Path, str]:
        return Path("cert.crt"), Path("cert.key"), "A" * 43

    def get_cert_pin_sha256(self) -> str:
        return "A" * 43

    def get_status(self, *, port: int = 8000) -> TunnelStatusDTO:
        return TunnelStatusDTO(
            lan_enabled=True,
            lan_url=f"https://192.168.1.10:{port}",
            lan_cert_pin="A" * 43,
            lan_network_profile="private",
            tailscale_installed=True,
            tailscale_connected=True,
            tailscale_ip="100.64.0.10",
            tailscale_https_url="https://box.tail.ts.net",
            cloudflare_enabled=False,
            cloudflare_url=None,
        )

    def configure(self, **_kw: object) -> TunnelStatusDTO:
        return self.get_status(port=8443)


class _StubTierPort:
    async def upgrade_trial_to_full(self, **_kw: object) -> TierUpgradeResultDTO:
        return TierUpgradeResultDTO(
            upgraded=True,
            backup_path="backups/pre.db",
            backup_sha256="deadbeef",
            tables_migrated=91,
            rows_migrated=12,
            sequences_reset=74,
            tsvectors_recomputed=3,
            warnings=(),
        )


class _InMemPairingStore:
    def __init__(self) -> None:
        self.devices: dict[str, PairedDeviceDTO] = {}
        self.challenges: dict[str, tuple[PairingChallengeDTO, str]] = {}
        self.state = OnboardingStateDTO(
            id="singleton",
            installation_tier="trial",
            deployment_mode="local",
            steps_json={},
            tour_completed=False,
            completed_at=None,
            updated_at=datetime.now(timezone.utc),
        )

    async def create_challenge(
        self, *, challenge_id: str, otp_salt: str, otp_hash: str, expires_at: datetime
    ) -> PairingChallengeDTO:
        dto = PairingChallengeDTO(
            id=challenge_id,
            otp_salt=otp_salt,
            otp_hash=otp_hash,
            expires_at=expires_at,
            attempts=0,
            consumed_at=None,
            created_at=datetime.now(timezone.utc),
        )
        self.challenges[challenge_id] = (dto, otp_hash)
        return dto

    async def consume_challenge(self, *, otp_code: str, max_attempts: int = 3) -> tuple[bool, str | None, str]:
        from monika.core.security.device_tokens import verify_otp_hash

        for cid, (dto, h) in list(self.challenges.items()):
            if dto.consumed_at is None and verify_otp_hash(otp_code, dto.otp_salt, h):
                self.challenges[cid] = (
                    PairingChallengeDTO(
                        id=dto.id,
                        otp_salt=dto.otp_salt,
                        otp_hash=dto.otp_hash,
                        expires_at=dto.expires_at,
                        attempts=dto.attempts,
                        consumed_at=datetime.now(timezone.utc),
                        created_at=dto.created_at,
                    ),
                    h,
                )
                return True, cid, ""
        return False, None, "invalid_otp"

    async def create_device(
        self,
        *,
        device_id: str,
        device_name: str,
        platform: str,
        token_salt: str,
        token_hash: str,
        public_key_b64: str | None = None,
        last_ip: str | None = None,
    ) -> PairedDeviceDTO:
        dto = PairedDeviceDTO(
            id=device_id,
            device_name=device_name,
            platform=platform,
            token_salt=token_salt,
            token_hash=token_hash,
            public_key_b64=public_key_b64,
            push_token=None,
            last_seen_at=None,
            last_ip=last_ip,
            revoked_at=None,
            created_at=datetime.now(timezone.utc),
        )
        self.devices[device_id] = dto
        return dto

    async def verify_device_token(self, token: str) -> str | None:
        return None

    async def touch_device_seen(self, *, device_id: str, client_ip: str | None = None) -> None:
        return None

    async def list_devices(self, *, include_revoked: bool = False) -> tuple[PairedDeviceDTO, ...]:
        return tuple(d for d in self.devices.values() if include_revoked or d.revoked_at is None)

    async def revoke_device(self, device_id: str) -> bool:
        dev = self.devices.get(device_id)
        if dev is None or dev.revoked_at is not None:
            return False
        self.devices[device_id] = PairedDeviceDTO(
            id=dev.id,
            device_name=dev.device_name,
            platform=dev.platform,
            token_salt=dev.token_salt,
            token_hash=dev.token_hash,
            public_key_b64=dev.public_key_b64,
            push_token=dev.push_token,
            last_seen_at=dev.last_seen_at,
            last_ip=dev.last_ip,
            revoked_at=datetime.now(timezone.utc),
            created_at=dev.created_at,
        )
        return True

    async def update_push_token(self, *, device_id: str, push_token: str) -> bool:
        dev = self.devices.get(device_id)
        if dev is None or dev.revoked_at is not None:
            return False
        self.devices[device_id] = PairedDeviceDTO(
            id=dev.id,
            device_name=dev.device_name,
            platform=dev.platform,
            token_salt=dev.token_salt,
            token_hash=dev.token_hash,
            public_key_b64=dev.public_key_b64,
            push_token=push_token,
            last_seen_at=dev.last_seen_at,
            last_ip=dev.last_ip,
            revoked_at=None,
            created_at=dev.created_at,
        )
        return True

    async def get_onboarding_state(self) -> OnboardingStateDTO:
        return self.state

    async def upsert_onboarding_state(
        self,
        *,
        installation_tier: str | None = None,
        deployment_mode: str | None = None,
        steps_patch: dict[str, object] | None = None,
        tour_completed: bool | None = None,
        mark_completed: bool = False,
    ) -> OnboardingStateDTO:
        steps = dict(self.state.steps_json)
        if steps_patch:
            steps.update(steps_patch)
        self.state = OnboardingStateDTO(
            id="singleton",
            installation_tier=installation_tier or self.state.installation_tier,
            deployment_mode=deployment_mode or self.state.deployment_mode,
            steps_json=steps,
            tour_completed=self.state.tour_completed if tour_completed is None else tour_completed,
            completed_at=datetime.now(timezone.utc) if mark_completed else self.state.completed_at,
            updated_at=datetime.now(timezone.utc),
        )
        return self.state


class _StubWsSessionPort:
    def __init__(self) -> None:
        self.closed_calls: list[tuple[str, int, str]] = []

    async def close_device_sockets(self, device_id: str, *, code: int = 1008, reason: str = "Device revoked") -> int:
        self.closed_calls.append((device_id, code, reason))
        return 4

    def count_device_sockets(self, _device_id: str) -> int:
        return 2


class _StubLeasePort:
    def __init__(self) -> None:
        self.lease: AccountLeaseDTO | None = None

    async def inspect_lease(self, *, account_key: str | None = None) -> AccountLeaseDTO | None:
        if self.lease is None or (account_key and self.lease.account_key != account_key):
            return None
        return self.lease

    async def acquire_lease(
        self,
        *,
        account_key: str,
        holder_node_id: str,
        holder_node_tag: str,
        holder_label: str,
        holder_mode: str,
        ttl_seconds: int = 90,
    ) -> tuple[bool, AccountLeaseDTO | None]:
        if self.lease and self.lease.holder_node_id != holder_node_id:
            return False, self.lease
        now = datetime.now(timezone.utc)
        self.lease = AccountLeaseDTO(
            account_key=account_key,
            holder_node_id=holder_node_id,
            holder_node_tag=holder_node_tag,
            holder_label=holder_label,
            holder_mode=holder_mode,
            acquired_at=now,
            heartbeat_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        return True, self.lease

    async def renew_lease(self, *, account_key: str, holder_node_id: str, ttl_seconds: int = 90) -> tuple[bool, None]:
        return True, None

    async def release_lease(self, *, account_key: str, holder_node_id: str) -> bool:
        return True


@pytest.mark.asyncio
async def test_onboarding_wizard_service_all_flows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_ows"))
    env_file = tmp_path / "mhome_ows" / ".env"
    cfg_dir = tmp_path / "mhome_ows" / "config"
    cfg_dir.mkdir(parents=True)
    settings_path = cfg_dir / "settings.yaml"
    settings_path.write_text(
        "installation_tier: trial\ntrading:\n  risk:\n    risk_percent_per_trade: 1.0\n", encoding="utf-8"
    )

    container = get_container()
    pairing_store = _InMemPairingStore()
    container.register_instance("broker_ea_installer_port", _StubEaPort())
    container.register_instance("device_pairing_store", pairing_store)
    container.register_instance("tier_migration_port", _StubTierPort())
    monkeypatch.setattr(ows_mod.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(env_file)))
    monkeypatch.setattr(ows_mod, "resolve_config_path", lambda: str(settings_path))

    try:
        # Mock ModelCatalogStore snapshot & discovery port cleanly
        fake_snap = SimpleNamespace(
            document=SimpleNamespace(
                providers={
                    "gemini": SimpleNamespace(
                        enabled=False, api_key_env="GEMINI_API_KEY", fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                    "groq": SimpleNamespace(
                        enabled=False, api_key_env="GROQ_API_KEY", fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                }
            )
        )
        monkeypatch.setattr(
            ows_mod.ModelCatalogStore,
            "get_instance",
            staticmethod(lambda: SimpleNamespace(get_snapshot=lambda: fake_snap)),
        )

        class _StubDiscovery:
            def __init__(self, *, ok: bool = True) -> None:
                self._ok = ok

            async def discover_provider(self, pid: str, **_kw: object) -> object:
                if self._ok:
                    return SimpleNamespace(status="ok", models=("m1",), error=None)
                return SimpleNamespace(status="error", models=(), error="invalid_key")

            async def discover_all(self, **_kw: object) -> dict[str, object]:
                return {}

            async def probe_model(self, model_id: str, **_kw: object) -> object:
                return SimpleNamespace(
                    ok=self._ok, model_id=model_id, latency_ms=12.5, error=None if self._ok else "bad model"
                )

        reconcile_calls: list[dict[str, object]] = []

        async def _fake_reconcile(patches: dict[str, object], **_kw: object) -> dict[str, object]:
            reconcile_calls.append(patches)
            return {}

        monkeypatch.setattr(ows_mod.ModelCatalogService, "update_provider_rate_limits", _fake_reconcile)

        # Fail probe restores original env var
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setenv("GROQ_API_KEY", "gsk_existing_real_key_123456")
        container.register_instance("model_discovery_port", _StubDiscovery(ok=False))
        fail_llm = await OnboardingWizardService.probe_llm(provider="gemini", api_key="bad_k")
        assert fail_llm["ok"] is False
        assert "GEMINI_API_KEY" not in ows_mod.os.environ

        # Validation failures
        assert (await OnboardingWizardService.probe_llm(provider="", api_key="k"))["ok"] is False
        assert (await OnboardingWizardService.probe_llm(provider="unknown_p", api_key="k"))["ok"] is False
        assert (await OnboardingWizardService.probe_llm(provider="gemini", api_key=""))["ok"] is False

        # Successful probe persists key + auto-reconciles disabled providers (G33)
        container.register_instance("model_discovery_port", _StubDiscovery(ok=True))
        ok_llm = await OnboardingWizardService.probe_llm(
            provider="gemini", api_key="AIzaRealKey999", settings_path=str(settings_path)
        )
        assert ok_llm["ok"] is True
        assert set(ok_llm["reconciled_disabled_providers"]) == {"gemini", "groq"}
        assert "AIzaRealKey999" in env_file.read_text(encoding="utf-8")

        ok_model = await OnboardingWizardService.probe_llm(
            provider="gemini", api_key="AIzaRealKey999", model="gemini-2.5-flash", save=False
        )
        assert ok_model["ok"] is True and "gemini-2.5-flash" in ok_model["message"]

        # MT5 terminals & probe_mt5
        terms = await OnboardingWizardService.list_mt5_terminals()
        assert len(terms) == 1 and terms[0]["ea_installed"] is True

        assert (await OnboardingWizardService.probe_mt5(login=0, password="p", server="s"))["ok"] is False
        monkeypatch.setattr(
            ows_mod.OnboardingService, "probe_mt5_connection", staticmethod(lambda *a: {"ok": False, "error": "bad pw"})
        )
        assert (await OnboardingWizardService.probe_mt5(login=123, password="p", server="s"))["ok"] is False

        monkeypatch.setattr(
            ows_mod.OnboardingService,
            "probe_mt5_connection",
            staticmethod(
                lambda *a: {
                    "ok": True,
                    "company": "FBS Demo",
                    "balance": 1000.0,
                    "currency": "USD",
                    "trade_allowed": True,
                }
            ),
        )
        ok_mt5 = await OnboardingWizardService.probe_mt5(
            login=105799, password="pw", server="FBS-Demo", terminal_exe="C:/Program Files/MT5/terminal64.exe"
        )
        assert ok_mt5["ok"] is True and ok_mt5["ea_installed"] is True and ok_mt5["algo_trading_enabled"] is True

        # install_ea & status
        inst = await OnboardingWizardService.install_ea(terminal_data_dir="C:/MT5/DataA")
        assert inst["installed"] is True
        fake_agent = SimpleNamespace(standby_mode=True, promote_from_onboarding=AsyncMock(return_value=(True, [])))
        status = await OnboardingWizardService.get_status(
            settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}},
            agent=fake_agent,
            settings_path=str(settings_path),
        )
        assert (
            status["standby_mode"] is True and status["ea_installed"] is True and status["trader_profile_ready"] is True
        )

        # Telegram probe
        assert (await OnboardingWizardService.probe_telegram(bot_token="bad", admin_chat_id="1"))["ok"] is False

        class _FakeResp:
            def __init__(self, st: int, payload: dict[str, object]) -> None:
                self.status = st
                self._p = payload

            async def json(self, **_kw: object) -> dict[str, object]:
                return self._p

            async def __aenter__(self) -> _FakeResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        class _FakeClient:
            def __init__(self, st: int = 200) -> None:
                self._st = st

            async def __aenter__(self) -> _FakeClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, _url: str) -> _FakeResp:
                return _FakeResp(self._st, {"ok": self._st == 200, "result": {"username": "monika_bot"}})

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _FakeClient(200))
        ok_tg = await OnboardingWizardService.probe_telegram(bot_token="123:ABC", admin_chat_id="999")
        assert ok_tg["ok"] is True and "@monika_bot" in ok_tg["message"]

        # Trader profile validation & write
        with pytest.raises(ValueError, match="risk_preset"):
            await OnboardingWizardService.save_trader_profile(
                risk_preset="yolo", risk_per_trade_pct=1.0, trading_style="swing"
            )
        with pytest.raises(ValueError, match="hard safety bounds"):
            await OnboardingWizardService.save_trader_profile(
                risk_preset="balanced", risk_per_trade_pct=9.0, trading_style="swing"
            )
        with pytest.raises(ValueError, match="trading_style"):
            await OnboardingWizardService.save_trader_profile(
                risk_preset="balanced", risk_per_trade_pct=1.5, trading_style=" "
            )

        tp_res = await OnboardingWizardService.save_trader_profile(
            risk_preset="balanced",
            risk_per_trade_pct=1.25,
            trading_style="Intraday London/NY",
            notes="Prefer XAUUSD",
            settings_path=str(settings_path),
        )
        assert tp_res["status"] == "ok" and "Intraday London/NY" in (cfg_dir / "TRADING_SOUL.md").read_text(
            encoding="utf-8"
        )

        # complete_onboarding + upgrade_trial_to_full
        comp = await OnboardingWizardService.complete_onboarding(
            mark_tour_completed=True, promote_engine=True, agent=fake_agent
        )
        assert comp["promoted"] is True and pairing_store.state.tour_completed is True

        comp_noop = await OnboardingWizardService.complete_onboarding(
            mark_tour_completed=False, promote_engine=False, agent=None
        )
        assert comp_noop["promoted"] is False

        upg = await OnboardingWizardService.upgrade_trial_to_full(
            target_database_url="postgresql+asyncpg://u:p@localhost/db"
        )
        assert upg["upgraded"] is True and upg["tables_migrated"] == 91
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_remote_device_and_node_coordination_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_rds"))
    cfg_dir = tmp_path / "mhome_rds" / "config"
    cfg_dir.mkdir(parents=True)
    settings_path = cfg_dir / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump(
            {
                "installation_tier": "full",
                "paper_trading": {"enabled": True},
                "trading": {
                    "asset_universe": ["XAUUSD", "EURUSD"],
                    "decision_mode": "hybrid",
                    "risk": {"risk_percent_per_trade": 1.0, "max_open_positions": 4},
                },
                "telegram": {"polling_enabled": True},
            }
        ),
        encoding="utf-8",
    )
    (cfg_dir / "TRADING_SOUL.md").write_text("# Old Soul\n", encoding="utf-8")

    container = get_container()
    pairing_store = _InMemPairingStore()
    ws_stub = _StubWsSessionPort()
    lease_stub = _StubLeasePort()
    container.register_instance("device_pairing_store", pairing_store)
    container.register_instance("device_ws_session_port", ws_stub)
    container.register_instance("remote_tunnel_port", _StubTunnelPort())
    container.register_instance("account_lease_store", lease_stub)
    get_pairing_ip_limiter().clear()

    try:
        # Node identity & 185B QR pairing challenge
        nid = RemoteDeviceService.get_node_identity(settings={"installation_tier": "trial"})
        assert nid["node_id"].startswith("nd_") and len(nid["node_tag"]) == 4

        chg = await RemoteDeviceService.create_pair_challenge(port=8443)
        assert len(chg["qr_uri"].encode("utf-8")) <= MAX_QR_URI_BYTES
        assert len(chg["cert_pin_sha256"]) == 43
        assert chg["endpoints"][0] == "https://box.tail.ts.net"

        # Bad OTP x3 triggers IP lockout (3/5m)
        for _ in range(3):
            with pytest.raises(PermissionError, match="OTP verification failed"):
                await RemoteDeviceService.exchange_pair_challenge(
                    otp_code="9999-8888",
                    device_name="Android",
                    platform_name="android",
                    client_ip="100.64.0.77",
                )
        with pytest.raises(PermissionError, match="temporarily locked"):
            await RemoteDeviceService.exchange_pair_challenge(
                otp_code=chg["otp_code"],
                device_name="Android",
                platform_name="android",
                client_ip="100.64.0.77",
            )

        # Valid exchange from unlocked IP issues mkd_* token
        ex = await RemoteDeviceService.exchange_pair_challenge(
            otp_code=chg["otp_code"],
            device_name="Pixel 9",
            platform_name="android",
            client_ip="100.64.0.15",
        )
        assert ex["device_token"].startswith("mkd_")
        devs = await RemoteDeviceService.list_devices()
        assert len(devs) == 1 and devs[0]["active_ws_count"] == 2

        await RemoteDeviceService.register_push_token(device_id=ex["device_id"], push_token="fcm_123")
        rev = await RemoteDeviceService.revoke_device(device_id=ex["device_id"])
        assert rev["details"]["closed_ws_channels"] == 4
        assert ws_stub.closed_calls == [(ex["device_id"], 1008, "Device revoked")]

        tun_st = await RemoteDeviceService.get_tunnel_status(port=8443)
        assert tun_st["lan_enabled"] is True
        tun_cfg = await RemoteDeviceService.configure_tunnel(enable_lan_tls=True, port=8443)
        assert tun_cfg["tailscale_connected"] is True

        # Execution Lease Coordination (Layer 1 & Layer 2)
        monkeypatch.setenv("MT5_ACCOUNT", "105799")
        monkeypatch.setenv("MT5_SERVER", "FBS-Demo")
        assert NodeCoordinationService.resolve_account_key() == "mt5:fbs-demo:105799"
        empty_lease = await NodeCoordinationService.get_execution_lease_status()
        assert empty_lease["holding_live_lease"] is False

        ok_acq, err_acq = await NodeCoordinationService.try_acquire_live_lease(account_key="mt5:fbs-demo:105799")
        assert ok_acq is True and err_acq is None
        held_lease = await NodeCoordinationService.get_execution_lease_status(account_key="mt5:fbs-demo:105799")
        assert held_lease["holding_live_lease"] is True

        # Layer 2 peer lease probe fails closed on HTTP error / foreign holder
        class _PeerResp:
            def __init__(self, st: int, body: dict[str, object]) -> None:
                self.status = st
                self._b = body

            async def json(self, **_kw: object) -> dict[str, object]:
                return self._b

            async def __aenter__(self) -> _PeerResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        class _PeerClient:
            def __init__(self, st: int, body: dict[str, object]) -> None:
                self._st = st
                self._b = body

            async def __aenter__(self) -> _PeerClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, *_a: object, **_kw: object) -> _PeerResp:
                return _PeerResp(self._st, self._b)

        monkeypatch.setattr(
            aiohttp,
            "ClientSession",
            lambda: _PeerClient(200, {"holding_live_lease": True, "holder_node_id": "nd_other_vps"}),
        )
        ok_peer, msg_peer = await NodeCoordinationService.try_acquire_live_lease(
            account_key="mt5:fbs-demo:105799",
            peer_urls=("https://vps.ts.net",),
            peer_token="mkd_peer",
        )
        assert ok_peer is False and "Peer node" in str(msg_peer)

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _PeerClient(500, {}))
        assert (
            await NodeCoordinationService.probe_peer_holds_lease(
                peer_url="https://vps.ts.net", account_key="mt5:fbs-demo:105799"
            )
            is True
        )

        # Config Sync G45: Export excludes Denylist, Apply rejects Denylist & RiskGate violations
        bundle = await NodeCoordinationService.export_sync_bundle(settings_path=str(settings_path))
        assert "installation_tier" not in bundle["settings_patch"]
        assert "paper_trading" not in bundle["settings_patch"]
        assert bundle["settings_patch"]["trading"]["asset_universe"] == ["XAUUSD", "EURUSD"]

        incoming_patch = {
            "installation_tier": "full",
            "paper_trading": {"enabled": False},
            "execution": {"magic_number": 999},
            "telegram": {"polling_enabled": False},
            ".env": {"GEMINI_API_KEY": "steal"},
            "trading": {
                "asset_universe": ["XAUUSD"],
                "risk": {
                    "risk_percent_per_trade": 1.5,
                    "max_daily_drawdown_percent": 99.0,  # exceeds RiskGate bound -> rejected!
                },
            },
        }
        incoming_md = {
            "config/TRADING_SOUL.md": "# Synced Soul\n",
            "config/../.env": "bad",
        }
        dry_sync = await NodeCoordinationService.apply_sync_bundle(
            settings_patch=incoming_patch,
            markdown_files=incoming_md,
            dry_run=True,
            settings_path=str(settings_path),
        )
        assert dry_sync["applied"] is False and dry_sync["dry_run"] is True
        for denied in (
            "installation_tier",
            "paper_trading",
            "execution",
            "telegram",
            ".env",
            "trading.risk.max_daily_drawdown_percent",
            "config/../.env",
        ):
            assert denied in dry_sync["rejected_keys"]
        assert "trading.asset_universe" in dry_sync["changed_keys"]
        assert "trading.risk.risk_percent_per_trade" in dry_sync["changed_keys"]
        assert "config/TRADING_SOUL.md" in dry_sync["changed_keys"]

        real_sync = await NodeCoordinationService.apply_sync_bundle(
            settings_patch=incoming_patch,
            markdown_files=incoming_md,
            dry_run=False,
            settings_path=str(settings_path),
        )
        assert real_sync["applied"] is True and Path(str(real_sync["backup_path"])).is_file()
        reloaded_yaml = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
        assert reloaded_yaml["trading"]["asset_universe"] == ["XAUUSD"]
        assert reloaded_yaml["trading"]["risk"]["risk_percent_per_trade"] == 1.5
        assert "max_daily_drawdown_percent" not in reloaded_yaml["trading"]["risk"]
        assert (cfg_dir / "TRADING_SOUL.md").read_text(encoding="utf-8") == "# Synced Soul\n"
    finally:
        get_pairing_ip_limiter().clear()
        container.reset()


@pytest.mark.asyncio
async def test_services_edge_and_fail_closed_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_edge"))
    env_file = tmp_path / "mhome_edge" / ".env"
    cfg_dir = tmp_path / "mhome_edge" / "config"
    cfg_dir.mkdir(parents=True)
    missing_cfg = cfg_dir / "new_settings.yaml"
    monkeypatch.setattr(ows_mod.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(env_file)))
    monkeypatch.setattr(ows_mod, "resolve_config_path", lambda: str(missing_cfg))

    container = get_container()
    container.register_instance("broker_ea_installer_port", _StubEaPort())
    container.register_instance("tier_migration_port", _StubTierPort())
    container.register_instance("remote_tunnel_port", _StubTunnelPort())

    # Unregistered device_pairing_store / ws_session_port hit fail-closed None helpers
    container.register_instance("device_pairing_store", "invalid_not_port")
    container.register_instance("device_ws_session_port", "invalid_ws")
    assert ows_mod._safe_pairing_store() is None
    assert rds_mod._ws_session_port() is None

    try:
        # OnboardingWizardService: auth_mode=none active provider & _resolve_provider_env_var fallback
        snap_mix = SimpleNamespace(
            document=SimpleNamespace(
                providers={
                    "gemini": SimpleNamespace(
                        enabled=True, api_key_env="GEMINI_API_KEY", fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                    "enabled_nokey": SimpleNamespace(
                        enabled=True, api_key_env="MISSING_KEY_ZZZ", fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                    "enabled_noenv": SimpleNamespace(
                        enabled=True, api_key_env=None, fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                    "ollama": SimpleNamespace(
                        enabled=True, api_key_env=None, fallback_api_key_envs=(), auth_mode="none"
                    ),
                    "custom_no_env": SimpleNamespace(
                        enabled=False, api_key_env=None, fallback_api_key_envs=(), auth_mode="none"
                    ),
                    "custom_env": SimpleNamespace(
                        enabled=False, api_key_env=None, fallback_api_key_envs=(), auth_mode="api_key"
                    ),
                },
                models={},
            ),
            provider_index={},
        )
        monkeypatch.setattr(
            ows_mod.ModelCatalogStore,
            "get_instance",
            staticmethod(lambda: SimpleNamespace(get_snapshot=lambda: snap_mix)),
        )
        monkeypatch.setenv("GEMINI_API_KEY", "AIzaEdgeKey111")
        assert "ollama" in ows_mod._active_enabled_providers()
        assert ows_mod._resolve_provider_env_var("openai") == "OPENAI_API_KEY"
        assert ows_mod._resolve_provider_env_var("custom_no_env") is None

        # get_status without pairing store
        st_no_store = await OnboardingWizardService.get_status(settings={"trading": {}}, agent=None)
        assert st_no_store["paired_devices_count"] == 0

        # probe_llm discovery exception restores prev env; auth_mode=none fails & succeeds without env var; save=False skips .env
        class _ExplodingDiscovery:
            async def discover_provider(self, _pid: str, **_kw: object) -> object:
                raise TimeoutError("probe timeout")

            async def discover_all(self, **_kw: object) -> dict[str, object]:
                return {}

            async def probe_model(self, _model_id: str, **_kw: object) -> object:
                raise TimeoutError("probe timeout")

        container.register_instance("model_discovery_port", _ExplodingDiscovery())
        err_llm = await OnboardingWizardService.probe_llm(provider="gemini", api_key="TempOverrideKey")
        assert err_llm["ok"] is False and ows_mod.os.environ["GEMINI_API_KEY"] == "AIzaEdgeKey111"

        fail_noenv = await OnboardingWizardService.probe_llm(provider="custom_no_env", api_key="")
        assert fail_noenv["ok"] is False

        class _OkNoEnvDiscovery:
            async def discover_provider(self, _pid: str, **_kw: object) -> object:
                return SimpleNamespace(status="ok", models=("m1",), error=None)

            async def discover_all(self, **_kw: object) -> dict[str, object]:
                return {}

            async def probe_model(self, model_id: str, **_kw: object) -> object:
                return SimpleNamespace(ok=True, model_id=model_id, latency_ms=1.0, error=None)

        reconcile_calls: list[dict[str, object]] = []

        async def _rec(p: dict[str, object], **_kw: object) -> dict[str, object]:
            reconcile_calls.append(p)
            return {}

        monkeypatch.setattr(ows_mod.ModelCatalogService, "update_provider_rate_limits", _rec)
        container.register_instance("model_discovery_port", _OkNoEnvDiscovery())
        res_enabled = await OnboardingWizardService.probe_llm(provider="ollama", api_key="", save=True)
        assert res_enabled["ok"] is True and res_enabled["reconciled_disabled_providers"] == []
        res_nosave = await OnboardingWizardService.probe_llm(provider="ollama", api_key="", save=False)
        assert res_nosave["ok"] is True

        # probe_mt5 edge branches: auto_install_ea=False, save=False, terminal_exe non-match, no terminals
        monkeypatch.setattr(
            ows_mod.OnboardingService,
            "probe_mt5_connection",
            staticmethod(
                lambda *a: {"ok": True, "company": "Demo", "balance": "nan", "currency": "EUR", "trade_allowed": False}
            ),
        )
        m1 = await OnboardingWizardService.probe_mt5(
            login=101, password="pw", server="Srv", terminal_exe="C:/Other/t.exe", save=False, auto_install_ea=False
        )
        assert m1["ok"] is True and m1["ea_installed"] is True and m1["balance"] is None

        class _EmptyEaPort(_StubEaPort):
            def discover_terminals(self, **_kw: object) -> tuple[TerminalCandidateDTO, ...]:
                return ()

            def install_ea(self, *, terminal_data_dir: str, **_kw: object) -> EaInstallResultDTO:
                return EaInstallResultDTO(
                    installed=False,
                    target_path="",
                    sha256="",
                    ea_heartbeat_alive=False,
                    ea_magic_match=False,
                    message="fail",
                )

        container.register_instance("broker_ea_installer_port", _EmptyEaPort())
        m2 = await OnboardingWizardService.probe_mt5(
            login=102, password="pw", server="Srv", terminal_exe=None, save=True
        )
        assert m2["ok"] is True and m2["ea_installed"] is False
        inst_fail = await OnboardingWizardService.install_ea(terminal_data_dir="")
        assert inst_fail["installed"] is False
        container.register_instance("broker_ea_installer_port", _StubEaPort())
        inst_ok_nostore = await OnboardingWizardService.install_ea(terminal_data_dir="C:/MT5/D1")
        assert inst_ok_nostore["installed"] is True
        sync_full = await OnboardingWizardService.sync_ea(common_files_dir="C:/MT5/Common")
        assert sync_full["any_updated"] is True and sync_full["compile_result"] is not None
        sync_nocmp = await OnboardingWizardService.sync_ea(compile_if_needed=False, auto_restart=False)
        assert sync_nocmp["compile_result"] is None and sync_nocmp["any_restarted"] is False

        class _TwoTermEaPort(_StubEaPort):
            def discover_terminals(self, **_kw: object) -> tuple[TerminalCandidateDTO, ...]:
                return (
                    TerminalCandidateDTO("C:/MT5/NoExe", "", "", "C:/MT5/NoExe/MQL5/Experts", False, False),
                    TerminalCandidateDTO(
                        "C:/MT5/DataA", "C:/MT5", "C:/MT5/terminal64.exe", "C:/MT5/DataA/MQL5/Experts", True, True
                    ),
                )

        container.register_instance("broker_ea_installer_port", _TwoTermEaPort())
        m_wrong = await OnboardingWizardService.probe_mt5(
            login=103, password="pw", server="Srv", terminal_exe="C:/Other/none.exe", save=False, auto_install_ea=True
        )
        assert m_wrong["ok"] is True and m_wrong["ea_installed"] is True
        m_noexe = await OnboardingWizardService.probe_mt5(
            login=104, password="pw", server="Srv", terminal_exe=None, save=False, auto_install_ea=True
        )
        assert m_noexe["ok"] is True and m_noexe["ea_installed"] is True
        container.register_instance("broker_ea_installer_port", _StubEaPort())

        # probe_telegram HTTP 401, exception, save=False, and save=True without pairing store
        class _BadResp:
            status = 401

            async def json(self, **_kw: object) -> dict[str, object]:
                return {"ok": False}

            async def __aenter__(self) -> _BadResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        class _ErrClient:
            def __init__(self, *, raise_exc: bool = False, status: int = 200) -> None:
                self._raise = raise_exc
                self._status = status

            async def __aenter__(self) -> _ErrClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, _url: str) -> object:
                if self._raise:
                    raise aiohttp.ClientError("net down")
                resp = _BadResp()
                resp.status = self._status
                return resp

        class _JsonErrResp:
            status = 200

            async def json(self, **_kw: object) -> dict[str, object]:
                raise aiohttp.ClientError("bad json stream")

            async def __aenter__(self) -> _JsonErrResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _ErrClient(status=401))
        assert (await OnboardingWizardService.probe_telegram(bot_token="1:A", admin_chat_id="2"))["ok"] is False
        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _ErrClient(raise_exc=True))
        assert (await OnboardingWizardService.probe_telegram(bot_token="1:A", admin_chat_id="2"))["ok"] is False

        class _JsonErrClient:
            async def __aenter__(self) -> _JsonErrClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, _url: str) -> _JsonErrResp:
                return _JsonErrResp()

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _JsonErrClient())
        assert (await OnboardingWizardService.probe_telegram(bot_token="1:A", admin_chat_id="2"))["ok"] is False

        class _OkResp:
            status = 200

            async def json(self, **_kw: object) -> dict[str, object]:
                return {"ok": True, "result": {"username": "m"}}

            async def __aenter__(self) -> _OkResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        class _OkClient:
            async def __aenter__(self) -> _OkClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, _url: str) -> object:
                return _OkResp()

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _OkClient())
        assert (await OnboardingWizardService.probe_telegram(bot_token="1:A", admin_chat_id="2", save=False))[
            "ok"
        ] is True
        assert (await OnboardingWizardService.probe_telegram(bot_token="1:A", admin_chat_id="2", save=True))[
            "ok"
        ] is True

        # save_trader_profile blank notes without store; complete_onboarding with store=None; upgrade_trial_to_full dry_run & store=None
        tp_nostore = await OnboardingWizardService.save_trader_profile(
            risk_preset="conservative",
            risk_per_trade_pct=0.5,
            trading_style="swing",
            notes="",
            settings_path=str(missing_cfg),
        )
        assert tp_nostore["status"] == "ok"
        comp_ns = await OnboardingWizardService.complete_onboarding(mark_tour_completed=False, promote_engine=False)
        assert comp_ns["promoted"] is False
        upg_dry = await OnboardingWizardService.upgrade_trial_to_full(
            target_database_url="sqlite+aiosqlite:///x.db", dry_run=True
        )
        assert upg_dry["upgraded"] is True  # stub returns upgraded=True, dry_run skips store update
        upg_ns = await OnboardingWizardService.upgrade_trial_to_full(
            target_database_url="sqlite+aiosqlite:///x.db", dry_run=False
        )
        assert upg_ns["upgraded"] is True

        # RemoteDeviceService edge paths: QR >200B compact fallback, empty endpoints default, revoke/push validation
        pairing_store = _InMemPairingStore()
        container.register_instance("device_pairing_store", pairing_store)
        long_qr = rds_mod._build_compact_qr_uri(
            endpoints=[f"https://{'x' * 210}.ts.net:8443"], otp_code="ABCD-2345", cert_pin="P" * 43
        )
        assert long_qr.startswith("monika://pair?c=ABCD-2345") and len(long_qr.encode("utf-8")) <= MAX_QR_URI_BYTES
        extreme_qr = rds_mod._build_compact_qr_uri(
            endpoints=["https://x.ts.net"], otp_code="ABCD-2345", cert_pin="Z" * 240
        )
        assert len(extreme_qr.encode("utf-8")) == MAX_QR_URI_BYTES

        class _NoEndpointTunnel(_StubTunnelPort):
            def get_status(self, *, port: int = 8000) -> TunnelStatusDTO:
                return TunnelStatusDTO(False, None, "A" * 43, "unknown", False, False, None, None, False, None)

        container.register_instance("remote_tunnel_port", _NoEndpointTunnel())
        chg_def = await RemoteDeviceService.create_pair_challenge(port=8123)
        assert chg_def["endpoints"] == ["https://127.0.0.1:8123"]

        with pytest.raises(ValueError, match="device_name"):
            await RemoteDeviceService.exchange_pair_challenge(
                otp_code="1234-5678", device_name=" ", platform_name="android"
            )
        with pytest.raises(ValueError, match="device_id"):
            await RemoteDeviceService.revoke_device(device_id=" ")
        with pytest.raises(LookupError, match="not found"):
            await RemoteDeviceService.revoke_device(device_id="missing_dev")
        with pytest.raises(PermissionError, match="paired mkd_"):
            await RemoteDeviceService.register_push_token(device_id="", push_token="tok")
        with pytest.raises(ValueError, match="push_token"):
            await RemoteDeviceService.register_push_token(device_id="dev_x", push_token=" ")
        with pytest.raises(LookupError, match="not found"):
            await RemoteDeviceService.register_push_token(device_id="missing_dev", push_token="tok")

        created = await RemoteDeviceService.exchange_pair_challenge(
            otp_code=chg_def["otp_code"], device_name="Win", platform_name="windows", client_ip="10.0.0.1"
        )
        # Revoke when device_ws_session_port is unavailable skips WS closure gracefully
        rev_nows = await RemoteDeviceService.revoke_device(device_id=created["device_id"])
        assert rev_nows["details"]["closed_ws_channels"] == 0

        # NodeCoordinationService edge paths: blank account, peer OK false, foreign lease, partial risk helpers, markdown-only sync
        monkeypatch.delenv("MT5_ACCOUNT", raising=False)
        assert NodeCoordinationService.resolve_account_key() is None
        assert ncs_mod._is_key_allowed("execution.magic") is False
        assert ncs_mod._is_key_allowed("completely.unknown") is False
        assert ncs_mod._validate_risk_patch_value("trading.decision_mode", "hybrid") is True
        assert ncs_mod._validate_risk_patch_value("trading.risk.hedge", True) is True
        assert ncs_mod._validate_risk_patch_value("trading.risk.risk_percent_per_trade", float("nan")) is False
        assert ncs_mod._validate_risk_patch_value("trading.risk.max_daily_drawdown_percent", float("nan")) is False
        assert ncs_mod._validate_risk_patch_value("trading.risk.max_open_positions", 5) is True
        assert ncs_mod._validate_risk_patch_value("trading.risk.max_open_positions", 99) is False
        assert ncs_mod._validate_risk_patch_value("trading.risk.custom_toggle", 1) is True

        lease_port = _StubLeasePort()
        now = datetime.now(timezone.utc)
        lease_port.lease = AccountLeaseDTO(
            "mt5:demo:1", "nd_other999999", "othe", "Other", "vps", now, now, now + timedelta(seconds=60)
        )
        container.register_instance("account_lease_store", lease_port)

        class _PeerFreeResp:
            status = 200

            async def json(self, **_kw: object) -> dict[str, object]:
                return {"holding_live_lease": False, "holder_node_id": ""}

            async def __aenter__(self) -> _PeerFreeResp:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

        class _PeerFreeClient:
            async def __aenter__(self) -> _PeerFreeClient:
                return self

            async def __aexit__(self, *_a: object) -> None:
                return None

            def get(self, *_a: object, **_kw: object) -> object:
                return _PeerFreeResp()

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: _PeerFreeClient())
        ok_l, msg_l = await NodeCoordinationService.try_acquire_live_lease(
            account_key="mt5:demo:1", peer_urls=("https://peer.ts.net",), peer_token="owner_api_tok"
        )
        assert ok_l is False and "nd_other999999" in str(msg_l)

        monkeypatch.setattr(aiohttp, "ClientSession", lambda: (_ for _ in ()).throw(TimeoutError("peer down")))
        assert (
            await NodeCoordinationService.probe_peer_holds_lease(
                peer_url="https://peer.ts.net", account_key="mt5:demo:1"
            )
            is True
        )

        # Apply sync onto non-existent settings file with markdown-only & blank keys
        new_settings_target = tmp_path / "fresh_cfg" / "settings.yaml"
        new_settings_target.parent.mkdir(parents=True)
        md_only = await NodeCoordinationService.apply_sync_bundle(
            settings_patch={"": 1, "trading": "bad_scalar", "unknown_root": 1},
            markdown_files={"config/MACRO_REALITY.md": "# Macro\n"},
            dry_run=False,
            settings_path=str(new_settings_target),
        )
        assert md_only["applied"] is True and "config/MACRO_REALITY.md" in md_only["changed_keys"]
        assert "trading" in md_only["rejected_keys"]
    finally:
        container.reset()


@pytest.mark.asyncio
async def test_upgrade_subcommand_delegates_to_tier_migration_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import monika.interfaces.cli.doctor as doc_mod
    import monika.interfaces.cli.wizard.runner as sw_mod
    import monika.interfaces.cli.subcommands.upgrade as sub_upgrade

    mhome = tmp_path / "mhome_cli_upg"
    data_dir = mhome / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "monika.db").write_bytes(b"sqlite")
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(data_dir / 'monika.db').as_posix()}")
    monkeypatch.setattr(sub_upgrade, "load_settings", lambda: {"installation_tier": "trial"})
    monkeypatch.setattr(sub_upgrade, "get_installation_tier", lambda _s: "trial")
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(mhome / ".env")))
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "update_env_values", staticmethod(lambda *a, **kw: True))
    monkeypatch.setattr(sub_upgrade.AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr("monika.core.config.settings.resolve_config_path", lambda: str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(sw_mod, "SetupWizard", lambda: SimpleNamespace(_test_db_connection=lambda _u: True))
    monkeypatch.setattr(
        doc_mod,
        "CliSystemDoctor",
        lambda **_kw: SimpleNamespace(run_diagnostics=AsyncMock(return_value=None), render_report=lambda: 0),
    )

    called_urls: list[str] = []

    async def _fake_upgrade(*, target_database_url: str | None = None, dry_run: bool = False) -> dict[str, object]:
        called_urls.append(str(target_database_url))
        return {
            "upgraded": True,
            "backup_path": "b.db",
            "backup_sha256": "abcdef1234567890",
            "tables_migrated": 91,
            "rows_migrated": 42,
            "sequences_reset": 74,
            "tsvectors_recomputed": 3,
            "warnings": [],
        }

    monkeypatch.setattr(OnboardingWizardService, "upgrade_trial_to_full", _fake_upgrade)
    up = sub_upgrade.UpgradeSubcommand()
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=True, skip_weights=True)) == 0
    assert len(called_urls) == 1 and called_urls[0].startswith("postgresql+asyncpg://")

    # Failure in Trial-to-Full engine warns and falls back gracefully to alembic check
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{(data_dir / 'monika.db').as_posix()}")
    monkeypatch.setattr(
        OnboardingWizardService, "upgrade_trial_to_full", AsyncMock(side_effect=RuntimeError("upg fail"))
    )
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")
    )
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=True, skip_weights=True)) == 0
