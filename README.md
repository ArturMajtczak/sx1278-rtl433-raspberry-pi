# SX1278 rtl_433 Weather Receiver for Raspberry Pi

Receive 433.92 MHz OOK weather sensor transmissions on a Raspberry Pi with an SX1278 module, then decode them with `rtl_433`.

This project captures raw OOK pulse timings from the SX1278 `DIO2` pin, converts each burst into an `rtl_433` pulse-data file, runs the real `rtl_433` decoders, and prints only decoded weather data to the console as JSON.

It was built to keep the setup simple:

- no SDR required
- no custom weather decoders in Python
- no log files
- no background database or MQTT dependency
- only decoded weather records on stdout

## What It Does

- configures the SX1278 for direct OOK receive mode on `433.92 MHz`
- captures pulse/gap timing from `DIO2`
- feeds each captured burst into `rtl_433`
- prints only weather-related decodes
- filters out clearly invalid values such as impossible humidity or pressure

## Current Scope

This project is focused on:

- `433.92 MHz`
- `OOK` weather sensors
- console JSON output
- Raspberry Pi GPIO + SPI

It is not a full replacement for an RTL-SDR setup. It does not try to decode every `rtl_433` protocol, and it is not aimed at FSK/TPMS-style devices in its current form.

## Hardware

Tested with:

- Raspberry Pi 4
- SX1278 433 MHz module

### Wiring

Use Raspberry Pi `SPI0` and connect the SX1278 like this:

| SX1278 | Raspberry Pi pin | GPIO |
|---|---:|---:|
| `3V3` | 1 | 3.3V |
| `GND` | 6 | GND |
| `MISO` | 21 | GPIO9 |
| `MOSI` | 19 | GPIO10 |
| `SCK` | 23 | GPIO11 |
| `NSS` | 24 | GPIO8 |
| `RST` | 15 | GPIO22 |
| `DIO2` | 16 | GPIO23 |

Notes:

- power the SX1278 from `3.3V` only
- connect an antenna suitable for `433 MHz`
- enable SPI on the Raspberry Pi

## Software Requirements

Install:

- Python 3
- `rtl_433`
- `python3-spidev`
- `python3-rpi.gpio`
- `python3-gpiod`

Example on Raspberry Pi OS:

```bash
sudo apt update
sudo apt install -y rtl_433 python3-spidev python3-rpi.gpio python3-gpiod
```

Enable SPI if needed:

```bash
sudo raspi-config
```

Then enable:

- `Interface Options`
- `SPI`

## Files

- `sx1278_rtl433_capture.py` - the receiver script

## Usage

Run directly on the Raspberry Pi:

```bash
python3 sx1278_rtl433_capture.py
```

Example output:

```json
{"time": "2026-04-14 13:15:18", "model": "TFA-TwinPlus", "id": 18, "channel": 1, "battery_ok": 0, "temperature_C": 20.8, "humidity": 20, "mic": "CHECKSUM"}
{"time": "2026-04-14 13:15:21", "model": "Hideki-TS04", "id": 10, "channel": 1, "battery_ok": 1, "temperature_C": 15.7, "humidity": 30, "mic": "CRC"}
{"time": "2026-04-14 13:18:48", "model": "Prologue-TH", "subtype": 9, "id": 94, "channel": 1, "battery_ok": 0, "temperature_C": 17.5, "humidity": 36, "button": 0}
{"time": "2026-04-14 13:24:58", "model": "inFactory-TH", "id": 219, "channel": 1, "battery_ok": 1, "button": 0, "temperature_F": 62.6, "humidity": 39, "mic": "CRC"}
{"time": "2026-04-14 13:24:49", "model": "Nexus-TH", "id": 92, "channel": 1, "battery_ok": 0, "temperature_C": 14.3, "humidity": 17}
```

Stop with:

```bash
Ctrl+C
```

## Optional Arguments

Useful options:

```bash
python3 sx1278_rtl433_capture.py
python3 sx1278_rtl433_capture.py --freq 433.92
python3 sx1278_rtl433_capture.py --seconds 60
python3 sx1278_rtl433_capture.py --min-pulse-us 250
python3 sx1278_rtl433_capture.py --rssi-delta-db 12
python3 sx1278_rtl433_capture.py --rssi-end-delta-db 5
```

Run `--help` for the full list:

```bash
python3 sx1278_rtl433_capture.py --help
```

## How It Works

1. The SX1278 is configured for direct OOK reception.
2. The Raspberry Pi listens for level changes on `DIO2`.
3. Each detected burst is converted into an `rtl_433` pulse-data file in `/tmp`.
4. `rtl_433` is executed on that temporary file.
5. Only weather-related JSON decodes are printed.
6. The temporary file is removed immediately.

## Known Limitations

- tuned for `433.92 MHz`
- intended for `OOK` weather sensors
- not designed for LoRa traffic
- not designed for full-band scanning
- not a drop-in replacement for an RTL-SDR receiver
- false negatives are still possible with weak or noisy signals

## Tested Result

Confirmed working with:

- `TFA-TwinPlus`

Other nearby OOK weather devices may also decode if `rtl_433` recognizes the captured pulse data.

## Why This Project Exists

`rtl_433` is excellent, but it normally expects an SDR or a supported radio input source. This project uses a cheap SX1278 module as a simple OOK front-end and reuses the real `rtl_433` decoder stack instead of reimplementing lots of sensor protocols in Python.

## License

This project is released under the MIT License. See `LICENSE`.
