import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import watch
from sample_fares import sample_page

now = datetime.combine(watch.INBOUND.day - timedelta(days=10), datetime.min.time(), watch.ZONE).replace(hour=14)


def test_reverse_route():
    html = sample_page(watch.INBOUND)
    with pytest.raises(ValueError):
        watch.parse(html, now)
    rows = watch.parse(html, now, watch.INBOUND)
    assert {r["destination"][:2] for r in rows} == {"大兴", "首都"}
    assert all(r["origin"].startswith("香港") for r in rows)
    assert len(rows) == 3 and not any(r["flight"].startswith("UO") for r in rows)
    assert rows[0]["flight"] == "CZ1001" and rows[0]["price"] == 1200
    assert min(q["price"] for q in rows if watch.is_cathay(q)) == 2100
    assert any(r["depart"] < "12:00" for r in rows)
    assert "HKG-BJS-day-10.html" in watch.page_url(now, watch.INBOUND)
    assert f"oneway-hkg-bjs?depdate={watch.INBOUND.day}" in watch.INBOUND.booking_url
    later = (now + timedelta(days=10)).replace(hour=15)
    assert all(r["depart"] > "15:00" for r in watch.parse(html, later, watch.INBOUND))


def test_inbound_alert_and_isolation(tmp_path, monkeypatch):
    rows = watch.parse(sample_page(watch.INBOUND), now, watch.INBOUND)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["watch.py", "--route", "hkg-bjs"])
    monkeypatch.setattr(watch, "fetch", Mock(return_value=rows))
    send = Mock()
    monkeypatch.setattr(watch, "notify", send)
    clock = Mock()
    clock.now.return_value = now
    monkeypatch.setattr(watch, "datetime", clock)
    path = watch.INBOUND.directory / "state.json"
    watch.main()
    assert json.loads(path.read_text())["baseline"] == 1200
    rows[0]["price"] += 20
    watch.main()
    send.assert_not_called()
    rows[0]["price"] = 1199
    watch.main()
    watch.main()
    send.assert_called_once()
    assert send.call_args.kwargs["route"] == watch.INBOUND
    title, body, _ = send.call_args.args
    assert title == f"[{watch.INBOUND.title}] ￥1199 [南方航空 08:30]"
    assert body == ("南方航空 香港T1 08:30 → 大兴  ¥1199   CZ1001\n\n"
                    f"此前最低：¥1200。\n采集时间：{now:%m-%d %H:%M} 携程手机版")
    assert json.loads(path.read_text())["cx_low"] == 2100
    assert not Path("state.json").exists() and not Path("history.jsonl").exists()
    assert json.loads(path.read_text())["notified_low"] == 1199
    assert len((watch.INBOUND.directory / "history.jsonl").read_text().splitlines()) == 4
    clock.now.return_value = now + timedelta(days=11)
    watch.main()
    assert watch.fetch.call_count == 4
