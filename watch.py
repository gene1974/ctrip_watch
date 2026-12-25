"""One-shot Ctrip mobile fare monitor. Run via the systemd user timer."""
import argparse
import fcntl
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from selectolax.lexbor import LexborHTMLParser

ZONE = ZoneInfo("Asia/Shanghai")
TOPIC = Path("topic")
PORTS = {"BJS": {"PEK": "首都", "PKX": "大兴"}, "HKG": {"HKG": "香港"}}
CATALOG = json.loads(Path(__file__).with_name("cities.json").read_text())
CITIES = {k: v for group in CATALOG.values() for k, v in group.items()}
ZONES = {k: ZoneInfo(z) for z, group in CATALOG.items() for k in group}


@dataclass(frozen=True)
class Route:
    src: str
    dst: str
    day: date
    start: int
    end: int
    directory: Path
    baseline: int | None = None

    @property
    def domestic(self):
        return ZONES[self.src] == ZONES[self.dst] == ZONE

    def ended(self, now):
        local = now.astimezone(ZONES[self.src])
        return local.date() > self.day or (local.date() == self.day and local.hour >= self.end)

    @property
    def cathay_default(self):
        return "HKG" in (self.src, self.dst)

    @property
    def title(self):
        return f"{self.day.month}.{self.day.day} {CITIES[self.src]} - {CITIES[self.dst]}"

    @property
    def booking_url(self):
        return (f"https://flights.ctrip.com/online/list/oneway-{self.src.lower()}-{self.dst.lower()}"
                f"?depdate={self.day}&cabin=y&adult=1&child=0&infant=0")


CONFIG = Path(__file__).with_name("routes.local.json")


def read_routes(config):
    cfg = json.loads(config.read_text(encoding="utf-8"))
    outbound, inbound = cfg["bjs-hkg"], cfg["hkg-bjs"]
    day = date.fromisoformat(inbound["date"])
    return (
        Route("BJS", "HKG", date.fromisoformat(outbound["date"]), 6, 12,
              Path("."), outbound.get("baseline")),
        Route("HKG", "BJS", day, 0, 24, Path(f"hkg-bjs-{day:%Y%m%d}"), inbound.get("baseline")),
    )


# Test imports can use the sample. The CLI requires an explicit local config.
OUTBOUND, INBOUND = read_routes(CONFIG if CONFIG.exists() else CONFIG.with_name("routes.example.json"))
ROUTES = {"bjs-hkg": OUTBOUND, "hkg-bjs": INBOUND}
STATE = OUTBOUND.directory / "state.json"


def page_url(now, route=OUTBOUND):
    days = (route.day - now.date()).days
    return f"https://m.ctrip.com/html5/flight/{route.src}-{route.dst}-day-{days}.html"


def excluded(flight, airline):
    name = re.sub(r"[\s-]", "", airline).upper()
    return flight.upper().startswith("UO") or any(
        alias in name for alias in ("香港快运", "香港快運", "香港快线", "香港快線",
                                   "HKEXPRESS", "HONGKONGEXPRESS"))


def is_cathay(q):
    return q["flight"].startswith("CX")


def excluded_leg(leg):
    return (excluded(leg["flightNo"], leg["airline"]["name"])
            or leg["airline"].get("code") == "UO"
            or (leg.get("sharedFlightNo") or "").startswith("UO"))


def airport(port, city):
    code = port["code"]
    if city in PORTS:
        name = PORTS[city].get(code)
    else:
        if port.get("cityCode") != city or not re.fullmatch("[A-Z]{3}", code):
            return None
        name = port.get("name") or code
        if not re.fullmatch(r"[\w ·-]{1,18}", name):
            name = code
    terminal = port.get("terminal") or ""
    if name and re.fullmatch("[A-Z0-9]{0,5}", terminal):
        return name + terminal


def offers(data, now, route=OUTBOUND):
    expected = (route.src, route.dst, route.day.isoformat(), 1)
    if (data["dcode"], data["acode"], data["ddate"], data["triptype"]) != expected or data.get("errorMsg"):
        raise ValueError("wrong itinerary or page error")
    if route.domestic and str(data.get("routeType")) != "1":
        raise ValueError("not a domestic result")
    out = []
    for row in data["flights"]:
        legs = row["flightItem"]["flights"]
        if row["isTransit"] is not False or row["transitCount"] != 0 or len(legs) != 1:
            continue
        leg = legs[0]
        if excluded_leg(leg):
            continue
        src, dst = airport(leg["dport"], route.src), airport(leg["aport"], route.dst)
        if leg["stops"] != [] or not src or not dst:
            continue
        dep = datetime.fromisoformat(leg["dtime"]).replace(tzinfo=ZONES[route.src])
        arr = datetime.fromisoformat(leg["atime"]).replace(tzinfo=ZONES[route.dst])
        elapsed = arr.timestamp() - dep.timestamp()
        if not (now < dep and 0 < elapsed < 86400 and dep.date() == route.day
                and route.start <= dep.hour < route.end):
            continue
        policy = row["policy"]
        price = policy["price"]
        if not (policy["isContainsTax"] is (not route.domestic) and policy["currency"] == "CNY"
                and policy["departDate"] == route.day.isoformat() and not policy["returnDate"]
                and policy["className"] == row["displayClass"] == "经济舱"
                and policy["specialChannelPrice"] is False and not policy.get("policy")
                and type(price) is int and price > 0 and price == row["showPrice"] == row["price"]):
            continue
        if not re.fullmatch(r"[A-Z0-9]{2}\d{2,5}", leg["flightNo"]):
            continue
        out.append(dict(price=price, flight=leg["flightNo"], airline=leg["airline"]["name"],
                        origin=src,
                        destination=dst,
                        next_day=arr.date() > dep.date(),
                        **({"previous_day": True} if arr.date() < dep.date() else {}),
                        depart=dep.strftime("%H:%M"), arrive=arr.strftime("%H:%M")))
    if not out:
        raise ValueError("no verified flights")
    # The mobile site can repeat a flight with different offers. Keep its best eligible fare.
    unique = {}
    for q in sorted(out, key=lambda f: (f["price"], f["next_day"], f["arrive"])):
        unique.setdefault(q["flight"], q)
    return list(unique.values())


def parse(html, now, route=OUTBOUND):
    marker = 'window.__INITIAL_STATE__='
    if marker not in html:
        raise ValueError("missing flight data")
    data = json.JSONDecoder().raw_decode(html.split(marker, 1)[1].lstrip())[0]["listData"]
    doc = LexborHTMLParser(html)
    active = doc.css_first(".date-item.current")
    if not active or route.day.strftime("%m/%d") not in active.text():
        raise ValueError("calendar mismatch")
    cards = doc.css(".flight-item")
    if len(cards) != len(data["flights"]):
        raise ValueError("card count mismatch")
    for row, card in zip(data["flights"], cards):
        if row["isTransit"] is not False:
            continue
        if any(excluded_leg(leg) for leg in row["flightItem"]["flights"]):
            continue
        if (card.css_first(".dport-info .time").text().strip() != row["cddate"] or
                card.css_first(".aport-info .time").text().strip() != row["cadate"] or
                card.css_first(".price-content").text().strip() != f'¥{row["showPrice"]}'):
            raise ValueError("visible fare mismatch")
    return offers(data, now, route)


def fetch(now, route=OUTBOUND):
    raw = subprocess.check_output(["curl", "--silent", "--show-error", "--fail",
        "--max-time", "35", "--compressed", page_url(now, route)], timeout=40)
    return parse(raw.decode("utf-8"), now, route)


def notify(title, body, urgent=False, *, route=OUTBOUND):
    topic = TOPIC.read_text().strip()
    if not re.fullmatch(r"fare-[0-9a-f]{28}", topic):
        raise ValueError("invalid topic")
    payload = dict(topic=topic, title=title, message=body, priority=5 if urgent else 3,
                   click=route.booking_url)
    response = httpx.post("https://ntfy.sh/", json=payload, timeout=15)
    response.raise_for_status()
    result = response.json()
    if result.get("event") != "message" or not result.get("id") or result.get("topic") != topic:
        raise ValueError("no push receipt")
    print("ntfy accepted", result["id"], flush=True)


def save(state, path=STATE):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def rebase(state, history, route):
    """Recalculate both reference prices without changing the raw historical snapshots."""
    batches = [[q for q in row["quotes"] if not excluded(q["flight"], q["airline"])]
               for row in history]
    lows = [min(q["price"] for q in batch) for batch in batches if batch]
    if not lows:
        raise ValueError("no eligible history for this route")
    state["baseline"] = route.baseline or lows[0]
    state["notified_low"] = min(lows)
    state["latest"] = [q for q in state["latest"] if not excluded(q["flight"], q["airline"])]
    cx_prices = [q["price"] for batch in batches for q in batch if is_cathay(q)]
    if cx_prices:
        state["cx_low"] = min(cx_prices)
    else:
        state.pop("cx_low", None)


def format_alert(route, quote, previous_low, now, *, cx_previous=None, route_best=None):
    airline, depart, price = quote["airline"], quote["depart"], quote["price"]
    title = f"[{route.title}] ￥{price} [{airline} {depart}]"
    body = f'{airline} {quote["origin"]} {depart} → {quote["destination"]}  ¥{price}   {quote["flight"]}\n\n'
    if previous_low is not None:
        body += f"此前最低：¥{previous_low}。\n"
    if cx_previous is not None:
        title += " · 国泰新低" if previous_low is None else " · 航线及国泰新低"
        body += f"国泰此前最低：¥{cx_previous}。\n"
        gap = price - route_best
        body += (f"本次航线最低：¥{route_best}，国泰高 ¥{gap}。\n" if gap
                 else "本次国泰也是航线最低价。\n")
    body += f"采集时间：{now:%m-%d %H:%M} 携程手机版"
    if route.domestic:
        body += " · 票面价，未含税费"
    return title, body


def process(state, now, results, send, route=OUTBOUND):
    state.update(failures=0, last_success=now.isoformat(), latest=results)
    winner = min(results, key=lambda q: q["price"])
    best = winner["price"]
    baseline = state.setdefault("baseline", route.baseline or best)
    previous_low = state.setdefault("notified_low", baseline)
    cx = min((q for q in results if is_cathay(q)), key=lambda q: q["price"], default=None)
    route_drop = best < previous_low
    cx_drop = cx is not None and cx["price"] < state.setdefault("cx_low", cx["price"])
    combined = route_drop and cx_drop and cx["price"] == best
    pending = []
    if route_drop and not combined:
        pending.append((winner, previous_low, None))
    if cx_drop:
        pending.append((cx, previous_low if combined else None, state["cx_low"]))

    # An unsuccessful push must not advance its threshold or block the other alert.
    errors = []
    for quote, prior, prior_cx in pending:
        title, body = format_alert(route, quote, prior, now, cx_previous=prior_cx, route_best=best)
        try:
            send(title, body, True)
        except Exception as exc:
            errors.append(exc)
            continue
        if prior is not None:
            state.update(notified_low=best, last_push=now.isoformat())
        if prior_cx is not None:
            state.update(cx_low=quote["price"], last_cx_push=now.isoformat())
    if errors:
        raise errors[0]


def record(route, state, now, results):
    state.pop("error", None)
    with (route.directory / "history.jsonl").open("a") as log:
        log.write(json.dumps(dict(time=now.isoformat(), source=page_url(now, route), quotes=results),
                             ensure_ascii=False) + "\n")
    try:
        process(state, now, results, partial(notify, route=route), route)
    finally:
        save(state, route.directory / "state.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--route", choices=ROUTES, default="bjs-hkg")
    args = ap.parse_args()
    if __name__ == "__main__" and not CONFIG.is_file():
        ap.error("Create routes.local.json from routes.example.json before monitoring")
    os.umask(0o077)
    route = ROUTES[args.route]
    route.directory.mkdir(exist_ok=True)
    path = route.directory / "state.json"
    with (route.directory / "watch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = datetime.now(ZONE)
        if now.date() > route.day or (now.date() == route.day and now.hour >= route.end):
            return
        if args.dry_run:
            print(json.dumps(fetch(now, route), ensure_ascii=False))
            return
        if __name__ == "__main__" and route.cathay_default:
            # Independent user service. A browser or network failure must not block Ctrip.
            try:
                subprocess.run(["systemctl", "--user", "start", "--no-block",
                                f"cathay@{args.route}.service"], check=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                print("Cathay service unavailable", flush=True)
        state = json.loads(path.read_text()) if path.exists() else dict(failures=0)
        state["last_attempt"] = now.isoformat()
        try:
            results = fetch(now, route)
        except Exception as exc:
            state["failures"] += 1
            state["error"] = type(exc).__name__
            save(state, path)
            raise
        record(route, state, now, results)


if __name__ == "__main__":
    main()
