---
description: Critical security rule prohibiting reading, printing, or exposing secret values from .env files
trigger: always_on
---

# Environment Secrets Boundary

Local environment files (`.env`, `.env.local`, `.env.*.local`) contain live API keys, identity-provider credentials, and local service passwords.

## Mandatory Invariant for AI Agents:
- Never read, cat, print, cite, or grep secret values from `.env` or any local `.env.*` file (except `.env.example`).
- Never write or overwrite credentials inside `.env` unless the user explicitly instructs you to do so.
- Use `.env.example` as the authoritative reference for environment variable names, structure, and defaults.
- When verifying whether required keys exist locally, inspect variable names only (e.g., `grep -oE '^[A-Z0-9_]+=' .env`) without printing values, and let operational scripts (such as `scripts/up.sh`) source `.env` directly.
