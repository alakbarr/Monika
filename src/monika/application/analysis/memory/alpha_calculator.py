import logging
from datetime import datetime
from typing import Any

from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger(__name__)


class AlphaCalculator:
    """
    Kalkulator untuk menghitung Alpha (Return Asset vs Benchmark).

    Benchmarks:
    - EURUSD/GBPUSD/AUDUSD/NZDUSD -> DXY inverse (-1.0)
    - USDJPY/USDCHF/USDCAD -> DXY (+1.0)
    - XAUUSD -> DXY inverse
    - XAGUSD -> XAUUSD
    - BTCUSD -> flat 0%
    - ETHUSD -> BTCUSD
    """

    def __init__(self, session: Any):
        self.session = session

    async def get_benchmark_return(
        self, benchmark_name: str, entry_time: datetime, exit_time: datetime, target_symbol: str = ""
    ) -> float:
        """Mendapatkan return benchmark antara entry_time dan exit_time dalam persentase."""
        if benchmark_name == "FLAT":
            return 0.0

        port = get_analysis_data_port(self.session)
        if benchmark_name == "DXY":
            proxy_sym = "USDJPY" if (target_symbol and target_symbol.upper() == "EURUSD") else "EURUSD"
            is_inverse = proxy_sym == "EURUSD"
            if entry_time.date() == exit_time.date() and port is not None:
                e_bars = await port.get_ohlcv_bars(proxy_sym, "H1", limit=1, as_of=entry_time)
                x_bars = await port.get_ohlcv_bars(proxy_sym, "H1", limit=1, as_of=exit_time)
                p_e = e_bars[0].get("close") if e_bars else None
                p_x = x_bars[0].get("close") if x_bars else None
                if p_e and p_x and p_e > 0:
                    proxy_ret = ((float(p_x) - float(p_e)) / float(p_e)) * 100.0
                    return -proxy_ret if is_inverse else proxy_ret

            macro = get_macro_data_port(self.session)
            e_dxy = await macro.get_latest_dxy(limit=1, as_of=entry_time) if macro is not None else []
            x_dxy = await macro.get_latest_dxy(limit=1, as_of=exit_time) if macro is not None else []
            entry_price = e_dxy[0].get("close") if e_dxy else None
            exit_price = x_dxy[0].get("close") if x_dxy else None
            if entry_price and exit_price and float(entry_price) > 0:
                return ((float(exit_price) - float(entry_price)) / float(entry_price)) * 100.0
            return 0.0

        if port is None:
            return 0.0
        e_bars = await port.get_ohlcv_bars(benchmark_name, "H1", limit=1, as_of=entry_time)
        x_bars = await port.get_ohlcv_bars(benchmark_name, "H1", limit=1, as_of=exit_time)
        entry_price = e_bars[0].get("close") if e_bars else None
        exit_price = x_bars[0].get("close") if x_bars else None
        if entry_price and exit_price and float(entry_price) > 0:
            return ((float(exit_price) - float(entry_price)) / float(entry_price)) * 100.0
        return 0.0

    async def calculate_alpha(
        self, symbol: str, direction: str, entry_time: datetime, exit_time: datetime, asset_return_pct: float
    ) -> dict:
        """
        Menghitung alpha untuk trade yang telah close.
        Returns dict dengan keys: benchmark_name, benchmark_return, alpha_return
        """
        symbol_upper = symbol.upper()

        benchmark_name = "DXY"
        benchmark_multiplier = 1.0

        if symbol_upper in ["EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "XAUUSD"]:
            benchmark_name = "DXY"
            benchmark_multiplier = -1.0
        elif symbol_upper in ["USDJPY", "USDCHF", "USDCAD"]:
            benchmark_name = "DXY"
            benchmark_multiplier = 1.0
        elif symbol_upper == "XAGUSD":
            benchmark_name = "XAUUSD"
            benchmark_multiplier = 1.0
        elif symbol_upper == "BTCUSD":
            benchmark_name = "FLAT"
            benchmark_multiplier = 1.0
        elif symbol_upper == "ETHUSD":
            benchmark_name = "BTCUSD"
            benchmark_multiplier = 1.0
        else:
            # Fallback jika tidak diketahui, bandingkan dengan DXY (karena mayoritas dipengaruhi USD)
            benchmark_name = "DXY"
            benchmark_multiplier = 1.0

        raw_benchmark_return = await self.get_benchmark_return(
            benchmark_name, entry_time, exit_time, target_symbol=symbol_upper
        )

        # Sesuaikan benchmark return berdasarkan arah korelasi dan arah trade
        # Jika trade SELL, maka return asset dibalik (karena harga turun = profit)
        # Tapi asset_return_pct sudah merupakan profit/loss (positif jika profit), jadi kita tidak mengubah asset_return_pct.
        # Kita hanya perlu menyesuaikan benchmark_return dari sudut pandang direction yang sama.
        # Jika kita BUY EURUSD, dan DXY turun 1%, maka benchmark return efektif = -(-1%) = 1%
        # Tapi jika kita SELL EURUSD (berharap EURUSD turun), dan DXY turun 1% (maka EURUSD seharusnya naik 1%), benchmark efektif untuk posisi short ini adalah -1%.

        # Rumus benchmark_eff_return:
        # return_mentah_benchmark * multiplier_korelasi * arah_posisi (BUY=1, SELL=-1)
        direction_mult = 1.0 if direction.upper() == "BUY" else -1.0
        eff_benchmark_return = raw_benchmark_return * benchmark_multiplier * direction_mult

        alpha = float(asset_return_pct) - float(eff_benchmark_return)

        return {"benchmark_name": benchmark_name, "benchmark_return": eff_benchmark_return, "alpha_return": alpha}
