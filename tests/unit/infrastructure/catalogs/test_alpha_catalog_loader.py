"""Full statement and branch coverage tests for infrastructure.catalogs."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from monika.infrastructure.catalogs import AlphaCatalogLoader


def test_get_default_catalog_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    expected = tmp_path / "alpha_catalog" / "factors.json"
    assert AlphaCatalogLoader.get_default_catalog_path() == expected


def test_load_catalog_dict_variants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    # Default path missing -> {}
    assert AlphaCatalogLoader.load_catalog_dict() == {}

    # Non-dict JSON root -> {}
    non_dict = tmp_path / "list.json"
    non_dict.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    assert AlphaCatalogLoader.load_catalog_dict(non_dict) == {}

    # Dict JSON with non-dict "factors" -> {}
    bad_factors = tmp_path / "bad_factors.json"
    bad_factors.write_text(json.dumps({"factors": ["a"]}), encoding="utf-8")
    assert AlphaCatalogLoader.load_catalog_dict(bad_factors) == {}

    # Valid dict JSON
    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps({"factors": {"alpha_1": {"name": "alpha_1"}}}), encoding="utf-8")
    assert AlphaCatalogLoader.load_catalog_dict(valid) == {"alpha_1": {"name": "alpha_1"}}

    # Corrupt JSON -> exception caught, returns {}
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    assert AlphaCatalogLoader.load_catalog_dict(corrupt) == {}


def test_read_factor_source(tmp_path: Path) -> None:
    missing = tmp_path / "missing.py"
    with pytest.raises(FileNotFoundError, match="Factor source file not found"):
        AlphaCatalogLoader.read_factor_source(missing)

    factor_file = tmp_path / "f1.py"
    factor_file.write_text("def compute(df):\n    return df\n", encoding="utf-8")
    assert "def compute" in AlphaCatalogLoader.read_factor_source(factor_file)


def test_discover_factor_sources(tmp_path: Path) -> None:
    missing_dir = tmp_path / "nope"
    assert AlphaCatalogLoader.discover_factor_sources(missing_dir) == []

    factors_dir = tmp_path / "factors"
    factors_dir.mkdir()
    (factors_dir / "__init__.py").write_text("", encoding="utf-8")
    sub = factors_dir / "sub"
    sub.mkdir()
    ok_file = sub / "alpha_ok.py"
    ok_file.write_text("VALUE = 1\n", encoding="utf-8")
    bad_file = factors_dir / "alpha_unreadable.py"
    bad_file.write_text("VALUE = 2\n", encoding="utf-8")

    orig_read_text = Path.read_text

    def _guarded_read(self: Path, *args: object, **kwargs: object) -> str:
        if self == bad_file:
            raise OSError("permission denied")
        return orig_read_text(self, encoding="utf-8")

    with patch.object(Path, "read_text", _guarded_read):
        discovered = AlphaCatalogLoader.discover_factor_sources(factors_dir)

    assert discovered == [(ok_file, "VALUE = 1\n")]


def test_load_factor_compute(tmp_path: Path) -> None:
    # Missing spec / loader
    with patch("importlib.util.spec_from_file_location", return_value=None):
        with pytest.raises(ImportError, match="Unable to load factor module spec"):
            AlphaCatalogLoader.load_factor_compute("mod_x", tmp_path / "x.py")

    # Spec present but loader is None
    class _SpecNoLoader:
        loader = None

    with patch("importlib.util.spec_from_file_location", return_value=_SpecNoLoader()):
        with pytest.raises(ImportError, match="Unable to load factor module spec"):
            AlphaCatalogLoader.load_factor_compute("mod_y", tmp_path / "y.py")

    # Valid module with compute attribute
    mod_file = tmp_path / "my_factor.py"
    mod_file.write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    fn = AlphaCatalogLoader.load_factor_compute("test_my_factor_mod", mod_file)
    assert callable(fn)
    assert fn(21) == 42


def test_hydrate_factor_registry(tmp_path: Path) -> None:
    missing_cat = tmp_path / "missing_catalog.json"
    with (
        patch("monika.domain.indicators.alpha_zoo.registry.FactorRegistry.ensure_zoo_loaded") as mock_ensure,
        patch(
            "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.list_factors",
            return_value=["a", "b"],
        ),
    ):
        count = AlphaCatalogLoader.hydrate_factor_registry(missing_cat)
    assert count == 2
    mock_ensure.assert_called_once()

    valid_cat = tmp_path / "factors.json"
    valid_cat.write_text(json.dumps({"factors": {"alpha_x": {"id": "alpha_x"}}}), encoding="utf-8")
    with patch(
        "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.hydrate_from_catalog",
        return_value=1,
    ) as mock_hydrate:
        count2 = AlphaCatalogLoader.hydrate_factor_registry(valid_cat)
    assert count2 == 1
    mock_hydrate.assert_called_once_with({"alpha_x": {"id": "alpha_x"}})
