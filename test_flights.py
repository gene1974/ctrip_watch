import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
import flights as f
import watch as w
from sample_fares import sample_page


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = datetime(2030, 2, 1, 10, tzinfo=w.ZONE)
    req = dict(op="add", src="BJS", dst="HKG", date="2030-03-01", start=6, end=12, cadence=3)
    route, _ = f.parse_request(req, now)
    monkeypatch.setattr(w, "fetch", Mock(return_value=w.parse(sample_page(route), now, route)))
    monkeypatch.setattr(w, "notify", Mock())
    monkeypatch.setattr(f.subprocess, "run", Mock())
    return req, now


def test_add_schedule_alert_cancel(monitor):
    req, now = monitor
    key = f.api(req, now)["id"]
    assert not w.notify.called
    cfg = json.loads(f.INDEX.read_text())[key]
    assert 3*3600-600 <= cfg["due"]-now.timestamp() <= 3*3600+600
    with pytest.raises(f.Invalid):
        f.api(dict(req, cadence=1), now)
    f.poll(now)
    assert w.fetch.call_count == 1
    assert f"cathay@{key}.service" in f.subprocess.run.call_args.args[0]
    w.fetch.return_value[0]["price"] -= 1
    f.poll(now + timedelta(hours=4))
    w.notify.assert_called_once()
    before = (f.ROOT / key / "state.json").read_text()
    assert len((f.ROOT / key / "history.jsonl").read_text().splitlines()) == 2
    f.api(dict(op="cancel", id=key), now)
    f.poll(now + timedelta(hours=10))
    assert (f.ROOT / key / "state.json").read_text() == before
    assert json.loads(f.INDEX.read_text()) == {}


def test_reject_and_recheck(monitor):
    req, now = monitor
    for invalid in [dict(dst="BJS"), dict(dst=".."), dict(start=True), dict(end=6),
                    dict(cadence=0), dict(date="2030-02-30"), dict(date="2030-02-01", end=9)]:
        with pytest.raises(f.Invalid):
            f.api(dict(req, **invalid), now)
    w.fetch.side_effect = ValueError()
    with pytest.raises(f.Invalid):
        f.api(req, now)
    assert not f.INDEX.exists()
    w.fetch.side_effect = None
    key = f.api(req, now)["id"]
    w.fetch.side_effect = ValueError()
    f.poll(now + timedelta(hours=5))
    state = json.loads((f.ROOT / key / "state.json").read_text())
    assert state["failures"] == 1 and state["notified_low"] == 1500
    w.fetch.side_effect = lambda *_: f.api(dict(op="cancel", id=key), now)
    f.poll(now + timedelta(hours=10))
    assert not w.notify.called
    assert not json.loads(f.INDEX.read_text())


def test_xian_mobile_code(monitor):
    req, now = monitor
    assert w.CITIES["XIY"] == "西安" and "SIA" not in w.CITIES
    for src, dst in [("SZX", "SIA"), ("SIA", "SZX"), ("SZX", "XIY")]:
        route, _ = f.parse_request(dict(req, src=src, dst=dst), now)
        pair = "SZX-XIY" if src == "SZX" else "XIY-SZX"
        assert route.domestic and pair in w.page_url(now, route)
        assert pair.lower() in route.booking_url
    with pytest.raises(f.Invalid):
        f.parse_request(dict(req, src="SIA", dst="XIY"), now)


def test_price_basis_and_airport(monitor):
    req, now = monitor
    route, _ = f.parse_request(dict(req, dst="SHA"), now)
    data = json.JSONDecoder().raw_decode(sample_page(route).split("window.__INITIAL_STATE__=")[1])[0]["listData"]
    data["routeType"] = 1
    for row in data["flights"]:
        row["flightItem"]["flights"][0]["aport"] = dict(code="PVG", cityCode="SHA", name="浦东", terminal="T2")
        row["policy"]["isContainsTax"] = False
    quote = w.offers(data, now, route)[0]
    assert quote["destination"] == "浦东T2"
    assert "票面价" in w.format_alert(route, quote, 1600, now)[1]
    assert not route.cathay_default
    data["routeType"] = 2
    with pytest.raises(ValueError):
        w.offers(data, now, route)
