"""Full statement and branch coverage tests for monika.core.dataframe.polars_bridge."""

from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.core.dataframe.polars_bridge import CANONICAL_OHLCV_SCHEMA, PolarsBridge, is_polars, to_pandas, to_polars


def test_polars_bridge_all_paths() -> None:
    dt_utc = pl.Series("timestamp", [1700000000_000000], dtype=pl.Datetime("us", "UTC"))
    df_utc = pl.DataFrame({"timestamp": dt_utc, "close": [1.0]})
    assert to_polars(df_utc) is df_utc

    df_ms = pl.DataFrame({"timestamp": pl.Series([1700000000_000], dtype=pl.Datetime("ms")), "close": [1.0]})
    casted = to_polars(df_ms)
    assert casted["timestamp"].dtype == pl.Datetime("us", "UTC")

    # LazyFrame with & without UTC timestamp
    assert to_polars(df_utc.lazy())["timestamp"].dtype == pl.Datetime("us", "UTC")
    assert to_polars(df_ms.lazy())["timestamp"].dtype == pl.Datetime("us", "UTC")
    assert "a" in to_polars(pl.DataFrame({"a": [1]}).lazy()).columns

    # pl.Series
    assert to_polars(pl.Series("x", [1, 2])).columns == ["x"]

    # pd.DataFrame: empty, named DatetimeIndex rename, DatetimeIndex with existing timestamp, string timestamps, no timestamp
    assert to_polars(pd.DataFrame()).schema == CANONICAL_OHLCV_SCHEMA

    idx = pd.date_range("2026-01-01", periods=2, freq="h", tz="UTC", name="dt")
    pdf_idx = pd.DataFrame({"close": [1.0, 2.0]}, index=idx)
    res_idx = to_polars(pdf_idx)
    assert res_idx["timestamp"].dtype == pl.Datetime("us", "UTC")

    pdf_both = pd.DataFrame(
        {"timestamp": ["2026-01-01T00:00:00", "2026-01-01T01:00:00"], "close": [1.0, 2.0]}, index=idx
    )
    res_str = to_polars(pdf_both)
    assert res_str["timestamp"].dtype == pl.Datetime("us", "UTC")

    pdf_no_ts = pd.DataFrame({"close": [1.0]})
    assert to_polars(pdf_no_ts).columns == ["close"]

    # pd.Series named and unnamed
    assert to_polars(pd.Series([1, 2], name="px")).columns == ["px"]
    assert to_polars(pd.Series([1, 2])).columns == ["value"]

    # Structured numpy arrays: empty, with timestamp, without timestamp
    candle_dtype = np.dtype([("timestamp", np.int64), ("close", np.float64)])
    assert to_polars(np.array([], dtype=candle_dtype)).schema == CANONICAL_OHLCV_SCHEMA
    arr_with_ts = np.array([(1700000000, 1.25)], dtype=candle_dtype)
    assert to_polars(arr_with_ts)["timestamp"].dtype == pl.Datetime("us", "UTC")

    plain_struct_dtype = np.dtype([("price", np.float64), ("qty", np.int32)])
    arr_no_ts = np.array([(1.5, 10)], dtype=plain_struct_dtype)
    assert to_polars(arr_no_ts).columns == ["price", "qty"]

    # 1D, 2D numpy, dict, unsupported TypeError
    assert to_polars(np.array([1.0, 2.0])).columns == ["value"]
    assert to_polars(np.array([[1.0, 2.0], [3.0, 4.0]])).shape == (2, 2)
    assert to_polars({"a": [1, 2]}).columns == ["a"]
    unsupported: object = "bad"
    with pytest.raises(TypeError, match="Unsupported data type"):
        to_polars(unsupported)

    # to_pandas variants
    assert to_pandas(pdf_no_ts) is pdf_no_ts
    pdf_from_lazy = to_pandas(df_utc.lazy(), set_datetime_index=True)
    assert isinstance(pdf_from_lazy.index, pd.DatetimeIndex)
    pdf_no_idx = to_pandas(pl.DataFrame({"a": [1]}), set_datetime_index=False)
    assert list(pdf_no_idx.columns) == ["a"]

    assert is_polars(df_utc) is True
    assert is_polars(df_utc.lazy()) is True
    assert is_polars(pl.Series([1])) is True
    assert PolarsBridge.is_polars(pdf_no_ts) is False
