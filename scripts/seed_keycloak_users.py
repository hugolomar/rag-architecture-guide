"""Seed local development passwords for imported Keycloak realm users.

Reads admin and development user passwords exclusively from environment
variables so no credentials are stored in repository files or realm JSON.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_KEYCLOAK_URL = "http://localhost:8080"
DEFAULT_REALM = "enterprise"
DEFAULT_USERS_PATH = (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "identity" / "users.json"
)


def _post_form(url: str, form_data: dict[str, str]) -> dict[str, Any]:
    """Send an application/x-www-form-urlencoded POST request and parse JSON response."""
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        payload: Any = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected non-object JSON response from Keycloak token endpoint")
    return payload


def _put_json(url: str, token: str, body: dict[str, Any]) -> None:
    """Send an authenticated JSON PUT request."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        if resp.status not in (200, 204):
            raise RuntimeError(f"Keycloak admin request failed with status {resp.status}")


def seed_dev_passwords(
    *,
    keycloak_url: str,
    realm: str,
    admin_user: str,
    admin_password: str,
    dev_user_password: str,
    users_file: Path = DEFAULT_USERS_PATH,
) -> int:
    """Assign the configured development password to every fixture user in Keycloak.

    Args:
        keycloak_url: Base HTTP URL of the Keycloak server.
        realm: Target Keycloak realm name.
        admin_user: Keycloak master admin username.
        admin_password: Keycloak master admin password.
        dev_user_password: Password assigned to local development personas.
        users_file: Path to the identity fixture catalog JSON.

    Returns:
        Number of users updated in Keycloak.
    """
    base = keycloak_url.rstrip("/")
    token_payload = _post_form(
        f"{base}/realms/master/protocol/openid-connect/token",
        {
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": admin_user,
            "password": admin_password,
        },
    )
    admin_token = str(token_payload["access_token"])

    users: list[dict[str, Any]] = json.loads(users_file.read_text(encoding="utf-8"))
    updated = 0
    for user in users:
        user_id = str(user["user_id"])
        _put_json(
            f"{base}/admin/realms/{realm}/users/{user_id}/reset-password",
            admin_token,
            {
                "type": "password",
                "value": dev_user_password,
                "temporary": False,
            },
        )
        updated += 1
    return updated


def main() -> int:
    """CLI entrypoint reading credentials from environment variables."""
    keycloak_url = os.environ.get("KEYCLOAK_URL", DEFAULT_KEYCLOAK_URL)
    realm = os.environ.get("KEYCLOAK_REALM", DEFAULT_REALM)
    admin_user = os.environ.get("KEYCLOAK_ADMIN", "")
    admin_password = os.environ.get("KEYCLOAK_ADMIN_PASSWORD", "")
    dev_user_password = os.environ.get("KEYCLOAK_DEV_USER_PASSWORD", "")

    missing = [
        name
        for name, val in (
            ("KEYCLOAK_ADMIN", admin_user),
            ("KEYCLOAK_ADMIN_PASSWORD", admin_password),
            ("KEYCLOAK_DEV_USER_PASSWORD", dev_user_password),
        )
        if not val.strip()
    ]
    if missing:
        sys.stderr.write(f"Missing required environment variables: {', '.join(missing)}\n")
        return 1

    try:
        count = seed_dev_passwords(
            keycloak_url=keycloak_url,
            realm=realm,
            admin_user=admin_user,
            admin_password=admin_password,
            dev_user_password=dev_user_password,
        )
    except (urllib.error.URLError, KeyError, RuntimeError, OSError) as exc:
        sys.stderr.write(f"Failed to seed Keycloak dev passwords: {exc}\n")
        return 1

    sys.stdout.write(f"Seeded passwords for {count} users in Keycloak realm '{realm}'.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
