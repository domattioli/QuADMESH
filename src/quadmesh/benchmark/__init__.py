"""Benchmark for triangle-to-quad methods."""
from ._metrics import BenchmarkRow
from ._protocol import (
    Adapter,
    AdapterOptions,
    AdapterResult,
    Availability,
    get_adapters,
    register,
)
from ._runner import ResultsRecord, run_benchmark

__all__ = [
    "Adapter", "AdapterOptions", "AdapterResult", "Availability", "BenchmarkRow",
    "ResultsRecord", "get_adapters", "register", "run_benchmark",
]
