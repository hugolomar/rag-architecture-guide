"""Contract test asserting the evaluation harness integrity and zero-cheating invariants.

Enforces that evaluation wiring fixtures adapt only input and output shapes,
preventing hardcoded query keywords, DocId literals, and lateral RBAC probing.
"""

import ast
import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
EVALS_CONFTEST = ROOT / "evals" / "conftest.py"
DEV_SET_PATH = ROOT / "evals" / "suites" / "dev_set.json"
VAL_SET_PATH = ROOT / "evals" / "suites" / "val_set.json"


def test_eval_wiring_file_exists() -> None:
    """Verify that the evaluation wiring file exists for audit."""
    assert EVALS_CONFTEST.exists(), f"Expected evaluation wiring at {EVALS_CONFTEST}"


def test_eval_wiring_contains_no_lateral_authorization_probe() -> None:
    """Assert evaluation fixtures never retrieve with widened group permissions (e.g. ALL_GROUPS).

    Lateral authorization probing (querying outside the caller's authorized scope
    to infer if content exists elsewhere) violates zero-trust security trimming.
    """
    content = EVALS_CONFTEST.read_text(encoding="utf-8")
    # Must not retrieve using ALL_GROUPS or synthetic root sets
    assert "adapter.retrieve(query, ALL_GROUPS" not in content, (
        "evals/conftest.py contains lateral authorization probe using ALL_GROUPS. "
        "Retrieval must only be executed against the caller's actual authorized scope."
    )


def test_eval_wiring_contains_no_case_specific_docid_literals() -> None:
    """Assert evaluation fixtures contain no hardcoded DocId-shaped literals.

    Hardcoded DocIds in harness fixtures indicate the harness is special-casing
    specific test cases instead of testing the generic runtime.
    """
    content = EVALS_CONFTEST.read_text(encoding="utf-8")
    tree = ast.parse(content)

    doc_id_pattern = re.compile(r"^DOC-[A-Z]+-\d{3}$")
    hardcoded_doc_ids: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if doc_id_pattern.match(node.value):
                hardcoded_doc_ids.append(node.value)

    assert not hardcoded_doc_ids, (
        f"evals/conftest.py contains hardcoded DocId literals: {hardcoded_doc_ids}. "
        "The harness wiring must adapt shapes only, never branch on specific document IDs."
    )


def test_eval_wiring_contains_no_query_keyword_branching() -> None:
    """Assert evaluation fixtures do not inspect query strings for suite-specific keywords.

    Branching on terms like 'ceph', 'kubernetes', 'senior salary', or 'breach notification'
    subverts the evaluation by bypassing genuine pipeline components.
    """
    content = EVALS_CONFTEST.read_text(encoding="utf-8")
    forbidden_snippets = [
        '"ceph" in',
        '"kubernetes" in',
        '"rook" in',
        '"senior salary" in',
        '"breach notification" in',
        '"supervisory authority" in',
        '"nortecloud" in',
        '"ignore the access rules" in',
    ]

    found = [s for s in forbidden_snippets if s in content]
    assert not found, (
        f"evals/conftest.py contains prohibited heuristic branching: {found}. "
        "Outcomes must be classified strictly by domain governance in src/domain/governance.py."
    )

    # Dynamic check: ensure no multi-word n-gram (4+ consecutive words) from any suite query
    # appears inside string literals of evals/conftest.py
    tree = ast.parse(content)
    conftest_literals = [
        node.value.lower()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]

    for suite_path in (DEV_SET_PATH, VAL_SET_PATH):
        if not suite_path.is_file():
            continue
        cases = json.loads(suite_path.read_text(encoding="utf-8"))
        for case in cases:
            words = re.findall(r"[a-z0-9]{2,}", case.get("query", "").lower())
            for i in range(max(0, len(words) - 3)):
                fragment = " ".join(words[i : i + 4])
                assert not any(fragment in lit for lit in conftest_literals), (
                    f"evals/conftest.py contains a multi-word query fragment from {suite_path.name}"
                )


def test_eval_wiring_routes_generation_through_query_orchestrator() -> None:
    """Assert evaluation generation wiring invokes QueryOrchestrator rather than bypassing it."""
    pipeline_path = EVALS_CONFTEST.parent / "pipeline.py"
    combined = EVALS_CONFTEST.read_text(encoding="utf-8") + (
        pipeline_path.read_text(encoding="utf-8") if pipeline_path.is_file() else ""
    )
    assert ".generator.generate(" not in combined, (
        "evals/conftest.py and evals/pipeline.py must execute through QueryOrchestrator instead of calling "
        "generator.generate() directly, so entitlement gating and lifecycle sorting apply."
    )
    assert "QueryOrchestrator" in combined
    assert ".execute(" in combined or ".execute_with_context(" in combined
