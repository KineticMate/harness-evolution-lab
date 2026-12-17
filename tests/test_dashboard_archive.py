import pytest

from hel.core.util import read_json, write_json
from hel.dashboard.store import _read_report


@pytest.mark.parametrize("release", [False, True])
def test_legacy_strata_are_removed_only_from_in_memory_display(tmp_path, release):
    path = tmp_path / "report.json"
    raw = {
        "per_stratum": {"hidden": {}},
        "per_task": [{"stratum": "hidden", "id": "a"}],
        "unknown": 1,
    }
    source = {"holdout": raw} if release else raw
    write_json(path, source)
    normalized = _read_report(path, release=release)
    report = normalized["holdout"] if release else normalized
    assert report == {"per_task": [{"id": "a"}], "unknown": 1}
    assert read_json(path) == source


def test_payload_structure_hides_numeric_and_dynamic_customer_ids():
    from hel.dashboard.site import _display_payload

    assert _display_payload({"customer-123": 984312}) == {"fields_redacted": 1}
    assert _display_payload(984312) == "[redacted value]"
