"""Phone view: a read-only stats page served on the local network.

Open http://<this PC's address>:<port> on a phone on the same Wi-Fi. The page fetches
/api/stats every few seconds. It can Start and Stop the bot (dashboard.phone_controls),
but only for a phone on Tailscale or this PC itself, never for other devices on the home
network, and nothing on it can change settings.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger(__name__)


def _private_lan(ip: str) -> bool:
    """A home-network address (192.168.x, 10.x, 172.16-31.x). 100.64-127.x is left out:
    VPN apps use that range, and the first build showed such an address that the phone
    couldn't reach."""
    a, b = (int(p) for p in ip.split(".")[:2])
    return a == 192 and b == 168 or a == 10 or a == 172 and 16 <= b <= 31


def addresses() -> list[str]:
    """This PC's IPv4 addresses, home-network ones first (no packet is sent)."""
    found: list[str] = []
    try:  # on Windows this lists every network adapter, Ethernet included
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:  # the address of the default route, which a VPN can take over
        s.connect(("10.255.255.255", 1))
        found.append(s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    unique = [ip for i, ip in enumerate(found) if ip not in found[:i] and not ip.startswith("127.")]
    return sorted(unique, key=lambda ip: not _private_lan(ip))


TAILSCALE_EXE = r"C:\Program Files\Tailscale\tailscale.exe"


def tailscale_address() -> str | None:
    """This PC's Tailscale address, asked from the Tailscale app, or None without it.

    VPN apps and Tailscale all use 100.64-127.x addresses, so the address alone
    can't say which one is Tailscale's.
    """
    exe = shutil.which("tailscale") or (TAILSCALE_EXE if os.path.exists(TAILSCALE_EXE) else None)
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    ip = out.strip().splitlines()[0].strip() if out.strip() else ""
    return ip if ip.count(".") == 3 else None


def phone_address() -> tuple[str, str]:
    """The address to show for the phone page, and how a phone reaches it."""
    ts = tailscale_address()
    if ts:
        return ts, "Tailscale: works on mobile data with the Tailscale app on the phone"
    found = addresses()
    if found and _private_lan(found[0]):
        return found[0], "same home network as this PC"
    return (found[0] if found else "127.0.0.1"), "may not be reachable from a phone"


def local_address() -> str:
    """The address to show for the phone page."""
    return phone_address()[0]


def may_control(client_ip: str, host_header: str) -> bool:
    """Who may press Start/Stop: this PC, or a device on Tailscale (100.64-127.x, which
    only your own signed-in devices get). The Host must be a plain address so another
    website can't reach the page under its own name (DNS rebinding)."""
    host = (host_header or "").rsplit(":", 1)[0].strip("[]")
    if host not in ("localhost",) and not all(p.isdigit() for p in host.split(".")):
        return False
    try:
        a, b = (int(p) for p in client_ip.split(".")[:2])
    except ValueError:
        return False
    return a == 127 or a == 100 and 64 <= b <= 127


def serve(snapshot, port: int, host: str = "0.0.0.0", control=None):
    """Start the page in a background thread. Returns the server (call .shutdown() to stop),
    or None if the port can't be used. `control("start" | "stop")`, when given, is what the
    page's Start/Stop button calls."""

    class Handler(BaseHTTPRequestHandler):
        def _allowed(self) -> bool:
            return control is not None and may_control(self.client_address[0],
                                                       self.headers.get("Host", ""))

        def do_POST(self):  # noqa: N802
            action = self.path.split("?")[0].removeprefix("/api/")
            # The custom header can't be sent by another website's form or script without a
            # CORS preflight, which this server never answers.
            if (action not in ("start", "stop") or self.headers.get("X-Cocbot") != "1"
                    or not self._allowed()):
                self.send_error(403)
                return
            control(action)
            log.info("Phone page pressed %s (from %s)", action.title(), self.client_address[0])
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):  # noqa: N802 (http.server's name)
            if self.path.split("?")[0] == "/api/stats":
                try:
                    data = snapshot()
                    data["controls"] = self._allowed()
                    body = json.dumps(data).encode()
                except Exception:  # a stats hiccup must not take the page down
                    log.exception("Could not build the stats for the phone page")
                    self.send_error(500)
                    return
                kind = "application/json"
            elif self.path.split("?")[0] in ("/", "/index.html"):
                body, kind = PAGE.encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the console and cocbot.log quiet
            pass

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as e:
        log.warning("Phone page not started: port %s is busy (%s)", port, e)
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    return server


PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cocbot</title>
<style>
:root { --bg:#16181d; --panel:#1f2229; --fg:#e8e8e8; --muted:#8a8f98; --line:#2c3039;
  --gold:#f2c94c; --elixir:#d16ad8; --dark:#9b8cff; --good:#5fd38d; --warn:#f0a35e;
  --error:#ff6b6b; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
  font:14px/1.4 -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width:900px; margin:0 auto; padding:12px 16px 32px; }
h2 { font-size:12px; font-weight:600; color:var(--muted); text-transform:uppercase;
  letter-spacing:.06em; margin:0 0 8px; }
.panel { background:var(--panel); border-radius:10px; padding:12px 14px; margin-top:12px; }
#status { font-size:18px; font-weight:600; }
#sub { color:var(--muted); margin-top:2px; }
.dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:8px;
  background:var(--muted); vertical-align:1px; }
.dot.on { background:var(--good); }
.head { display:flex; align-items:center; justify-content:space-between; gap:12px; }
#btn { font:inherit; font-weight:600; color:#fff; background:#2e9e5b; border:0; border-radius:8px;
  padding:10px 22px; }
#btn.stop { background:#c0392b; } #btn:disabled { opacity:.5; }
.rates { display:grid; grid-template-columns:repeat(3, 1fr); gap:8px; }
.rate .v { font-size:24px; font-weight:700; font-variant-numeric:tabular-nums; }
.rate .k, .muted { color:var(--muted); font-size:12px; }
.gold { color:var(--gold); } .elixir { color:var(--elixir); } .dark { color:var(--dark); }
.grid2 { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
@media (max-width:560px) { .grid2 { grid-template-columns:1fr; } .rate .v { font-size:20px; } }
.kv { display:flex; justify-content:space-between; padding:3px 0;
  border-bottom:1px solid var(--line); font-variant-numeric:tabular-nums; }
.kv:last-child { border-bottom:0; }
.kv span:first-child { color:var(--muted); }
.bar { display:flex; height:10px; border-radius:5px; overflow:hidden; background:var(--line);
  margin:6px 0 4px; }
.bar div { height:100%; }
table { width:100%; border-collapse:collapse; font-variant-numeric:tabular-nums; font-size:13px; }
th { color:var(--muted); font-weight:500; text-align:right; padding:4px 6px;
  border-bottom:1px solid var(--line); }
td { text-align:right; padding:4px 6px; border-bottom:1px solid var(--line); white-space:nowrap; }
th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) { text-align:left; }
.scroll { overflow-x:auto; }
#log div { padding:2px 0; word-wrap:break-word; }
#log .t { color:var(--muted); margin-right:8px; font-variant-numeric:tabular-nums; }
.warn { color:var(--warn); } .error { color:var(--error); } .good { color:var(--good); }
</style></head>
<body><main>
<div class="panel"><div class="head"><div id="status"><span class="dot" id="dot"></span><span id="st">...</span></div>
  <button id="btn" hidden onclick="press()">Start</button></div>
  <div id="sub"></div></div>
<div class="panel rates">
  <div class="rate"><div class="k">Gold / hr</div><div class="v gold" id="rg">-</div></div>
  <div class="rate"><div class="k">Elixir / hr</div><div class="v elixir" id="re">-</div></div>
  <div class="rate"><div class="k">Dark / hr</div><div class="v dark" id="rd">-</div></div>
</div>
<div class="grid2">
  <div class="panel"><h2>Walls</h2><div id="walls"></div></div>
  <div class="panel"><h2>Searching</h2><div id="search"></div></div>
  <div class="panel"><h2>Time</h2><div class="bar" id="tbar"></div><div id="time"></div></div>
  <div class="panel"><h2>Lifetime</h2><div id="life"></div></div>
</div>
<div class="panel"><h2>Attacks</h2><div class="scroll"><table>
  <thead><tr><th>Time</th><th>Side</th><th>Available</th><th>Won</th><th>Star</th><th>Took</th></tr></thead>
  <tbody id="hist"></tbody></table></div></div>
<div class="panel"><h2>Log</h2><div id="log"></div></div>
</main>
<script>
const $ = id => document.getElementById(id);
function short(n) { if (n == null) return "-"; n = +n;
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(0) + "k"; return Math.round(n) + ""; }
function dur(s) { if (s == null) return "-"; s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return h ? h + "h " + String(m).padStart(2, "0") + "m" : m ? m + "m " + String(x).padStart(2, "0") + "s" : x + "s"; }
function esc(t) { return String(t).replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }
function kv(rows) { return rows.map(([k, v, c]) => `<div class="kv"><span>${k}</span><span class="${c||""}">${v}</span></div>`).join(""); }
let running = false;
async function press() {
  const action = running ? "stop" : "start";
  if (action === "stop" && !confirm("Stop the bot after this step?")) return;
  $("btn").disabled = true;
  try { await fetch("/api/" + action, {method: "POST", headers: {"X-Cocbot": "1"}}); } catch (e) {}
  setTimeout(refresh, 1500);
}
function render(s) {
  running = s.running;
  const b = $("btn"); b.hidden = !s.controls; b.disabled = false;
  b.textContent = running ? "Stop" : "Start"; b.className = running ? "stop" : "";
  $("dot").className = "dot" + (s.running ? " on" : "");
  $("st").textContent = s.status;
  const stop = s.stop, bits = [s.army, s.attacks + " attacks", dur(s.hours * 3600)];
  if (stop.minutes_left != null) bits.push("stops in " + dur(stop.minutes_left * 60));
  if (stop.walls_left != null) bits.push(stop.walls_left + " walls to the limit");
  const sch = s.schedule || {};
  if (sch.phase == "farm" && sch.until && sch.until != sch.stop_at) bits.push("rest at " + sch.until);
  if (sch.stop_at) bits.push("stops at " + sch.stop_at);
  const bl = (s.builders || {}).builders || {};
  if (bl.free_in != null) bits.push(bl.free_in <= 0 ? "builder free" : "next builder in " + dur(bl.free_in));
  if ((s.builders || {}).saving_for) bits.push("saving for " + s.builders.saving_for);
  $("sub").textContent = bits.join(" \\u00b7 ");
  $("rg").textContent = short(s.per_hour.gold); $("re").textContent = short(s.per_hour.elixir);
  $("rd").textContent = short(s.per_hour.dark);
  const w = s.walls;
  $("walls").innerHTML = kv([["Upgraded", w.done], ["Gold / elixir", w.gold + " / " + w.elixir],
    ["Spent", short(w.spent.gold) + " g \\u00b7 " + short(w.spent.elixir) + " e"],
    ["Walls left", w.left != null ? "\\u2248" + w.left : "-"], ["Next wall", w.price ? short(w.price) : "-"],
    ["Done in", w.finish_hours != null ? "\\u2248" + dur(w.finish_hours * 3600) : "-"]]);
  const q = s.search;
  $("search").innerHTML = kv([["Bases skipped", q.skipped], ["Searches", q.searches],
    ["Avg search", dur(q.avg_seconds)], ["Avg skips", q.avg_skips != null ? q.avg_skips.toFixed(1) : "-"]]);
  const ph = s.phases, tot = Object.values(ph).reduce((a, b) => a + b, 0) || 1;
  const cols = {searching:"#5b9cf0", attacking:"#f0a35e", walls:"#5fd38d", other:"#555b66"};
  $("tbar").innerHTML = Object.keys(cols).map(k => `<div style="width:${ph[k] / tot * 100}%;background:${cols[k]}"></div>`).join("");
  $("time").innerHTML = kv(Object.keys(cols).map(k => [`<span style="color:${cols[k]}">&#9632;</span> ${k}`, dur(ph[k]) + " \\u00b7 " + Math.round(ph[k] / tot * 100) + "%"]));
  const L = s.lifetime;
  $("life").innerHTML = kv([["Since", L.since], ["Attacks", L.attacks], ["Walls", L.walls],
    ["Gold", short(L.gold), "gold"], ["Elixir", short(L.elixir), "elixir"], ["Dark", short(L.dark), "dark"],
    ["Time", dur(L.hours * 3600)]]);
  $("hist").innerHTML = s.history.slice().reverse().map(a => {
    const av = a.available ? short(a.available.gold) + " / " + short(a.available.elixir) : "-";
    return `<tr><td>${a.time}</td><td>${esc(a.side || "")}</td><td>${av}</td>` +
      `<td><span class="gold">${short(a.won.gold)}</span> / <span class="elixir">${short(a.won.elixir)}</span> / <span class="dark">${short(a.won.dark)}</span></td>` +
      `<td>${a.star ? "\\u2605" : "-"}</td><td>${dur(a.seconds)}</td></tr>`; }).join("");
  $("log").innerHTML = s.log.slice().reverse().map(([t, x, lv]) => `<div class="${lv}"><span class="t">${t}</span>${esc(x)}</div>`).join("");
}
async function refresh() {
  try { const r = await fetch("/api/stats", {cache: "no-store"}); if (r.ok) render(await r.json()); }
  catch (e) { $("st").textContent = "Can't reach the bot"; $("dot").className = "dot"; }
}
async function tick() { await refresh(); setTimeout(tick, 3000); }
tick();
</script></body></html>
"""
