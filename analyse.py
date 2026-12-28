"""Review any gauge log: python3 analyse.py logs/FILE.csv   Works with older logs too; missing readings are skipped."""
import csv, json, statistics as st, sys
from datetime import datetime
from pathlib import Path

path = Path(sys.argv[1]); R = []
for r in csv.DictReader(path.open()):
    o = {k: float(v) for k, v in r.items() if k not in ("time", "mil", "codes") and v not in ("", "None", None)}
    o["t"], o["clock"] = datetime.fromisoformat(r["time"]).timestamp(), r["time"][11:]
    R.append(o)
if not R: sys.exit("Empty log")
run = [r for r in R if r.get("rpm", 0) > 400]
have = lambda rows, *k: [r for r in rows if all(x in r for x in k)]
def line(name, rows, key, unit=""):
    v = [r[key] for r in have(rows, key) if key != "volts" or r[key] > 5]  # 0 V means the ignition was off
    if v: print(f"  {name:32} {st.median(v):8.2f} {unit}  (range {min(v):.2f} to {max(v):.2f}, {len(v)} s)")

km = sum(r["speed"] * min(b["t"] - r["t"], 5) / 3600 for r, b in zip(R, R[1:]) if "speed" in r)
print(f"{path.name}: {(R[-1]['t'] - R[0]['t']) / 60:.0f} min, {km:.1f} km, top {max((r.get('speed', 0) for r in R), default=0):.0f} km/h, {len(R)} rows")

# steady = speed and load nearly constant for 6 s, so the trims describe that condition
steady = []
for i in range(6, len(run)):
    w = have(run[i - 6:i + 1], "speed", "load", "stft", "ltft")
    if len(w) == 7 and w[-1]["t"] - w[0]["t"] < 10 and max(x["speed"] for x in w) - min(x["speed"] for x in w) <= 5 and max(x["load"] for x in w) - min(x["load"] for x in w) <= 12:
        if w[-1].get("coolant", 80) >= 75 and w[-1].get("loop", 2) == 2: steady.append(w[-1])
idle, cruise = [r for r in steady if r["speed"] == 0], [r for r in steady if r["speed"] > 30]
print("\nFuel trim, warm, steady" + (", closed loop only" if have(R, "loop") else " (loop status was not logged)"))
for name, rows in (("idle", idle), ("cruise", cruise), ("idle, vapour valve shut", [r for r in idle if r.get("purge", 9) < 1]), ("idle, vapour valve open", [r for r in idle if r.get("purge", 0) >= 5])):
    if rows:
        v = [r["stft"] + r["ltft"] for r in rows]
        print(f"  {name:32} {st.mean(v):+8.1f} %  (long term {st.mean(r['ltft'] for r in rows):+.1f}, {len(rows)} s){'  few samples' if len(rows) < 60 else ''}")

hard = [r for r in run if r.get("load", 0) >= 80 and r.get("speed", 0) > 0]
print(f"\nHard acceleration (load 80% or more): {len(hard)} s")
line("fuel pressure", hard, "rail", "bar"); line("fuel pressure at idle", idle, "rail", "bar")
gap = [{"g": r["lambda"] - r["lambda_goal"]} for r in have(hard, "lambda", "lambda_goal")]
line("measured minus target ratio", gap, "g"); print("  Above about +0.05 for several seconds would mean too little fuel." if gap else "  No air-fuel readings in this log.")

print("\nBattery and charging")
line("engine running", run, "volts", "V")
start = next((i for i, r in enumerate(R) if r.get("rpm", 0) > 400), len(R))
line("before starting", [r for r in R[:start] if r.get("rpm") == 0], "volts", "V")
line("after switching off", [r for r in R[start:] if r.get("rpm") == 0], "volts", "V")
print("\nTemperatures"); [line(n, run, k, "C") for n, k in (("coolant", "coolant"), ("intake air", "intake"), ("catalytic converter", "cat_temp"))]
print("\nLongest gap without data: %.0f s" % max((b["t"] - a["t"] for a, b in zip(R, R[1:])), default=0))

checks = path.with_name(path.stem + "_checks.jsonl")
if checks.exists():
    print("\nCode checks")
    for l in checks.open():
        d = json.loads(l); print(f"  {d['time'][11:]} {d['why']:12} stored {d.get('03')}  pending {d.get('07')}  misfires {[d.get(f'06A{n}') for n in (2, 3, 4, 5)]}")
