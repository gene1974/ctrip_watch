"""Private flight subscriptions. The original two timers keep their own history."""
import fcntl
import json
import os
import secrets
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import watch as w

ROOT = Path("private/flights")
INDEX = ROOT / "active.json"


class Invalid(ValueError):
    pass


@contextmanager
def registry():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "active.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = json.loads(INDEX.read_text()) if INDEX.exists() else {}
        yield entries


def parse_request(req, now):
    # Older dashboard pages sent SIA. Ctrip mobile expects XIY in both directions.
    src, dst = ("XIY" if code == "SIA" else code for code in (req.get("src"), req.get("dst")))
    if not all(isinstance(c, str) and c in w.CITIES for c in (src, dst)) or src == dst:
        raise Invalid("请从城市列表选择不同的出发地和目的地")
    start, end, cadence = (req.get(k) for k in ("start", "end", "cadence"))
    if not all(type(n) is int for n in (start, end, cadence)) or not 0 <= start < end <= 24:
        raise Invalid("请检查起飞时段，结束时间必须晚于开始时间")
    if cadence not in (1, 3, 6, 12, 24):
        raise Invalid("请选择有效的查价间隔")
    try:
        day = date.fromisoformat(req.get("date"))
    except (TypeError, ValueError):
        raise Invalid("请选择有效的出发日期") from None
    r = w.Route(src, dst, day, start, end, ROOT / secrets.token_hex(10))
    if r.ended(now) or not 0 <= (day - now.date()).days <= 365:
        raise Invalid("请选择未来一年内尚未结束的起飞时段")
    return r, cadence


def scheduled(now, hours):
    return int(now.timestamp()) + hours * 3600 + secrets.randbelow(1201) - 600


def duplicate(entries, r):
    key = (r.src, r.dst, r.day.isoformat(), r.start, r.end)
    if any((v.src, v.dst, str(v.day), v.start, v.end) == key for v in w.ROUTES.values()) or any(
        tuple(v[k] for k in ("src", "dst", "date", "start", "end")) == key for v in entries.values()
    ):
        raise Invalid("该航线、日期和时段已订阅")


def api(req, now):
    if req.get("op") == "cancel":
        key = req.get("id")
        with registry() as entries:
            if not isinstance(key, str) or key not in entries:
                raise Invalid("找不到这条可取消的订阅")
            del entries[key]
            w.save(entries, INDEX)
        return {"ok": True}
    if req.get("op") != "add":
        raise Invalid("无效操作")
    r, cadence = parse_request(req, now)
    with registry() as entries:
        duplicate(entries, r)
    try:
        quotes = w.fetch(now, r)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, subprocess.SubprocessError):
        raise Invalid("携程未返回可核验的直飞报价，请调整日期、时段或稍后重试。未添加订阅。") from None
    key = r.directory.name
    cutoff = datetime.combine(r.day, datetime.min.time(), w.ZONES[r.src]) + timedelta(hours=r.end)
    with registry() as entries:
        duplicate(entries, r)
        r.directory.mkdir(mode=0o700)
        # No configured baseline: process() records the first batch silently.
        w.record(r, {"last_attempt": now.isoformat()}, now, quotes)
        entries[key] = dict(src=r.src, dst=r.dst, date=str(r.day), start=r.start, end=r.end,
                            cadence=cadence, due=scheduled(now, cadence), endAt=int(cutoff.timestamp()*1000),
                            domestic=r.domestic, calendarPending=r.cathay_default)
        w.save(entries, INDEX)
    return {"id": key}


def poll(now):
    with registry() as entries:
        keys = list(entries)
    for key in keys:
        with registry() as entries:
            v = entries.get(key)
            if not v or v["endAt"] <= now.timestamp()*1000:
                continue
            r = w.Route(v["src"], v["dst"], date.fromisoformat(v["date"]), v["start"], v["end"], ROOT/key)
            due = v["due"] <= now.timestamp()
            if r.cathay_default and (due or v["calendarPending"]):
                try:
                    subprocess.run(["systemctl", "--user", "start", "--no-block", f"cathay@{key}.service"],
                                   check=True, timeout=4)
                    v["calendarPending"] = False
                    w.save(entries, INDEX)
                except (OSError, subprocess.SubprocessError):
                    print("Cathay service unavailable", flush=True)
            if not due:
                continue
        try:
            result = w.fetch(now, r)
        except Exception as exc:
            print("Flight search failed", type(exc).__name__, flush=True)
            result = None
        with registry() as entries:
            if key not in entries:
                continue  # cancelled while fetching
            path = r.directory / "state.json"
            state = json.loads(path.read_text())
            state["last_attempt"] = now.isoformat()
            if result:
                try:
                    w.record(r, state, now, result)
                except Exception as exc:
                    print("Flight record or alert failed", type(exc).__name__, flush=True)
            else:
                state["failures"] = state.get("failures", 0) + 1
                w.save(state, path)
            entries[key]["due"] = scheduled(now, v["cadence"])
            w.save(entries, INDEX)


if __name__ == "__main__":
    os.umask(0o077)
    if not w.CONFIG.is_file():
        sys.exit("Missing route configuration")
    if sys.argv[1:] == ["--api"]:
        try:
            print(json.dumps(api(json.load(sys.stdin), datetime.now(w.ZONE))))
        except Invalid as exc:
            print(json.dumps({"error": str(exc)}))
    elif sys.argv[1:] == ["--poll"]:
        ROOT.mkdir(parents=True, exist_ok=True)
        with (ROOT / "poll.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            poll(datetime.now(w.ZONE))
