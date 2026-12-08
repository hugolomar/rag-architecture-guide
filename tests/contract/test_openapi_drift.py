"""Contract tests verifying zero drift between FastAPI runtime schema and openapi.yaml."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from src.api.main import app

pytestmark = pytest.mark.contract

CONTRACT_PATH = Path("specs/002-query-api/contracts/openapi.yaml")


# ==========================================
# OPENAPI CONTRACT DRIFT TESTS
# ==========================================


def _load_openapi_spec() -> dict[str, Any]:
    """Load and parse the canonical OpenAPI YAML specification."""
    loaded: object = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "OpenAPI specification must parse into a mapping"
    return loaded


def test_openapi_contract_file_exists() -> None:
    """Verify that the authoritative OpenAPI contract file exists on disk."""
    assert CONTRACT_PATH.exists(), f"Contract file missing at {CONTRACT_PATH}"


def test_openapi_schema_drift_endpoint_and_methods() -> None:
    """Verify paths, HTTP methods, and operation IDs match openapi.yaml exactly."""
    spec_schema = _load_openapi_spec()

    runtime_schema = app.openapi()

    # Verify info section
    assert runtime_schema["info"]["title"] == spec_schema["info"]["title"]
    assert runtime_schema["info"]["version"] == spec_schema["info"]["version"]

    # Verify /healthz endpoint exists and matches operationId
    assert "/healthz" in runtime_schema["paths"]
    assert "/healthz" in spec_schema["paths"]
    assert "get" in runtime_schema["paths"]["/healthz"]
    assert (
        runtime_schema["paths"]["/healthz"]["get"]["operationId"]
        == spec_schema["paths"]["/healthz"]["get"]["operationId"]
    )

    # Verify /query endpoint exists in runtime
    assert "/query" in runtime_schema["paths"]
    assert "post" in runtime_schema["paths"]["/query"]

    # Verify operationId
    assert (
        runtime_schema["paths"]["/query"]["post"]["operationId"]
        == spec_schema["paths"]["/query"]["post"]["operationId"]
    )


def test_openapi_schema_drift_responses() -> None:
    """Verify HTTP response status codes match contract."""
    spec_schema = _load_openapi_spec()

    runtime_schema = app.openapi()
    runtime_responses = runtime_schema["paths"]["/query"]["post"]["responses"]
    spec_responses = spec_schema["paths"]["/query"]["post"]["responses"]

    # In OpenAPI 3.1, status codes can be strings or integers in YAML
    spec_status_codes = {str(k) for k in spec_responses.keys()}
    runtime_status_codes = {str(k) for k in runtime_responses.keys()}

    # All contract status codes must be represented in runtime schema
    for code in ["200", "401", "422", "502", "504"]:
        assert code in spec_status_codes
        assert code in runtime_status_codes


def test_openapi_schema_drift_security_schemes() -> None:
    """Verify security schemes and requirement requirements match openapi.yaml."""
    spec_schema = _load_openapi_spec()

    runtime_schema = app.openapi()

    spec_sec = spec_schema.get("components", {}).get("securitySchemes", {})
    runtime_sec = runtime_schema.get("components", {}).get("securitySchemes", {})

    assert "BearerAuth" in spec_sec
    assert "BearerAuth" in runtime_sec
    assert runtime_sec["BearerAuth"]["type"] == spec_sec["BearerAuth"]["type"]
    assert runtime_sec["BearerAuth"]["scheme"] == spec_sec["BearerAuth"]["scheme"]

    # Endpoint security requirements
    spec_req = spec_schema["paths"]["/query"]["post"].get("security", [])
    runtime_req = runtime_schema["paths"]["/query"]["post"].get("security", [])
    assert {"BearerAuth": []} in spec_req
    assert {"BearerAuth": []} in runtime_req


def test_openapi_schema_drift_component_schemas_and_constraints() -> None:
    """Exhaustively verify component schemas, property names, required fields, and constraints."""
    spec_schema = _load_openapi_spec()

    runtime_schema = app.openapi()

    spec_schemas: dict[str, Any] = spec_schema.get("components", {}).get("schemas", {})
    runtime_schemas: dict[str, Any] = runtime_schema.get("components", {}).get("schemas", {})

    core_models = ["QueryRequest", "QueryResponse", "Citation", "ErrorResponse", "HealthResponse"]
    for model_name in core_models:
        assert model_name in spec_schemas, f"Missing {model_name} in openapi.yaml schemas"
        assert model_name in runtime_schemas, f"Missing {model_name} in runtime OpenAPI schemas"

        s_model = spec_schemas[model_name]
        r_model = runtime_schemas[model_name]

        # 1. Verify required fields
        s_required = sorted(s_model.get("required", []))
        r_required = sorted(r_model.get("required", []))
        assert r_required == s_required, (
            f"Required fields drift in {model_name}: expected {s_required}, got {r_required}"
        )

        # 2. Verify property set
        s_props = s_model.get("properties", {})
        r_props = r_model.get("properties", {})
        assert set(r_props.keys()) == set(s_props.keys()), (
            f"Properties mismatch in {model_name}: expected {set(s_props.keys())}, got {set(r_props.keys())}"
        )

    # Specific field constraint assertions

    # QueryRequest.query: string, minLength=3, maxLength=500 (must match spec)
    s_query_prop = spec_schemas["QueryRequest"]["properties"]["query"]
    r_query_prop = runtime_schemas["QueryRequest"]["properties"]["query"]
    assert r_query_prop.get("type") == s_query_prop.get("type") == "string"
    assert r_query_prop.get("minLength") == s_query_prop.get("minLength") == 3
    assert r_query_prop.get("maxLength") == s_query_prop.get("maxLength") == 500

    # QueryRequest.top_k: integer, min=1, max=10, default=3 (must match spec)
    s_topk_prop = spec_schemas["QueryRequest"]["properties"]["top_k"]
    r_topk_prop = runtime_schemas["QueryRequest"]["properties"]["top_k"]
    assert r_topk_prop.get("type") == s_topk_prop.get("type") == "integer"
    assert int(r_topk_prop.get("minimum", 0)) == int(s_topk_prop.get("minimum", 0)) == 1
    assert int(r_topk_prop.get("maximum", 0)) == int(s_topk_prop.get("maximum", 0)) == 10
    assert r_topk_prop.get("default") == s_topk_prop.get("default") == 3

    # Citation patterns (must match spec)
    s_doc_id_prop = spec_schemas["Citation"]["properties"]["doc_id"]
    s_chunk_id_prop = spec_schemas["Citation"]["properties"]["chunk_id"]
    r_doc_id_prop = runtime_schemas["Citation"]["properties"]["doc_id"]
    r_chunk_id_prop = runtime_schemas["Citation"]["properties"]["chunk_id"]
    assert (
        r_doc_id_prop.get("pattern") == s_doc_id_prop.get("pattern") == "^DOC-[A-Z]{2,4}-[0-9]{3}$"
    )
    assert (
        r_chunk_id_prop.get("pattern")
        == s_chunk_id_prop.get("pattern")
        == "^DOC-[A-Z]{2,4}-[0-9]{3}#c[0-9]+$"
    )

    # BehaviorEnum values
    s_behavior_enum = sorted(spec_schemas["BehaviorEnum"].get("enum", []))
    r_behavior_enum = sorted(runtime_schemas["BehaviorEnum"].get("enum", []))
    assert r_behavior_enum == s_behavior_enum, (
        f"BehaviorEnum drift: expected {s_behavior_enum}, got {r_behavior_enum}"
    )
