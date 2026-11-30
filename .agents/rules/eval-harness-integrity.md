# Evaluation Harness Integrity Standards

This rule governs the authoring, maintenance, and wiring of evaluation harnesses and fixtures across `evals/**` and `src/**`.

## Core Principle: No Data Leakage and No Wiring Heuristics

The evaluation harness evaluates the genuine production runtime. It must never compensate for missing, incomplete, or failing production logic by introducing heuristics, bypasses, or test-specific shortcuts in test wiring or fixtures.

## Mandatory Invariants

### 1. Harness Wiring Adapts Shapes Only
Fixtures connecting datasets to system interfaces (such as `evals/conftest.py`) must only adapt input and output data structures.
- **Forbidden**: Branching on query text, suite keywords, test case identifiers, or document identifiers.
- **Forbidden**: Hardcoded string matching (e.g. `if "ceph" in query:` or `if "breach notification" in query:`).
- **Forbidden**: Re-implementing access control, lifecycle sorting, ambiguity detection, or behavior resolution in the test harness.

### 2. No Lateral Authorization Probing
- Fixtures and test adapters must never execute queries with widened permissions (e.g. `ALL_GROUPS`, root, or admin groups) to infer whether a document exists or whether an unauthorized document would have matched.
- Inquiries must execute solely against the caller's actual, verified security context (`ugroups`), adhering strictly to Article 7 (Zero-Trust & Deterministic Trimming).

### 3. Target the Composition Root
- Evaluation fixtures must wire directly into the production composition root (or production pipeline orchestrator) using real domain ports and production adapters.
- Fixtures must not assemble bespoke mini-pipelines that bypass production guards, telemetry, or domain validation.

### 4. Scorer Exemption
- Metric scorers and harness assertors (e.g. `evals/harness.py`, `evals/runners/`) are explicitly exempt from this rule: they are required to inspect test case definitions, gold labels, and expected outputs to compute correctness metrics.

### 5. Dataset Secrecy & Gate Honesty
- Fixtures and implementation code must not contain dataset query fragments or document ID constants drawn from `evals/suites/`.
- Expect suites to fail if the runtime does not yet implement a behavior. Never patch the harness to force tests to pass.
