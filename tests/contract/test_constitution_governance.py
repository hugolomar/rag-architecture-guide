"""Contract test verifying repository constitution governance and amendment integrity.

Verifies constitution document integrity, synchronization impact reports,
and semantic versioning metadata prior to merges.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

CONSTITUTION_PATH = Path(".specify/memory/constitution.md")


# ==============================================================================
# Constitution File Integrity & Fixture Setup
# ==============================================================================


@pytest.fixture(scope="module")
def constitution_content() -> str:
    """Load constitution content once for all governance tests."""
    assert CONSTITUTION_PATH.exists(), f"Constitution file {CONSTITUTION_PATH} is missing"
    content = CONSTITUTION_PATH.read_text(encoding="utf-8")
    assert len(content.strip()) > 0, "Constitution file cannot be empty"
    return content


def test_constitution_file_not_empty(constitution_content: str) -> None:
    """Verify that the constitution file is non-empty."""
    assert len(constitution_content.strip()) > 0, "Constitution file cannot be empty"


# ==============================================================================
# Versioning & Sync Impact Report Governance
# ==============================================================================


def test_constitution_sync_impact_report_present(constitution_content: str) -> None:
    """Verify that constitution has an up-to-date SYNC IMPACT REPORT header."""
    assert "SYNC IMPACT REPORT" in constitution_content, (
        "Constitution missing mandatory 'SYNC IMPACT REPORT' header comment"
    )

    version_change_match = re.search(
        r"Version change:\s*([^\s]+)\s*->\s*([^\s]+)", constitution_content
    )
    assert version_change_match is not None, (
        "SYNC IMPACT REPORT missing valid 'Version change: <old> -> <new>' declaration"
    )

    target_version = version_change_match.group(2)
    assert re.match(r"^\d+\.\d+\.\d+$", target_version), (
        f"Target version '{target_version}' in SYNC IMPACT REPORT must follow SemVer"
    )


def test_constitution_version_footer_matches_sync_report(constitution_content: str) -> None:
    """Verify that the footer **Version** matches the SYNC IMPACT REPORT target version."""
    version_change_match = re.search(
        r"Version change:\s*([^\s]+)\s*->\s*([^\s]+)", constitution_content
    )
    assert version_change_match is not None
    target_version = version_change_match.group(2)

    footer_match = re.search(r"\*\*Version\*\*:\s*([^\s|]+)", constitution_content)
    assert footer_match is not None, "Constitution footer missing '**Version**: X.Y.Z'"
    footer_version = footer_match.group(1).strip()

    assert footer_version == target_version, (
        f"Constitution version mismatch: SYNC IMPACT REPORT targets '{target_version}' "
        f"but footer declares '{footer_version}'"
    )

    last_amended_match = re.search(
        r"\*\*Last Amended\*\*:\s*(\d{4}-\d{2}-\d{2})", constitution_content
    )
    assert last_amended_match is not None, (
        "Constitution footer missing valid '**Last Amended**: YYYY-MM-DD'"
    )


# ==============================================================================
# Mandatory Governance Articles Verification (Articles 15-16)
# ==============================================================================


@pytest.mark.parametrize(
    "required_article",
    [
        "Article 15 — Supremacy",
        "Article 16 — Amendment procedure, versioning, and compliance",
    ],
)
def test_constitution_governance_articles_intact(
    constitution_content: str, required_article: str
) -> None:
    """Verify that foundational Governance articles (Articles 15-16) are present."""
    assert required_article in constitution_content, (
        f"Constitution missing required governance clause: '{required_article}'"
    )


# ==============================================================================
# Plan Constitution Check Integrity (Zero-Hallucination Gate)
# ==============================================================================


def test_plan_constitution_checks_reference_valid_articles(
    constitution_content: str,
) -> None:
    """Assert every article cited in any plan.md Constitution Check exists in the constitution.

    Guards against LLM drift where Architecture Decision Records (ADRs) or imaginary
    article numbers are cited as constitutional mandates.
    """
    valid_articles = {
        int(match.group(1)) for match in re.finditer(r"### Article (\d+) —", constitution_content)
    }
    assert valid_articles, "No valid articles found in constitution.md"

    specs_dir = Path("specs")
    if not specs_dir.exists():
        return

    plan_files = list(specs_dir.glob("*/plan.md"))
    assert plan_files, "Expected at least one plan.md file under specs/"

    for plan_path in plan_files:
        plan_text = plan_path.read_text(encoding="utf-8")
        # Match table rows citing articles like "| **Article 1 (...)** |" or "| Article 1 |"
        cited_articles = [
            int(match.group(1))
            for match in re.finditer(
                r"\|\s*\*{0,2}Article\s+(\d+)(?:\s+[—–\-(].*?)?\*{0,2}\s*\|",
                plan_text,
                re.IGNORECASE,
            )
        ]

        for cited_num in cited_articles:
            assert cited_num in valid_articles, (
                f"{plan_path} cites non-existent Article {cited_num} in Constitution Check. "
                f"Valid articles defined in constitution.md are: {sorted(valid_articles)}. "
                "Ensure ADR numbers are not being conflated with constitutional articles."
            )
