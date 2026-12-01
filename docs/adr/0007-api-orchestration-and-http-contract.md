# ADR 0007: API Orchestration and HTTP Contract

- Status: Accepted
- Date: 2026-10-23

## Context

ADR 0001 defines a stateless FastAPI runtime. ADR 0003 and ADR 0004 define domain ports and
validated contracts. ADR 0005 defines query vectorization in Python, and ADR 0006 defines Qdrant
as the retrieval store with pre-inference filtering by `allowed_groups` and `status`.

What remains open is the API boundary contract and orchestration commitments: source of truth for
HTTP schema, error semantics, operational limits, response payload shape, and identity transport.

## Decision

### 1) HTTP contract source of truth

- Keep one versioned OpenAPI document as the HTTP contract source of truth. Its path follows the specification layout.
- Follow contract-first governance for API changes.
- Validate contract quality in CI with Spectral (`--fail-severity=error`).
- Add a contract-drift test so the FastAPI-generated schema matches that OpenAPI document.

### 2) Endpoint orchestration order

For a query request, orchestration runs in this order:

1. Validate HTTP input (`QueryRequest`).
2. Authenticate the bearer token and resolve `CallerContext` (`user_id` and `groups`) via
   `TokenValidatorPort` (groups are never accepted from the caller).
3. Retrieve authorized evidence (`status` in `current`, `deprecated`, intersecting `allowed_groups`)
   via `RetrievalPort` using ADR 0005 dual vectorization.
4. Order `current` documents ahead of `deprecated` ones (preserving relative score order).
5. Resolve the single mutually exclusive `behavior` deterministically via `resolve_behavior()`.
6. If `behavior` is `deny_access`, `abstain`, or `clarify`, return the governed response with empty
   citations immediately without calling the generative model.
7. Otherwise (`ground_answer`), synthesize the grounded answer and citations via `GenerationPort`
   using only the retrieved evidence.

Evaluation suites bypass HTTP and exercise the production orchestrator directly using fixture
identity catalogs and deterministic generation.

### 3) HTTP error semantics

- **422 Unprocessable Entity** for invalid request shape/constraints (missing fields, invalid
  `top_k`, query length out of bounds).
- **401 Unauthorized** for missing/unknown identity in request headers.
- **502 Bad Gateway** or **504 Gateway Timeout** for upstream provider/runtime dependency failures.
- **200 OK** for business outcomes `ground_answer`, `deny_access`, `abstain`, and `clarify`
  (classification is expressed in payload `behavior`, not HTTP status code).

### 4) Operational limits

- Query length: min `3`, max `500` characters.
- `top_k`: default `3`, max `10`.
- Global endpoint timeout budget: `10s`.
- No HTTP-layer retries in the API route: a second pass would repeat the model call and make latency unstable inside the 10s budget.

### 5) Public response model

The query response contract includes:

- `answer`
- `behavior` (`ground_answer` | `deny_access` | `abstain` | `clarify`)
- `citations` (possibly empty for `deny_access` or `abstain`)
- `trace_id`
- `latency_ms`

### 6) Identity transport for this stage

- Use `Authorization: Bearer <token>` as the required identity transport for runtime HTTP requests.
- Validate the token through OIDC metadata/JWKS checks (`iss`, `aud`, signature, `exp`) before
  orchestration.
- Resolve `user_id` from token `sub` and caller groups from token `groups` claim.
- Missing/invalid tokens are rejected with `401` before orchestration.
- Deterministic evaluation suites remain direct port calls and use fixture identity catalogs; they
  do not require live HTTP authentication (ADR 0010).

### 7) Behavior resolution and ambiguity detection

- **Single domain authority:** Outcome classification (`ground_answer`, `deny_access`, `abstain`,
  `clarify`) lives exclusively in the pure domain function `resolve_behavior()`
  (`src/domain/governance.py`). HTTP routes, adapters, and evaluation fixtures never classify
  outcomes independently.
- **Zero-latency ambiguity detection:** `clarify` detection is an in-memory domain check over the
  already-retrieved `top_k` authorized chunks (comparing relative scores among distinct `current`
  documents against a configurable margin). It adds no extra retrieval round-trip and no
  classifier LLM call inside the 10-second budget.
- **Entitlement-level `deny_access`:** Consistent with ADR 0009, `deny_access` is reserved for
  pre-retrieval service entitlement checks (retained in the contract for API stability and future
  service-level access policies), while empty post-trimming retrieval resolves uniformly to
  `abstain`.

## Rationale

- A versioned OpenAPI file supports spec-driven development and multi-consumer governance.
- Drift checks keep implementation and contract aligned.
- Business outcomes remain explicit without leaking authorization semantics into transport-level
  status codes.
- Fixed limits and no route-level retries protect latency and cost envelopes.
- Pure in-memory behavior resolution and ambiguity detection avoid extra network or LLM round-trips
  inside the 10-second budget and short-circuit synthesis on refusals and clarifications.
- Bearer-token identity supports realistic runtime auth while preserving deterministic suite runs
  outside the HTTP boundary.

## Alternatives Considered

1. **FastAPI-generated OpenAPI only (no versioned file)**
   - Pros: less maintenance.
   - Cons: weaker contract governance and reviewability.
   - Rejected.

2. **Caller-supplied groups in request payload**
   - Pros: fewer lookups.
   - Cons: violates domain rule that identity context is resolved by system authority.
   - Rejected.

3. **403/404 for deny/abstain**
   - Pros: conventional HTTP usage.
   - Cons: confuses transport failure with governed business behavior for this RAG contract.
   - Rejected.

4. **Route-level retries**
   - Pros: simple resilience mechanism.
   - Cons: retry amplification for interactive traffic and unstable latency.
   - Rejected.

## Consequences

- **Positive:** API behavior is explicit, testable, and contract-governed.
- **Positive:** deterministic identity handling aligns with evaluation suites and security rules.
- **Negative:** requires maintaining both implementation and versioned OpenAPI file.
- **Negative:** local/integration environments must manage bearer-token issuance and validation.
- **Boundary:** this ADR does not choose the LLM provider, gateway product, or telemetry backend.
- **Follow-up:** identity-provider implementation details are defined in ADR 0010.
