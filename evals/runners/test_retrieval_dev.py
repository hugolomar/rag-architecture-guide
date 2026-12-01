"""Development suite: 20 cases for local iteration.

Every case exercises the production composition root via ``retrieve_fn`` and
``generate_fn``. Do not point this module at the protected suite.
"""

from collections.abc import Callable
from typing import Any

import pytest

from evals.harness import load_dev_suite, parametrize_suite, run_evaluation_case


@pytest.mark.parametrize("case", parametrize_suite(load_dev_suite(), pytest.mark.dev))
def test_dev_case(
    case: dict[str, Any],
    retrieve_fn: Callable[[str, str, int], dict[str, Any]],
    generate_fn: Callable[[str, list[str], str], dict[str, Any]],
) -> None:
    """Score one development case through the phases its ``target_stage`` selects."""
    run_evaluation_case(case, retrieve_fn, generate_fn)
