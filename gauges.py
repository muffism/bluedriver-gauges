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
byte = lambda v: v[0]
pct = lambda v: v[0] / 2.55
trim = lambda v: v[0] / 1.28 - 100
word = lambda v: v[0] * 256 + v[1]
# two of these on every pass: what fuel trim and load need
MID = {"load": ("0104", 1, pct), "stft": ("0106", 1, trim), "ltft": ("0107", 1, trim),
       "loop": ("0103", 2, byte),  # 1 open (cold), 2 closed, 4 open (load or coasting), 8 open (fault), 16 closed (fault)
       "map": ("010B", 1, byte), "lambda": ("0134", 4, lambda v: word(v) / 32768),
       "lambda_goal": ("0144", 2, lambda v: word(v) / 32768), "throttle": ("0111", 1, pct), "purge": ("012E", 1, pct),
       "rail": ("0159", 2, lambda v: word(v) / 10)}  # fuel pressure at the injectors, bar
# one of these every few passes: they change slowly
SLOW = {"coolant": ("0105", 1, lambda v: v[0] - 40), "volts": ("0142", 2, lambda v: word(v) / 1000),
        "fuel": ("012F", 1, pct), "intake": ("010F", 1, lambda v: v[0] - 40), "timing": ("010E", 1, lambda v: v[0] / 2 - 64),
        "o2_rear": ("0115", 2, lambda v: v[0] / 200), "cat_temp": ("013C", 2, lambda v: word(v) / 10 - 40),
        "outside": ("0146", 1, lambda v: v[0] - 40), "baro": ("0133", 1, byte),
        "cat_temp2": ("013E", 2, lambda v: word(v) / 10 - 40), "abs_load": ("0143", 2, lambda v: word(v) / 2.55),
        "tank_pa": ("0132", 2, lambda v: (word(v) - 65536 * (v[0] > 127)) / 4),
        "throttle_rel": ("0145", 1, pct), "throttle_b": ("0147", 1, pct), "throttle_goal": ("014C", 1, pct),
        "pedal_d": ("0149", 1, pct), "pedal_e": ("014A", 1, pct),
        "stft_rear": ("0155", 1, trim), "ltft_rear": ("0156", 1, trim)}
KEYS = (*FAST, *MID, *SLOW)
CHECKS = ("03", "07", "0A", "0101", "0141", "011F", "0121", "0130", "0131", "014D", "014E",  # codes, self-tests, distances and times
          "06A1", "06A2", "06A3", "06A4", "06A5")  # misfires, all and per cylinder
FULL = ("020200", "0113", "011C", *(f"06{m:02X}" for m in (0x01, 0x02, 0x21, 0x35, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x41, 0x42)))  # once per connection
state = {"status": "Starting", "values": {}, "at": {}, "mil": None, "codes": None, "check": None}
history = deque(maxlen=900)  # one row a second, 15 minutes: [unix time, *readings]

def xor(b): return bytes(x if x in b"\r>" else x ^ 0x26 for x in b)

class Reader:
    def __init__(self, client):
        self.c, self.buf, self.acks, self.none = client, bytearray(), asyncio.Queue(), {}
    def on_data(self, _, data):
        self.buf.extend(data); self.acks.put_nowait(len(data))
    async def acker(self):
        while True:
            n = await self.acks.get()
            await self.c.write_gatt_char(TX, bytes([1, min(n, 255), 0]), response=False)
    async def ask(self, cmd, limit=3):
        assert cmd[:2] in ("LM", "01", "02", "03", "06", "07", "0A")  # reading only: never clears codes (04) or controls parts (08)
        self.buf.clear(); end = time.time() + limit
        await self.c.write_gatt_char(RX, xor(cmd.encode() + b"\r"), response=False)
        while b">" not in self.buf:
            if time.time() > end or not self.c.is_connected: raise TimeoutError(cmd)
            await asyncio.sleep(0.01)
        rows = []
        for line in xor(bytes(self.buf)).decode("ascii", "replace").replace(">", "").split("\r"):
            try: rows.append([int(h, 16) for h in line.split()])
            except ValueError: pass
        self.text = xor(bytes(self.buf)).decode("ascii", "replace").replace(">", "").split("\r")
        return [r for r in rows if r]
    async def read(self, name, spec):
        cmd, size, decode = spec
        if self.none.get(name, 0) >= 3: return  # this car does not have it
        rows = [r for r in await self.ask(cmd) if len(r) == size]
        if rows:
            state["values"][name] = round(decode(rows[0]), 2); state["at"][name] = time.time(); self.none[name] = 0
        elif name not in FAST and time.time() - state["at"].get("rpm", 0) < 2: self.none[name] = self.none.get(name, 0) + 1
    async def check_light(self):
        await self.ask("LMX1")  # wait for every module to answer
        rows = [r for r in await self.ask("0101", 5) if len(r) == 4]
        await self.ask("LMX0")
        if any(r[2] for r in rows):  # the engine computer is the one reporting monitors
            state["mil"] = any(r[0] & 0x80 for r in rows)
            state["codes"] = sum(r[0] & 0x7F for r in rows)

    async def checkup(self, why):
        """Codes and misfire counters, kept as the raw replies next to the log."""
        got = {}
        try:
            await self.ask("LMX1")
            for cmd in CHECKS + (FULL if why == "connected" else ()):
                try: await self.ask(cmd, 5); got[cmd] = [t.strip() for t in self.text if t.strip()]
                except TimeoutError: got[cmd] = "no answer"
        finally:
            if got:
                row = {"time": datetime.now().isoformat(timespec="seconds"), "why": why, **got}
                save_check(row); state["check"] = summary(row)
        await self.ask("LMX0")

def summary(got):
    """The checkup in plain words for the page. Codes are shown as raw bytes, because the reader shortens long replies."""
    def nums(cmd, size):
        for t in got.get(cmd) or [] if got.get(cmd) != "no answer" else []:
            try: v = [int(h, 16) for h in t.split()]
            except ValueError: continue
            if len(v) >= size: return v
    out, warn = {"time": got["time"][11:] + ", " + got["why"]}, []
    for name, cmd in (("codes", "03"), ("pending", "07"), ("permanent", "0A")):
        r = got.get(cmd)
        if not r or r == "no answer": continue
        found = [t for t in r if t.replace(" ", "") != "NODATA" and any(h not in ("00", "") for h in t.split())]
        out[name] = "Found: " + "; ".join(found) if found else "None"
        if found: warn.append(name)
    miss = [nums(f"06A{n}", 5) for n in (2, 3, 4, 5)]
    if all(miss):
        miss = [v[3] * 256 + v[4] for v in miss]; out["misfires"] = " / ".join(map(str, miss))
        if any(miss): warn.append("misfires")
    km, minutes, lit, run = nums("0131", 2), nums("014E", 2), nums("0121", 2), nums("011F", 2)
    if km: out["since_clear"] = f"{word(km):,} km" + (f", {word(minutes) // 60} h" if minutes else "")
    if lit: out["light_on"] = f"{word(lit)} km"
    if run: out["run_time"] = f"{word(run) // 60} min"
    return {**out, "warn": warn}

save_check = lambda row: None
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
            mid, slow, i, light, logged, misses = list(MID.items()), list(SLOW.items()), 0, 0, 0, 0
            checked, still, ran = 0, None, False  # last checkup, standing still since, engine has run
            while c.is_connected:
                try:
                    if time.time() - light > 60: await r.check_light(); light = time.time()
                    for item in FAST.items(): await r.read(*item)
                    now, rpm, speed = time.time(), state["values"].get("rpm"), state["values"].get("speed")
                    fresh = min(state["at"].get("rpm", 0), state["at"].get("speed", 0)) > now - 3
                    if fresh and rpm < 400: await r.read("volts", SLOW["volts"])  # battery at rest and while starting
                    else:
                        for k in (2 * i, 2 * i + 1): await r.read(*mid[k % len(mid)])
                        if i % 2 == 0: await r.read(*slow[(i // 2) % len(slow)])
                    i += 1
                    if fresh:
                        still = None if speed else still or now
                        stopped = ran and rpm == 0
                        why = "engine off" if stopped else "connected" if not checked else "standing" if still and now - still > 15 and now - checked > 180 else None
                        if why and still: await r.checkup(why); checked = time.time()
                        ran = rpm > 400 or ran and not stopped
                    misses, state["status"] = 0, "Live"
                except TimeoutError:
                    misses += 1; state["status"] = "Car not answering"
                    if misses > 3: return
                if time.time() - logged >= 1:
                    logged, now = time.time(), time.time()
                    row = [state["values"][k] if now - state["at"].get(k, 0) < (30 if k in SLOW else 6) else None for k in KEYS]
                    history.append([round(now, 1), *row])
                    log([datetime.now().isoformat(timespec="seconds"), *row, state["mil"], state["codes"]])
        finally:
            task.cancel(); state["mil"] = state["codes"] = None

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/data":
            now = time.time()
            body = json.dumps({**{k: state[k] for k in ("status", "values", "mil", "codes", "check")},
                               "age": {k: round(now - t, 1) for k, t in state["at"].items()}}).encode()
            kind = "application/json"
        elif self.path == "/history":
            body = json.dumps({"now": time.time(), "keys": ["t", *KEYS], "rows": list(history)}).encode()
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
    keys = KEYS
    with open(path, newline="") as f:
        rows = [([float(r[k]) if r.get(k) not in (None, "", "None") else None for k in keys], r["mil"], r["codes"])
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
        w = csv.writer(f); w.writerow(["time", *KEYS, "mil", "codes"])
        def log(row): w.writerow(row); f.flush()
        global save_check
        def save_check(row):
            with path.with_name(path.stem + "_checks.jsonl").open("a") as g: g.write(json.dumps(row) + "\n")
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
