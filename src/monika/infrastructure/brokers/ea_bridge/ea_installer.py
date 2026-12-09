"""Zero-guess MT5 terminal discovery (`origin.txt` UTF-16 BOM) and atomic EA installer."""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import tempfile
from pathlib import Path
from typing import Optional

from monika.core.paths import PACKAGE_ROOT, get_data_dir
from monika.domain.ports.onboarding_infra_port import EaInstallResultDTO, TerminalCandidateDTO
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager

logger = logging.getLogger("TradingAgent.Broker.EaInstaller")

EA_BINARY_FILENAME = "AIAgent_EA.ex5"
DEFAULT_EA_MAGIC = 20250101


def _default_terminal_root() -> Path:
    if platform.system() == "Windows":
        appdata = os.getenv("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "MetaQuotes" / "Terminal"
    return get_data_dir() / "mt5_terminals"


def find_bundled_ea_binary(override: Optional[Path] = None) -> Optional[Path]:
    """Locate bundled compiled `AIAgent_EA.ex5` inside override, package root, or sibling directory."""
    candidates: list[Path] = []
    if override is not None:
        candidates.append(Path(override))
    candidates.extend(
        [
            Path(__file__).resolve().parent / EA_BINARY_FILENAME,
            PACKAGE_ROOT / "infrastructure" / "brokers" / "ea_bridge" / EA_BINARY_FILENAME,
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def compute_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file cleanly."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def parse_terminal_origin_txt(origin_path: Path) -> Optional[Path]:
    """Decode MT5 `origin.txt` (UTF-16 BOM / UTF-16LE / UTF-8) into an installation Path."""
    if not origin_path.is_file():
        return None
    raw_bytes = origin_path.read_bytes()
    if not raw_bytes:
        return None

    decoded = ""
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        decoded = raw_bytes.decode("utf-16", errors="replace")
    elif b"\x00" in raw_bytes:
        decoded = raw_bytes.decode("utf-16-le", errors="replace")
    else:
        decoded = raw_bytes.decode("utf-8-sig", errors="replace")

    cleaned = decoded.lstrip("\ufeff").replace("\x00", "").strip()
    if not cleaned:
        return None
    return Path(cleaned)


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    payload = src.read_bytes()
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=f".{dst.name}_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dst)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class EaInstallerAdapter:
    """Concrete adapter implementing `BrokerEaInstallerPort`."""

    def check_ea_heartbeat(
        self,
        *,
        common_files_dir: Optional[Path] = None,
        expected_magic: Optional[int] = None,
    ) -> tuple[bool, bool]:
        """Inspect `ea_heartbeat.txt` age & `magic=<int>` parity without mutating heartbeat state."""
        eff_magic = DEFAULT_EA_MAGIC if expected_magic is None else int(expected_magic)
        mgr = HeartbeatManager(
            mt5_common_path=str(common_files_dir) if common_files_dir is not None else None,
            expected_magic=eff_magic,
        )
        alive, _stale = mgr.check_ea_alive(expected_magic=eff_magic)
        magic_match = bool(alive and (mgr.last_ea_magic is None or mgr.last_ea_magic == eff_magic))
        return bool(alive), magic_match

    def discover_terminals(
        self,
        *,
        search_root: Optional[Path] = None,
        bundled_ea_path: Optional[Path] = None,
    ) -> tuple[TerminalCandidateDTO, ...]:
        """Scan MetaQuotes terminal data directories and inspect installed EA SHA-256 parity."""
        root = Path(search_root) if search_root is not None else _default_terminal_root()
        if not root.is_dir():
            return ()

        bundled = find_bundled_ea_binary(bundled_ea_path)
        bundled_sha = compute_sha256(bundled) if bundled is not None else ""
        results: list[TerminalCandidateDTO] = []

        for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            origin_file = entry / "origin.txt"
            experts_dir = entry / "MQL5" / "Experts"
            if not origin_file.is_file() and not (entry / "MQL5").is_dir():
                continue

            install_dir = parse_terminal_origin_txt(origin_file)
            install_str = str(install_dir) if install_dir is not None else ""
            terminal_exe_str = ""
            if install_dir is not None:
                for exe_name in ("terminal64.exe", "terminal.exe"):
                    cand_exe = install_dir / exe_name
                    if cand_exe.is_file():
                        terminal_exe_str = str(cand_exe)
                        break

            target_ea = experts_dir / EA_BINARY_FILENAME
            ea_installed = target_ea.is_file()
            ea_match = bool(ea_installed and bundled_sha and compute_sha256(target_ea) == bundled_sha)
            results.append(
                TerminalCandidateDTO(
                    data_dir=str(entry),
                    install_dir=install_str,
                    terminal_exe=terminal_exe_str,
                    experts_dir=str(experts_dir),
                    ea_installed=ea_installed,
                    ea_sha256_match=ea_match,
                )
            )
        return tuple(results)

    def install_ea(
        self,
        *,
        terminal_data_dir: str,
        magic_number: Optional[int] = None,
        bundled_ea_path: Optional[Path] = None,
        common_files_dir: Optional[Path] = None,
    ) -> EaInstallResultDTO:
        """Atomically copy `AIAgent_EA.ex5` into `MQL5/Experts` and verify SHA-256 + heartbeat."""
        clean_dir = (terminal_data_dir or "").strip()
        if not clean_dir:
            return EaInstallResultDTO(
                installed=False,
                target_path="",
                sha256="",
                ea_heartbeat_alive=False,
                ea_magic_match=False,
                message="terminal_data_dir is required",
            )

        data_path = Path(clean_dir)
        if not data_path.is_dir():
            return EaInstallResultDTO(
                installed=False,
                target_path="",
                sha256="",
                ea_heartbeat_alive=False,
                ea_magic_match=False,
                message=f"Terminal data directory does not exist: {clean_dir}",
            )

        bundled = find_bundled_ea_binary(bundled_ea_path)
        if bundled is None:
            return EaInstallResultDTO(
                installed=False,
                target_path="",
                sha256="",
                ea_heartbeat_alive=False,
                ea_magic_match=False,
                message=f"Bundled {EA_BINARY_FILENAME} binary not found",
            )

        src_sha = compute_sha256(bundled)
        target_ea = data_path / "MQL5" / "Experts" / EA_BINARY_FILENAME
        try:
            _atomic_copy_file(bundled, target_ea)
            dst_sha = compute_sha256(target_ea)
        except Exception as exc:
            logger.exception("[EaInstaller] Atomic copy failed for %s", target_ea)
            return EaInstallResultDTO(
                installed=False,
                target_path=str(target_ea),
                sha256="",
                ea_heartbeat_alive=False,
                ea_magic_match=False,
                message=f"Failed copying EA binary: {exc}",
            )

        if dst_sha != src_sha:
            return EaInstallResultDTO(
                installed=False,
                target_path=str(target_ea),
                sha256=dst_sha,
                ea_heartbeat_alive=False,
                ea_magic_match=False,
                message="SHA-256 verification mismatch after copy",
            )

        alive, magic_ok = self.check_ea_heartbeat(
            common_files_dir=common_files_dir,
            expected_magic=magic_number,
        )
        return EaInstallResultDTO(
            installed=True,
            target_path=str(target_ea),
            sha256=dst_sha,
            ea_heartbeat_alive=alive,
            ea_magic_match=magic_ok,
            message=(
                "EA installed & heartbeat verified"
                if alive
                else "EA installed; waiting for MT5 AlgoTrading/EA chart activation"
            ),
        )


__all__ = [
    "DEFAULT_EA_MAGIC",
    "EA_BINARY_FILENAME",
    "EaInstallerAdapter",
    "compute_sha256",
    "find_bundled_ea_binary",
    "parse_terminal_origin_txt",
]
