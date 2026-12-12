"""A fixed independent comparator and names for existing daily research archives."""

from unittest.mock import Mock

import pytest
from test_quant_lab_api import SPEC, lab  # noqa: F401
from test_quant_lab_engine import _bars

from app.custom.quant_lab import engine, service


def test_batch_names_and_read_only_comparison(lab):  # noqa: F811
    client, repo, _ = lab
    first = client.post("run", json=SPEC).raise_for_status().json()
    second = client.post("run", json={**SPEC, "symbol": "600001.SH"}).raise_for_status().json()
    archive = service._file(repo, first["id"])
    before = archive.read_bytes()
    assert first["name"] and second["name"]
    repo.get_name_map = Mock(return_value={SPEC["symbol"]: "示例指数基金"})
    items = client.get("history").raise_for_status().json()["items"]
    assert {i["symbol"]: i["name"] for i in items} == {
        SPEC["symbol"]: "示例指数基金",
        "600001.SH": "",
    }
    repo.get_name_map.assert_called_once()
    assert set(repo.get_name_map.call_args.args[0]) == {SPEC["symbol"], "600001.SH"}
    current = client.get("records/" + first["id"]).raise_for_status().json()
    assert current["name"] == "示例指数基金"
    assert current["comparison"] == first["comparison"]
    assert current["test"] == first["test"] and current["trials"] == first["trials"]
    assert len(current["comparison"]["defensive"]["curve"]) == current["test"]["days"]
    assert "comparison" not in service.read(repo, first["id"])
    assert archive.read_bytes() == before
    repo.get_name_map.side_effect = OSError("unavailable")
    assert all(not i["name"] for i in client.get("history").json()["items"])
    assert client.get("records/" + first["id"]).json()["test"] == first["test"]


def test_fixed_mode_tracks_without_reselection(lab):  # noqa: F811
    from datetime import timedelta

    client, repo, clock = lab
    result = client.post("run", json={**SPEC, "mode": "defensive"}).raise_for_status().json()
    assert len(result["trials"]) == 1 and result["trials"][0]["family"] == "defensive"
    assert result["comparison"]["defensive"]["net"] == result["test"]["net"]
    assert result["comparison"]["half_hold"] == result["test"]["baseline"]
    assert result["comparison"]["held_days"] == result["comparison"]["defensive"]["held_days"]
    clock.now += timedelta(days=10)
    next_day = client.post("records/" + result["id"] + "/observe").raise_for_status().json()
    assert next_day["forward"]["first"] > result["test"]["last"]
    assert next_day["comparison"] == result["comparison"]
    assert next_day["test"] == result["test"]
    assert service.read(repo, result["id"])["spec"]["mode"] == "defensive"


def test_defensive_signal_previous_close_only_and_cost_inclusive_limit():
    spec = {"symbol": "510300.SH", "asset": "etf", "capital": 10_010}
    rising = [round(9.2 + i * 0.02, 3) for i in range(40)]
    bars = _bars([*rising, 9.5, 9.6], opens=[*rising, 10.0, 9.6])
    result = engine.simulate(bars, 40, ("defensive", 20), spec)
    entry, exit_ = result["fills"]
    assert entry["signal"] == bars[39]["time"]
    assert entry["day"] == bars[40]["time"] and exit_["day"] == bars[41]["time"]
    assert entry["price"] * entry["qty"] + entry["fee"] <= spec["capital"] / 2
    assert entry["qty"] == 400
    assert result["pairs"] == 1
    assert engine.simulate(bars[:-1], 40, ("defensive", 20), spec)["fills"] == [entry]


def test_predeclared_control_is_not_selected_on_training_trades(lab, monkeypatch):  # noqa: F811
    client, _, _ = lab
    monkeypatch.setattr(engine, "signal", lambda _c, family, _w, _q: family == "hold")
    r = client.post("run", json={**SPEC, "mode": "defensive"}).raise_for_status().json()
    assert not r["trials"][0]["eligible"]
    assert r["status"] == "insufficient" and r["test"]["pairs"] == 0
    assert r["comparison"]["held_days"] == 0
    assert client.post("run", json=SPEC).json()["test"] is None


@pytest.mark.parametrize("closes", [[10.0] * 45, [10 - i * 0.02 for i in range(45)]])
def test_cash_during_flat_or_falling_market(closes):
    spec = {"symbol": "510300.SH", "asset": "etf", "capital": 10000}
    bars = _bars(closes)
    result = engine.simulate(bars, 40, ("defensive", 20), spec)
    assert not result["fills"] and result["net"] == 0 and result["win_rate"] is None
    assert not engine.signal([11.0] * 20 + [9.7] * 4 + [11.2], "defensive", 20, False)
    assert not engine.signal([11.0] * 5 + [10.0] * 15 + [10.2] * 5, "defensive", 20, False)
