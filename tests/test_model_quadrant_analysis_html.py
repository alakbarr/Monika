# ==============================================================================
# File: tests/test_model_quadrant_analysis_html.py
# ==============================================================================

import json
import re
import pytest

from monika.core.paths import get_repo_root
from scripts.generate_model_quadrant import compute_stats, generate_html, parse_csv

root_dir = get_repo_root()
csv_fixture_path = root_dir / "tests" / "fixtures" / "benchmark" / "model_all.csv"


@pytest.fixture
def generated_html_path(tmp_path):
    assert csv_fixture_path.exists(), f"{csv_fixture_path} does not exist"
    models = parse_csv(str(csv_fixture_path))
    stats = compute_stats(models)
    out_path = tmp_path / "model_quadrant_analysis.html"
    generate_html(models, stats, str(out_path))
    return out_path


@pytest.fixture
def html_content(generated_html_path):
    return generated_html_path.read_text(encoding="utf-8")


@pytest.fixture
def raw_models(html_content):
    m = re.search(r"const rawModels = (\[.*?\]);", html_content)
    assert m is not None, "rawModels JSON array not found in HTML"
    return json.loads(m.group(1))


def test_html_file_exists_and_size(generated_html_path):
    assert generated_html_path.exists()
    assert generated_html_path.stat().st_size > 20000


def test_data_integrity_72_models(raw_models):
    assert len(raw_models) == 72
    ids = [m["id"] for m in raw_models]
    assert ids == list(range(1, 73)), "Model IDs must be 1 to 72"

    for m in raw_models:
        assert "provider" in m
        assert "model" in m
        assert "thinking" in m
        assert isinstance(m["score"], (int, float))
        assert isinstance(m["cost"], (int, float))
        assert m["score"] > 0
        assert m["cost"] >= 0.0


def test_tooltip_and_threshold_controls(html_content):
    assert "tooltip:" in html_content
    assert "setThresholdsFromModel" in html_content
    assert "function setThresholds(" in html_content


def test_zero_cost_models_and_scale_controls(html_content, raw_models):
    zero_cost_models = [m for m in raw_models if m["cost"] == 0.0]
    assert len(zero_cost_models) >= 2, "Expected models with 0.0 cost"
    assert "scale" in html_content.lower()
    assert "m.cost" in html_content


def test_table_sorting_and_provider_headers(html_content):
    assert 'data-sort="provider"' in html_content
    assert "selectedProviders" in html_content
    assert "searchInput" in html_content


def test_slider_and_number_inputs_present(html_content):
    assert 'id="numScore"' in html_content
    assert 'id="rangeScore"' in html_content
    assert 'id="providerFilterContainer"' in html_content


def test_echarts_initialization_and_series(html_content):
    assert "echarts.init(chartDom" in html_content
    assert "providerColors" in html_content
    assert "markArea:" in html_content
    assert "legend:" in html_content
