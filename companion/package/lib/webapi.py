"""US3000 Companion web API, served as a CGI by DSM's web server.

Everything is read-only except action=control, which forwards an allow-listed command
to the addon's root gatekeeper (us3000-ctl); the gatekeeper enforces the allow-list."""

import json
import os
import sys
import time
import urllib.parse

import ucore

RANGES = {           # range -> (seconds, bucket seconds)
    "1h": (3600, 30),
    "24h": (86400, 300),
    "7d": (7 * 86400, 1800),
    "30d": (30 * 86400, 7200),
}
LIVE_KEYS = ["ups.status", "battery.charge", "battery.charge.low", "battery.runtime",
             "input.voltage", "output.voltage", "ups.load", "ups.beeper.status",
             "device.mfr", "device.model", "device.serial", "driver.version",
             "driver.parameter.subdriver", "ups.delay.shutdown", "ups.delay.start",
             "ups.test.result", "battery.voltage"]
# Vendor report 0x71 (addon 1.3.0+); absent with older addons.
PACK_KEYS = ["frame.status", "frame.age", "firmware", "cell1.voltage", "cell2.voltage",
             "cell3.voltage", "cell4.voltage", "input.voltage", "output.voltage",
             "charge.current.raw", "discharge.current.raw", "temperature1", "temperature2",
             "lb.reason", "byte43", "byte44", "raw20", "raw24", "raw28"]
# What the app offers; us3000-ctl has the final say and refuses anything else.
CONTROL_CMDS = {"beeper.enable", "beeper.disable", "beeper.mute",
                "test.battery.start.quick", "test.battery.start.deep", "test.battery.stop"}


def _since(con, now):
    """When the UPS entered its current power state."""
    row = con.execute("SELECT ts, kind FROM events WHERE kind IN ('ON_BATTERY','ON_MAINS') "
                      "ORDER BY ts DESC LIMIT 1").fetchone()
    if row:
        return row["ts"]
    row = con.execute("SELECT MIN(ts) AS t FROM samples").fetchone()
    return row["t"] if row and row["t"] else now


def estimate(con, now, live):
    """Time left on battery from the charge trend of the current outage.

    Uses the first and latest charge readings since the outage began; needs at
    least 2 points of drop over 2 minutes, because the charge moves in whole %.
    Assumes the load stays as it was, so it's a rough guide."""
    if not live or "OB" not in (live.get("ups.status") or "").split():
        return None
    o = con.execute("SELECT start_ts FROM outages WHERE end_ts IS NULL "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    if o is None:
        return None
    rows = con.execute("SELECT ts, charge FROM samples WHERE ts >= ? AND charge IS NOT NULL "
                       "ORDER BY ts", (o["start_ts"],)).fetchall()
    if len(rows) < 2:
        return None
    (t0, c0), (t1, c1) = (rows[0]["ts"], rows[0]["charge"]), (rows[-1]["ts"], rows[-1]["charge"])
    if c0 - c1 < 2 or t1 - t0 < 120:
        return {"ready": False}
    rate = (c0 - c1) / float(t1 - t0)            # % per second
    low = ucore.num(live, "battery.charge.low") or 0
    return {"ready": True, "rate_per_min": round(rate * 60, 3),
            "to_low": max(0, int((c1 - low) / rate)), "to_empty": int(c1 / rate),
            "since": t0}


def status(con, now):
    try:
        v = ucore.nut_list_vars()
        live = {k: v.get(k) for k in LIVE_KEYS}
        live["battery.runtime"] = ucore.runtime_of(v)
        live.update({ucore.XP + k: v.get(ucore.XP + k) for k in PACK_KEYS})
        live["driver.flag.us3000_frames"] = v.get("driver.flag.us3000_frames")
        err = None
    except ucore.NutError as e:
        live, err = None, str(e)
    last_poll = ucore.meta_get(con, "last_poll")
    try:
        pong = ucore.ctl_call({"op": "ping"}, timeout=5)
        controls = {"available": bool(pong.get("ok")), "version": pong.get("version"),
                    "allowed": pong.get("allowed", []), "error": pong.get("error")}
    except ucore.CtlError as e:
        controls = {"available": False, "error": str(e)}
    return {
        "controls": controls,
        "now": now,
        "live": live,
        "estimate": estimate(con, now, live),
        "comm_error": err,
        "since": _since(con, now),
        "health": ucore.meta_get(con, "health"),
        "collector": {"last_poll": last_poll,
                      "running": bool(last_poll and now - last_poll < 30)},
    }


def history(con, now, rng):
    span, bucket = RANGES.get(rng, RANGES["24h"])
    start = now - span
    # The collector adds the pack columns to older databases at its next start;
    # until then this read-only connection may not see them.
    have = {r[1] for r in con.execute("PRAGMA table_info(samples)")}
    agg = {"vbat": "AVG", "vdc": "AVG", "cell_min": "MIN", "cell_max": "MAX",
           "chg": "AVG", "dis": "AVG", "temp": "AVG", "b43": "AVG", "b44": "AVG",
           "c1": "AVG", "c2": "AVG", "c3": "AVG", "c4": "AVG", "t1": "AVG", "t2": "AVG"}
    pack_sql = "".join("%s(%s) AS %s, " % (f, c, c) if c in have else "NULL AS %s, " % c
                       for c, f in agg.items())
    rows = con.execute(
        "SELECT (ts / ?) * ? AS t, AVG(charge) AS charge, MIN(charge) AS charge_min, "
        "AVG(vin) AS vin, AVG(vout) AS vout, AVG(load) AS load, "
        + pack_sql + 
        "MAX(status LIKE '%OB%') AS ob, MAX(status = 'NOCOMM') AS nocomm "
        "FROM samples WHERE ts >= ? GROUP BY t ORDER BY t",
        (bucket, bucket, start)).fetchall()
    bands = con.execute(
        "SELECT start_ts, COALESCE(end_ts, ?) AS end_ts FROM outages "
        "WHERE COALESCE(end_ts, ?) >= ? ORDER BY start_ts", (now, now, start)).fetchall()
    return {"range": rng if rng in RANGES else "24h", "start": start, "end": now,
            "bucket": bucket, "points": [dict(r) for r in rows],
            "outages": [dict(b) for b in bands]}


def outages(con, now):
    out = []
    for r in con.execute("SELECT * FROM outages ORDER BY start_ts DESC LIMIT 500"):
        d = dict(r)
        end = d["end_ts"] or now
        d["duration"] = end - d["start_ts"]
        d["ongoing"] = d["end_ts"] is None
        drop = (d["start_charge"] - d["min_charge"]
                if d["start_charge"] is not None and d["min_charge"] is not None else None)
        # Only outages long enough to move the charge reading say anything about wear.
        d["rate"] = (round(drop / (d["duration"] / 60.0), 3)
                     if drop is not None and drop > 0 and d["duration"] >= 120 else None)
        d["lb_after"] = d["lb_ts"] - d["start_ts"] if d["lb_ts"] else None
        out.append(d)
    return {"outages": out}


def events(con, limit):
    rows = con.execute("SELECT ts, kind, detail FROM events ORDER BY ts DESC, id DESC LIMIT ?",
                       (max(1, min(limit, 500)),)).fetchall()
    return {"events": [dict(r) for r in rows]}


def control(body, user, db_path, now):
    try:
        req = json.loads(body or "{}")
    except ValueError:
        return 400, {"error": "body must be JSON"}
    cmd = req.get("cmd") if isinstance(req, dict) else None
    if cmd not in CONTROL_CMDS:
        return 400, {"error": "unknown command"}
    try:
        reply = ucore.ctl_call({"op": "instcmd", "cmd": cmd, "confirm": req.get("confirm") is True})
    except ucore.CtlError as e:
        return 502, {"ok": False, "error": str(e)}
    detail = "%s by %s: %s" % (cmd, user, "accepted by the UPS" if reply.get("ok")
                               else reply.get("error") or reply.get("result", "failed"))
    try:   # the CGI runs as the package user, so it may append to the collector's log
        con = ucore.db_open(db_path)
        con.execute("INSERT INTO events(ts, kind, detail) VALUES(?, 'CONTROL', ?)", (now, detail))
        con.commit()
        con.close()
    except Exception:
        pass
    return 200, reply


def handle(params, db_path=ucore.DEFAULT_DB, now=None, method="GET", body=None,
           user=None, same_origin=False):
    now = int(now or time.time())
    action = params.get("action", "status")
    if action == "control":
        if method != "POST":
            return 405, {"error": "control needs POST"}
        if not same_origin:   # browsers can't add this header cross-site without CORS
            return 403, {"error": "missing X-US3000 header"}
        return control(body, user, db_path, now)
    if not os.path.exists(db_path):
        return 503, {"error": "no data yet: the collector hasn't created its database"}
    con = ucore.db_open(db_path, readonly=True)
    try:
        if action == "status":
            return 200, status(con, now)
        if action == "history":
            return 200, history(con, now, params.get("range", "24h"))
        if action == "outages":
            return 200, outages(con, now)
        if action == "events":
            try:
                limit = int(params.get("limit", "100"))
            except ValueError:
                limit = 100
            return 200, events(con, limit)
        return 400, {"error": "unknown action"}
    finally:
        con.close()


def cgi_main(auth=ucore.dsm_admin_user, db_path=ucore.DEFAULT_DB, out=sys.stdout):
    env = os.environ
    params = dict(urllib.parse.parse_qsl(env.get("QUERY_STRING", "")))
    method = env.get("REQUEST_METHOD", "GET").upper()
    body = None
    if method == "POST":
        try:
            n = min(int(env.get("CONTENT_LENGTH") or 0), 4096)
        except ValueError:
            n = 0
        body = sys.stdin.read(n) if n else ""
    user = auth()
    if not user:
        code, payload = 403, {"error": "sign in to DSM as an administrator"}
    else:
        try:
            code, payload = handle(params, db_path, method=method, body=body, user=user,
                                   same_origin=env.get("HTTP_X_US3000") == "1")
        except Exception as e:     # keep the UI informative rather than a bare 500 page
            code, payload = 500, {"error": "%s: %s" % (type(e).__name__, e)}
    reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 405: "Method Not Allowed",
              500: "Internal Server Error", 502: "Bad Gateway",
              503: "Service Unavailable"}[code]
    out.write("Status: %d %s\r\nContent-Type: application/json; charset=utf-8\r\n"
              "Cache-Control: no-store\r\n\r\n" % (code, reason))
    out.write(json.dumps(payload))
