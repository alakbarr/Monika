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


def test_audit_settings_keys_script_exports():
    mod = _load_audit_script()
    assert callable(mod.flatten_dict)
    assert callable(mod.audit_keys)
