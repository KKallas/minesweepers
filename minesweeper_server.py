#!/usr/bin/env python3
"""Run a shared-state Minesweeper server (medium: 16x16, 40 mines).

Inputs:
  --port (int, optional): Server port (default: 8765).
  --host (str, optional): Bind address (default: 0.0.0.0).
  --foreground: Run in foreground instead of detaching.
  --no-iframe: Skip pushing the dashboard iframe widget.
  --dashboard-port (int): Imp dashboard server port (default: 8421).

Process: Spawns a small stdlib HTTP server holding a single shared board
in memory. All connected browsers play on the same board. Clicking a closed
cell starts a 5-second "pending" timer; any subsequent click on the same
cell (by anyone) cancels it. When the timer elapses, the cell opens.
Pushes an iframe widget to the Imp dashboard pointing at the live server.

Output: Prints the server URL and dashboard link, writes pid to
.imp/minesweeper_server.pid for stop_server."""

import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parent          # /…/minesweepers/
IMP_ROOT = SCRIPT_ROOT / "Imp"                         # /…/minesweepers/Imp/
PID_FILE = IMP_ROOT / ".imp" / "minesweeper_server.pid"
META_FILE = IMP_ROOT / ".imp" / "minesweeper_server.json"

# ──────────────────────────────────────────────────────────────────────
# Server implementation — runs as a subprocess via __main__ when --serve
# ──────────────────────────────────────────────────────────────────────

SERVER_SCRIPT = r'''
import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROWS = 16
COLS = 16
MINES = 40
PENDING_SECS = 5.0

LOCK = threading.Lock()
STATE = {
    "mines": set(),         # set of (r,c)
    "adjacent": {},         # (r,c) -> int
    "opened": set(),        # set of (r,c)
    "pending": {},          # (r,c) -> deadline_ts
    "game_over": False,
    "won": False,
    "started_at": time.time(),
    "exploded": None,       # (r,c) or None
}


def init_board():
    cells = [(r, c) for r in range(ROWS) for c in range(COLS)]
    random.shuffle(cells)
    mines = set(cells[:MINES])
    adj = {}
    for r in range(ROWS):
        for c in range(COLS):
            if (r, c) in mines:
                continue
            n = 0
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < ROWS and 0 <= nc < COLS and (nr, nc) in mines:
                        n += 1
            adj[(r, c)] = n
    STATE["mines"] = mines
    STATE["adjacent"] = adj
    STATE["opened"] = set()
    STATE["pending"] = {}
    STATE["game_over"] = False
    STATE["won"] = False
    STATE["exploded"] = None
    STATE["started_at"] = time.time()


def flood_open(r, c):
    """Open (r,c) and flood-fill zero-adjacent neighbours. Returns set opened."""
    if (r, c) in STATE["opened"]:
        return set()
    stack = [(r, c)]
    opened_now = set()
    while stack:
        cr, cc = stack.pop()
        if (cr, cc) in STATE["opened"]:
            continue
        STATE["opened"].add((cr, cc))
        opened_now.add((cr, cc))
        if STATE["adjacent"].get((cr, cc), 0) == 0 and (cr, cc) not in STATE["mines"]:
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nr, nc = cr + dr, cc + dc
                    if 0 <= nr < ROWS and 0 <= nc < COLS and (nr, nc) not in STATE["opened"]:
                        stack.append((nr, nc))
    return opened_now


def resolve_pending():
    """Move any pending cells whose timer expired into 'opened'."""
    now = time.time()
    if STATE["game_over"]:
        # Once game ends we still let pending clear naturally
        STATE["pending"] = {}
        return
    expired = [k for k, dl in STATE["pending"].items() if dl <= now]
    for cell in expired:
        del STATE["pending"][cell]
        if cell in STATE["opened"]:
            continue
        if cell in STATE["mines"]:
            STATE["opened"].add(cell)
            STATE["game_over"] = True
            STATE["won"] = False
            STATE["exploded"] = list(cell)
            # Reveal all mines
            for m in STATE["mines"]:
                STATE["opened"].add(m)
            STATE["pending"] = {}
            return
        flood_open(*cell)
    # Win check: every non-mine cell opened
    if not STATE["game_over"]:
        non_mine = ROWS * COLS - len(STATE["mines"])
        non_mine_open = sum(1 for c in STATE["opened"] if c not in STATE["mines"])
        if non_mine_open >= non_mine:
            STATE["game_over"] = True
            STATE["won"] = True
            STATE["pending"] = {}


def state_dict():
    resolve_pending()
    now = time.time()
    cells = []
    for r in range(ROWS):
        row = []
        for c in range(COLS):
            cell = {"r": r, "c": c}
            if (r, c) in STATE["opened"]:
                if (r, c) in STATE["mines"]:
                    cell["state"] = "mine"
                else:
                    cell["state"] = "open"
                    cell["n"] = STATE["adjacent"].get((r, c), 0)
            elif (r, c) in STATE["pending"]:
                cell["state"] = "pending"
                cell["remaining"] = max(0.0, STATE["pending"][(r, c)] - now)
            else:
                cell["state"] = "closed"
            row.append(cell)
        cells.append(row)
    return {
        "rows": ROWS,
        "cols": COLS,
        "mines_total": MINES,
        "opened": len(STATE["opened"] - STATE["mines"]),
        "game_over": STATE["game_over"],
        "won": STATE["won"],
        "exploded": STATE["exploded"],
        "started_at": STATE["started_at"],
        "now": now,
        "cells": cells,
    }


PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Shared Minesweeper</title>
<style>
  html,body { margin:0; padding:0; background:#0d1117; color:#c9d1d9;
    font-family: -apple-system, system-ui, sans-serif; }
  .wrap { padding: 12px; }
  .hud { display:flex; gap:18px; align-items:center; margin-bottom:10px;
    font-size:13px; color:#8b949e; }
  .hud b { color:#c9d1d9; }
  .hud .lose { color:#f85149; font-weight:700; }
  .hud .win  { color:#3fb950; font-weight:700; }
  button { background:#21262d; color:#c9d1d9; border:1px solid #30363d;
    border-radius:6px; padding:5px 12px; cursor:pointer; font-size:12px; }
  button:hover { background:#30363d; }
  .board { display:grid; gap:2px; user-select:none;
    grid-template-columns: repeat(16, 28px); }
  .cell { width:28px; height:28px; line-height:28px; text-align:center;
    font-weight:700; font-size:14px; border-radius:3px; cursor:pointer;
    background:#30363d; color:#c9d1d9; transition: background 0.05s; }
  .cell:hover { background:#3a4047; }
  .cell.open  { background:#161b22; cursor:default; }
  .cell.open[data-n="0"] { color:transparent; }
  .cell.open[data-n="1"] { color:#58a6ff; }
  .cell.open[data-n="2"] { color:#3fb950; }
  .cell.open[data-n="3"] { color:#f85149; }
  .cell.open[data-n="4"] { color:#a371f7; }
  .cell.open[data-n="5"] { color:#db6d28; }
  .cell.open[data-n="6"] { color:#39c5cf; }
  .cell.open[data-n="7"] { color:#e3b341; }
  .cell.open[data-n="8"] { color:#f0883e; }
  .cell.mine  { background:#7d1f1f; color:#fff; }
  .cell.exploded { background:#f85149; color:#000; }
  .cell.pending { background:#bf8700; color:#000; animation: pulse 0.6s infinite alternate; }
  @keyframes pulse { from { filter:brightness(0.85);} to { filter:brightness(1.15);} }
  .cell.optimistic { background:#444c56; color:#bbb; }
</style></head>
<body><div class="wrap">
  <div class="hud">
    <span>Opened: <b id="opened">0</b> / <b id="total">0</b></span>
    <span>Mines: <b id="minesTotal">0</b></span>
    <span id="status"></span>
    <button id="reset">New game</button>
  </div>
  <div id="board" class="board"></div>
</div>
<script>
const ROWS = 16, COLS = 16;
const board = document.getElementById('board');
const optimistic = new Map();   // "r,c" -> timestamp until we trust server

function key(r,c){ return r+','+c; }

function render(state) {
  document.getElementById('opened').textContent = state.opened;
  document.getElementById('total').textContent = (state.rows*state.cols - state.mines_total);
  document.getElementById('minesTotal').textContent = state.mines_total;
  const status = document.getElementById('status');
  if (state.game_over && state.won) status.innerHTML = '<span class="win">YOU WIN</span>';
  else if (state.game_over) status.innerHTML = '<span class="lose">BOOM</span>';
  else status.textContent = '';

  if (board.children.length !== ROWS*COLS) {
    board.innerHTML = '';
    for (let r=0; r<ROWS; r++) for (let c=0; c<COLS; c++) {
      const d = document.createElement('div');
      d.className = 'cell';
      d.dataset.r = r; d.dataset.c = c;
      d.addEventListener('click', () => onClick(r,c));
      d.addEventListener('contextmenu', e => { e.preventDefault(); onClick(r,c); });
      board.appendChild(d);
    }
  }

  const now = Date.now()/1000;
  for (let r=0; r<ROWS; r++) for (let c=0; c<COLS; c++) {
    const cell = state.cells[r][c];
    const el = board.children[r*COLS+c];
    el.className = 'cell';
    el.removeAttribute('data-n');
    el.textContent = '';

    // Optimistic ... overlay if we just clicked and server hasn't caught up
    const ok = key(r,c);
    if (optimistic.has(ok) && optimistic.get(ok) > now && cell.state === 'closed') {
      el.classList.add('optimistic');
      el.textContent = '...';
      continue;
    } else if (optimistic.has(ok) && cell.state !== 'closed') {
      optimistic.delete(ok);
    } else if (optimistic.has(ok) && optimistic.get(ok) <= now) {
      optimistic.delete(ok);
    }

    if (cell.state === 'closed') {
      // empty
    } else if (cell.state === 'pending') {
      el.classList.add('pending');
      const rem = Math.max(0, Math.ceil(cell.remaining));
      el.textContent = rem;
    } else if (cell.state === 'open') {
      el.classList.add('open');
      el.dataset.n = cell.n;
      if (cell.n > 0) el.textContent = cell.n;
    } else if (cell.state === 'mine') {
      el.classList.add('mine');
      if (state.exploded && state.exploded[0]===r && state.exploded[1]===c)
        el.classList.add('exploded');
      el.textContent = '*';
    }
  }
}

async function onClick(r,c) {
  // Optimistic '...' for ~1.5s — server poll will overwrite
  optimistic.set(key(r,c), Date.now()/1000 + 1.5);
  // Re-render immediately so user sees feedback
  if (lastState) render(lastState);
  try {
    const res = await fetch('/api/click', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({row:r, col:c})
    });
    const j = await res.json();
    lastState = j;
    render(j);
  } catch(e) { /* ignore */ }
}

async function reset() {
  await fetch('/api/reset', {method:'POST'});
  optimistic.clear();
  poll();
}
document.getElementById('reset').addEventListener('click', reset);

let lastState = null;
async function poll() {
  try {
    const res = await fetch('/api/state');
    lastState = await res.json();
    render(lastState);
  } catch(e) {}
}
setInterval(poll, 500);
poll();
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a, **kw):
        return  # silence

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/state":
            with LOCK:
                self._json(state_dict())
            return
        self.send_response(404); self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        if self.path == "/api/click":
            r = int(data.get("row", -1)); c = int(data.get("col", -1))
            with LOCK:
                if 0 <= r < ROWS and 0 <= c < COLS and not STATE["game_over"]:
                    cell = (r, c)
                    if cell in STATE["opened"]:
                        pass  # ignore
                    elif cell in STATE["pending"]:
                        # Anyone clicking a pending cell cancels the timer
                        del STATE["pending"][cell]
                    else:
                        STATE["pending"][cell] = time.time() + PENDING_SECS
                self._json(state_dict())
            return
        if self.path == "/api/reset":
            with LOCK:
                init_board()
                self._json(state_dict())
            return
        self.send_response(404); self.end_headers()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    init_board()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Minesweeper server: http://{args.host}:{args.port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
'''


def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def push_iframe(server_url: str, dashboard_port: int):
    """Wrap the live server URL in an iframe and save to public/charts/."""
    artifact_id = hashlib.md5(f"minesweeper{time.time()}".encode()).hexdigest()[:12]
    artifact_dir = IMP_ROOT / "public" / "charts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Minesweeper (shared)</title>
<style>
  html,body {{ margin:0; padding:0; height:100%; background:#0d1117; }}
  iframe {{ display:block; width:100%; height:100vh; border:0; }}
</style></head>
<body><iframe src="{server_url}" allow="clipboard-write"></iframe></body></html>
"""
    html_path = artifact_dir / f"{artifact_id}.html"
    html_path.write_text(html)
    base = f"http://127.0.0.1:{dashboard_port}"
    return f"{base}/public/charts/{artifact_id}.html"


def main() -> int:
    ap = argparse.ArgumentParser(description="Run shared-state Minesweeper server")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--foreground", action="store_true")
    ap.add_argument("--no-iframe", action="store_true")
    ap.add_argument("--dashboard-port", type=int, default=8421)
    ap.add_argument("--_serve", action="store_true",
                    help=argparse.SUPPRESS)  # internal: actually run the server
    args = ap.parse_args()

    if args._serve:
        # Run server inline (used when foreground or as detached child)
        ns = argparse.Namespace()
        sys.argv = ["minesweeper_server", "--host", args.host, "--port", str(args.port)]
        exec(SERVER_SCRIPT, {"__name__": "__main__"})
        return 0

    # If a server is already running per pid file, refuse
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            os.kill(old_pid, 0)
            print(f"Server already running (pid {old_pid}). "
                  "Use minesweeper_stop.py first.", file=sys.stderr)
            return 1
        except (OSError, ValueError):
            PID_FILE.unlink(missing_ok=True)

    # Spawn a detached child running this same script with --_serve
    cmd = [sys.executable, str(Path(__file__).resolve()),
           "--_serve", "--host", args.host, "--port", str(args.port)]

    if args.foreground:
        # Run in this terminal
        os.execvp(cmd[0], cmd)
        return 0  # unreachable

    log_path = IMP_ROOT / ".imp" / "minesweeper_server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    proc = subprocess.Popen(
        cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
        start_new_session=True, cwd=str(SCRIPT_ROOT),
    )
    PID_FILE.write_text(str(proc.pid))

    # Wait briefly and probe
    server_url_local = f"http://127.0.0.1:{args.port}"
    for _ in range(40):
        time.sleep(0.1)
        try:
            urllib.request.urlopen(f"{server_url_local}/api/state", timeout=1)
            break
        except Exception:
            continue
    else:
        print("Server failed to come up — see .imp/minesweeper_server.log",
              file=sys.stderr)
        return 1

    lan_ip = get_lan_ip()
    public_url = f"http://{lan_ip}:{args.port}"

    META_FILE.write_text(json.dumps({
        "pid": proc.pid,
        "port": args.port,
        "host": args.host,
        "url": public_url,
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2))

    print(f"Minesweeper server running (pid {proc.pid})")
    print(f"  Local:  {server_url_local}")
    print(f"  LAN:    {public_url}")
    print(f"  Stop:   python minesweeper_stop.py")

    if not args.no_iframe:
        url = push_iframe(server_url_local, args.dashboard_port)
        print(f"\n[Open in dashboard]({url})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
