"""Offline tests: drive the collector with a scripted UPS and a fake clock,
then check what the web API returns. Run: python3 -I tests/test_backend.py"""

import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "package", "lib"))
sys.path.insert(0, os.path.join(HERE, "..", "package", "bin"))
import ucore      # noqa: E402
import webapi     # noqa: E402
import collector  # noqa: E402


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def ups(status, charge, runtime=65535, vin=12.0):
    return {"ups.status": status, "battery.charge": str(charge), "battery.runtime": str(runtime),
            "input.voltage": str(vin), "output.voltage": "12.0", "ups.load": "1",
            "battery.charge.low": "20", "driver.version": "2.8.5"}


def run(c, clock, script):
    """script: list of (seconds, vars or exception)"""
    for secs, state in script:
        def q(state=state):
            if isinstance(state, Exception):
                raise state
            return state
        c.query = q
        steps = int(secs // 5)
        for _ in range(steps):
            c.poll()
            clock.t += 5


fails = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


tmp = tempfile.mkdtemp()
db = os.path.join(tmp, "t.db")
clock = Clock(1_800_000_000)
con = ucore.db_open(db)
c = collector.Collector(con, health=lambda v, e: {"level": "ok", "checks": []}, clock=clock)
c.startup()

# 10 min mains, 12 min outage dropping 100 -> 76 with LB at the end, then mains again.
script = [(600, ups("OL DISCHRG", 100))]
ch = 100
for i in range(12):
    ch -= 2
    st = "OB DISCHRG LB" if ch <= 80 else "OB DISCHRG"
    script.append((60, ups(st, ch, runtime=900 - i * 60, vin=0.0)))
script.append((300, ups("OL DISCHRG CHRG", ch)))
script.append((30, ucore.NutError("Connection refused")))
script.append((30, ups("OL DISCHRG CHRG", ch + 1)))
run(c, clock, script)

o = con.execute("SELECT * FROM outages").fetchall()
check(len(o) == 1, "one outage recorded")
o = dict(o[0])
check(o["end_reason"] == "power_restored", "outage closed by power restore")
check(o["start_charge"] == 98 and o["min_charge"] == 76, "start/min charge tracked (%s/%s)" % (o["start_charge"], o["min_charge"]))
check(o["runtime_start"] == 900, "first real runtime estimate kept (%s)" % o["runtime_start"])
check(o["lb_ts"] is not None and o["lb_charge"] == 80, "first LB recorded at 80%")
kinds = [r["kind"] for r in con.execute("SELECT kind FROM events ORDER BY id")]
check(kinds == ["COLLECTOR_START", "ON_BATTERY", "LOW_BATTERY", "ON_MAINS", "COMM_LOST", "COMM_OK"],
      "event sequence %s" % kinds)
n_ob = con.execute("SELECT COUNT(*) FROM samples WHERE status LIKE 'OB%'").fetchone()[0]
check(60 <= n_ob <= 80, "denser sampling on battery (%d samples in 12 min)" % n_ob)

# NAS dies mid-outage: open outage, then collector restarts 10 min later.
run(c, clock, [(120, ups("OB DISCHRG", ch))])
clock.t += 600
c2 = collector.Collector(con, health=c.health, clock=clock)
c2.startup()
last = dict(con.execute("SELECT * FROM outages ORDER BY id DESC LIMIT 1").fetchone())
check(last["end_reason"] == "nas_down" and last["end_ts"] is not None, "stale outage closed as nas_down")

# Restart within the resume window keeps the outage open.
run(c2, clock, [(60, ups("OB DISCHRG", ch))])
clock.t += 30
c3 = collector.Collector(con, health=c.health, clock=clock)
c3.startup()
check(c3.open_outage() is not None, "quick restart during an outage keeps it open")
run(c3, clock, [(30, ups("OL", ch))])
check(c3.open_outage() is None, "and it closes normally afterwards")
con.close()

# ---- web API on top of that data
code, body = webapi.handle({"action": "outages"}, db, now=clock.t)
check(code == 200 and len(body["outages"]) == 3, "API lists 3 outages")
first = body["outages"][-1]
check(first["rate"] is not None and abs(first["rate"] - 22 / 12.0) < 0.2,
      "discharge rate ~1.83 %%/min (%s)" % first["rate"])
check(first["lb_after"] is not None, "LB time-into-outage reported")
for rng in ["1h", "24h", "7d", "30d", "bogus"]:
    code, body = webapi.handle({"action": "history", "range": rng}, db, now=clock.t)
    check(code == 200 and body["points"] and body["outages"] is not None,
          "history %s -> %d points, %d bands" % (rng, len(body["points"]), len(body["outages"])))
code, body = webapi.handle({"action": "events", "limit": "5"}, db, now=clock.t)
check(code == 200 and len(body["events"]) == 5, "events limit")
code, _ = webapi.handle({"action": "nope"}, db, now=clock.t)
check(code == 400, "unknown action -> 400")
code, _ = webapi.handle({"action": "status"}, os.path.join(tmp, "missing.db"))
check(code == 503, "missing DB -> 503")

# CGI wrapper: auth refused / accepted
buf = io.StringIO()
webapi.cgi_main(auth=lambda: None, db_path=db, out=buf)
check(buf.getvalue().startswith("Status: 403"), "CGI refuses non-admins")
os.environ["QUERY_STRING"] = "action=outages&SynoToken=abc"
buf = io.StringIO()
webapi.cgi_main(auth=lambda: "admin", db_path=db, out=buf)
head, _, payload = buf.getvalue().partition("\r\n\r\n")
check(head.startswith("Status: 200") and "outages" in json.loads(payload), "CGI serves admins")

# ---- addon boot status (v1.2.0 status file vs the kernel boot ID)
bdir = tempfile.mkdtemp()
ucore.ADDON_STATUS = os.path.join(bdir, "status")
ucore.BOOT_ID = os.path.join(bdir, "boot_id")
open(ucore.BOOT_ID, "w").write("aaaa-1111\n")
lvl, msg = ucore.addon_boot_status()
check(lvl == "warning" and "older than v1.2.0" in msg, "no status file -> warning")
open(ucore.ADDON_STATUS, "w").write("version=1.2.0\nmode=late\nboot_id=aaaa-1111\ntime=t\nresult=ok\nerrors=\n")
check(ucore.addon_boot_status()[0] == "ok", "status from this boot, ok -> ok")
open(ucore.ADDON_STATUS, "w").write("version=1.2.0\nmode=late\nboot_id=bbbb-2222\ntime=t\nresult=ok\nerrors=\n")
lvl, msg = ucore.addon_boot_status()
check(lvl == "critical" and "did not run at this boot" in msg, "status from an earlier boot -> critical")
open(ucore.ADDON_STATUS, "w").write("version=1.2.0\nmode=late\nboot_id=aaaa-1111\ntime=t\nresult=error\nerrors=driver missing\n")
lvl, msg = ucore.addon_boot_status()
check(lvl == "critical" and "driver missing" in msg, "errors at this boot -> critical with the message")

# ---- control endpoint against a fake us3000-ctl
import socketserver, threading  # noqa: E401,E402
ctl_reqs = []


class FakeCtl(socketserver.StreamRequestHandler):
    def handle(self):
        req = json.loads(self.rfile.readline())
        ctl_reqs.append(req)
        if req.get("op") == "ping":
            rep = {"ok": True, "version": "1.2.0", "allowed": sorted(webapi.CONTROL_CMDS)}
        elif req.get("cmd") == "test.battery.start.quick":
            rep = {"ok": False, "error": "refused: the UPS is on battery"}
        else:
            rep = {"ok": True, "code": 0, "result": "handled"}
        self.wfile.write((json.dumps(rep) + "\n").encode())


ucore.CTL_SOCK = os.path.join(bdir, "ctl.sock")
ctl_srv = socketserver.ThreadingUnixStreamServer(ucore.CTL_SOCK, FakeCtl)
threading.Thread(target=ctl_srv.serve_forever, daemon=True).start()

code, _ = webapi.handle({"action": "control"}, db, now=clock.t, method="GET", body='{"cmd":"beeper.enable"}', same_origin=True)
check(code == 405, "control via GET -> 405")
code, _ = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"beeper.enable"}', same_origin=False)
check(code == 403, "control without the X-US3000 header -> 403")
code, _ = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"load.off"}', same_origin=True)
check(code == 400 and not any(r.get("cmd") == "load.off" for r in ctl_reqs), "unknown command never reaches the gatekeeper")
code, _ = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body="not json", same_origin=True)
check(code == 400, "malformed body -> 400")
code, body = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"beeper.enable"}', user="admin", same_origin=True)
check(code == 200 and body["ok"] and ctl_reqs[-1] == {"op": "instcmd", "cmd": "beeper.enable", "confirm": False}, "beeper.enable forwarded")
code, body = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"test.battery.start.deep","confirm":true}', user="admin", same_origin=True)
check(code == 200 and ctl_reqs[-1]["confirm"] is True, "deep test forwards confirm=true")
code, body = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"test.battery.start.quick"}', user="admin", same_origin=True)
check(code == 200 and not body["ok"] and "on battery" in body["error"], "gatekeeper refusal passed through")
code, body = webapi.handle({"action": "events", "limit": "5"}, db, now=clock.t)
ctl_events = [e for e in body["events"] if e["kind"] == "CONTROL"]
check(len(ctl_events) == 3 and "beeper.enable by admin: accepted by the UPS" in [e["detail"] for e in ctl_events],
      "control actions recorded as events with the user")
ucore.nut_list_vars = lambda: {"ups.status": "OL", "ups.beeper.status": "enabled"}
code, body = webapi.handle({"action": "status"}, db, now=clock.t)
check(body["controls"]["available"] and body["controls"]["version"] == "1.2.0", "status reports controls available")
ctl_srv.shutdown(); ctl_srv.server_close(); os.unlink(ucore.CTL_SOCK)
code, body = webapi.handle({"action": "status"}, db, now=clock.t)
check(not body["controls"]["available"] and "v1.2.0" in body["controls"]["error"], "missing gatekeeper -> controls unavailable with reason")
code, body = webapi.handle({"action": "control"}, db, now=clock.t, method="POST", body='{"cmd":"beeper.enable"}', user="admin", same_origin=True)
check(code == 502, "control with no gatekeeper -> 502")

# ---- collector records beeper / test-result changes
con = ucore.db_open(db)
c4 = collector.Collector(con, health=lambda v, e: {"level": "ok", "checks": []}, clock=clock)
for beep, test in [("disabled", "No test initiated"), ("disabled", "No test initiated"), ("enabled", "In progress"), ("enabled", "Done and passed")]:
    st = ups("OL", 100); st["ups.beeper.status"] = beep; st["ups.test.result"] = test
    c4.query = lambda st=st: st
    c4.poll(); clock.t += 5
kinds = [(r["kind"], r["detail"]) for r in con.execute("SELECT kind, detail FROM events WHERE kind IN ('BEEPER','TEST_RESULT') ORDER BY id")]
check(kinds == [("TEST_RESULT", "none → No test initiated"), ("BEEPER", "disabled → enabled"), ("TEST_RESULT", "No test initiated → In progress"), ("TEST_RESULT", "In progress → Done and passed")],
      "beeper/test changes recorded once each: %s" % kinds)
# The US3000 only reports ups.test.result after its first test (seen live 2026-10-22).
st = ups("OL", 100); st["ups.beeper.status"] = "enabled"; st.pop("ups.test.result", None)
con.execute("DELETE FROM meta WHERE key='last:ups.test.result'")
for result in (None, None, "Done and passed"):
    st2 = dict(st)
    if result:
        st2["ups.test.result"] = result
    c4.query = lambda st2=st2: st2
    c4.poll(); clock.t += 5
last = con.execute("SELECT detail FROM events WHERE kind='TEST_RESULT' ORDER BY id DESC LIMIT 1").fetchone()["detail"]
check(last == "none → Done and passed", "first-ever test result is logged (%s)" % last)
con.close()

# Low-battery logic row of the health panel (addon 1.3.0 reads the 0x71 vendor report).
V = {"battery.charge.low": "20", "driver.flag.us3000_frames": "enabled",
     "experimental.us3000.firmware": "3.7"}
for status, level in (("ok", "ok"), ("stale", "critical"), ("waiting", "warning"),
                      ("unsupported-model", "warning"), (None, "warning")):
    v = dict(V)
    if status:
        v["experimental.us3000.frame.status"] = status
        v["experimental.us3000.frame.age"] = "42"
    got = ucore.lb_check(v)[0]
    check(got == level, "lb_check frames %s -> %s (got %s)" % (status, level, got))
check(ucore.lb_check({"driver.flag.ignorelb": "enabled", "battery.charge": "0",
                      "battery.charge.low": "20"})[0] == "critical",
      "old ignorelb setup with the charge stuck at 0 is flagged")
check(ucore.lb_check({"driver.flag.ignorelb": "enabled", "battery.charge": "80",
                      "battery.charge.low": "20"})[0] == "ok", "ignorelb with a live charge is fine")
check(ucore.lb_check({})[0] == "warning", "no LB logic at all is a warning")

# ---- vendor-report fields (addon 1.3.0): migration, recording, events, estimate
import sqlite3  # noqa: E402
old = os.path.join(tmp, "old.db")
oc = sqlite3.connect(old)
oc.executescript(ucore.SCHEMA +   # the schema before the pack columns
                 "INSERT INTO samples VALUES (1, 'OL', 100, NULL, 12, 12, 1);")
oc.commit(); oc.close()
code, body = webapi.handle({"action": "history", "range": "30d"}, old, now=1000)
check(code == 200 and body["points"][0]["vbat"] is None, "history works on a not-yet-migrated database")
con = ucore.db_open(old)
cols = {r[1] for r in con.execute("PRAGMA table_info(samples)")}
check({c for c, _ in ucore.PACK_COLS} <= cols, "db_open adds the pack columns to an old database")
check(con.execute("SELECT charge FROM samples WHERE ts=1").fetchone()[0] == 100, "old rows survive the migration")
con.close()


def pack_ups(status, charge, fs="ok", pack="13.20"):
    v = ups(status, charge)
    v.update({"driver.flag.us3000_frames": "enabled", "battery.voltage": pack,
              "experimental.us3000.frame.status": fs, "experimental.us3000.frame.age": "12",
              "experimental.us3000.input.voltage": "0.26",
              "experimental.us3000.charge.current.raw": "0",
              "experimental.us3000.discharge.current.raw": "10",
              "experimental.us3000.temperature1": "25", "experimental.us3000.temperature2": "30",
              "experimental.us3000.byte43": "98", "experimental.us3000.byte44": "95",
              "experimental.us3000.raw20": "867", "experimental.us3000.raw24": "580",
              "experimental.us3000.raw28": "11"})
    for i, mv in enumerate(("3.301", "3.295", "3.299", "3.298")):
        v["experimental.us3000.cell%d.voltage" % (i + 1)] = mv
    return v


check(ucore.pack_of(pack_ups("OB", 90, fs="stale"))["vbat"] is None, "stale frames are not recorded")
p = ucore.pack_of(pack_ups("OB", 90))
check(p["vbat"] == 13.2 and p["cell_min"] == 3.295 and p["cell_max"] == 3.301 and p["temp"] == 30
      and p["dis"] == 10 and p["vdc"] == 0.26 and p["b43"] == 98 and p["b44"] == 95
      and (p["c1"], p["c2"], p["c3"], p["c4"]) == (3.301, 3.295, 3.299, 3.298)
      and (p["t1"], p["t2"]) == (25, 30),
      "pack_of reads the vendor-report vars: %s" % p)

pdb = os.path.join(tmp, "pack.db")
pclock = Clock(1_900_000_000)
con = ucore.db_open(pdb)
c5 = collector.Collector(con, health=lambda v, e: {"level": "ok", "checks": []}, clock=pclock)
c5.startup()
seq = [(60, pack_ups("OL", 100, fs="waiting")), (60, pack_ups("OL", 100))]
chg = 100
for i in range(10):       # 10 min on battery, 1 % per minute
    chg -= 1
    seq.append((60, pack_ups("OB", chg, pack="%.2f" % (13.2 - i * 0.02))))
seq.append((30, pack_ups("OB", chg, fs="stale")))
seq.append((30, pack_ups("OB", chg)))
run(c5, pclock, seq)
row = con.execute("SELECT vbat, cell_min, dis, c1, c4, t1, t2 FROM samples WHERE vbat IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
check(row is not None and row["cell_min"] == 3.295 and row["dis"] == 10, "collector stores pack readings")
check(row["c1"] == 3.301 and row["c4"] == 3.298 and row["t1"] == 25 and row["t2"] == 30,
      "collector stores each cell and each temperature sensor")
kinds = [(r["kind"], r["detail"]) for r in con.execute(
    "SELECT kind, detail FROM events WHERE kind LIKE 'BATTERY_REPORT%' ORDER BY id")]
check([k for k, _ in kinds] == ["BATTERY_REPORT_OK", "BATTERY_REPORT_LOST", "BATTERY_REPORT_OK"],
      "battery report events: first reading, lost, back (%s)" % kinds)
check("first reading" in kinds[0][1] and "12s" in kinds[1][1], "report event details: %s" % kinds)
con.close()

ucore.nut_list_vars = lambda: pack_ups("OB", chg)
code, body = webapi.handle({"action": "status"}, pdb, now=pclock.t)
e = body["estimate"]
check(e and e["ready"] and 0.75 <= e["rate_per_min"] <= 1.05, "estimate: drain rate about 1 %%/min, less the minute without data (%s)" % e)
check(e and 70 * 60 <= e["to_low"] <= 95 * 60 and e["to_empty"] > e["to_low"],
      "estimate: time to LB and to empty (%s)" % e)
check(body["live"]["experimental.us3000.cell1.voltage"] == "3.301", "status passes vendor-report vars")
check(body["live"]["experimental.us3000.byte43"] == "98" and body["live"]["experimental.us3000.byte44"] == "95",
      "status passes the byte 43/44 vars the pack card shows")
check(body["live"]["experimental.us3000.raw20"] == "867" and body["live"]["experimental.us3000.raw28"] == "11",
      "status passes the unidentified raw fields")
ucore.nut_list_vars = lambda: pack_ups("OL", chg)
code, body = webapi.handle({"action": "status"}, pdb, now=pclock.t)
check(body["estimate"] is None, "no estimate on mains")
code, body = webapi.handle({"action": "history", "range": "1h"}, pdb, now=pclock.t)
check(any(pt["vbat"] for pt in body["points"]) and any(pt["dis"] for pt in body["points"]),
      "history carries pack voltage and current")

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
