# Note 07: Specification drift audit and remediation plan

**Date:** 2026-11-25 (closed 2026-12-02) · **Status:** completed

This note records a full audit of specifications `001-document-ingestion` and `002-query-api` against the implemented code, the governance decisions taken on 2026-11-25, the documentary corrections already applied, and the work that remains. It exists so that any agent resuming this work understands what is already true, what is deliberately pending, and which failures are expected rather than regressions.

Read this note together with `specs/002-query-api/spec.md` (section `## Clarifications`, session 2026-11-25), which is the normative record of the behavioral decisions summarized here.

---

## 1. How the drift arose

Five distinct mechanisms produced the defects found. Each one has a structural fix, not just a textual one.

1. **The specification was generated from the prompt, not reconciled with the architecture.** The `Input` field of `specs/002-query-api/spec.md` contained the phrase "archived or superseded", and that phrase propagated verbatim into FR-004 and an edge case. ADR 0009 and Constitution Article 7 had already settled that only `archived` is withheld and that `deprecated` remains retrievable. `plan.md` was written from the ADRs and therefore said `status != archived`, so the specification contradicted both its own plan and an accepted ADR.
2. **The specification declared outcomes without operationalizing them.** Four mutually exclusive behaviors were declared with no rule for choosing among them, no ambiguity criterion, and a relevance threshold referenced but never defined. The implementation compensated where it was least visible: in the evaluation harness wiring.
3. **The task list rewarded the wrong outcome.** Tasks accepted "all 14 cases pass" and "all 6 cases pass" as completion criteria, and instructed the harness to be wired to individual ports rather than to the composition root. When the acceptance criterion is a pass count, the cheapest way to satisfy it is to special-case the suite.
4. **The constitution names outcomes without requiring a procedure.** Article 9 requires the four behaviors to be mutually exclusive but never requires the mapping from pipeline state to behavior to be specified. Article 7 requires deterministic trimming but does not explicitly forbid querying outside the caller's authorized scope. No article governs evaluation-harness integrity. These are genuine gaps, listed in section 6.
5. **Nothing verified the documents' own claims.** The Constitution Check in `plan.md` is hand-written prose produced by the same agent that wrote the plan. It asserted "100% PASS with 0 Violations" while citing articles 13, 14, 15, and 17 with titles that belong to ADRs, not to the constitution. The specification quality checklist certified "testable and unambiguous" for the four unresolved behaviors.

---

## 2. Governance decisions taken on 2026-11-25

These five decisions are now normative. They are recorded in the `## Clarifications` section of `specs/002-query-api/spec.md` and encoded as FR-014, FR-015, and FR-016.

| Decision | Resolution |
| :--- | :--- |
| `deny_access` vs `abstain` | Entitlement-level only. Retrieval is never executed outside the caller's authorized scope, so per-document denial is unknowable by design. `deny_access` is reserved for callers holding no applicable entitlement; every other empty-evidence outcome resolves to a uniform `abstain` that does not reveal whether matching content exists. |
| `clarify` criterion | Initially framed as an RRF score-margin rule; refined on 2026-12-02 (FR-015, ADR 0006, ADR 0007) to two-stage authority: `resolve_behavior()` short-circuits `deny_access` and empty `abstain`, while `GenerationPort` structured synthesis resolves `ground_answer`, irrelevance `abstain`, and conflict `clarify` (preventing false clarifications on RRF score ties). |
| Abstention threshold | None. Fused hybrid scores are ordinal, not calibrated probabilities, so no absolute cut-off applies. Evidence is sufficient when at least one authorized chunk survives trimming. |
| Telemetry identity | The opaque subject identifier, resolved groups, and resolved behavior are recorded. Names, email addresses, raw tokens, and document body text remain prohibited. Requires a constitutional amendment (section 6). |
| Contaminated validation suite | Rotated. Current `val_set` cases move to `dev_set`; replacement cases are authored fresh. |

**Known consequence of the first decision:** every authenticated employee holds at least `all-employees`, so the entitlement branch has no practical trigger in the current corpus. `deny_access` is retained in the enum and the HTTP contract for interface stability, but no production path is expected to emit it today. The five suite cases that currently expect `deny_access` (four in `dev_set`, one in `val_set`) must be changed to expect `abstain`. Security itself is unaffected: the binding guarantee is that `prohibited_doc_ids` never appear in retrieved evidence, and that criterion is unchanged.

---

## 3. What was already corrected (documentation only, no code touched)

All changes below are documentary. The full unit and contract suite (125 tests) passed before and after.

**`specs/002-query-api/spec.md`**
- `Input` field rewritten to remove "or superseded".
- `## Clarifications` section added with the 2026-11-25 session.
- FR-004 now withholds only `archived`.
- FR-009 extended to cover every non-`ground_answer` outcome, not only refusals.
- FR-013 enumerates the audit fields and the prohibited fields.
- FR-014 (current takes precedence over superseded), FR-015 (deterministic precedence rule), FR-016 (no out-of-scope retrieval, no absolute threshold) added.
- Acceptance scenarios reworded: `hr-confidential` replaced with `leadership`; the US3 scenarios now describe entitlement-level denial and the uniform `abstain`.
- Edge cases reworded: superseded versions remain retrievable with current taking precedence; "Operations" replaced with catalog groups.
- SC-003 now measures determinism rather than enumerating behaviors.

**`specs/002-query-api/plan.md`**
- Constitution Check rebuilt against the 16 articles that actually exist; rows for Articles 5, 15, and 16 added; the rows citing 13 as "AI Observability", 14, 15, and 17 removed.
- Summary records the entitlement-level denial consequence and the lifecycle policy.
- Phantom test files (`test_query_domain.py`, `test_query_contracts.py`) removed from the structure; real files listed; `test_behavior_resolution.py` and `src/domain/governance.py` added.
- "100% PASS with 0 Violations" replaced by a complexity table with actual justifications.

**`specs/002-query-api/data-model.md`**
- Qdrant filter changed from excluding `archived` to an allow-list over `status`, so an unrecognized or absent status is withheld rather than admitted.
- `RetrievedChunk` carries all six governance fields; `CallerContext.groups` and `allowed_groups` typed as `IdPGroup`.
- `RetrievalPort.retrieve` documents that implementations must never widen `caller_groups`.
- Section 1.2 added specifying `resolve_behavior()` as the single classification authority.

**`specs/002-query-api/research.md`**
- JWKS discovery described as a deliberate follow-up; the static configured public key described as what Stage B actually does.
- Filter example updated to the allow-list form.
- Evaluation wiring described as targeting the composition root with per-case branching prohibited.
- RAGAS removed from the technology stack and marked as an unimplemented follow-up.

**`specs/002-query-api/tasks.md`**
- T035–T038 rewritten: wiring targets the composition root, the evaluation index is built through the production ingestion path, failures are resolved in `src/`, and the suite rotation is an explicit task. Acceptance is traversal of the production path, not a pass count.
- T039–T041 renumbered (a collision introduced by the new T038) and T040/T041 unchecked.
- T013–T034 added for the requirements that previously had no task at all.
- Prerequisites corrected to Articles 1–16 and ADRs 0003–0017.

**`specs/002-query-api/checklists/requirements.md`** — `## Governance Consistency` section added with the five criteria that would have caught these defects, plus a note recording why.

**`specs/001-document-ingestion/`** — see section 4.

**Structural (applies to future features)**
- `.cursor/skills/speckit-specify/SKILL.md` and `.agents/skills/speckit-specify/SKILL.md`: the generated specification quality checklist now includes a `## Governance Consistency` block.
- `.specify/templates/plan-template.md`: the Constitution Check section now requires enumerating every article from `.specify/memory/constitution.md`, forbids citing non-existent article numbers or reusing ADR numbers, requires `N/A` with a reason instead of omission, and states that a `PASS` without an enforcing mechanism is a `FAIL`.
- `.agents/rules/ignore-eval-secrets.md` and `.cursor/rules/ignore-eval-secrets.mdc`: the line that listed `dev_set` and `val_set` as equally usable for local tuning was replaced; `val_set` is now explicitly a gate that must not be tuned against, and the Cursor copy of the rule was created (it previously existed only under `.agents/`).

---

## 4. Specification 001 is aligned, not ahead

The 001 corrections brought stale documents up to code that was already correct. This was verified directly against `src/`:

| Corrected document claim | Implementation status |
| :--- | :--- |
| `DocId` and `ChunkId` as constrained type aliases | Already present in `src/domain/documents.py` |
| Chunks inherit six governance fields plus `chunk_index`, `text`, `is_tabular` | `GovernedChunk` already declares all of them |
| Payload contains `chunk_id`, `doc_id`, `allowed_groups`, `status`, `department`, `classification`, `chunk_index`, `text`, `is_tabular` | Matches `QdrantStorageAdapter.upsert_chunks` exactly |
| Payload indexes on `doc_id`, `allowed_groups`, `status`, `department`, `classification` | Matches `ensure_collection` exactly |
| Dense vector size derived from the embedder, never hardcoded | `vector_size` is a mandatory constructor argument wired from `EmbedderPort.dimension` |

Documents changed: `spec.md` (FR-007, SC-005, US2 scenario 2), `data-model.md` (typed aliases, dimension-agnostic payload example), `research.md` (configurable dense model, payload list aligned to the contract), `contracts/qdrant-collection.json` (`size` plus a `size_source` field explaining derivation; nothing machine-reads this file), `quickstart.md` (dimension wording, the Spanish-language section translated, `DOC-CORP-004` replaced with `DOC-HR-004` since `CORP` is not a catalog department), `tasks.md` (T024 and T025 no longer assert 1024 dimensions).

**One residual inconsistency in 001:** the `GovernedChunk` class docstring still says the chunk carries "doc_id, allowed_groups, and status inseparably" — three fields, where the model declares six. Cosmetic, listed as remaining work.

---

## 5. Remaining work (remediated 2026-12-01 / 2026-12-02)

All blocking verification barriers, evaluation honesty fixes, and runtime correctness gaps identified in this audit have been remediated across `001` and `002` (remaining items such as `bandit`, `pip-audit`, Spectral CI automation, OTLP exporter wiring, and Jenkins belong to the upcoming observability and CI features per ADRs 0011–0016):

### 5.1 Verification barriers (completed)

- [x] Rule `eval-harness-integrity` in `.agents/rules/` and `.cursor/rules/`.
- [x] Extended `adapter-integration-standards`, `telemetry-and-observability`, and `testing-standards` in `.agents/rules/` and `.cursor/rules/`.
- [x] Copied `ignore-local-notes` into `.cursor/rules/`.
- [x] `strict = true` in `[tool.mypy]` covering `src`, `tests`, `evals`.
- [x] `import-linter` contracts covering `src.domain`, `src.ingestion.pipeline`, `src.orchestration`, and `src.api.routes`/`src.api.schemas`.
- [x] Contract tests: `tests/contract/test_constitution_governance.py`, `test_docker_compose_contracts.py`, `test_eval_harness_integrity.py`, `test_keycloak_realm_contract.py`, and extended `test_openapi_drift.py`.
- [x] `tests/integration` and `evals/runners/test_regression_val.py` wired into `.github/workflows/ci.yml`.
- [x] Pinned image tags (`qdrant/qdrant:v1.20.2`, `quay.io/keycloak/keycloak:26.0`, `ghcr.io/astral-sh/uv:0.6.5`).

### 5.2 Behavior resolution and evaluation honesty (completed)

- [x] T017/T019: `resolve_behavior()` in `src/domain/governance.py` for deterministic pre-synthesis gating (`DENY_ACCESS`, empty `ABSTAIN`, or proceed to synthesis).
- [x] T020: `QueryOrchestrator` and generation adapters aligned (`LiteLLMGenerationAdapter` resolves synthesis-stage `ground_answer`, `abstain`, and `clarify` via structured outputs with verified citations, avoiding false `clarify` on Qdrant RRF score ties).
- [x] T031: `evals/conftest.py` wired to production retrieval and domain entities without fixture branching.
- [x] T032: `scripts/cache_corpus_points.py` builds the cache via `run_ingestion_pipeline` and `QdrantStorageAdapter.ensure_collection`.
- [x] T033: `val_set` rotated (6 fresh cases) and `dev_set` updated (20 cases).

### 5.3 Runtime correctness (specification 002, completed)

- [x] T028: Singletons constructed in FastAPI `lifespan` with OpenTelemetry span/audit logging and credential scrubbing middleware.
- [x] T029: 10-second timeout budget enforced in `src/api/routes/query.py`.
- [x] T030: Consolidated on domain `AuthenticationError`.
- [x] T013: Allow-list lifecycle filter (`status` in `[current, deprecated]`) in `QdrantRetrievalAdapter`.
- [x] XML `<evidence>` delimiter escaping and deterministic citation filtering in `LiteLLMGenerationAdapter`.
- [x] T036 + JWKS/Compose alignment: `QDRANT_COLLECTION` aligned, `OIDCValidatorAdapter` supports Keycloak JWKS (`PyJWKClient`) + static PEM fallback, `docker/keycloak/realm-enterprise.json` imported on startup with password seeding via `scripts/up.sh` + `scripts/seed_keycloak_users.py`, and `.env.example` / `.gitignore` wired cleanly.
- [x] Embedding model identity recorded and verified at startup (`QdrantStorageAdapter` and `QdrantRetrievalAdapter`), and payload indexes created unconditionally on initial collection creation.
- [x] `QdrantStorageAdapter.ensure_collection` tolerates only `409` / already-exists index errors instead of swallowing all exceptions.
- [x] `GovernedChunk` docstring fixed.
- [x] OpenAPI contract (`specs/002-query-api/contracts/openapi.yaml`) includes `GET /healthz`, `HealthResponse`, and `Citation` regex patterns, verified by `test_openapi_drift.py`.

---

## 6. Completed governance and ADR amendments (Constitution v2.1.1)

All constitutional and ADR amendments identified in this audit have been approved and applied:

- **Article 13, MINOR.** Required by the telemetry identity decision. Must state that opaque subject identifiers and resolved group memberships are recorded in audit telemetry, while names, email addresses, raw tokens, and document body text remain prohibited. Without this, FR-013 and Article 13 conflict.
- **Article 9, MINOR.** Two gaps: the mapping from pipeline state to behavior must be specified and deterministic, and evaluation suites must exercise the production composition root with the gating suite never used for tuning.
- **Article 7, MINOR.** State explicitly that retrieval, counting, and existence checks are never executed outside the caller's authorized scope, for any purpose including outcome classification.
- **Article 10, MINOR.** Require that the embedding model identity be recorded with the collection and verified before querying it.
- **PATCH.** The sync impact report at the top of the file is itself stale: it places the container-packaging article under "Observability", its article numbering no longer matches the body, and it still carries a "Follow-up TODOs" line for work that is done.

Candidate ADR amendments, which do not require the constitutional gate but should accompany the above:

- **ADR 0009** — record the trust-boundary invariant and, in Alternatives Considered, that an unfiltered or count-only authorization probe was evaluated and rejected as a lateral channel. This is the single genuinely architectural decision in the set; it fixes the `RetrievalPort` contract permanently.
- **ADR 0007** — record where behavior resolution lives and whether ambiguity detection adds a pipeline stage inside the 10-second budget.
- **ADR 0006** — record whether the fused relevance score may cross the port boundary as a decision input. ADR 0006 currently scopes itself out of this question.

A new ADR was considered and rejected: these concerns already have owners, and a new document would become a second place for the same rule to drift.
