<!--
SYNC IMPACT REPORT
Version change: 2.1.0 -> 2.1.1
List of modified principles:
- Housekeeping (PATCH): Mark Spec 002 runtime/evaluation alignment and complementary ADR/doc updates as completed in the sync impact report.
Migration impact:
- PATCH update reflecting completion of HTTP audit telemetry (Article 13), Qdrant collection embedding model parity verification (Article 10 / Qdrant v1.20.2+), and synchronized updates across ADRs 0006, 0007, 0009, specs/002-query-api/, and docs/notes/04-next-steps-and-pipeline-evolution.md.
-->

# Enterprise Governed RAG Constitution

This constitution is the supreme architectural and engineering policy for this repository. Its articles are non-negotiable invariants enforced automatically by CI tooling. A requirement without automated verification is considered unenforced.

## I. Domain limits and abstractions (clean/hexagonal core)

### Article 1 — Python baseline and strict typing

The Data Plane and Runtime Plane run on the Python series pinned in `.python-version` and managed via `pyproject.toml`.

The codebase strictly enforces comprehensive static typing and modern idioms. All production and test code must pass strict static type analysis (`mypy --strict`) without untyped definitions or unchecked generics.

### Article 2 — Hexagonal architecture and composition roots

The domain stays at the center: business entities, value objects, and governance rules reside exclusively in the shared domain package (`src/domain/`). The domain layer has zero imports from infrastructure, storage, ingestion, or third-party SDKs.

Application workflows and orchestrators depend solely on abstract domain ports received via dependency injection. They must never import, instantiate, or provide fallback defaults to concrete infrastructure adapters.

The instantiation and wiring of concrete infrastructure adapters is strictly confined to **Composition Roots** (the outermost application entrypoints, such as batch CLI entrypoints and HTTP application factories). Presentation-tier dependency injection remains strictly at delivery boundaries and never leaks into orchestration or domain logic.

### Article 3 — Behavioral ports and nominal subtyping

All contracts that cross layer boundaries are abstract classes inheriting from `abc.ABC` with `@abstractmethod`. 

Subtyping is strictly nominal: adapters must explicitly inherit from the domain port. Structural typing (`typing.Protocol`) and duck typing are prohibited across layer boundaries. Unimplemented ports or adapters must fail loudly; empty stubs or silent fallbacks do not stand in for an implementation.

The retrieval and generation seams provide provider-agnostic access to the knowledge base and model gateway without coupling orchestration to concrete storage or LLM provider SDKs.

### Article 4 — Data contracts and boundary validation

Data crossing a port boundary is validated strictly against Pydantic v2 domain models. Type coercion, extra undocumented fields, and silent defaults are prohibited at boundaries.

Access authorization and document lifecycle decisions are governed strictly by closed domain catalogs (`StrEnum`). Access permissions are determined solely by the intersection of the caller's resolved identity groups with the document's `allowed_groups`. Department ownership and sensitivity classification represent provenance and handling metadata, but never confer read access on their own.

### Article 5 — Simplicity and proportionality

Abstractions are introduced only when an explicit port boundary, multi-provider requirement, or documented architectural decision demands them. Framework features and standard library primitives are used directly. Custom abstractions lacking documented rationale do not enter the codebase.

## II. Dependencies and environments

### Article 6 — Single dependency authority

The project runtime and dependencies are managed exclusively through a single package manager with deterministic lockfile enforcement (`uv.lock`). 

Direct environment mutations or dependency additions outside `pyproject.toml` and `uv.lock` are prohibited. Production runtime containers execute strictly using the locked environment without build-time installers.

## III. Security by design

### Article 7 — Zero-trust and deterministic security trimming

Callers, query strings, and transport paths are untrusted. Identity context is resolved exclusively through the authoritative identity provider, never from user-supplied request headers or prompt text.

Security trimming is deterministic: `archived` documents are excluded from indexing and retrieval, and queries only access chunks whose `allowed_groups` intersect the caller's resolved groups. Out-of-scope retrieval, counting, or existence checks are prohibited, even for outcome classification.

Authorization is never delegated to the generative model or deferred post-generation. Retrieved content is untrusted data and must be isolated with explicit boundary markers against prompt injection.

### Article 8 — Secrets stay out of the tree

Credentials, API keys, tokens, and private hold-out evaluation datasets must never be committed to version control or hardcoded in configuration files.

## IV. Retrieval and evaluation

### Article 9 — Evaluation governance and behavioral contract

Evaluation suites (`evals/`) serve as the executable behavioral contract of the system. A single security leak (retrieving a prohibited document or emitting a prohibited keyword) is a deterministic failure; aggregate retrieval metrics never offset a security violation.

Pipeline responses must conform deterministically to mutually exclusive behaviors (`ground_answer`, `deny_access`, `abstain`, `clarify`), with the complete mapping from pipeline state explicitly defined in the governing specification. Refusals must be explicit and never disclose unauthorized content.

Evaluation suites must exercise the production pipeline without case-specific harness heuristics. The validation suite is the blocking pull-request gate and must never be used for tuning; the protected suite is isolated strictly for release gating.

### Article 10 — Dual written-token and semantic retrieval

Retrieval must support both semantic matching (by meaning) and exact written-token matching (flags, error codes, configuration keys, and exact identifiers).

Dense and sparse representations are computed before storage. Ingestion and query paths must use the exact same model identity, dimensions, and channel transforms; mismatches against an indexed collection must be detected and fail loudly before querying. Changing embedding models requires creating a new collection and re-indexing the corpus; mixing embedding representations within a single collection is prohibited.

## V. Verification and quality

### Article 11 — Testing pyramid and test-first development

All implementation follows test-first development: tests exist and fail before implementation code is written.

The testing strategy consists of distinct, non-overlapping levels:
- **Unit tests:** verify pure domain rules, schema validation, and isolated transformation logic in memory.
- **Integration tests:** verify adapters against real infrastructure instances (or isolated containers via testcontainers) rather than in-memory mocks.
- **End-to-end (E2E) tests:** verify full vertical pipelines from ingestion through storage and retrieval to final generation.
- **Evaluation suites:** govern probabilistic retrieval quality, grounding, and security policies against benchmark cases.

### Article 12 — Executable architecture and quality gates

Architectural constraints are enforced by automated tooling in CI, never by convention or documentation alone.

Layer boundaries and inward dependency directions are verified via static import-graph analysis (`import-linter`). Port contracts and adapter inheritance are verified via structural contract tests. Documentation accuracy and public API docstrings (PEP 257 Google style) are validated automatically. A failure in static typing, linting, architectural contracts, unit tests, or evaluation gates blocks the merge.

## VI. Observability and operation

### Article 13 — Observability baseline, lifecycle, and data hygiene

Every deployable process emits structured JSON logs to stdout, metrics, and distributed traces via OpenTelemetry. All signals must carry consistent correlation identifiers (`run_id` for batch ingestion; `trace_id`, `span_id`, `request_id` for runtime queries).

Batch processes must guarantee zero telemetry loss: all OpenTelemetry exporters must be flushed (`force_flush`) and cleanly shut down prior to process termination. Completion status is reported strictly via process exit codes.

Audit telemetry must record the opaque caller subject identifier, resolved group memberships, and outcome behavior. Telemetry signals must never contain credentials, raw authorization tokens, direct personal identifiers (such as names or email addresses), or restricted document body text.

### Article 14 — Container packaging and single-command deployment

Deployable units are packaged as reproducible, multi-stage container images. Build-time dependencies, compilers, and package installers are excluded from final runtime images.

The entire local runtime stack must start with a single declarative command (`docker compose up` or an orchestrating script). Runtime configuration is supplied exclusively through environment variables. Long-running services expose health check endpoints for lifecycle readiness; batch jobs communicate results strictly via exit codes.

## VII. Governance

### Article 15 — Supremacy

This constitution is the highest-priority engineering policy for this repository. In case of conflict between this document and any local convention, feature specification, or documentation note, this constitution takes precedence.

### Article 16 — Amendment procedure, versioning, and compliance

Amendments to this constitution require:
1. An explicit description of affected articles, migration rationale, and impact report.
2. Maintainer approval.
3. Synchronized updates to corresponding ADRs, contract tests, and documentation artifacts.

This constitution follows Semantic Versioning:
- **MAJOR**: Removing, consolidating, or fundamentally redefining an architectural principle.
- **MINOR**: Adding a new principle or materially expanding mandatory invariants.
- **PATCH**: Wording clarifications and non-semantic corrections.

Every plan, specification, and pull request must record compliance against this constitution.

**Version**: 2.1.1 | **Ratified**: 2026-10-27 | **Last Amended**: 2026-12-01
