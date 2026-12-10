#!/usr/bin/env python3
"""
Smoke-test the Yamaha Dashboard APIs (https://ym.elementsenergies.com).

Logs in with your username/password, then calls every API the dashboard uses
and checks the status code. Exits non-zero if any call fails (CI-friendly).

Credentials come from environment variables or a .env file next to this script:

    TEST_USER=...
    TEST_PASS=...

(Alternatively set YAMAHA_TOKEN to an existing token to skip the login.)

    python check_apis.py
    python check_apis.py --date 2026-12-01 --include-external --verbose

Options:
    --date 2026-12-01       day to query (default: yesterday)
    --include-post          also hit POST /api/tracking/* (off by default: they WRITE data)
    --include-external      also hit Open-Meteo and the ML models API
    --only dashboard        only run endpoints whose path contains this text
    --timeout 30            per-request timeout in seconds
    --slow 5000             flag responses slower than this many ms (default 5000)
    --verbose               print the start of each response body
"""

import argparse
import os
import sys
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

# ---- Settings (values match what the dashboard itself sends) ---------------
LOGIN_URL = "https://elementsenergies.com/api/login"
TARIFF = "HT_1"
ZONES = "all"
UNIT = "kWh"
REALTIME_DEVICE = "Compressor"
DEMAND_DEVICE = "HT_Room"
CONSUMPTION_ZONE = "Compressor"
ALERT_HISTORY_DAYS = 30
MODEL_TYPE = "default"
PLANT_LAT, PLANT_LON = 28.4089, 77.3178
# ---------------------------------------------------------------------------


def load_env_file(path: Path):
    """Minimal .env reader (KEY=VALUE lines); real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def login(username: str, password: str, timeout: float) -> str:
    r = requests.post(LOGIN_URL, json={"username": username, "password": password}, timeout=timeout)
    try:
        body = r.json()
    except ValueError:
        body = {}
    token = body.get("token") or r.cookies.get("token")
    if r.status_code != 200 or not token:
        msg = body.get("message") or r.text[:150]
        sys.exit(f"Login failed ({r.status_code}): {msg}")
    return token


def build_endpoints(day: date):
    d = day.isoformat()
    rng = {"start": f"{d}T00:00:00", "end": f"{d}T23:59:59"}
    month, year = day.strftime("%Y-%m"), day.strftime("%Y")
    dev = lambda device: {"device": device, **rng}

    return [
        # (group, method, path, params, expected statuses)
        ("User", "GET", "/api/me", {}),
        ("User", "GET", "/api/profiles", {}),
        ("App", "GET", "/component-id-map.json", {}),
        ("Dashboard", "GET", "/api/dashboard/overview", {**rng, "tariff": TARIFF}),
        ("Dashboard", "GET", "/api/dashboard/cost-centers", rng),
        ("Dashboard", "GET", "/api/dashboard/feeder-hourly", {**rng, "zones": ZONES, "unit": UNIT}),
        ("Dashboard", "GET", "/api/dashboard/feeder-daily", {"month": month, "zones": ZONES, "unit": UNIT}),
        ("Dashboard", "GET", "/api/dashboard/feeder-yearly", {"year": year, "zones": ZONES, "unit": UNIT}),
        ("Dashboard", "GET", "/api/dashboard/zone-hourly", {**rng, "zones": ZONES}),
        ("Dashboard", "GET", "/api/dashboard/zone-daily", {"month": month, "zones": ZONES}),
        ("Dashboard", "GET", "/api/dashboard/zone-yearly", {"year": year, "zones": ZONES}),
        ("Realtime", "GET", "/api/realtime", {"device": REALTIME_DEVICE}),
        ("Realtime", "GET", "/api/realtime/sld-feeders", {}),
        ("Realtime", "GET", "/api/realtime/trend/hourly", dev(DEMAND_DEVICE)),
        ("Demand", "GET", "/api/demand/hourly", dev(DEMAND_DEVICE)),
        ("Demand", "GET", "/api/demand/range", dev(DEMAND_DEVICE)),
        ("Demand", "GET", "/api/demand/events", dev(DEMAND_DEVICE)),
        ("Harmonics", "GET", "/api/harmonics/thd-trend/range", dev(DEMAND_DEVICE)),
        ("Alerts", "GET", "/api/alerts/active", {}),
        ("Alerts", "GET", "/api/alerts/history", {"days": ALERT_HISTORY_DAYS}),
        ("Alerts", "GET", "/api/alerts/assignable-users", {}),
        ("Alerts", "GET", "/api/alerts/assignments", {}),
        ("Consumption", "GET", "/api/consumption", {"unit": UNIT, "date": d, "zone": CONSUMPTION_ZONE}),
        ("Consumption", "GET", "/api/consumption/sources", {"date": d}),
        ("Shift", "GET", "/api/shift-consumption/range", rng),
        ("Shift", "GET", "/api/shift-consumption/hourly", rng),
        ("Utilities", "GET", "/api/utilities/steam", rng),
        ("DG", "GET", "/api/dg/summary", {"month": month}),
        ("DG", "GET", "/api/dg/events", {"month": month}),
        ("DG", "GET", "/api/dg/activity/range", rng),
        ("Solar", "GET", "/api/solar/performance", {"date": d}),
    ]


def post_endpoints():
    sid = f"api-smoke-{uuid.uuid4()}"
    now = datetime.now().astimezone().isoformat()
    return [
        ("Tracking", "POST", "/api/tracking/session",
         {"sessionId": sid, "userId": "api-smoke-test", "startTime": now}),
        ("Tracking", "POST", "/api/tracking/events",
         {"sessionId": sid, "events": [{"type": "api_smoke_test", "timestamp": now, "page": "/smoke-test", "metadata": {}}]}),
    ]


def external_endpoints(day: date):
    return [
        ("External", "GET", "https://api.open-meteo.com/v1/forecast", {
            "latitude": PLANT_LAT, "longitude": PLANT_LON, "current": "temperature_2m",
            "hourly": "temperature_2m", "daily": "temperature_2m_max", "timezone": "auto", "forecast_days": 1}),
        ("External", "GET", "https://models.elementsenergies.com/global/yamaha",
         {"date": day.isoformat(), "type": MODEL_TYPE}),
    ]


def call(session, base_url, method, path, payload, args):
    url = path if path.startswith("http") else base_url + path
    t0 = time.perf_counter()
    try:
        if method == "GET":
            r = session.get(url, params=payload, timeout=args.timeout)
        else:
            r = session.post(url, json=payload, timeout=args.timeout)
    except requests.RequestException as e:
        ms = (time.perf_counter() - t0) * 1000
        print(f"FAIL  ERR  {ms:7.0f} ms  {method:4} {path} -> {type(e).__name__}: {e}")
        return {"ok": False, "status": None, "ms": ms, "path": path}

    ms = (time.perf_counter() - t0) * 1000
    ok = (200 <= r.status_code < 300)  # tracking POSTs return 201
    note = ""
    if ok:
        try:
            r.json()
        except ValueError:
            note = "  (2xx but body is not JSON)"
        if ms > args.slow:
            note += f"  SLOW (> {args.slow:.0f} ms)"
    else:
        note = f"  -> {r.text[:150].strip()!r}"
    print(f"{'PASS' if ok else 'FAIL'}  {r.status_code}  {ms:7.0f} ms  {method:4} {path}{note}")
    if args.verbose and ok:
        print(f"        {r.text[:200]}")
    return {"ok": ok, "status": r.status_code, "ms": ms, "path": path}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--include-post", action="store_true")
    ap.add_argument("--include-external", action="store_true")
    ap.add_argument("--only", help="only endpoints whose path contains this text")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--slow", type=float, default=5000)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    load_env_file(Path(__file__).with_name(".env"))
    base_url = os.environ.get("BASE_URL", "https://ym.elementsenergies.com").rstrip("/")
    day = date.fromisoformat(args.date) if args.date else date.today() - timedelta(days=1)

    token = os.environ.get("YAMAHA_TOKEN")
    if not token:
        user, password = os.environ.get("TEST_USER"), os.environ.get("TEST_PASS")
        if not user or not password:
            sys.exit("Set TEST_USER and TEST_PASS (in .env or the environment), or YAMAHA_TOKEN.")
        token = login(user, password, args.timeout)
        print("Logged in.")

    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})

    print(f"Base URL: {base_url}   date: {day}\n")

    # Fail fast on a bad token instead of 30 identical 401s.
    print("[User]")
    first = call(s, base_url, "GET", "/api/me", {}, args)
    if first["status"] in (401, 403):
        sys.exit("\nToken rejected (401/403). Check TEST_USER/TEST_PASS, or get a fresh YAMAHA_TOKEN.")

    endpoints = build_endpoints(day)[1:]  # /api/me already done
    if args.include_post:
        endpoints += post_endpoints()
    if args.include_external:
        endpoints += external_endpoints(day)
    if args.only:
        endpoints = [e for e in endpoints if args.only in e[2]]

    ext = requests.Session()  # no Bearer token sent to third parties
    results = [first]
    group = "User"
    for grp, method, path, payload in endpoints:
        if grp != group:
            print(f"\n[{grp}]")
            group = grp
        sess = ext if path.startswith("http") and "elementsenergies.com" not in path else s
        results.append(call(sess, base_url, method, path, payload, args))

    failed = [r for r in results if not r["ok"]]
    slow = [r for r in results if r["ok"] and r["ms"] > args.slow]
    print(f"\n{len(results) - len(failed)}/{len(results)} OK"
          + (f", {len(slow)} slow" if slow else ""))
    for r in failed:
        print(f"  FAILED: {r['status'] or 'ERR'}  {r['path']}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
