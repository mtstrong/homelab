"""netmon: watch the home internet connection from inside the cluster.

- Pings every target once a second over unprivileged ICMP (the pod sets net.ipv4.ping_group_range).
- Runs an Ookla speed test at startup, every SPEEDTEST_EVERY_HOURS hours, and when packet loss to the
  internet targets starts (at most once per TRIGGER_COOLDOWN_MIN). Pings pause while a test runs so
  the test's own load isn't counted as loss.
- Serves Prometheus metrics on :9101/metrics.
- If SHEETS_URL and SHEETS_TOKEN are set, appends rows to a Google Sheet through the Apps Script web
  app in sheets-apps-script.gs: "Speed tests" (one per test), "Hourly" (one per hour) and
  "Loss events" (one per event). Rows that fail to send (e.g. during an outage) are retried.

Standard library only, so it runs on the stock python:alpine image.
"""
import json
import logging
import os
import queue
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("netmon")

TARGETS = [tuple(x.split("=", 1)) for x in
           os.environ.get("TARGETS", "pfsense=192.168.2.1,xfinity-gw=10.0.0.1,1.1.1.1=1.1.1.1,8.8.8.8=8.8.8.8")
           .split(",")]
INTERNET = os.environ.get("INTERNET_TARGETS", "1.1.1.1,8.8.8.8").split(",")
LOSS_THRESHOLD_PCT = float(os.environ.get("LOSS_THRESHOLD_PCT", "5"))
SPEEDTEST_EVERY_HOURS = int(os.environ.get("SPEEDTEST_EVERY_HOURS", "4"))
# Scheduled tests run when UTC hour % EVERY == OFFSET. 2 = 00:00/04:00/08:00... US Central standard time.
SPEEDTEST_UTC_OFFSET = int(os.environ.get("SPEEDTEST_UTC_HOUR_OFFSET", "2"))
TRIGGER_COOLDOWN = int(os.environ.get("TRIGGER_COOLDOWN_MIN", "30")) * 60
SPEEDTEST_BIN = os.environ.get("SPEEDTEST_BIN", "/opt/ookla/speedtest")
SHEETS_URL = os.environ.get("SHEETS_URL", "").strip()
SHEETS_TOKEN = os.environ.get("SHEETS_TOKEN", "").strip()
PING_TIMEOUT = 1.0
MIN_SAMPLES = 30  # a minute with fewer pings (mostly paused for a speed test) counts as neither lossy nor clean

lock = threading.Lock()
testing = threading.Event()


class Target:
    def __init__(self, name, ip):
        self.name, self.ip = name, ip
        self.sent_total = self.recv_total = 0
        self.m_sent = self.m_recv = 0
        self.m_rtts = []
        self.h_sent = self.h_recv = 0
        self.h_rtts = []
        self.last_loss = 0.0
        self.last_rtt_avg = self.last_rtt_max = None

    def record(self, ok, rtt):
        self.sent_total += 1
        self.m_sent += 1
        if ok:
            self.recv_total += 1
            self.m_recv += 1
            self.m_rtts.append(rtt)

    def take_minute(self):
        """Close the current minute; returns (sent, received, rtts) and folds it into the hour."""
        out = (self.m_sent, self.m_recv, self.m_rtts)
        self.h_sent += self.m_sent
        self.h_recv += self.m_recv
        self.h_rtts.extend(self.m_rtts)
        self.m_sent = self.m_recv = 0
        self.m_rtts = []
        if out[0]:
            self.last_loss = 100.0 * (out[0] - out[1]) / out[0]
        if out[2]:
            self.last_rtt_avg = sum(out[2]) / len(out[2])
            self.last_rtt_max = max(out[2])
        return out

    def take_hour(self):
        out = (self.h_sent, self.h_recv, self.h_rtts)
        self.h_sent = self.h_recv = 0
        self.h_rtts = []
        return out


targets = [Target(n, ip) for n, ip in TARGETS]
by_name = {t.name: t for t in targets}
missing = [n for n in INTERNET if n not in by_name]
if missing:
    raise SystemExit(f"INTERNET_TARGETS {missing} are not in TARGETS")

# Speed test state (read by /metrics)
st = {"download_bps": None, "upload_bps": None, "latency": None, "jitter": None,
      "loaded_down": None, "loaded_up": None, "last_ts": None, "last_trigger_ts": 0.0,
      "runs": {}, "failures": 0, "loss_events": 0, "sheets_errors": 0, "hour_tests": 0}
st_queue = queue.Queue()
st_pending = set()
sheet_rows = deque(maxlen=5000)


def loss_pct(sent, recv):
    return round(100.0 * (sent - recv) / sent, 2) if sent else None


def ms(seconds):
    return round(seconds * 1000, 1) if seconds is not None else None


def when(ts):
    return {"epoch_ms": int(ts * 1000)}  # the Apps Script turns this into a Date in the sheet's time zone


# ---------------------------------------------------------------- Google Sheets

def queue_row(sheet, header, row):
    if SHEETS_URL and SHEETS_TOKEN:
        sheet_rows.append({"token": SHEETS_TOKEN, "sheet": sheet, "header": header, "row": row})


def sheets_sender():
    while True:
        if not sheet_rows:
            time.sleep(2)
            continue
        item = sheet_rows[0]
        try:
            req = urllib.request.Request(SHEETS_URL, data=json.dumps(item).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode(errors="replace").strip()
            if body != "ok":
                raise RuntimeError(f"Apps Script answered {body[:200]!r}")
            sheet_rows.popleft()
        except Exception as e:  # keep the row and retry; the internet may be the thing that's down
            st["sheets_errors"] += 1
            log.warning("Sheets append to %r failed (%s); %d rows waiting", item["sheet"], e, len(sheet_rows))
            time.sleep(60)


# ---------------------------------------------------------------- pinging

def icmp_echo(seq):
    payload = b"netmon-ping"
    hdr = struct.pack("!BBHHH", 8, 0, 0, 0, seq)
    data = hdr + payload
    s = sum((data[i] << 8) + (data[i + 1] if i + 1 < len(data) else 0) for i in range(0, len(data), 2))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return struct.pack("!BBHHH", 8, 0, ~s & 0xFFFF, 0, seq) + payload


def pinger(t):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    seq = 0
    next_send = time.monotonic()
    while True:
        next_send += 1.0
        if not testing.is_set():
            seq = (seq + 1) & 0xFFFF
            t0 = time.monotonic()
            ok = False
            try:
                sock.sendto(icmp_echo(seq), (t.ip, 0))
                deadline = t0 + PING_TIMEOUT
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    sock.settimeout(remaining)
                    data, _ = sock.recvfrom(1024)
                    # On ICMP datagram sockets Linux hands back just the ICMP message (no IP header).
                    if len(data) >= 8 and data[0] == 0 and struct.unpack("!H", data[6:8])[0] == seq:
                        ok = True
                        break
            except socket.timeout:
                pass
            except OSError as e:  # no route, network unreachable... all count as lost
                log.debug("ping %s: %s", t.ip, e)
            rtt = time.monotonic() - t0
            if not testing.is_set():  # a speed test started mid-ping: drop the sample
                with lock:
                    t.record(ok, rtt)
        delay = next_send - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_send = time.monotonic()


# ---------------------------------------------------------------- loss events and hourly summary

event = None
hour_loss_minutes = 0
EVENT_HEADER = ["Start", "End", "Minutes", "Peak internet loss %", "Avg internet loss %",
                "Peak xfinity-gw loss %", "Peak pfsense loss %", "Likely location"]


def close_event(ev):
    st["loss_events"] += 1
    gw, pf = ev["peak"].get("xfinity-gw", 0), ev["peak"].get("pfsense", 0)
    if pf >= LOSS_THRESHOLD_PCT:
        where = "Inside the home network (pfSense unreachable too)"
    elif gw >= LOSS_THRESHOLD_PCT:
        where = "Between pfSense and the Xfinity gateway"
    else:
        where = "Beyond the Xfinity gateway (Comcast line/network)"
    minutes = int((ev["end"] - ev["start"]) / 60)
    log.warning("loss event %s..%s, peak %.1f%% (%s)", time.ctime(ev["start"]), time.ctime(ev["end"]),
                ev["peak_inet"], where)
    queue_row("Loss events", EVENT_HEADER,
              [when(ev["start"]), when(ev["end"]), minutes, ev["peak_inet"],
               round(sum(ev["losses"]) / len(ev["losses"]), 2), gw, pf, where])


def handle_minute(minute_start, snap):
    global event, hour_loss_minutes
    inet = [loss_pct(*snap[n][:2]) for n in INTERNET if snap[n][0] >= MIN_SAMPLES]
    if len(inet) < len(INTERNET):
        return  # mostly paused for a speed test: neutral
    inet_loss = min(inet)  # both internet targets must be losing, so one host rate-limiting ICMP isn't an event
    if inet_loss >= LOSS_THRESHOLD_PCT:
        hour_loss_minutes += 1
        if event is None:
            event = {"start": minute_start, "losses": [], "peak": {}, "peak_inet": 0.0, "clean": 0}
            if time.time() - st["last_trigger_ts"] >= TRIGGER_COOLDOWN:
                st["last_trigger_ts"] = time.time()
                request_speedtest("packet-loss")
        event["losses"].append(inet_loss)
        event["peak_inet"] = max(event["peak_inet"], inet_loss)
        for name, (sent, recv, _) in snap.items():
            if sent:
                event["peak"][name] = max(event["peak"].get(name, 0), loss_pct(sent, recv))
        event["end"] = minute_start + 60
        event["clean"] = 0
    elif event is not None:
        event["clean"] += 1
        if event["clean"] >= 2:
            close_event(event)
            event = None


def flush_hour(hour_start):
    global hour_loss_minutes
    with lock:
        hours = {t.name: t.take_hour() for t in targets}
    rtts = [r for n in INTERNET for r in hours[n][2]]
    header = ["Hour"] + [f"{t.name} loss %" for t in targets] + \
             ["Internet avg ms", "Internet max ms", "Minutes with loss", "Speed tests"]
    row = [when(hour_start)] + [loss_pct(*hours[t.name][:2]) for t in targets] + \
          [ms(sum(rtts) / len(rtts)) if rtts else None, ms(max(rtts)) if rtts else None,
           hour_loss_minutes, st["hour_tests"]]
    queue_row("Hourly", header, row)
    hour_loss_minutes = 0
    st["hour_tests"] = 0


def minute_loop():
    while True:
        time.sleep(60 - time.time() % 60 + 0.2)  # just after each minute boundary
        minute_start = int(time.time() // 60 * 60) - 60
        with lock:
            snap = {t.name: t.take_minute() for t in targets}
        try:
            handle_minute(minute_start, snap)
            if (minute_start + 60) % 3600 == 0:
                flush_hour(minute_start + 60 - 3600)
        except Exception:
            log.exception("minute processing failed")


# ---------------------------------------------------------------- speed tests

SPEED_HEADER = ["Time", "Trigger", "Download Mbps", "Upload Mbps", "Idle ping ms", "Jitter ms",
                "Loaded ping down ms", "Loaded ping up ms", "Server", "Result URL", "Error"]


def request_speedtest(trigger):
    if trigger not in st_pending:
        st_pending.add(trigger)
        st_queue.put(trigger)


def run_speedtest(trigger):
    started = time.time()
    testing.set()
    time.sleep(PING_TIMEOUT + 0.2)  # let in-flight pings finish before loading the line
    err = None
    res = {}
    try:
        p = subprocess.run([SPEEDTEST_BIN, "--accept-license", "--accept-gdpr", "-f", "json", "-p", "no"],
                           capture_output=True, text=True, timeout=180)
        for line in p.stdout.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") == "result":
                res = obj
        if not res:
            err = (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:300]
    except Exception as e:
        err = str(e)[:300]
    finally:
        testing.clear()

    st["runs"][trigger] = st["runs"].get(trigger, 0) + 1
    st["hour_tests"] += 1
    if res:
        down = res["download"]["bandwidth"] * 8
        up = res["upload"]["bandwidth"] * 8
        st.update(download_bps=down, upload_bps=up, latency=res["ping"]["latency"] / 1000,
                  jitter=res["ping"]["jitter"] / 1000,
                  loaded_down=res["download"].get("latency", {}).get("iqm", 0) / 1000,
                  loaded_up=res["upload"].get("latency", {}).get("iqm", 0) / 1000, last_ts=time.time())
        log.info("speed test (%s): %.0f down / %.0f up Mbps, %.1f ms", trigger, down / 1e6, up / 1e6,
                 res["ping"]["latency"])
        srv = res.get("server", {})
        queue_row("Speed tests", SPEED_HEADER,
                  [when(started), trigger, round(down / 1e6, 1), round(up / 1e6, 1),
                   round(res["ping"]["latency"], 1), round(res["ping"]["jitter"], 1),
                   round(res["download"].get("latency", {}).get("iqm", 0), 1),
                   round(res["upload"].get("latency", {}).get("iqm", 0), 1),
                   f"{srv.get('name', '')} ({srv.get('location', '')})", res.get("result", {}).get("url", ""), ""])
    else:
        st["failures"] += 1
        log.warning("speed test (%s) failed: %s", trigger, err)
        queue_row("Speed tests", SPEED_HEADER, [when(started), trigger] + [None] * 8 + [err])


def speedtest_worker():
    while True:
        trigger = st_queue.get()
        st_pending.discard(trigger)
        try:
            run_speedtest(trigger)
        except Exception:
            log.exception("speed test crashed")


def scheduler():
    last = None
    while True:
        time.sleep(20)
        now = time.gmtime()
        slot = (now.tm_year, now.tm_yday, now.tm_hour)
        if (now.tm_min == 0 and slot != last
                and now.tm_hour % SPEEDTEST_EVERY_HOURS == SPEEDTEST_UTC_OFFSET % SPEEDTEST_EVERY_HOURS):
            last = slot
            request_speedtest("scheduled")


# ---------------------------------------------------------------- metrics

def render_metrics():
    out = []

    def metric(name, kind, help_, samples):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            if value is None:
                continue
            lab = ",".join(f'{k}="{v}"' for k, v in labels.items())
            out.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    with lock:
        rows = [({"target": t.name, "ip": t.ip}, t) for t in targets]
        metric("netmon_ping_sent_total", "counter", "Pings sent (paused during speed tests)",
               [(lab, t.sent_total) for lab, t in rows])
        metric("netmon_ping_received_total", "counter", "Ping replies received within 1s",
               [(lab, t.recv_total) for lab, t in rows])
        metric("netmon_ping_loss_ratio", "gauge", "Packet loss over the last full minute",
               [(lab, t.last_loss / 100) for lab, t in rows])
        metric("netmon_ping_rtt_seconds", "gauge", "Average round trip over the last full minute",
               [(lab, t.last_rtt_avg) for lab, t in rows])
        metric("netmon_ping_rtt_max_seconds", "gauge", "Slowest round trip over the last full minute",
               [(lab, t.last_rtt_max) for lab, t in rows])
    metric("netmon_speedtest_running", "gauge", "1 while a speed test runs", [({}, int(testing.is_set()))])
    metric("netmon_speedtest_download_bits_per_second", "gauge", "Last speed test download",
           [({}, st["download_bps"])])
    metric("netmon_speedtest_upload_bits_per_second", "gauge", "Last speed test upload", [({}, st["upload_bps"])])
    metric("netmon_speedtest_latency_seconds", "gauge", "Last speed test idle latency", [({}, st["latency"])])
    metric("netmon_speedtest_jitter_seconds", "gauge", "Last speed test idle jitter", [({}, st["jitter"])])
    metric("netmon_speedtest_loaded_latency_seconds", "gauge", "Last speed test latency under load (IQM)",
           [({"direction": "download"}, st["loaded_down"]), ({"direction": "upload"}, st["loaded_up"])])
    metric("netmon_speedtest_last_success_timestamp_seconds", "gauge", "When the last speed test succeeded",
           [({}, st["last_ts"])])
    metric("netmon_speedtest_runs_total", "counter", "Speed tests run, by trigger",
           [({"trigger": k}, v) for k, v in st["runs"].items()])
    metric("netmon_speedtest_failures_total", "counter", "Speed tests that returned no result", [({}, st["failures"])])
    metric("netmon_loss_events_total", "counter", "Packet loss events closed", [({}, st["loss_events"])])
    metric("netmon_loss_event_active", "gauge", "1 while a packet loss event is open", [({}, int(event is not None))])
    metric("netmon_sheets_errors_total", "counter", "Failed Google Sheets appends", [({}, st["sheets_errors"])])
    metric("netmon_sheets_rows_pending", "gauge", "Rows waiting to be sent to Google Sheets", [({}, len(sheet_rows))])
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            body, ctype = render_metrics().encode(), "text/plain; version=0.0.4"
        elif self.path == "/healthz":
            body, ctype = b"ok", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("targets %s, internet %s, loss threshold %.1f%%, speed test every %dh, sheets %s",
             TARGETS, INTERNET, LOSS_THRESHOLD_PCT, SPEEDTEST_EVERY_HOURS, "on" if SHEETS_URL else "off")
    for t in targets:
        threading.Thread(target=pinger, args=(t,), daemon=True, name=f"ping-{t.name}").start()
    for fn in (minute_loop, speedtest_worker, scheduler, sheets_sender):
        threading.Thread(target=fn, daemon=True, name=fn.__name__).start()
    request_speedtest("startup")
    ThreadingHTTPServer(("", 9101), Handler).serve_forever()


if __name__ == "__main__":
    main()
