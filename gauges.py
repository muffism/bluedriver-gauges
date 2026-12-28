"""Live BlueDriver gauges at http://127.0.0.1:8765. Read-only; works with no internet.

python gauges.py                      live from the reader
python gauges.py --replay trip.csv    play back a saved log, no car needed
"""
import argparse, asyncio, csv, json, threading, time, webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent
URL = "http://127.0.0.1:8765"
SVC = "331a36f5-2459-45ea-9d95-6142f0c4b307"
RX = "a9da6040-0823-4995-94ec-9ce41ca28833"
TX = "a73e9a10-628f-4494-a099-12efaf72258f"

# name: (command, bytes expected, decode)
FAST = {"rpm": ("010C", 2, lambda v: (v[0] * 256 + v[1]) / 4), "speed": ("010D", 1, lambda v: v[0])}
SLOW = {"coolant": ("0105", 1, lambda v: v[0] - 40),
        "volts": ("0142", 2, lambda v: (v[0] * 256 + v[1]) / 1000),
        "fuel": ("012F", 1, lambda v: v[0] / 2.55),
        "load": ("0104", 1, lambda v: v[0] / 2.55),
        "stft": ("0106", 1, lambda v: v[0] / 1.28 - 100),
        "ltft": ("0107", 1, lambda v: v[0] / 1.28 - 100)}
state = {"status": "Starting", "values": {}, "at": {}, "mil": None, "codes": None}
history = deque(maxlen=900)  # one row a second, 15 minutes: [unix time, *readings]

def xor(b): return bytes(x if x in b"\r>" else x ^ 0x26 for x in b)

class Reader:
    def __init__(self, client):
        self.c, self.buf, self.acks = client, bytearray(), asyncio.Queue()
    def on_data(self, _, data):
        self.buf.extend(data); self.acks.put_nowait(len(data))
    async def acker(self):
        while True:
            n = await self.acks.get()
            await self.c.write_gatt_char(TX, bytes([1, min(n, 255), 0]), response=False)
    async def ask(self, cmd, limit=3):
        assert cmd[:2] in ("LM", "01")  # current data only: never clears codes
        self.buf.clear(); end = time.time() + limit
        await self.c.write_gatt_char(RX, xor(cmd.encode() + b"\r"), response=False)
        while b">" not in self.buf:
            if time.time() > end or not self.c.is_connected: raise TimeoutError(cmd)
            await asyncio.sleep(0.01)
        rows = []
        for line in xor(bytes(self.buf)).decode("ascii", "replace").replace(">", "").split("\r"):
            try: rows.append([int(h, 16) for h in line.split()])
            except ValueError: pass
        return [r for r in rows if r]
    async def read(self, name, spec):
        cmd, size, decode = spec
        rows = [r for r in await self.ask(cmd) if len(r) == size]
        if rows:
            state["values"][name] = round(decode(rows[0]), 2); state["at"][name] = time.time()
    async def check_light(self):
        await self.ask("LMX1")  # wait for every module to answer
        rows = [r for r in await self.ask("0101", 5) if len(r) == 4]
        await self.ask("LMX0")
        if any(r[2] for r in rows):  # the engine computer is the one reporting monitors
            state["mil"] = any(r[0] & 0x80 for r in rows)
            state["codes"] = sum(r[0] & 0x7F for r in rows)

async def session(log):
    from bleak import BleakClient, BleakScanner
    state["status"] = "Looking for BlueDriver"
    d = await BleakScanner.find_device_by_filter(
        lambda d, a: SVC in a.service_uuids or (a.local_name or "").startswith("BlueDriv"), timeout=10)
    if not d: return
    state["status"] = "Connecting"
    async with BleakClient(d, timeout=12) as c:
        r = Reader(c)
        await c.start_notify(TX, r.on_data)
        await c.write_gatt_char(TX, bytes([0, 0xFF, 0x7F]), response=False)
        task = asyncio.create_task(r.acker())
        try:
            for cmd in ("LMI", "LMD", "LMDP", "LMX0"): await r.ask(cmd)
            slow, i, light, logged, misses = list(SLOW.items()), 0, 0, 0, 0
            while c.is_connected:
                try:
                    if time.time() - light > 60: await r.check_light(); light = time.time()
                    for item in FAST.items(): await r.read(*item)
                    await r.read(*slow[i % len(slow)]); i += 1
                    misses, state["status"] = 0, "Live"
                except TimeoutError:
                    misses += 1; state["status"] = "Car not answering"
                    if misses > 3: return
                if time.time() - logged >= 1:
                    logged, now = time.time(), time.time()
                    row = [state["values"][k] if now - state["at"].get(k, 0) < 5 else None for k in (*FAST, *SLOW)]
                    history.append([round(now, 1), *row])
                    log([datetime.now().isoformat(timespec="seconds"), *row, state["mil"], state["codes"]])
        finally:
            task.cancel(); state["mil"] = state["codes"] = None

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/data":
            now = time.time()
            body = json.dumps({**{k: state[k] for k in ("status", "values", "mil", "codes")},
                               "age": {k: round(now - t, 1) for k, t in state["at"].items()}}).encode()
            kind = "application/json"
        elif self.path == "/history":
            body = json.dumps({"now": time.time(), "keys": ["t", *FAST, *SLOW], "rows": list(history)}).encode()
            kind = "application/json"
        elif self.path == "/":
            body, kind = (HERE / "index.html").read_bytes(), "text/html; charset=utf-8"
        else:
            self.send_error(404); return
        self.send_response(200); self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
    def log_message(self, *_): pass

def replay(path):
    """Fill the graphs with up to 15 minutes, then keep playing one row a second."""
    keys = (*FAST, *SLOW)
    with open(path, newline="") as f:
        rows = [([float(r[k]) if r[k] not in ("", "None") else None for k in keys], r["mil"], r["codes"])
                for r in csv.DictReader(f)]
    if not rows: raise SystemExit("That log is empty.")
    start = min(len(rows) - 1, 900)
    for i, (vals, _, _) in enumerate(rows[:start]): history.append([time.time() - start + i, *vals])
    print("Replaying", path, "at", URL, "\nPress Control-C to stop.", flush=True)
    for vals, mil, codes in rows[start:]:
        now = time.time(); history.append([round(now, 1), *vals])
        for k, v in zip(keys, vals):
            if v is not None: state["values"][k], state["at"][k] = v, now
        state["mil"] = {"True": True, "False": False}.get(mil)
        state["codes"] = int(codes) if codes.isdigit() else None
        state["status"] = "Replay"; time.sleep(1)
    state["status"] = "Replay finished"
    while True: time.sleep(1)

async def main():
    path = HERE / "logs" / f"{datetime.now():%Y-%m-%d_%H%M%S}.csv"
    path.parent.mkdir(exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f); w.writerow(["time", *FAST, *SLOW, "mil", "codes"])
        def log(row): w.writerow(row); f.flush()
        print("Gauges:", URL, "\nLog:", path, "\nPress Control-C to stop.", flush=True)
        while True:
            try: await session(log)
            except Exception as e: print("Reconnecting:", repr(e), flush=True)
            state["status"] = "Reconnecting"; await asyncio.sleep(2)

if __name__ == "__main__":
    args = argparse.ArgumentParser(description="Live BlueDriver gauges")
    args.add_argument("--replay", metavar="CSV", help="play back a saved log")
    args = args.parse_args()
    try: server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    except OSError:
        print("Already running; opening it."); webbrowser.open(URL); raise SystemExit
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webbrowser.open(URL)
    try: replay(args.replay) if args.replay else asyncio.run(main())
    except KeyboardInterrupt: print("Stopped.")
