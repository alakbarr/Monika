"""Unit & integration tests for S1-C EA 1-click installer & UTF-16 BOM origin.txt discovery."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from monika.infrastructure.brokers.ea_bridge import ea_installer as ea_mod
from monika.infrastructure.brokers.ea_bridge.ea_installer import (
    DEFAULT_EA_MAGIC,
    EA_BINARY_FILENAME,
    EaInstallerAdapter,
    compute_sha256,
    find_bundled_ea_binary,
    parse_terminal_origin_txt,
)
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import EA_HEARTBEAT_FILENAME


def test_parse_origin_txt_encodings_and_bundled_lookup(tmp_path: Path) -> None:
    # Missing & empty files fail closed to None
    assert parse_terminal_origin_txt(tmp_path / "missing.txt") is None
    empty_origin = tmp_path / "empty_origin.txt"
    empty_origin.write_bytes(b"")
    assert parse_terminal_origin_txt(empty_origin) is None
    blank_origin = tmp_path / "blank_origin.txt"
    blank_origin.write_bytes(b"\xff\xfe" + "   \r\n".encode("utf-16-le"))
    assert parse_terminal_origin_txt(blank_origin) is None

    # UTF-16LE BOM (standard MetaTrader 5 origin.txt format)
    utf16_bom = tmp_path / "origin_utf16_bom.txt"
    target_str = r"C:\Program Files\FBS MetaTrader 5"
    utf16_bom.write_bytes(b"\xff\xfe" + target_str.encode("utf-16-le"))
    assert parse_terminal_origin_txt(utf16_bom) == Path(target_str)

    # UTF-16LE without BOM & UTF-8 BOM
    utf16_nobom = tmp_path / "origin_utf16_nobom.txt"
    utf16_nobom.write_bytes(target_str.encode("utf-16-le"))
    assert parse_terminal_origin_txt(utf16_nobom) == Path(target_str)

    utf8_file = tmp_path / "origin_utf8.txt"
    utf8_file.write_text(f"{target_str}\n", encoding="utf-8-sig")
    assert parse_terminal_origin_txt(utf8_file) == Path(target_str)

    # Canonical bundled AIAgent_EA.ex5 exists in repository
    bundled = find_bundled_ea_binary()
    assert bundled is not None and bundled.is_file() and bundled.name == EA_BINARY_FILENAME
    override_bin = tmp_path / "CustomEA.ex5"
    override_bin.write_bytes(b"custom_ea")
    assert find_bundled_ea_binary(override_bin) == override_bin


def test_discover_terminals_and_atomic_install_ea(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = EaInstallerAdapter()
    assert adapter.discover_terminals(search_root=tmp_path / "missing_root") == ()

    # Prepare fake bundled EA & fake MetaQuotes\Terminal directory tree
    bundled_ea = tmp_path / "bundled" / EA_BINARY_FILENAME
    bundled_ea.parent.mkdir(parents=True)
    bundled_ea.write_bytes(b"MONIKA_EX5_BINARY_PAYLOAD_V1")
    expected_sha = compute_sha256(bundled_ea)

    terminals_root = tmp_path / "MetaQuotes" / "Terminal"
    terminals_root.mkdir(parents=True)
    (terminals_root / "Common").mkdir()  # No origin.txt or MQL5 -> ignored
    (terminals_root / "not_a_dir.txt").write_text("x", encoding="utf-8")

    install_dir = tmp_path / "FBS MetaTrader 5"
    install_dir.mkdir()
    exe_file = install_dir / "terminal64.exe"
    exe_file.write_bytes(b"MZ")

    term_a = terminals_root / "AABBCCDD11223344"
    (term_a / "MQL5" / "Experts").mkdir(parents=True)
    (term_a / "origin.txt").write_bytes(b"\xff\xfe" + str(install_dir).encode("utf-16-le"))

    term_b = terminals_root / "EEFF001122334455"
    (term_b / "MQL5" / "Experts").mkdir(parents=True)
    (term_b / "MQL5" / "Experts" / EA_BINARY_FILENAME).write_bytes(b"OLD_OUTDATED_EA")

    discovered = adapter.discover_terminals(search_root=terminals_root, bundled_ea_path=bundled_ea)
    assert len(discovered) == 2
    cand_a, cand_b = discovered
    assert cand_a.data_dir == str(term_a)
    assert cand_a.install_dir == str(install_dir)
    assert cand_a.terminal_exe == str(exe_file)
    assert cand_a.ea_installed is False and cand_a.ea_sha256_match is False
    assert cand_b.install_dir == "" and cand_b.terminal_exe == ""
    assert cand_b.ea_installed is True and cand_b.ea_sha256_match is False

    # Fail-closed install validation paths
    bad_blank = adapter.install_ea(terminal_data_dir="   ", bundled_ea_path=bundled_ea)
    assert bad_blank.installed is False
    bad_dir = adapter.install_ea(terminal_data_dir=str(tmp_path / "nonexistent"), bundled_ea_path=bundled_ea)
    assert bad_dir.installed is False

    # No heartbeat yet -> atomic install still succeeds & reports ea_heartbeat_alive=False
    common_dir = tmp_path / "mt5_common"
    common_dir.mkdir()
    ok_res = adapter.install_ea(
        terminal_data_dir=str(term_a),
        magic_number=DEFAULT_EA_MAGIC,
        bundled_ea_path=bundled_ea,
        common_files_dir=common_dir,
    )
    assert ok_res.installed is True
    assert ok_res.sha256 == expected_sha
    assert ok_res.ea_heartbeat_alive is False
    assert ok_res.ea_magic_match is False

    # Live EA heartbeat with matching magic -> both alive and magic_match become True
    (common_dir / EA_HEARTBEAT_FILENAME).write_text(f"{int(time.time())}|magic={DEFAULT_EA_MAGIC}", encoding="utf-8")
    live_res = adapter.install_ea(
        terminal_data_dir=str(term_b),
        magic_number=DEFAULT_EA_MAGIC,
        bundled_ea_path=bundled_ea,
        common_files_dir=common_dir,
    )
    assert live_res.installed is True and live_res.ea_heartbeat_alive is True and live_res.ea_magic_match is True

    # Mismatched EA magic fails closed on heartbeat check
    (common_dir / EA_HEARTBEAT_FILENAME).write_text(f"{int(time.time())}|magic=999999", encoding="utf-8")
    alive_bad, magic_bad = adapter.check_ea_heartbeat(common_files_dir=common_dir, expected_magic=DEFAULT_EA_MAGIC)
    assert alive_bad is False and magic_bad is False

    # Missing bundled binary, copy OSError, and SHA-256 verification mismatch fail closed
    monkeypatch.setattr(ea_mod, "find_bundled_ea_binary", lambda _o=None: None)
    no_bin = adapter.install_ea(terminal_data_dir=str(term_a))
    assert no_bin.installed is False and "not found" in no_bin.message
    monkeypatch.undo()

    monkeypatch.setattr(ea_mod, "_atomic_copy_file", lambda _s, _d: (_ for _ in ()).throw(OSError("disk full")))
    err_copy = adapter.install_ea(terminal_data_dir=str(term_a), bundled_ea_path=bundled_ea)
    assert err_copy.installed is False and "disk full" in err_copy.message
    monkeypatch.undo()

    # Check atomic copy cleans temp file on os.replace error
    def _fail_replace(_src: str | Path, _dst: str | Path) -> None:
        raise OSError("locked target")

    monkeypatch.setattr(ea_mod.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="locked target"):
        ea_mod._atomic_copy_file(bundled_ea, tmp_path / "fail_dst.ex5")
    assert not list(tmp_path.glob(".fail_dst.ex5_*"))
    monkeypatch.undo()

    # Corrupted target checksum after copy is caught fail-closed
    monkeypatch.setattr(ea_mod, "_atomic_copy_file", lambda _s, _d: None)
    sha_mismatch = adapter.install_ea(
        terminal_data_dir=str(term_a),
        bundled_ea_path=bundled_ea,
        common_files_dir=common_dir,
    )
    # Prepare wrong content so checksum differs
    (term_a / "MQL5" / "Experts" / EA_BINARY_FILENAME).write_bytes(b"TAMPERED")
    sha_mismatch = adapter.install_ea(
        terminal_data_dir=str(term_a),
        bundled_ea_path=bundled_ea,
        common_files_dir=common_dir,
    )
    assert sha_mismatch.installed is False and "SHA-256" in sha_mismatch.message
    monkeypatch.undo()

    # Windows default root (empty APPDATA) + non-Windows root + terminal.exe fallback + bundled None
    monkeypatch.setattr(ea_mod.platform, "system", lambda: "Windows")
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    assert ea_mod._default_terminal_root() == tmp_path / "AppData" / "MetaQuotes" / "Terminal"
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_win_noapp"))
    assert "mt5_terminals" in str(ea_mod._default_terminal_root())

    monkeypatch.setattr(ea_mod.platform, "system", lambda: "Linux")
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_lin"))
    assert "mt5_terminals" in str(ea_mod._default_terminal_root())

    inst_only = tmp_path / "Install_Only"
    inst_only.mkdir(parents=True)
    (inst_only / "terminal.exe").write_bytes(b"MZ")
    term_c = terminals_root / "DEADBEAF00001111"
    (term_c / "MQL5").mkdir(parents=True)
    (term_c / "origin.txt").write_text(str(inst_only), encoding="utf-8")

    # Install dir without any terminal exe hits loop completion cleanly
    inst_empty = tmp_path / "Install_NoExe"
    inst_empty.mkdir(parents=True)
    term_d = terminals_root / "FEEDFACE00002222"
    (term_d / "MQL5").mkdir(parents=True)
    (term_d / "origin.txt").write_text(str(inst_empty), encoding="utf-8")

    discovered_extra = adapter.discover_terminals(search_root=terminals_root, bundled_ea_path=bundled_ea)
    assert any(c.terminal_exe.endswith("terminal.exe") for c in discovered_extra)
    assert any(c.data_dir == str(term_d) and c.terminal_exe == "" for c in discovered_extra)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "is_file", lambda _s: False)
        assert find_bundled_ea_binary(tmp_path / "missing.ex5") is None


def test_check_ea_heartbeat_stale_does_not_emit_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    common_dir = tmp_path / "mt5_common_stale"
    common_dir.mkdir()
    (common_dir / EA_HEARTBEAT_FILENAME).write_text(
        f"{int(time.time()) - 453}|magic={DEFAULT_EA_MAGIC}",
        encoding="utf-8",
    )
    adapter = EaInstallerAdapter()
    with caplog.at_level(logging.DEBUG, logger="TradingAgent.Heartbeat"):
        alive, magic_ok = adapter.check_ea_heartbeat(common_files_dir=common_dir, expected_magic=DEFAULT_EA_MAGIC)

    assert alive is False and magic_ok is False
    assert not any(rec.levelno == logging.WARNING for rec in caplog.records)
    assert any(rec.levelno == logging.DEBUG and "EA heartbeat stale" in rec.message for rec in caplog.records)
