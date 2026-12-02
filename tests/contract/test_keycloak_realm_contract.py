"""Contract tests verifying Keycloak dev realm parity with identity fixtures and domain enums."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.domain.enums import IdPGroup

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
REALM_FILE = ROOT / "docker" / "keycloak" / "realm-enterprise.json"
USERS_FILE = ROOT / "tests" / "fixtures" / "identity" / "users.json"


# ==========================================
# KEYCLOAK REALM TOPOLOGY & PARITY
# ==========================================


def test_keycloak_realm_file_exists_and_contains_no_secrets() -> None:
    """Verify realm JSON exists and stores no hardcoded passwords or client secrets."""
    assert REALM_FILE.is_file(), f"Missing Keycloak realm file at {REALM_FILE}"
    realm: dict[str, Any] = json.loads(REALM_FILE.read_text(encoding="utf-8"))

    assert realm["realm"] == "enterprise"
    assert realm["enabled"] is True

    for user in realm.get("users", []):
        assert "credentials" not in user, (
            f"User {user.get('username')} must not embed hardcoded credentials in git"
        )

    for client in realm.get("clients", []):
        assert "secret" not in client, (
            f"Client {client.get('clientId')} must not embed a hardcoded client secret in git"
        )


def test_keycloak_realm_groups_match_domain_catalog() -> None:
    """Verify Keycloak realm groups match the closed IdPGroup domain catalog."""
    realm: dict[str, Any] = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    realm_groups = {g["name"] for g in realm.get("groups", [])}
    expected_groups = {g.value for g in IdPGroup}
    assert realm_groups == expected_groups


def test_keycloak_realm_users_match_identity_fixtures() -> None:
    """Verify realm users preserve exact UUIDs, emails, and group memberships from users.json."""
    realm: dict[str, Any] = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    fixture_users: list[dict[str, Any]] = json.loads(USERS_FILE.read_text(encoding="utf-8"))

    realm_users_by_id = {u["id"]: u for u in realm.get("users", [])}
    assert len(realm_users_by_id) == len(fixture_users)

    for f_user in fixture_users:
        uid = f_user["user_id"]
        assert uid in realm_users_by_id, f"Missing fixture user {uid} in realm-enterprise.json"
        r_user = realm_users_by_id[uid]
        assert r_user["email"] == f_user["user_principal_name"]
        assert r_user["enabled"] is True

        realm_user_groups = {g.lstrip("/") for g in r_user.get("groups", [])}
        assert realm_user_groups == set(f_user["groups"])


def test_keycloak_realm_client_emits_groups_and_audience_claims() -> None:
    """Verify the dev client maps groups without leading slashes and targets rag-query-api."""
    realm: dict[str, Any] = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    clients = {c["clientId"]: c for c in realm.get("clients", [])}
    assert "rag-cli" in clients

    cli = clients["rag-cli"]
    assert cli["publicClient"] is True
    assert cli["directAccessGrantsEnabled"] is True

    mappers = {m["name"]: m for m in cli.get("protocolMappers", [])}
    assert "groups" in mappers
    assert mappers["groups"]["protocolMapper"] == "oidc-group-membership-mapper"
    assert mappers["groups"]["config"]["full.path"] == "false"
    assert mappers["groups"]["config"]["claim.name"] == "groups"
    assert mappers["groups"]["config"]["access.token.claim"] == "true"

    assert "rag-query-api-audience" in mappers
    assert mappers["rag-query-api-audience"]["protocolMapper"] == "oidc-audience-mapper"
    assert (
        mappers["rag-query-api-audience"]["config"]["included.custom.audience"] == "rag-query-api"
    )
    assert mappers["rag-query-api-audience"]["config"]["access.token.claim"] == "true"
