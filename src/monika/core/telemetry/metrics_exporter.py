# ==============================================================================
# File: logging_observability/metrics_exporter.py
# ==============================================================================

"""
Prometheus / OpenMetrics Exporter untuk AI Trading Agent.
Menyediakan metrik operasional, latensi analisis, biaya LLM, status MT5, dan metrik risiko.
"""

import threading
import time
from typing import Any, Dict, List, Optional

from monika.core.container import (
    ContainerSingletonMeta,
    get_container_singleton,
    resolve_container_singleton,
)


class MetricsCollector(metaclass=ContainerSingletonMeta):
    """Singleton thread-safe in-memory metric collector yang menghasilkan format Prometheus."""

    _singleton_key = "singleton:metrics_collector"
    _lock = threading.RLock()

    def __new__(cls):
        def _create() -> "MetricsCollector":
            instance = super(MetricsCollector, cls).__new__(cls)
            instance._init_metrics()
            return instance

        return resolve_container_singleton(cls._singleton_key, _create, lock=cls._lock)

    @classmethod
    def reset(cls) -> None:
        """Reset singleton and metrics state for test isolation."""
        with cls._lock:
            existing = get_container_singleton(cls._singleton_key)
            if existing is not None:
                existing._init_metrics()

    def _init_metrics(self):
        self._counters: dict[str, float] = {}
        self._gauges: dict[str, float] = {}
        self._labeled_counters: dict[str, dict[str, float]] = {}
        self._labeled_gauges: dict[str, dict[str, float]] = {}
        self._histograms: dict[str, list[float]] = {}
        self._summary_counts: dict[str, int] = {}
        self._summary_sums: dict[str, float] = {}

        # Inisialisasi fail-closed baseline (zeroed until observed from live components)
        self.set_gauge("agent_uptime_seconds", 0.0)
        self.set_gauge("open_positions_count", 0.0)
        self.set_gauge("floating_pnl_usd", 0.0)
        self.set_gauge("account_equity_usd", 0.0)
        self.set_gauge("vix_current_level", 0.0)
        self.set_gauge("mt5_primary_connected", 0.0)
        self.set_gauge("mt5_secondary_connected", 0.0)
        self.set_gauge("active_gateway_is_primary", 0.0)

    @staticmethod
    def _format_labels(labels: dict[str, Any]) -> str:
        parts = []
        for k, v in sorted(labels.items()):
            v_esc = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            parts.append(f'{k}="{v_esc}"')
        return ",".join(parts)

    def inc_counter(self, name: str, value: float = 1.0, labels: dict[str, str] | None = None):
        with self._lock:
            if labels:
                label_key = self._format_labels(labels)
                if name not in self._labeled_counters:
                    self._labeled_counters[name] = {}
                self._labeled_counters[name][label_key] = self._labeled_counters[name].get(label_key, 0.0) + value
            else:
                self._counters[name] = self._counters.get(name, 0.0) + value

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None):
        with self._lock:
            if labels:
                label_key = self._format_labels(labels)
                if name not in self._labeled_gauges:
                    self._labeled_gauges[name] = {}
                self._labeled_gauges[name][label_key] = float(value)
            else:
                self._gauges[name] = float(value)

    def record_histogram(self, name: str, value: float):
        with self._lock:
            val_f = float(value)
            if name not in self._histograms:
                self._histograms[name] = []
            self._histograms[name].append(val_f)
            # Simpan sampel recent untuk quantile inspection (maks 500)
            if len(self._histograms[name]) > 500:
                self._histograms[name] = self._histograms[name][-500:]
            # Pertahankan counter kumulatif yang strictly monotonic untuk spesifikasi Prometheus
            self._summary_counts[name] = self._summary_counts.get(name, 0) + 1
            self._summary_sums[name] = self._summary_sums.get(name, 0.0) + val_f

    def generate_prometheus_metrics(self) -> str:
        """Menghasilkan representasi string teks Prometheus/OpenMetrics standar."""
        lines = []
        with self._lock:
            # Gauges
            for name, val in sorted(self._gauges.items()):
                metric_name = f"trading_agent_{name}"
                lines.append(f"# HELP {metric_name} Gauge metric for {name}")
                lines.append(f"# TYPE {metric_name} gauge")
                lines.append(f"{metric_name} {val}")

            # Labeled Gauges
            for name, label_dict in sorted(self._labeled_gauges.items()):
                metric_name = f"trading_agent_{name}"
                lines.append(f"# HELP {metric_name} Labeled gauge metric for {name}")
                lines.append(f"# TYPE {metric_name} gauge")
                for label_str, val in sorted(label_dict.items()):
                    lines.append(f"{metric_name}{{{label_str}}} {val}")

            # Counters
            for name, val in sorted(self._counters.items()):
                metric_name = f"trading_agent_{name}"
                lines.append(f"# HELP {metric_name} Counter metric for {name}")
                lines.append(f"# TYPE {metric_name} counter")
                lines.append(f"{metric_name} {val}")

            # Labeled Counters
            for name, label_dict in sorted(self._labeled_counters.items()):
                metric_name = f"trading_agent_{name}"
                lines.append(f"# HELP {metric_name} Labeled counter metric for {name}")
                lines.append(f"# TYPE {metric_name} counter")
                for label_str, val in sorted(label_dict.items()):
                    lines.append(f"{metric_name}{{{label_str}}} {val}")

            # Histograms / Summaries (Count, Sum - strictly monotonic)
            for name in sorted(set(self._histograms.keys()) | set(self._summary_counts.keys())):
                count = self._summary_counts.get(name, len(self._histograms.get(name, [])))
                val_sum = self._summary_sums.get(name, sum(self._histograms.get(name, [])))
                metric_name = f"trading_agent_{name}"
                lines.append(f"# HELP {metric_name} Summary metric for {name}")
                lines.append(f"# TYPE {metric_name} summary")
                lines.append(f"{metric_name}_count {count}")
                lines.append(f"{metric_name}_sum {val_sum:.4f}")

        return "\n".join(lines) + "\n"


# Global helper instance
metrics = MetricsCollector()
