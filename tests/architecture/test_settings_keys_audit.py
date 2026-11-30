import importlib.util
from pathlib import Path


def _load_audit_script():
    script_path = (
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "scripts"
        / "audit_settings_keys.py"
    )
    spec = importlib.util.spec_from_file_location("scripts_audit_settings_keys", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_flatten_dict_nested():
    mod = _load_audit_script()
    data = {
        "a": 1,
        "b": {
            "c": 2,
            "d": {
                "e": 3,
            },
        },
    }
    flat = mod.flatten_dict(data)
    assert flat == {
        "a": 1,
        "b.c": 2,
        "b.d.e": 3,
    }


def test_audit_settings_keys_against_settings_example(capsys):
    mod = _load_audit_script()
    assert callable(mod.flatten_dict)
    assert callable(mod.audit_keys)

    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    example_yaml = repo_root / "config" / "settings.example.yaml"
    assert example_yaml.is_file()

    result = mod.audit_keys(settings_path=example_yaml)
    captured = capsys.readouterr().out

    assert "Loaded" in captured
    assert "Found" in captured
    assert result["settings_path"] == str(example_yaml)
    assert {"trading", "paper_trading", "analysis", "execution", "database", "security"}.issubset(result["root_keys"])
    assert "paper_trading.enabled" in result["valid_keys"]
    assert len(result["valid_keys"]) >= 100
    assert {"trading", "analysis", "execution", "paper_trading"}.issubset(result["code_keys"])
    assert "trading" not in result["missing_root"]
    assert "paper_trading" not in result["missing_root"]


def test_settings_example_passes_full_v4_integrity_gate():
    """Permanent anti-regression gate for config/settings.example.yaml."""
    mod = _load_audit_script()
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    example_yaml = repo_root / "config" / "settings.example.yaml"
    violations = mod.audit_settings_integrity(example_yaml, require_paper_enabled=True)
    assert violations == [], "settings.example.yaml integrity violations:\n" + "\n".join(violations)
