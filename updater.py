"""Fetch new daily kolkostruva.bg ZIPs, reduce them and publish JSON under DATA_DIR."""
import json, os, shutil, sys, time, urllib.request, urllib.error, tempfile, datetime
from collections import Counter
from reduce import reduce
import trends

BASE = os.environ.get("SOURCE_BASE", "https://kolkostruva.bg/opendata_files")
DATA = os.environ.get("DATA_DIR", "/data")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "90"))
BACKFILL = int(os.environ.get("BACKFILL_DAYS", "14"))
INTERVAL = int(os.environ.get("INTERVAL_SECONDS", "3600"))
CARRY = int(os.environ.get("CARRY_DAYS", "7"))


def fetch(date, dest):
    req = urllib.request.Request(f"{BASE}/{date}.zip", headers={"User-Agent": "kolkostruva-mirror"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def write_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def merge_carry(by_day):
    """Newest-first list of (date, data); chains missing from the newest day are filled from older days with an asof date."""
    cols = by_day[0][1]["cols"] + ["asof"]
    seen, rows = set(), []
    for i, (d, data) in enumerate(by_day):
        fresh = {r[0] for r in data["rows"]} - seen
        rows += [r + [None if i == 0 else d] for r in data["rows"] if r[0] in fresh]
        seen |= fresh
    return {"date": by_day[0][0], "cols": cols, "rows": rows}


def write_cities(days, date):
    names = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ekatte.json"), encoding="utf-8"))
    cdir = os.path.join(DATA, "cities")
    os.makedirs(cdir, exist_ok=True)
    codes = set()
    for d in days:
        codes |= {f[:-5] for f in os.listdir(os.path.join(DATA, "cities_by_day", d))}
    index = []
    for code in sorted(codes):
        by_day = []
        for d in reversed(days):
            try:
                by_day.append((d, json.load(open(os.path.join(DATA, "cities_by_day", d, f"{code}.json"), encoding="utf-8"))))
            except OSError:
                pass
        if by_day[0][0] != days[-1]:
            continue
        merged = merge_carry(by_day)
        write_atomic(os.path.join(cdir, f"{code}.json"), merged)
        name, area = names.get(code, [code, ""])
        index.append({"code": code, "name": name, "area": area, "products": len(merged["rows"]), "chains": len({r[0] for r in merged["rows"]})})
    keep = {c["code"] for c in index}
    for f in os.listdir(cdir):
        if f.endswith(".json") and f[:-5] not in keep and f != "index.json":
            os.remove(os.path.join(cdir, f))
    index.sort(key=lambda c: -c["products"])
    write_atomic(os.path.join(cdir, "index.json"), {"date": date, "cities": index})


def run_once():
    hist = os.path.join(DATA, "history")
    os.makedirs(hist, exist_ok=True)
    today = datetime.date.today()
    dates = [(today - datetime.timedelta(days=i)).isoformat() for i in range(BACKFILL)]
    for d in reversed(dates):
        out = os.path.join(hist, f"{d}.json")
        cday = os.path.join(DATA, "cities_by_day", d)
        if os.path.exists(out) and os.path.isdir(cday):
            continue
        with tempfile.NamedTemporaryFile(suffix=".zip") as tmp:
            if not fetch(d, tmp.name):
                continue
            res = reduce(tmp.name, d, cities=True)
            cit = res.pop("cities")
            write_atomic(out, res)
            os.makedirs(cday, exist_ok=True)
            for code, cd in cit.items():
                write_atomic(os.path.join(cday, f"{code}.json"), cd)
            print("ingested", d, flush=True)
    trends.update(DATA)
    days = sorted(f[:-5] for f in os.listdir(hist) if f.endswith(".json"))
    for old in days[:-KEEP_DAYS]:
        os.remove(os.path.join(hist, f"{old}.json"))
    days = days[-KEEP_DAYS:]
    cbd = os.path.join(DATA, "cities_by_day")
    if os.path.isdir(cbd):
        for old in os.listdir(cbd):
            if old not in days[-CARRY:]:
                shutil.rmtree(os.path.join(cbd, old))
    if days:
        window = [d for d in days[-CARRY:] if os.path.isdir(os.path.join(cbd, d))]
        if window and window[-1] == days[-1]:
            write_cities(window, days[-1])
        by_day = [(d, json.load(open(os.path.join(hist, f"{d}.json"), encoding="utf-8"))) for d in reversed(days[-CARRY:])]
        write_atomic(os.path.join(DATA, "latest.json"), merge_carry(by_day))
        write_atomic(os.path.join(DATA, "meta.json"), {"latest": days[-1], "days": days, "source": "КЗП, kolkostruva.bg/opendata"})
    return days[-1] if days else None


if __name__ == "__main__":
    while True:
        failed = False
        try:
            print("check ok, latest day:", run_once(), flush=True)
        except Exception as e:
            failed = True
            print("update failed, retry in 60s:", e, file=sys.stderr, flush=True)
        if "--once" in sys.argv:
            break
        time.sleep(min(INTERVAL, 60) if failed else INTERVAL)
