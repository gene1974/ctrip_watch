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
