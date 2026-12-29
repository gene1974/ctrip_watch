from datetime import timedelta
import copy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import watch
from sample_fares import sample_page

now = watch.datetime.combine(watch.OUTBOUND.day - timedelta(days=11), watch.datetime.min.time(), watch.ZONE).replace(hour=13)


@pytest.fixture
def data():
    html = sample_page(watch.OUTBOUND)
    assert watch.parse(html, now)[0]["flight"] == "MU1001"
    state = json.JSONDecoder().raw_decode(html.split("window.__INITIAL_STATE__=")[1])[0]
    return state["listData"]


def test_filter(data):
    rows = watch.offers(data, now)
    assert len(rows) == 4 and rows[0]["price"] == 1500
    assert all("06:00" <= f["depart"] < "12:00" for f in rows)
    assert "day-10.html" in watch.page_url(now + timedelta(days=1))
    later = (now + timedelta(days=11)).replace(hour=9)
    assert all(r["depart"] > "09:00" for r in watch.offers(data, later))
    data["ddate"] = "invalid"
    with pytest.raises(ValueError):
        watch.offers(data, now)


def test_reject_bad_data(data):
    row = next(r for r in data["flights"] if r["dfltnoFlgno"] == "MU1001")
    for field, value in [("isContainsTax", False), ("currency", "HKD"), ("specialChannelPrice", True),
                         ("price", 0), ("className", "商务舱")]:
        invalid = copy.deepcopy(row)
        invalid["policy"][field] = value
        with pytest.raises(ValueError):
            watch.offers(dict(data, flights=[invalid]), now)
    row["flightItem"]["flights"][0]["stops"] = ["X"]
    with pytest.raises(ValueError):
        watch.offers(dict(data, flights=[row]), now)
    with pytest.raises(ValueError):
        watch.parse("whaleguard blockId", now)


def test_alerts(data):
    send = Mock()
    state = dict(notified_low=1650)
    rows = watch.offers(data, now)
    watch.process(state, now, rows[2:], send)
    assert not send.called
    watch.process(state, now, rows, send)
    watch.process(state, now, rows, send)
    assert send.call_count == 1
    rows[0]["price"] -= 1
    with pytest.raises(RuntimeError):
        watch.process(state, now, rows, Mock(side_effect=RuntimeError))
    assert state["notified_low"] == 1500
    watch.process(state, now, rows, send)
    assert send.call_count == 2


def test_notification_format_and_rolling_low(data):
    rows = watch.offers(data, now)
    quote = rows[0]
    quote["price"] = 1450
    send = Mock()
    state = {"baseline": 1650, "notified_low": 1500}
    when = now.replace(hour=15, minute=55)
    watch.process(state, when, rows, send)
    send.assert_called_once_with(
        f"[{watch.OUTBOUND.title}] ￥1450 [东方航空 08:15]",
        f"东方航空 大兴 08:15 → 香港T1  ¥1450   MU1001\n\n"
        f"此前最低：¥1500。\n采集时间：{when:%m-%d %H:%M} 携程手机版",
        True,
    )
    quote["price"] = 1400
    watch.process(state, when, rows, send)
    assert "此前最低：¥1450。" in send.call_args.args[1]


def test_no_message_on_repeated_failures(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["watch.py"])
    clock = Mock()
    clock.now.return_value = now
    monkeypatch.setattr(watch, "datetime", clock)
    monkeypatch.setattr(watch, "fetch", Mock(side_effect=ValueError("no valid price")))
    send = Mock()
    monkeypatch.setattr(watch, "notify", send)
    for _ in range(5):
        with pytest.raises(ValueError):
            watch.main()
    assert json.loads(watch.STATE.read_text())["failures"] == 5
    send.assert_not_called()


def test_filter_and_rebase(data):
    rows = watch.offers(data, now)
    uo = dict(rows[0], flight="UO1000", price=500, airline="香港快运航空")
    assert watch.excluded("UO999", "other")
    assert watch.excluded("XX999", "香港快运航空")
    assert watch.excluded("XX999", "HK Express")
    assert not watch.excluded("HX305", "香港航空")
    state = {"baseline": 500, "notified_low": 500, "latest": [uo, *rows]}
    earlier = [dict(q, price=q["price"] - 1) for q in rows]
    watch.rebase(state, [{"quotes": [uo, *earlier]}, {"quotes": state["latest"]}], watch.INBOUND)
    assert state["baseline"] == state["notified_low"] == 1499
    assert state["cx_low"] == 2199
    assert state["latest"] == rows


def test_cathay_only_and_combined(data):
    rows = watch.offers(data, now)
    state = {"notified_low": 1500}
    send = Mock()
    others = [q for q in rows if not watch.is_cathay(q)]
    watch.process(state, now, others, send)
    assert "cx_low" not in state
    watch.process(state, now, rows, send)
    assert state["cx_low"] == 2200
    send.assert_not_called()
    cx = next(q for q in rows if q["flight"] == "CX1004")
    cx["price"] = 2000
    watch.process(state, now, rows, send)
    send.assert_called_once()
    assert "国泰新低" in send.call_args.args[0]
    body = send.call_args.args[1]
    assert "国泰此前最低：¥2200。" in body
    assert "本次航线最低：¥1500，国泰最低：¥2000。" in body.splitlines()
    assert state["notified_low"] == 1500
    watch.process(state, now, others, send)
    cx["price"] = 2100
    watch.process(state, now, rows, send)
    assert state["cx_low"] == 2000
    send.assert_called_once()
    cx["price"] = 1400
    watch.process(state, now, rows, send)
    watch.process(state, now, rows, send)
    assert send.call_count == 2
    assert state["notified_low"] == state["cx_low"] == 1400
    assert "航线及国泰新低" in send.call_args.args[0]
    assert "国泰此前最低：¥2000" in send.call_args.args[1]
    assert "本次航线最低：¥1400，国泰最低：¥1400。" in send.call_args.args[1].splitlines()


def test_separate_drops_retry_independently(data):
    rows = watch.offers(data, now)
    state = {"notified_low": 1600, "cx_low": 2300}
    send = Mock(side_effect=[RuntimeError("timeout"), None, None])
    with pytest.raises(RuntimeError):
        watch.process(state, now, rows, send)
    assert send.call_count == 2
    assert state["notified_low"] == 1600 and state["cx_low"] == 2200
    watch.process(state, now, rows, send)
    assert send.call_count == 3
    assert state["notified_low"] == 1500


def test_overnight_non_express():
    before = watch.datetime.combine(watch.INBOUND.day - timedelta(days=1), watch.datetime.min.time(), watch.ZONE)
    html = sample_page(watch.INBOUND)
    data = json.JSONDecoder().raw_decode(html.split('window.__INITIAL_STATE__=')[1])[0]["listData"]
    row = next(r for r in data["flights"] if r["dfltnoFlgno"] == "UO1000")
    leg = row["flightItem"]["flights"][0]
    leg.update(flightNo="HX999", airline={"name": "香港航空", "code": "HX"})
    assert watch.offers(data, before, watch.INBOUND)[0]["next_day"] is True
    leg["sharedFlightNo"] = "UO1000"
    assert watch.offers(data, before, watch.INBOUND)[0]["price"] == 1200
