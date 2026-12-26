"""
Prometheus metrics.

The API runs several worker processes, so set PROMETHEUS_MULTIPROC_DIR to an
empty directory there (the Docker image does). Gauges describing stored state
live in workers/monitor.py: declared here, the API would export them as zero.
"""

import os

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)

HTTP_REQUESTS = Counter(
    "clarium_http_requests_total", "HTTP requests", ["method", "route", "status"]
)
HTTP_SECONDS = Histogram(
    "clarium_http_request_duration_seconds",
    "HTTP request duration",
    ["route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
KYC_DECISIONS = Counter("clarium_kyc_decisions_total", "KYC outcomes", ["status"])
AML_CHECKS = Counter("clarium_aml_checks_total", "AML outcomes", ["status"])
FRAUD_SIGNALS = Counter("clarium_fraud_signals_total", "Tamper signals", ["signal"])
OCR_FAILURES = Counter("clarium_ocr_failures_total", "OCR failures", ["reason"])
AUTH_FAILURES = Counter("clarium_auth_failures_total", "Rejected API keys")
RATE_LIMITED = Counter("clarium_rate_limited_total", "Requests refused with 429")
REDIS_ERRORS = Counter("clarium_redis_errors_total", "Rate limiter Redis errors")
FX_FAILURES = Counter("clarium_fx_refresh_failures_total", "Exchange rate failures")


def render() -> tuple:
    """Return (body, content type), merging worker processes when configured."""
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY
    return generate_latest(registry), CONTENT_TYPE_LATEST
