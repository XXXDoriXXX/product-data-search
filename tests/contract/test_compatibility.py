import copy
import json

import pytest

from tests.contract.compatibility import broken_clients
from tests.contract.schemas import BASELINE, current_interface


def test_services_built_for_the_live_api_keep_working() -> None:
    assert broken_clients(json.loads(BASELINE.read_text()), current_interface()) == []


@pytest.mark.parametrize(
    ("section", "change", "problem"),
    [
        ("answer", lambda s: s["properties"].pop("offers"), "offers is gone"),
        ("answer", lambda s: s["required"].remove("trace_id"), "trace_id may now be missing"),
        ("body", lambda s: s["properties"].pop("model"), "model is gone"),
        ("body", lambda s: s.setdefault("required", []).append("city"), "city is now required"),
    ],
)
def test_a_change_that_would_break_a_service_is_reported(section: str, change: object, problem: str) -> None:
    old = json.loads(BASELINE.read_text())
    new = copy.deepcopy(old)
    offers = new["api"]["POST /v1/find_offers"]
    assert callable(change)
    change(offers["responses"]["200"] if section == "answer" else offers["body"])
    [found] = broken_clients(old, new)
    assert problem in found
