import pytest
import os
import tempfile
import shutil
from monika.interfaces.cli.doctor import CliSystemDoctor
from monika.interfaces.cli.profile_manager import ProfileManager
from monika.core.config.settings import load_settings


@pytest.mark.asyncio
async def test_system_doctor_checks():
    doctor = CliSystemDoctor(fix=False, live_probes=False)
    results = await doctor.run_diagnostics()
    assert len(results) > 0

    categories = {r.category for r in results}
    assert "Filesystem" in categories
    assert "Config" in categories
    assert "Credentials" in categories
    assert "MT5" in categories


def test_profile_manager_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        pm = ProfileManager(root_dir=tmpdir)

        # 1. Default profile
        assert pm.get_active_profile_name() == "default"
        profiles = pm.list_profiles()
        assert len(profiles) == 1
        assert profiles[0].name == "default"
        assert profiles[0].is_active

        # 2. Create new profile
        new_dir = pm.create_profile("prop_firm_50k")
        assert os.path.exists(new_dir)
        profiles = pm.list_profiles()
        assert len(profiles) == 2
        names = [p.name for p in profiles]
        assert "prop_firm_50k" in names

        # 3. Switch profile
        pm.set_active_profile("prop_firm_50k")
        assert pm.get_active_profile_name() == "prop_firm_50k"

        # 4. Switch back
        pm.set_active_profile("default")
        assert pm.get_active_profile_name() == "default"


def test_profile_manager_extended():
    with tempfile.TemporaryDirectory() as tmpdir:
        pm = ProfileManager(root_dir=tmpdir)

        # 1. Verify active env and data paths
        env_path = pm.get_env_path_for_active()
        data_dir = pm.get_data_dir_for_active()
        assert data_dir is not None
        assert os.path.exists(data_dir)

        # 2. Create and export profile
        p_dir = pm.create_profile("test_exp")
        assert os.path.exists(p_dir)
        zip_path = os.path.join(tmpdir, "exported.zip")
        out_zip = pm.export_profile("test_exp", zip_path)
        assert os.path.exists(out_zip)

        # 3. Delete profile
        assert pm.delete_profile("test_exp") is True
        names = [p.name for p in pm.list_profiles()]
        assert "test_exp" not in names

        # 4. Import profile from zip
        imported_dir = pm.import_profile(out_zip, new_name="imported_profile")
        assert os.path.exists(imported_dir)
        names = [p.name for p in pm.list_profiles()]
        assert "imported_profile" in names


def test_settings_disk_lkg_recovery():
    from monika.core.config.settings import save_lkg_good_backup

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = os.path.join(tmpdir, "settings.yaml")
        good_path = f"{cfg_path}.good"

        # 1. Write valid yaml and verify read-only load_settings does not touch .good
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("trading:\n  risk:\n    max_risk_per_trade_percent: 1.5\n")

        data = load_settings(path=cfg_path, validate=False)
        assert data["trading"]["risk"]["max_risk_per_trade_percent"] == 1.5
        assert not os.path.exists(good_path)

        # Persist validated LKG backup explicitly (as ConfigManagementService does on write)
        save_lkg_good_backup(cfg_path)
        assert os.path.exists(good_path)

        # 2. Corrupt the yaml file with syntax error
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("trading: risk: [corrupted syntax:\n  unbalanced: {{{")

        # 3. load_settings should recover from .good backup
        recovered = load_settings(path=cfg_path, validate=False)
        assert recovered["trading"]["risk"]["max_risk_per_trade_percent"] == 1.5

        # Check corrupt backup was created
        files = os.listdir(tmpdir)
        corrupt_files = [f for f in files if "corrupt" in f]
        assert len(corrupt_files) >= 1


def test_system_doctor_port_collision_detection():
    doctor = CliSystemDoctor(fix=False, live_probes=False)

    # Collision scenario: guardian and timesfm on same port 8001
    colliding_settings = {
        "guardian": {"port": 8001},
        "timesfm": {"sidecar_url": "http://127.0.0.1:8001"},
        "dashboard": {"port": 8000},
    }
    doctor.check_configuration(colliding_settings)
    port_diag = next(d for d in doctor.diagnostics if d.name == "port_allocation")
    assert port_diag.status == "FAIL"
    assert "Port collision" in port_diag.message

    # Clean scenario: guardian 8001, timesfm 8002, dashboard 8000
    doctor.diagnostics.clear()
    clean_settings = {
        "guardian": {"port": 8001},
        "timesfm": {"sidecar_url": "http://127.0.0.1:8002"},
        "dashboard": {"port": 8000},
    }
    doctor.check_configuration(clean_settings)
    port_diag_clean = next(d for d in doctor.diagnostics if d.name == "port_allocation")
    assert port_diag_clean.status == "OK"
    assert "Dedicated ports isolated" in port_diag_clean.message
