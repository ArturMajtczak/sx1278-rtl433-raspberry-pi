#!/usr/bin/env python3
"""SX1278 OOK capture for Raspberry Pi with rtl_433 weather-only stdout output."""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import gpiod
import RPi.GPIO as GPIO
import spidev


REG_OP_MODE = 0x01
REG_BITRATE_MSB = 0x02
REG_BITRATE_LSB = 0x03
REG_FRF_MSB = 0x06
REG_FRF_MID = 0x07
REG_FRF_LSB = 0x08
REG_PA_RAMP = 0x0A
REG_LNA = 0x0C
REG_RX_CONFIG = 0x0D
REG_RSSI_CONFIG = 0x0E
REG_RSSI_VALUE_FSK = 0x11
REG_RX_BW = 0x12
REG_OOK_PEAK = 0x14
REG_OOK_FIX = 0x15
REG_OOK_AVG = 0x16
REG_PREAMBLE_DETECT = 0x1F
REG_PACKET_CONFIG_1 = 0x30
REG_PACKET_CONFIG_2 = 0x31
REG_DIO_MAPPING_1 = 0x40
REG_VERSION = 0x42

F_XOSC = 32_000_000
FSTEP = F_XOSC / (1 << 19)

PD_MAX_PULSES = 1200
PD_MIN_PULSES = 4
MINIMUM_SIGNAL_LENGTH_US = 40_000
RTL433_ESP_OOK_FLOOR = 0x0F

WEATHER_KEYS = {
    "temperature_C",
    "temperature_1_C",
    "temperature_2_C",
    "humidity",
    "pressure_hPa",
    "wind_avg_km_h",
    "wind_max_km_h",
    "wind_speed_ms",
    "wind_dir_deg",
    "rain_mm",
    "rain_rate_mm_h",
    "moisture",
    "uv",
    "light_lux",
}


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class SX1278:
    def __init__(self, spi_bus: int, spi_dev: int, rst_pin: int) -> None:
        self.rst_pin = rst_pin
        self.spi = spidev.SpiDev()
        self.spi.open(spi_bus, spi_dev)
        self.spi.max_speed_hz = 500_000
        self.spi.mode = 0

    def close(self) -> None:
        self.spi.close()

    def read_reg(self, reg: int) -> int:
        return self.spi.xfer2([reg & 0x7F, 0x00])[1]

    def write_reg(self, reg: int, value: int) -> None:
        self.spi.xfer2([reg | 0x80, value & 0xFF])

    def reset(self) -> None:
        GPIO.output(self.rst_pin, 0)
        time.sleep(0.05)
        GPIO.output(self.rst_pin, 1)
        time.sleep(0.05)

    def set_frequency(self, mhz: float) -> None:
        frf = int((mhz * 1_000_000) / FSTEP)
        self.write_reg(REG_FRF_MSB, (frf >> 16) & 0xFF)
        self.write_reg(REG_FRF_MID, (frf >> 8) & 0xFF)
        self.write_reg(REG_FRF_LSB, frf & 0xFF)

    def set_bitrate(self, bps: float) -> None:
        bitrate = max(1, int(F_XOSC / bps))
        self.write_reg(REG_BITRATE_MSB, (bitrate >> 8) & 0xFF)
        self.write_reg(REG_BITRATE_LSB, bitrate & 0xFF)

    def set_sleep_lf(self) -> None:
        self.write_reg(REG_OP_MODE, 0x08)
        time.sleep(0.01)

    def set_standby_ook_lf(self) -> None:
        self.write_reg(REG_OP_MODE, 0x29)
        time.sleep(0.01)

    def set_rx_ook_lf(self) -> None:
        self.write_reg(REG_OP_MODE, 0x2D)

    def configure_ook_direct(self, freq_mhz: float) -> None:
        self.set_sleep_lf()
        self.set_standby_ook_lf()
        self.set_frequency(freq_mhz)
        self.set_bitrate(1_200)
        self.write_reg(REG_PREAMBLE_DETECT, 0x00)
        self.write_reg(REG_RX_CONFIG, 0x08)
        self.write_reg(REG_PACKET_CONFIG_2, 0x00)
        self.write_reg(REG_DIO_MAPPING_1, 0x00)
        self.write_reg(REG_PACKET_CONFIG_1, 0x00)
        self.write_reg(REG_RX_BW, 0x01)
        self.write_reg(REG_PA_RAMP, 0x40)
        self.write_reg(REG_RSSI_CONFIG, 0x00)
        self.write_reg(REG_OOK_PEAK, 0x08)
        self.write_reg(REG_OOK_FIX, RTL433_ESP_OOK_FLOOR)
        self.write_reg(REG_OOK_AVG, 0x12)
        self.write_reg(REG_LNA, 0x20)
        self.set_rx_ook_lf()
        time.sleep(0.05)

    def get_rssi_dbm(self) -> float:
        return -self.read_reg(REG_RSSI_VALUE_FSK) / 2.0


@dataclass
class PulseTrain:
    start_ns: int
    end_ns: int
    pulses: list[int] = field(default_factory=list)
    gaps: list[int] = field(default_factory=list)

    @property
    def num_pulses(self) -> int:
        return len(self.pulses)

    @property
    def signal_duration_us(self) -> int:
        return int((self.end_ns - self.start_ns) / 1_000)

    def dump_ook_file(self, path: Path, freq_hz: float) -> None:
        lines = [
            ";pulse data",
            ";version 1",
            ";timescale 1us",
            f";created {utc_stamp()} UTC",
            f";received {utc_stamp()} UTC",
            f";ook {self.num_pulses} pulses",
            f";freq1 {freq_hz:.0f}",
            f";centerfreq {freq_hz:.0f} Hz",
            ";samplerate 1000000 Hz",
            ";sampledepth 1 bits",
        ]
        for idx, pulse in enumerate(self.pulses):
            gap = self.gaps[idx] if idx < len(self.gaps) else 0
            lines.append(f"{pulse} {gap}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class CaptureSession:
    def __init__(
        self,
        min_pulse_us: int,
        min_signal_us: int,
        max_pulses: int,
        quiet_finalize_us: int,
        max_signal_us: int,
    ) -> None:
        self.min_pulse_us = min_pulse_us
        self.min_signal_us = min_signal_us
        self.max_pulses = max_pulses
        self.quiet_finalize_us = quiet_finalize_us
        self.max_signal_us = max_signal_us
        self.reset()

    def reset(self) -> None:
        self.receive_mode = False
        self.signal_start_ns = 0
        self.signal_end_ns = 0
        self.last_change_ns = 0
        self.current_level: int | None = None
        self.pulse: list[int] = [0] * self.max_pulses
        self.gap: list[int] = [0] * self.max_pulses
        self.nrpulses = 0

    def start(self, now_ns: int, level: int) -> None:
        self.receive_mode = True
        self.signal_start_ns = now_ns
        self.signal_end_ns = now_ns
        self.last_change_ns = now_ns
        self.current_level = level
        self.nrpulses = 0
        self.pulse = [0] * self.max_pulses
        self.gap = [0] * self.max_pulses

    def handle_level_change(self, new_level: int, now_ns: int) -> None:
        if not self.receive_mode:
            return

        duration_us = int((now_ns - self.last_change_ns) / 1_000)
        if duration_us <= self.min_pulse_us:
            self.last_change_ns = now_ns
            self.current_level = new_level
            self.signal_end_ns = now_ns
            return

        if new_level == 0:
            if self.nrpulses < self.max_pulses:
                self.pulse[self.nrpulses] = duration_us
        else:
            if self.nrpulses < self.max_pulses:
                if self.pulse[self.nrpulses] > 0:
                    self.gap[self.nrpulses] = duration_us
                    self.nrpulses += 1
                elif self.nrpulses > 1:
                    self.gap[self.nrpulses - 1] += duration_us
                else:
                    self.gap[self.nrpulses] = duration_us
                    self.nrpulses += 1

        self.last_change_ns = now_ns
        self.current_level = new_level
        self.signal_end_ns = now_ns

    def maybe_finalize(self, now_ns: int) -> PulseTrain | None:
        if not self.receive_mode:
            return None

        signal_us = int((now_ns - self.signal_start_ns) / 1_000)
        quiet_us = int((now_ns - self.signal_end_ns) / 1_000)
        expired = signal_us >= self.max_signal_us
        if quiet_us < self.quiet_finalize_us and not expired:
            return None

        if self.current_level == 0 and self.nrpulses < self.max_pulses and self.pulse[self.nrpulses] > 0 and self.gap[self.nrpulses] == 0:
            self.gap[self.nrpulses] = int((now_ns - self.last_change_ns) / 1_000)
            self.nrpulses += 1

        train = PulseTrain(
            start_ns=self.signal_start_ns,
            end_ns=now_ns,
            pulses=self.pulse[: self.nrpulses],
            gaps=self.gap[: self.nrpulses],
        )
        self.receive_mode = False
        if train.num_pulses < PD_MIN_PULSES or train.signal_duration_us < self.min_signal_us:
            return None
        return train


def decode_with_rtl433(path: Path, rtl433_bin: str) -> list[dict]:
    binary = shutil.which(rtl433_bin) if rtl433_bin else shutil.which("rtl_433")
    if not binary:
        return []
    try:
        result = subprocess.run(
            [binary, "-r", str(path), "-F", "json", "-M", "utc"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []

    decoded: list[dict] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            decoded.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return decoded


def is_weather_decode(item: dict) -> bool:
    return any(key in item for key in WEATHER_KEYS)


def is_plausible_weather_decode(item: dict) -> bool:
    if not is_weather_decode(item):
        return False
    if "temperature_C" in item:
        value = item["temperature_C"]
        if not isinstance(value, (int, float)) or not (-60.0 <= float(value) <= 85.0):
            return False
    if "humidity" in item:
        value = item["humidity"]
        if not isinstance(value, int) or not (0 <= value <= 100):
            return False
    if "channel" in item:
        value = item["channel"]
        if isinstance(value, int) and not (1 <= value <= 8):
            return False
    if "pressure_hPa" in item:
        value = item["pressure_hPa"]
        if not isinstance(value, (int, float)) or not (800.0 <= float(value) <= 1200.0):
            return False
    return True


def emit_weather_decodes(items: list[dict], capture_time: str) -> None:
    seen: set[str] = set()
    for item in items:
        if not is_plausible_weather_decode(item):
            continue
        clean = dict(item)
        clean["time"] = capture_time
        key = json.dumps(clean, sort_keys=True, separators=(",", ":"))
        if key in seen:
            continue
        seen.add(key)
        print(json.dumps(clean, ensure_ascii=True), flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Receive weather data on SX1278 and decode it through rtl_433.")
    parser.add_argument("--freq", type=float, default=433.92, help="Receive frequency in MHz.")
    parser.add_argument("--seconds", type=float, default=0.0, help="Run time in seconds, 0 runs until Ctrl+C.")
    parser.add_argument("--spi-bus", type=int, default=0)
    parser.add_argument("--spi-dev", type=int, default=0)
    parser.add_argument("--rst-pin", type=int, default=22, help="BCM GPIO for SX1278 reset.")
    parser.add_argument("--dio2-pin", type=int, default=23, help="BCM GPIO for SX1278 DIO2/DATA.")
    parser.add_argument("--chip", default="/dev/gpiochip0", help="GPIO chip for libgpiod.")
    parser.add_argument("--min-pulse-us", type=int, default=250)
    parser.add_argument("--min-signal-us", type=int, default=5_000)
    parser.add_argument("--quiet-finalize-us", type=int, default=MINIMUM_SIGNAL_LENGTH_US)
    parser.add_argument("--max-signal-us", type=int, default=1_500_000)
    parser.add_argument("--poll-timeout", type=float, default=0.001, help="Edge wait timeout in seconds.")
    parser.add_argument("--event-buffer-size", type=int, default=16384, help="GPIO edge event buffer size.")
    parser.add_argument("--rssi-samples", type=int, default=4096, help="Number of RSSI samples for moving baseline.")
    parser.add_argument("--rssi-delta-db", type=float, default=12.0, help="Signal start threshold above average RSSI in dB.")
    parser.add_argument("--rssi-end-delta-db", type=float, default=5.0, help="Signal end hysteresis above average RSSI in dB.")
    parser.add_argument("--rtl433-bin", default="rtl_433", help="Path or command name for rtl_433.")
    parser.add_argument("--temp-dir", default="/tmp", help="Directory for temporary .ook files.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stop = False

    def stop_handler(signum: int, frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)

    temp_dir = Path(args.temp_dir)
    temp_dir.mkdir(parents=True, exist_ok=True)

    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(args.rst_pin, GPIO.OUT)

    radio = SX1278(args.spi_bus, args.spi_dev, args.rst_pin)
    chip = None
    request = None
    session = CaptureSession(
        min_pulse_us=args.min_pulse_us,
        min_signal_us=args.min_signal_us,
        max_pulses=PD_MAX_PULSES,
        quiet_finalize_us=args.quiet_finalize_us,
        max_signal_us=args.max_signal_us,
    )
    start = time.monotonic()
    rssi_sum = 0.0
    rssi_count = 0
    average_rssi: float | None = None
    signal_present = False
    signal_end_ns = 0

    try:
        radio.reset()
        version = radio.read_reg(REG_VERSION)
        if version != 0x12:
            print(f"unexpected SX1278 version: 0x{version:02X}", file=sys.stderr, flush=True)
        radio.configure_ook_direct(args.freq)

        chip = gpiod.Chip(args.chip)
        request = chip.request_lines(
            consumer="sx1278-rtl433-weather",
            config={
                (args.dio2_pin,): gpiod.LineSettings(
                    direction=gpiod.line.Direction.INPUT,
                    edge_detection=gpiod.line.Edge.BOTH,
                    event_clock=gpiod.line.Clock.MONOTONIC,
                )
            },
            event_buffer_size=args.event_buffer_size,
        )

        while not stop:
            current_rssi = radio.get_rssi_dbm()
            if average_rssi is None:
                average_rssi = current_rssi
            elif not signal_present:
                average_rssi = (average_rssi * 0.995) + (current_rssi * 0.005)
            rssi_sum += current_rssi
            rssi_count += 1
            if rssi_count >= args.rssi_samples:
                average_rssi = ((average_rssi * 3.0) + (rssi_sum / rssi_count)) / 4.0
                rssi_sum = 0.0
                rssi_count = 0

            signal_threshold = average_rssi + args.rssi_delta_db
            signal_end_threshold = average_rssi + args.rssi_end_delta_db

            now_ns = time.monotonic_ns()
            if current_rssi > signal_threshold:
                if not session.receive_mode:
                    session.start(now_ns, request.get_value(args.dio2_pin))
                signal_present = True
                signal_end_ns = now_ns
            elif signal_present and current_rssi > signal_end_threshold:
                signal_end_ns = now_ns
            elif signal_present and (now_ns - signal_end_ns) / 1_000 >= args.quiet_finalize_us:
                signal_present = False

            if request.wait_edge_events(args.poll_timeout):
                for event in request.read_edge_events():
                    level = 1 if event.event_type == gpiod.edge_event.EdgeEvent.Type.RISING_EDGE else 0
                    session.handle_level_change(level, event.timestamp_ns)

            train = session.maybe_finalize(now_ns if not signal_present else signal_end_ns)
            if train:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=".ook",
                    prefix="sx1278_",
                    dir=temp_dir,
                    delete=False,
                    encoding="utf-8",
                ) as handle:
                    tmp_path = Path(handle.name)
                try:
                    train.dump_ook_file(tmp_path, args.freq * 1_000_000)
                    decoded = decode_with_rtl433(tmp_path, args.rtl433_bin)
                    emit_weather_decodes(decoded, utc_stamp())
                finally:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass

            if args.seconds > 0 and time.monotonic() - start >= args.seconds:
                break

        return 0
    finally:
        if request is not None:
            request.release()
        if chip is not None:
            chip.close()
        radio.close()
        GPIO.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
