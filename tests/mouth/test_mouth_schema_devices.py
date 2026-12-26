"""The schema's device entry holds the keys `--standing` writes, plus `routes`."""
import json
from pathlib import Path

from mouth import standing

SCHEMA = Path(__file__).resolve().parents[2] / "settings" / "mouth.schema.json"


def _device():
    s = json.loads(SCHEMA.read_text())
    return s["properties"]["devices"]["additionalProperties"]


def test_device_keys_are_standing_keys_plus_routes():
    assert set(_device()["properties"]) == set(standing.KEYS) | {"routes"}


def test_routes_hold_the_two_routes_and_the_barge_keys():
    routes = _device()["properties"]["routes"]
    assert routes["additionalProperties"] is False
    assert set(routes["properties"]) == {"headphones", "speaker"}
    for r in routes["properties"].values():
        assert r["additionalProperties"] is False
        assert set(r["properties"]) == set(standing.BARGE_KEYS)
