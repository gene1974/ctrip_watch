from datetime import date, timedelta
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest
import hotels as h


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "DATA", tmp_path)
    db = h.database()
    start = date.fromisoformat(h.today()) + timedelta(days=9)
    q = h.criteria(dict(city="示例城市", keyword="示例酒店", start=str(start),
                        end=str(start+timedelta(days=2)), adults=2, kids=[6]))
    yield db, q
    db.close()


def sample(q, price="1000.00", tax="100", hid="43210"):
    query = urlencode(dict(hotelid=hid, adult=q["adults"], crn=1, children=len(q["kids"]),
                           checkIn=q["start"], checkOut=q["end"], curr="CNY", highlight=101))
    return dict(hotelId=hid, name=dict(display="示例酒店"), location=dict(cityName="示例城市"),
                availability=dict(status="AVAILABLE"),
                prices=dict(currency="CNY", dayCount=2, stayTotalWithTax=dict(amount=price),
                            stayTotalBeforeTax=dict(amount="900.00"), taxes=dict(stayTotal=tax)),
                actions=dict(targetLink=dict(online="https://hk.trip.com/hotels/detail?"+query)))


def subscribe(db, q, monkeypatch):
    monkeypatch.setattr(h, "trip", lambda *args: dict(hotels=[sample(q)], pagination=dict(totalCount=1)))
    search = h.api(db, dict(op="search", query=q))
    token = search["hits"][0]["token"]
    for _ in range(2):
        data = h.api(db, dict(op="add", token=token, price=1))
        assert len(data["items"]) == 1 and data["items"][0]["low"] == 100000
    return data["items"][0]["id"]


def due(db, monkeypatch, result, send):
    db.execute("UPDATE subscriptions SET due=1")
    db.commit()
    row = db.execute("SELECT * FROM subscriptions").fetchone()
    monkeypatch.setattr(h, "trip", Mock(return_value=dict(hotels=result)))
    tick = db.execute("SELECT max(t) FROM samples").fetchone()[0] + 21000
    monkeypatch.setattr(h.time, "time", lambda: tick)
    h.check(db, row, send)
    return h.board(db)["items"][0]


def test_drop_only_and_cancel(setup, monkeypatch):
    db, q = setup
    key = subscribe(db, q, monkeypatch)
    send = Mock()
    lower = sample(q, "999.99", "99.99")
    assert due(db, monkeypatch, [sample(q)], send)["status"] == "ok"
    assert due(db, monkeypatch, [sample(q, "930", "30", "12")], send)["status"] == "missing"
    assert due(db, monkeypatch, [], send)["points"][-1][1] is None
    send.assert_not_called()
    assert due(db, monkeypatch, [lower], send)["low"] == 99999
    assert due(db, monkeypatch, [lower], send)["low"] == 99999
    send.assert_called_once()
    assert send.call_args.args[2] == 100000
    row = db.execute("SELECT * FROM subscriptions").fetchone()
    assert not h.api(db, dict(op="cancel", id=key))["items"]
    h.check(db, row, send)
    assert not h.board(db)["items"]
    assert not db.execute("SELECT * FROM samples").fetchall()
    send.assert_called_once()


def test_failed_notification_and_expiry(setup, monkeypatch):
    db, q = setup
    subscribe(db, q, monkeypatch)
    send = Mock(side_effect=[TimeoutError, None])
    lower = sample(q, "990.00", "90")
    failed = due(db, monkeypatch, [lower], send)
    assert failed["status"] == "push_failed" and failed["low"] == 100000
    assert due(db, monkeypatch, [lower], send)["low"] == 99000
    assert send.call_count == 2
    monkeypatch.setattr(h, "today", lambda: q["end"])
    expired = h.api(db, {"op": "list"})["items"][0]
    assert expired["due"] is None and expired["status"] == "expired"


def test_matching(setup):
    _, q = setup
    for k, v in [("currency", "USD"), ("dayCount", 1), ("taxes", dict(stayTotal="0"))]:
        hotel = sample(q)
        hotel["prices"][k] = v
        assert not h.offer(hotel, q)
    assert not h.offer(sample(q), dict(q, adults=1))
    assert not h.offer(sample(q), dict(q, kids=[]))
    assert not h.offer(sample(q), dict(q, start=q["end"]))
    assert not h.offer(sample(q), dict(q, cancel=True))
    assert not h.offer(sample(q), dict(q, meal="two"))
    hotel = sample(q)
    hotel["actions"]["targetLink"]["online"] = hotel["actions"]["targetLink"]["online"].replace("hk.trip.com", "other.example")
    assert not h.offer(hotel, q)
    for params in [dict(adults=0), dict(kids=[18]), dict(city=""), dict(end=q["start"])]:
        with pytest.raises(h.InputError):
            h.criteria(dict(q, **params))


def test_bad_token_and_unique_filters(setup, monkeypatch):
    db, q = setup
    subscribe(db, q, monkeypatch)
    with pytest.raises(h.InputError):
        h.api(db, dict(op="add", token="nonexistent"))
    hotel = sample(q)
    hotel["labels"] = [dict(kind="CANCELLATION_POLICY", text="免費取消")]
    monkeypatch.setattr(h, "trip", lambda *args: dict(hotels=[hotel], pagination=dict(totalCount=1)))
    r = h.api(db, dict(op="search", query=dict(q, cancel=True)))
    assert len(h.api(db, dict(op="add", token=r["hits"][0]["token"]))["items"]) == 2


def test_date_cap_exact_boundary_and_silent_low(setup, monkeypatch):
    db, q = setup
    hotel = sample(q, "2500", "1600")
    monkeypatch.setattr(h, "trip", lambda *args: dict(hotels=[hotel], pagination=dict(totalCount=1)))
    token = h.api(db, dict(op="search", query=q))["hits"][0]["token"]
    first = h.api(db, dict(op="add", token=token))["items"][0]
    data = h.api(db, dict(op="budget", date=q["start"], amount=150000))
    assert data["items"][0] == first and data["dateBudgets"][q["start"]] == 150000
    send = Mock()
    over = due(db, monkeypatch, [sample(q, "2000", "1100")], send)
    assert over["points"][-1][1] == over["low"] == 200000
    send.assert_not_called()
    for value in ["1500.01", "1500", "1500", "1499.99"]:
        item = sample(q, value, str(h.Decimal(value)-900))
        due(db, monkeypatch, [item], send)
    assert [(c.args[1]["price"], c.args[2]) for c in send.call_args_list] == [(150000, 150001), (149999, 150000)]


def test_date_inheritance_override_and_removal(setup, monkeypatch):
    db, q = setup
    day = q["start"]
    h.api(db, dict(op="budget", date=day, amount=95000))
    key = subscribe(db, q, monkeypatch)
    assert h.effective_budget(db, key, day) == 95000
    assert h.effective_budget(db, "other", q["end"]) is None
    h.api(db, dict(op="budget", id=key, amount=98000))
    h.api(db, dict(op="budget", date=day, amount=94000))
    assert h.effective_budget(db, key, day) == 98000
    assert h.effective_budget(db, "other", day) == 94000
    send = Mock()
    due(db, monkeypatch, [sample(q, "970", "70")], send)
    send.assert_called_once()
    h.api(db, dict(op="budget", id=key, amount=None))
    assert h.effective_budget(db, key, day) == 94000
    due(db, monkeypatch, [sample(q, "960", "60")], send)
    h.api(db, dict(op="budget", date=day, amount=None))
    assert h.effective_budget(db, key, day) is None
    due(db, monkeypatch, [sample(q, "965", "65")], send)
    send.assert_called_once()
    due(db, monkeypatch, [sample(q, "955", "55")], send)
    assert send.call_count == 2


def test_budget_validation_and_atomic_add(setup, monkeypatch):
    db, q = setup
    monkeypatch.setattr(h, "trip", lambda *args: dict(hotels=[sample(q)], pagination=dict(totalCount=1)))
    token = h.api(db, dict(op="search", query=q))["hits"][0]["token"]
    for amount in (0, -10, 112.5, True, "100", 10**13):
        with pytest.raises(h.InputError):
            h.api(db, dict(op="add", token=token, amount=amount))
        assert not h.board(db)["items"]
    sub = h.api(db, dict(op="add", token=token, amount=85055))["items"][0]
    assert sub["budget"] == 85055
    for params in [dict(id=sub["id"]), dict(date="bad", amount=1200), dict(id="lost", amount=9900),
                   dict(date=q["start"], id=sub["id"], amount=11000)]:
        with pytest.raises(h.InputError):
            h.api(db, dict(op="budget", **params))
    assert h.board(db)["items"][0]["budget"] == 85055
    h.api(db, dict(op="cancel", id=sub["id"]))
    assert not db.execute("SELECT * FROM budgets").fetchall()


def test_mcp_outage_recovery(setup, monkeypatch):
    db, q = setup
    web = Mock(return_value=Mock(stdout='TRIP_WEB={"web":[],"more":false}'))
    mcp = Mock(side_effect=ValueError("unavailable"))
    monkeypatch.setattr(h, "mcp_search", mcp)
    monkeypatch.setattr(h.subprocess, "run", web)
    assert h.trip(q)["web"] == []
    h.trip(q)
    assert web.call_count == 2 and mcp.call_count == 1
    h.os.utime(h.DATA/"mcp-down", (1, 1))
    mcp.side_effect = None
    mcp.return_value = {"hotels": []}
    assert h.trip(q) == mcp.return_value
    assert not (h.DATA/"mcp-down").exists()
