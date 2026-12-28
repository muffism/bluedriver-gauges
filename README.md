# BlueDriver live gauges

Free live gauges, graphs and trip logs on your computer, using a BlueDriver OBD2 reader over Bluetooth. No account, and no internet after setup.

![Live gauges and graphs](docs/gauges.png)

## Features
- Engine speed, road speed, coolant, voltage, fuel level, engine load and fuel trims
- Graphs of the last 1, 5 or 15 minutes, with exact values when you point at them
- Check engine light and code count
- A CSV log of every run, and replay of any log without the car
- km/h and °C, or mph and °F

It only reads. It never clears codes or changes anything in the car.

![Table view](docs/table.png)

## Status
Early version, tested on one car (2013 Hyundai Sonata) with one reader (LSB2) on one Mac. Windows and Linux might work but are untested. Reports are welcome in Issues; please leave out your VIN.

## Start
Needs Python 3.10 or later. The first run needs internet to install [bleak](https://github.com/hbldh/bleak).

**Mac:** double-click `Start Gauges.command`, and allow Bluetooth if asked.

**By hand:**
```sh
python3 -m venv .venv
.venv/bin/python -m pip install bleak
.venv/bin/python gauges.py
```

Then:
1. Close the BlueDriver phone app and turn off the phone's Bluetooth. The reader talks to one device at a time.
2. Turn the ignition on and plug the reader in.
3. The first time, connect **within 60 seconds of plugging it in**. The reader refuses to pair after that.
4. Open http://127.0.0.1:8765 if it doesn't open by itself.

Replay a log: `.venv/bin/python gauges.py --replay logs/your-trip.csv`

## Safety
Don't look at or operate this while driving. Never idle an engine in a closed garage. This is a hobby tool, not a replacement for a mechanic.

## Limits
- Shows how many codes there are, not which ones. Use the BlueDriver app for that.
- Doesn't cover ABS, airbags or other modules.
- A reading your car doesn't support shows as `--`.

## How it talks to the reader
ELM327-style text over Bluetooth LE. Each byte is XORed with `0x26` except carriage return and `>`, and adapter commands start with `LM` instead of `AT`.

## Credits and license
Protocol details come from [Cap-go/capacitor-bluedriver](https://github.com/Cap-go/capacitor-bluedriver) (MPL-2.0). This project is also MPL-2.0; see `LICENSE`.

Unofficial. Not affiliated with or endorsed by BlueDriver or Lemur Monitors.
