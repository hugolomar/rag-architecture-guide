"""Contract tests verifying observability stack configurations and cross-signal parity.

Validates Grafana Alloy allow-list log collection, Prometheus alert rules and
retention, Loki/Tempo 7-day retention, Grafana datasource bidirectional trace
correlation, and dashboard PromQL metric parity with TelemetryManager.
"""

import json
import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
OBS_DIR = ROOT / "docker" / "observability"


# ==========================================
# ALLOY ALLOW-LIST & ROUTING CONTRACTS
# ==========================================


def test_alloy_config_enforces_infra_allowlist_and_routes_all_three_signals() -> None:
    """Verify config.alloy routes OTLP signals and scrapes only qdrant and keycloak stdout logs."""
    alloy_cfg = (OBS_DIR / "alloy" / "config.alloy").read_text(encoding="utf-8")

    assert re.search(r'endpoint\s*=\s*"0\.0\.0\.0:4317"', alloy_cfg)
    assert re.search(r'endpoint\s*=\s*"tempo:4317"', alloy_cfg)
    assert re.search(r'url\s*=\s*"http://prometheus:9090/api/v1/write"', alloy_cfg)
    assert re.search(r'endpoint\s*=\s*"http://loki:3100/otlp"', alloy_cfg)
    assert re.search(r'url\s*=\s*"http://loki:3100/loki/api/v1/push"', alloy_cfg)

    assert re.search(r'regex\s*=\s*"\^rag-pipeline\$"', alloy_cfg)
    assert re.search(r'regex\s*=\s*"\^\(qdrant\|keycloak\)\$"', alloy_cfg)
    assert "langfuse" not in re.search(
        r'discovery\.relabel\s+"infra_only"\s*\{(.*?)\n\}', alloy_cfg, re.DOTALL
    ).group(1)  # type: ignore[union-attr]
    assert re.search(r'action\s*=\s*"keep"', alloy_cfg)


# ==========================================
# PROMETHEUS ALERTS & RETENTION CONTRACTS
# ==========================================


def test_prometheus_alerts_match_translated_otel_metrics_and_thresholds() -> None:
    """Verify baseline operational alert rules use translated Prometheus series and thresholds."""
    alerts_data = yaml.safe_load(
        (OBS_DIR / "prometheus" / "alerts.yml").read_text(encoding="utf-8")
    )
    rules = alerts_data["groups"][0]["rules"]
    by_name = {rule["alert"]: rule for rule in rules}

    assert set(by_name.keys()) == {
        "QueryApiHigh5xxErrorRate",
        "QueryApiHighP95Latency",
        "ObservabilityOrInfraTargetDown",
    }

    assert by_name["QueryApiHigh5xxErrorRate"]["for"] == "2m"
    assert "api_query_errors_total" in by_name["QueryApiHigh5xxErrorRate"]["expr"]
    assert "api_query_requests_total" in by_name["QueryApiHigh5xxErrorRate"]["expr"]
    assert "> 0.05" in by_name["QueryApiHigh5xxErrorRate"]["expr"]

    assert by_name["QueryApiHighP95Latency"]["for"] == "2m"
    assert "api_query_duration_milliseconds_bucket" in by_name["QueryApiHighP95Latency"]["expr"]
    assert "> 5000" in by_name["QueryApiHighP95Latency"]["expr"]

    assert by_name["ObservabilityOrInfraTargetDown"]["for"] == "1m"
    assert "up == 0" in by_name["ObservabilityOrInfraTargetDown"]["expr"]


def test_telemetry_backends_configure_seven_day_retention() -> None:
    """Verify Prometheus, Loki, and Tempo all enforce 7-day (168h) local retention."""
    compose = yaml.safe_load((ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))
    prom_cmd = " ".join(str(x) for x in compose["services"]["prometheus"]["command"])
    assert "--storage.tsdb.retention.time=7d" in prom_cmd
    assert "--web.enable-remote-write-receiver" in prom_cmd

    loki_cfg = yaml.safe_load((OBS_DIR / "loki" / "loki-config.yml").read_text(encoding="utf-8"))
    assert loki_cfg["limits_config"]["retention_period"] == "168h"
    assert loki_cfg["compactor"]["retention_enabled"] is True

    tempo_cfg = yaml.safe_load((OBS_DIR / "tempo" / "tempo-config.yml").read_text(encoding="utf-8"))
    assert tempo_cfg["compactor"]["compaction"]["block_retention"] == "168h"


# ==========================================
# GRAFANA DATASOURCES & DASHBOARD CONTRACTS
# ==========================================


def test_grafana_datasources_configure_bidirectional_trace_id_correlation() -> None:
    """Verify Grafana provisions Prometheus, Loki->Tempo derivedFields, and Tempo->Loki links."""
    ds_cfg = yaml.safe_load(
        (OBS_DIR / "grafana" / "provisioning" / "datasources" / "datasources.yml").read_text(
            encoding="utf-8"
        )
    )
    by_uid = {ds["uid"]: ds for ds in ds_cfg["datasources"]}
    assert set(by_uid.keys()) == {"prometheus", "loki", "tempo"}
    assert by_uid["prometheus"]["isDefault"] is True

    loki_fields = by_uid["loki"]["jsonData"]["derivedFields"]
    assert any(
        field["datasourceUid"] == "tempo" and "trace_id" in field["matcherRegex"]
        for field in loki_fields
    )

    tempo_to_logs = by_uid["tempo"]["jsonData"]["tracesToLogsV2"]
    assert tempo_to_logs["datasourceUid"] == "loki"
    assert "traceId" in tempo_to_logs["query"]


def test_grafana_dashboard_queries_exact_translated_prometheus_series() -> None:
    """Verify rag-operational.json panels query the exact translated Prometheus metric names."""
    dashboard = json.loads(
        (OBS_DIR / "grafana" / "dashboards" / "rag-operational.json").read_text(encoding="utf-8")
    )
    assert dashboard["uid"] == "rag-operational-overview"
    exprs = " ".join(
        target["expr"]
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
        if "expr" in target
    )
    for series in (
        "api_query_requests_total",
        "api_query_errors_total",
        "api_query_duration_milliseconds_bucket",
        "ingestion_documents_processed_total",
        "ingestion_documents_rejected_total",
        "ingestion_chunks_created_total",
        "up",
    ):
        assert series in exprs, f"Dashboard missing expected Prometheus series '{series}'"
    assert "api_query_duration_ms_milliseconds" not in exprs
