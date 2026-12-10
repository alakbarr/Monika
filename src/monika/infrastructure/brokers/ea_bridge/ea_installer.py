"""Zero-guess MT5 terminal discovery (`origin.txt` UTF-16 BOM) and atomic EA installer."""

from __future__ import annotations

import logging
import os
import platform
import tempfile
from pathlib import Path
from typing import Optional

from monika.core.paths import PACKAGE_ROOT, get_data_dir
from monika.domain.ports.onboarding_infra_port import (
    EaCompileResultDTO,
    EaInstallResultDTO,
    EaSyncResultDTO,
    TerminalCandidateDTO,
    TerminalSyncItemDTO,
)
from monika.infrastructure.brokers.ea_bridge._ea_compiler_and_restart import (
    EA_SOURCE_FILENAME,
    compile_mql5_source,
    compute_file_sha256,
    decode_mql5_text_file,
    find_default_ea_source,
    restart_mt5_terminal_safely,
)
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
    return compute_file_sha256(path)


def parse_terminal_origin_txt(origin_path: Path) -> Optional[Path]:
    """Decode MT5 `origin.txt` (UTF-16 BOM / UTF-16LE / UTF-8) into an installation Path."""
    if not origin_path.is_file():
        return None
    cleaned = decode_mql5_text_file(origin_path).replace("\x00", "").strip()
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

    def compile_ea_if_needed(
        self,
        *,
        source_path: Optional[Path] = None,
        force: bool = False,
        mt5_path: Optional[str] = None,
        stamp_path: Optional[Path] = None,
        search_root: Optional[Path] = None,
    ) -> EaCompileResultDTO:
        """Compile `.mq5` -> `.ex5` with fail-closed zero-error verification when outdated or forced."""
        install_dirs = tuple(
            Path(c.install_dir) for c in self.discover_terminals(search_root=search_root) if c.install_dir
        )
        return compile_mql5_source(
            source_path=source_path,
            force=force,
            mt5_path=mt5_path,
            install_dirs=install_dirs,
            stamp_path=stamp_path,
        )

    def sync_and_deploy_ea(
        self,
        *,
        source_path: Optional[Path] = None,
        bundled_ea_path: Optional[Path] = None,
        search_root: Optional[Path] = None,
        common_files_dir: Optional[Path] = None,
        compile_if_needed: bool = True,
        force_compile: bool = False,
        auto_restart: bool = True,
        allow_restart_with_open_positions: bool = False,
        magic_number: Optional[int] = None,
        mt5_path: Optional[str] = None,
        mt5_account: Optional[int] = None,
        mt5_password: Optional[str] = None,
        mt5_server: Optional[str] = None,
    ) -> EaSyncResultDTO:
        """Compile if needed, atomically sync EA binaries/sources, and safely restart MT5 terminals."""
        _ = (mt5_account, mt5_password, mt5_server)
        compile_res: Optional[EaCompileResultDTO] = None
        if compile_if_needed:
            compile_res = self.compile_ea_if_needed(
                source_path=source_path,
                force=force_compile,
                mt5_path=mt5_path,
                search_root=search_root,
            )
            if not compile_res.compiled and not compile_res.skipped_up_to_date:
                return EaSyncResultDTO(
                    compile_result=compile_res,
                    terminals=(),
                    any_updated=False,
                    any_restarted=False,
                    message=compile_res.message,
                )

        eff_bundled = bundled_ea_path
        if eff_bundled is None and compile_res is not None and compile_res.output_binary:
            eff_bundled = Path(compile_res.output_binary)
        bundled_ex5 = find_bundled_ea_binary(eff_bundled)
        if bundled_ex5 is None:
            return EaSyncResultDTO(
                compile_result=compile_res,
                terminals=(),
                any_updated=False,
                any_restarted=False,
                message=f"Bundled {EA_BINARY_FILENAME} binary not found",
            )

        bundled_mq5 = find_default_ea_source(source_path)
        mq5_src_sha = compute_sha256(bundled_mq5) if bundled_mq5 is not None else ""
        ex5_sha = compute_sha256(bundled_ex5)
        terminals = self.discover_terminals(search_root=search_root, bundled_ea_path=bundled_ex5)
        if not terminals:
            return EaSyncResultDTO(
                compile_result=compile_res,
                terminals=(),
                any_updated=False,
                any_restarted=False,
                message="No MetaTrader 5 terminal data directories discovered",
            )

        eff_magic = DEFAULT_EA_MAGIC if magic_number is None else int(magic_number)
        hb_mgr = HeartbeatManager(
            mt5_common_path=str(common_files_dir) if common_files_dir is not None else None,
            expected_magic=eff_magic,
        )
        hb_file_path = hb_mgr.ea_heartbeat_file

        synced_items: list[TerminalSyncItemDTO] = []
        for cand in terminals:
            target_ex5 = Path(cand.experts_dir) / EA_BINARY_FILENAME
            ex5_needs_update = (not cand.ea_sha256_match) or (not target_ex5.is_file())

            mq5_updated = False
            if bundled_mq5 is not None:
                target_mq5 = Path(cand.experts_dir) / EA_SOURCE_FILENAME
                curr_mq5_sha = compute_sha256(target_mq5) if target_mq5.is_file() else ""
                if curr_mq5_sha != mq5_src_sha:
                    _atomic_copy_file(bundled_mq5, target_mq5)
                    mq5_updated = True

            ex5_updated = False
            restarted = False
            skip_reason = ""
            alive, magic_ok = self.check_ea_heartbeat(
                common_files_dir=common_files_dir,
                expected_magic=magic_number,
            )
            msg = "EA already up to date"

            if ex5_needs_update:
                inst = self.install_ea(
                    terminal_data_dir=cand.data_dir,
                    magic_number=magic_number,
                    bundled_ea_path=bundled_ex5,
                    common_files_dir=common_files_dir,
                )
                if not inst.installed:
                    synced_items.append(
                        TerminalSyncItemDTO(
                            data_dir=cand.data_dir,
                            terminal_exe=cand.terminal_exe,
                            ex5_updated=False,
                            mq5_updated=mq5_updated,
                            sha256=inst.sha256,
                            restarted=False,
                            restart_skipped_reason="install_failed",
                            ea_heartbeat_alive=inst.ea_heartbeat_alive,
                            ea_magic_match=inst.ea_magic_match,
                            message=inst.message,
                        )
                    )
                    continue
                ex5_updated = True
                alive = inst.ea_heartbeat_alive
                magic_ok = inst.ea_magic_match
                msg = inst.message

                if auto_restart:
                    if not cand.terminal_exe:
                        skip_reason = "terminal_exe_unknown"
                    else:
                        restarted, skip_reason, alive, magic_ok = restart_mt5_terminal_safely(
                            terminal_exe=Path(cand.terminal_exe),
                            allow_with_open_positions=allow_restart_with_open_positions,
                            check_heartbeat_fn=lambda: self.check_ea_heartbeat(
                                common_files_dir=common_files_dir,
                                expected_magic=magic_number,
                            ),
                            heartbeat_file_path=hb_file_path,
                        )
                        if restarted and not skip_reason:
                            msg = "EA updated, MT5 restarted, & fresh heartbeat verified"
                        elif restarted:
                            msg = f"EA updated & MT5 restarted ({skip_reason})"
                        elif skip_reason != "terminal_not_running":
                            msg = f"EA updated on disk; MT5 restart skipped ({skip_reason})"
                else:
                    skip_reason = "auto_restart_disabled"
            elif mq5_updated:
                msg = "EA source synced (.ex5 already up to date)"

            synced_items.append(
                TerminalSyncItemDTO(
                    data_dir=cand.data_dir,
                    terminal_exe=cand.terminal_exe,
                    ex5_updated=ex5_updated,
                    mq5_updated=mq5_updated,
                    sha256=ex5_sha,
                    restarted=restarted,
                    restart_skipped_reason=skip_reason,
                    ea_heartbeat_alive=alive,
                    ea_magic_match=magic_ok,
                    message=msg,
                )
            )

        any_updated = any(item.ex5_updated or item.mq5_updated for item in synced_items)
        any_restarted = any(item.restarted for item in synced_items)
        return EaSyncResultDTO(
            compile_result=compile_res,
            terminals=tuple(synced_items),
            any_updated=any_updated,
            any_restarted=any_restarted,
            message="EA sync completed cleanly",
        )


__all__ = [
    "DEFAULT_EA_MAGIC",
    "EA_BINARY_FILENAME",
    "EA_SOURCE_FILENAME",
    "EaInstallerAdapter",
    "compute_sha256",
    "find_bundled_ea_binary",
    "parse_terminal_origin_txt",
]
