"""Trip.com hotel alerts using MCP with a browser fallback for public search."""
import fcntl
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
MCP = "https://ext-agent-api.trip.com/mcp"
VERSION = "2025-06-18"
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "private"
MEALS = {"any": "不限早餐", "breakfast": "含早", "two": "双早"}
BATCH_SIZE = 40


class InputError(ValueError):
    pass


def today():
    return datetime.now(ZONE).date().isoformat()


def clean(s, n=100):
    if not isinstance(s, str) or len(s) > n or any(ord(c) < 32 for c in s):
        raise InputError("请检查城市或关键词")
    return s.strip()


def criteria(raw):
    city, keyword = clean(raw.get("city"), 64), clean(raw.get("keyword", ""))
    try:
        start, end = [date.fromisoformat(raw[k]) for k in ("start", "end")]
    except (TypeError, ValueError, KeyError):
        raise InputError("请选择正确的入住和退房日期")
    if not city or start.isoformat() < today() or end <= start:
        raise InputError("请填写城市，入住不能早于今天，退房须晚于入住")
    adults, kids = raw.get("adults"), raw.get("kids", [])
    if (type(adults) is not int or not 1 <= adults <= 8 or not isinstance(kids, list)
            or len(kids) > 8 or any(type(x) is not int or not 0 <= x <= 17 for x in kids)):
        raise InputError("请检查人数和儿童年龄（0 至 17 岁）")
    meal, cancel = raw.get("meal", "any"), raw.get("cancel", False)
    kind = raw.get("kind", "HOTEL")
    if meal not in tuple(MEALS) or type(cancel) is not bool or kind not in ("HOTEL", "POI"):
        raise InputError("无效的筛选条件")
    return dict(city=city, keyword=keyword, kind=kind, start=str(start), end=str(end),
                adults=adults, kids=sorted(kids), meal=meal, cancel=cancel)


def rpc(method, params, session=None, seq=1):
    data = dict(jsonrpc="2.0", method=method, params=params)
    if seq is not None:
        data["id"] = seq
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session:
        headers.update({"MCP-Session-Id": session, "MCP-Protocol-Version": VERSION})
    with urlopen(Request(MCP, data=json.dumps(data).encode(), headers=headers), timeout=10) as r:
        if seq is None:
            return
        message = json.loads(r.read(4_000_000))
        if message.get("id") != seq or "error" in message or message["result"].get("isError"):
            raise ValueError("MCP search failed")
        return r.headers.get("MCP-Session-Id"), message["result"]


def mcp_search(q, page=1):
    session, server = rpc("initialize", dict(protocolVersion=VERSION, capabilities={},
                                             clientInfo={"name": "hotel-watch", "version": "1.0"}))
    if not session or server["protocolVersion"] != VERSION:
        raise ValueError("MCP unavailable")
    rpc("notifications/initialized", {}, session, None)
    dest = dict(cityName=q["city"], type="CITY")
    if q["keyword"]:
        dest.update(type=q["kind"], name=q["keyword"])
    filters = dict(priceDisplay="STAY_TOTAL_WITH_TAX")
    if q["meal"] != "any":
        filters["meals"] = ["TWO_BREAKFAST" if q["meal"] == "two" else "BREAKFAST"]
    if q["cancel"]:
        filters["bookingPolicies"] = ["FREE_CANCELLATION"]
    args = dict(head=dict(locale="zh-CN", currency="CNY", deviceType="Desktop", userCountryCode="CN", pos="CN"),
                destination=dest, stay=dict(checkIn=q["start"].replace("-", ""), checkOut=q["end"].replace("-", ""),
                                            adults=q["adults"], roomCount=1, children=[dict(age=a) for a in q["kids"]]),
                filters=filters, page=dict(index=page, size=20))
    _, result = rpc("tools/call", dict(name="search_hotels", arguments=args), session, 2)
    response = result["structuredContent"]
    if response["code"] != "SUCCESS" or response.get("warnings"):
        raise ValueError("Trip.com could not confirm the search")
    return response["data"]


def trip(q, page=1):
    # Back off while the Trip.com MCP server reports its tools unavailable.
    outage = DATA / "mcp-down"
    try:
        last_error = outage.stat().st_mtime
    except FileNotFoundError:
        last_error = 0
    if time.time() - last_error > 3600:
        try:
            result = mcp_search(q, page)
            outage.unlink(missing_ok=True)
            return result
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print("Trip MCP unavailable", type(exc).__name__, flush=True, file=sys.stderr)
            outage.touch()
    result = subprocess.run(["xvfb-run", "-a", "timeout", "29s", "node", "trip_web.cjs"], cwd=ROOT,
                            input=json.dumps(dict(q=q, page=page)), text=True,
                            stdout=subprocess.PIPE, check=True, timeout=32)
    data = json.loads(result.stdout.rsplit("TRIP_WEB=", 1)[-1])
    if not isinstance(data.get("web"), list):
        raise ValueError("no verified search results")
    return data


def cents(x):
    value = Decimal(str(x)) * 100
    if not value.is_finite() or value < 0 or value > 10**12 or value != int(value):
        raise ValueError("Invalid amount")
    return int(value)


def offer(h, q):
    """Only accept bookable stay totals with matching hotel, occupancy, dates and currency."""
    if h["availability"]["status"] != "AVAILABLE":
        return
    hid, url = str(h["hotelId"]), h["actions"]["targetLink"]["online"]
    u = urlsplit(url)
    if (not re.fullmatch(r"[1-9]\d{0,19}", hid) or u.scheme != "https" or
            not re.fullmatch(r"(?:[a-z]{2,3}\.)?trip\.com", u.netloc) or u.path.rstrip("/") != "/hotels/detail"):
        return
    query = parse_qs(u.query, keep_blank_values=True)
    expected = dict(hotelid=hid, checkIn=q["start"], checkOut=q["end"], adult=str(q["adults"]),
                    children=str(len(q["kids"])), crn="1", curr="CNY")
    if any(query.get(k) != [v] for k, v in expected.items()):
        return
    p = h["prices"]
    if p["currency"] != "CNY" or p["dayCount"] != (date.fromisoformat(q["end"]) - date.fromisoformat(q["start"])).days:
        return
    price = cents(p["stayTotalWithTax"]["amount"])
    base, tax = cents(p["stayTotalBeforeTax"]["amount"]), cents(p["taxes"]["stayTotal"])
    if base <= 0 or base + tax != price:
        return
    labels = {x["kind"]: x["text"] for x in h.get("labels") or []}
    if q["cancel"] and not re.search("免[費费]取消|free cancellation", labels.get("CANCELLATION_POLICY", ""), re.I):
        return
    if q["meal"] != "any" and not labels.get("BREAKFAST"):
        return
    name = clean(h["name"]["display"], 180)
    if not name:
        return
    return dict(hotel=hid, name=name, city=h["location"]["cityName"], address=h["location"].get("address") or "",
                score=(h.get("rating") or {}).get("score"), stars=(h.get("star") or {}).get("value"),
                terms=[labels[k] for k in ("BREAKFAST", "CANCELLATION_POLICY") if labels.get(k)],
                price=price, tax=tax, url=url, room=query.get("highlight", [""])[0])


def offers(data, q):
    if "web" in data:
        return data["web"]
    result = {}
    for h in data["hotels"]:
        try:
            item = offer(h, q)
            if item and (item["hotel"] not in result or result[item["hotel"]]["price"] > item["price"]):
                result[item["hotel"]] = item
        except (TypeError, ValueError, KeyError, InvalidOperation, AttributeError):
            continue
    return list(result.values())


def database():
    DATA.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(DATA / "hotels.sqlite", timeout=14)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS subscriptions(
        id TEXT PRIMARY KEY, identity TEXT UNIQUE, query TEXT, hotel TEXT,
        current TEXT, low INTEGER, due INTEGER, status TEXT, created INTEGER);
    CREATE TABLE IF NOT EXISTS samples(
        id TEXT, t INTEGER, price INTEGER, room TEXT, PRIMARY KEY(id,t));
    CREATE TABLE IF NOT EXISTS budgets(
        scope TEXT NOT NULL CHECK(scope IN ('date','subscription')),
        target TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount>0),
        PRIMARY KEY(scope,target));
    CREATE TABLE IF NOT EXISTS candidates(
        token TEXT PRIMARY KEY, t INTEGER, query TEXT, offer TEXT);
    """)
    return db


def identity(h, q):
    return json.dumps([h["hotel"], q["start"], q["end"], q["adults"], q["kids"], q["meal"], q["cancel"]])


def schedule(t):
    return t + 6*3600 + secrets.randbelow(1201) - 600


def expire(db):
    with db:
        db.execute("UPDATE subscriptions SET status='expired',due=NULL WHERE due IS NOT NULL AND json_extract(query,'$.start')<?", (today(),))
        db.execute("DELETE FROM candidates WHERE t<?", (int(time.time())-900,))


def set_budget(db, scope, target, amount):
    # API amounts are integer fen. Null is an explicit request to remove a cap.
    if amount is None:
        db.execute("DELETE FROM budgets WHERE scope=? AND target=?", (scope, target))
        return
    if type(amount) is not int or not 0 < amount <= 10**12:
        raise InputError("请输入有效的预算金额")
    db.execute("""INSERT INTO budgets(scope,target,amount) VALUES(?,?,?)
                  ON CONFLICT(scope,target) DO UPDATE SET amount=excluded.amount""",
               (scope, target, amount))


def effective_budget(db, key, start):
    row = db.execute("""SELECT amount FROM budgets
                        WHERE (scope='subscription' AND target=?) OR (scope='date' AND target=?)
                        ORDER BY scope='subscription' DESC LIMIT 1""", (key, start)).fetchone()
    return row[0] if row else None


def board(db):
    budgets = {"date": {}, "subscription": {}}
    for scope, target, amount in db.execute("SELECT scope,target,amount FROM budgets"):
        budgets[scope][target] = amount
    items = []
    for row in db.execute("SELECT * FROM subscriptions ORDER BY created DESC"):
        points = [list(p) for p in db.execute("SELECT t,price FROM samples WHERE id=? ORDER BY t", (row["id"],))]
        items.append(dict(id=row["id"], q=json.loads(row["query"]), item=json.loads(row["current"]),
                          budget=budgets["subscription"].get(row["id"]),
                          low=row["low"], due=row["due"], status=row["status"], points=points))
    return dict(items=items, today=today(), dateBudgets=budgets["date"])


def api(db, req):
    expire(db)
    op = req.get("op")
    if op == "list":
        return board(db)
    if op == "search":
        q = criteria(req["query"])
        page = req.get("page", 1)
        if type(page) is not int or not 1 <= page <= 500:
            raise InputError("页码无效")
        data = trip(q, page)
        hits = offers(data, q)
        t = int(time.time())
        with db:
            for h in hits:
                token = secrets.token_hex(16)
                db.execute("INSERT INTO candidates VALUES(?,?,?,?)", (token, t, json.dumps(q), json.dumps(h)))
                h["token"] = token
        more = data["more"] if "web" in data else page*20 < (data["pagination"].get("totalCount") or 0)
        return dict(hits=hits, more=more, q=q, t=t)
    if op not in ("add", "cancel", "budget"):
        raise InputError("无效操作")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if op == "budget":
            if "amount" not in req or ("id" in req) == ("date" in req):
                raise InputError("请选择入住日期或一条订阅")
            if "date" in req:
                day = req["date"]
                try:
                    if date.fromisoformat(day).isoformat() != day or day < today():
                        raise ValueError
                except (ValueError, TypeError):
                    raise InputError("请选择今天或之后的入住日期")
                set_budget(db, "date", day, req["amount"])
            else:
                key = clean(req.get("id"), 40)
                if not db.execute("SELECT 1 FROM subscriptions WHERE id=? AND due IS NOT NULL", (key,)).fetchone():
                    raise InputError("该订阅已结束或已取消")
                set_budget(db, "subscription", key, req["amount"])
        elif op == "cancel":
            key = clean(req.get("id"), 40)
            set_budget(db, "subscription", key, None)
            db.execute("DELETE FROM samples WHERE id=?", (key,))
            db.execute("DELETE FROM subscriptions WHERE id=?", (key,))
        else:
            token = clean(req.get("token"), 40)
            row = db.execute("SELECT * FROM candidates WHERE token=?", (token,)).fetchone()
            if not row or row["t"] < time.time()-900:
                raise InputError("报价已过期，请重新搜索")
            q, h = criteria(json.loads(row["query"])), json.loads(row["offer"])
            unique = identity(h, q)
            if not db.execute("SELECT 1 FROM subscriptions WHERE identity=?", (unique,)).fetchone():
                key, t = secrets.token_hex(12), int(time.time())
                db.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?,?,?,?,?)",
                           (key, unique, row["query"], h["hotel"], row["offer"], h["price"], schedule(t), "ok", t))
                db.execute("INSERT INTO samples VALUES(?,?,?,?)", (key, row["t"], h["price"], h["room"]))
                if req.get("amount") is not None:
                    set_budget(db, "subscription", key, req["amount"])
    return board(db)


def money(n):
    return f"¥{n//100:,}.{n%100:02d}"


def notify(q, h, low, t):
    topic = (ROOT/"topic").read_text().strip()
    if not re.fullmatch(r"fare-[0-9a-f]{28}", topic):
        raise ValueError("Missing topic")
    title = f"[{q['start'][5:]} 入住] {h['name'][:48]} {money(h['price'])}"
    when = datetime.fromtimestamp(t, ZONE).strftime("%m-%d %H:%M")
    policy = MEALS[q["meal"]] + (" · 免费取消" if q["cancel"] else "")
    msg = (f"{q['start']} → {q['end']} · 1 间 · {q['adults']} 成人 · {len(q['kids'])} 儿童\n"
           f"{policy} · 全程含税 {money(h['price'])}\n此前最低：{money(low)}，降了 {money(low-h['price'])}。\n"
           f"采集时间：{when} Trip.com · 房型可能变化")
    payload = dict(topic=topic, title=title, message=msg, click=h["url"], priority=4)
    with urlopen(Request("https://ntfy.sh/", data=json.dumps(payload).encode(),
                         headers={"Content-Type": "application/json"}), timeout=9) as r:
        receipt = json.load(r)
        if receipt.get("event") != "message" or not receipt.get("id") or receipt.get("topic") != topic:
            raise ValueError("No push receipt")


def check(db, row, send=notify, recover=False):
    q, old = json.loads(row["query"]), json.loads(row["current"])
    if q["start"] < today():
        expire(db)
        return
    lookup = dict(q, keyword=old["name"], kind="HOTEL")
    h, status = None, "missing"
    try:
        try:
            data = trip(lookup)
            h = next((x for x in offers(data, lookup) if x["hotel"] == row["hotel"]), None)
        except (subprocess.SubprocessError, ValueError, OSError):
            if lookup == q:
                raise
        if h is None and lookup != q:
            # Some localized listing names are not recognized by the hotel-name search.
            time.sleep(2)
            h = next((x for x in offers(trip(q), q) if x["hotel"] == row["hotel"]), None)
        if h:
            if h.get("source") == "web":
                h["name"] = old["name"]
            status = "ok"
    except Exception as e:
        status = "error"
        print("hotel query", type(e).__name__, flush=True)
    t = int(time.time())
    with db:
        # Re-check after network I/O so cancelling an in-flight lookup cannot recreate a subscription.
        db.execute("BEGIN IMMEDIATE")
        live = db.execute("SELECT * FROM subscriptions WHERE id=? AND due=?",
                          (row["id"], row["due"])).fetchone()
        if live and live["due"] > t and not (recover and live["status"] in ("error", "missing")):
            return
        if not live or q["start"] < today():
            return
        low = live["low"]
        db.execute("INSERT INTO samples VALUES(?,?,?,?)", (row["id"], t, h and h["price"], h and h["room"]))
        if h and h["price"] < low:
            # Read inside the write transaction, after the potentially slow lookup.
            cap = effective_budget(db, row["id"], q["start"])
            if cap is not None and h["price"] > cap:
                # A suppressed low still counts: lifting a cap never replays past drops.
                low = h["price"]
            else:
                try:
                    send(q, h, low, t)
                    low = h["price"]
                except Exception as e:
                    status = "push_failed"
                    print("hotel push", type(e).__name__, flush=True)
        db.execute("UPDATE subscriptions SET current=?,low=?,due=?,status=? WHERE id=?",
                   (json.dumps(h or old), low, schedule(t), status, row["id"]))


def main():
    os.umask(0o077)
    db = database()
    if sys.argv[1:] in (["--poll"], ["--recover"]):
        recover = sys.argv[1:] == ["--recover"]
        with (DATA/"hotels.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if recover:
                    raise
                return  # another poll or a recovery is already processing the queue
            expire(db)
            rows = db.execute("SELECT * FROM subscriptions WHERE due<=? ORDER BY due LIMIT ?", (int(time.time()), BATCH_SIZE)).fetchall()
            if recover:
                rows = db.execute("SELECT * FROM subscriptions WHERE status IN ('error','missing') AND due IS NOT NULL ORDER BY due").fetchall()
            for i, row in enumerate(rows):
                if i:
                    time.sleep(2)
                check(db, row, recover=recover)
    elif sys.argv[1:] == ["--api"]:
        try:
            print(json.dumps(api(db, json.load(sys.stdin))))
        except InputError as e:
            print(json.dumps(dict(error=str(e))))
        except Exception as e:
            print(type(e).__name__, file=sys.stderr)
            print(json.dumps(dict(error="暂时无法核实数据，请稍后再试")))


if __name__ == "__main__":
    main()
