#!/usr/bin/env python3
"""Sweep BMC fan duty while stressing GPUs and recording telemetry."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import errno
import glob
import http.cookiejar
import json
import math
import os
import pty
import re
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


BMC_URL_ENV = "S_TUI_BMC_URL"
BMC_USERNAME_ENV = "S_TUI_BMC_USERNAME"
BMC_PASSWORD_ENV = "S_TUI_BMC_PASSWORD"
BMC_VERIFY_TLS_ENV = "S_TUI_BMC_VERIFY_TLS"
BMC_TIMEOUT = 15.0
BMC_DISCOVERY_TIMEOUT = 5.0
DEFAULT_LAN_CHANNELS = ("", "1", "8")

DEFAULT_GPU_STRESS = "/home/fdusc/gpu-test/gpu_stress"
DEFAULT_GPU_BURN = "/home/fdusc/gpu-burn/gpu_burn"

GPU_FINAL_RE = re.compile(
    r"GPU\s+(?P<gpu>\d+):\s+(?P<tflops>[0-9.]+)\s+TFLOPS,\s+"
    r"(?P<iterations>\d+)\s+GEMMs,\s+(?P<seconds>[0-9.]+)\s+s"
)
GPU_PROGRESS_RE = re.compile(
    r"GPU\s+(?P<gpu>\d+)\s+progress:.*?window=(?P<tflops>[0-9.]+)\s+TFLOPS"
)
FLOAT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
IP_ADDRESS_RE = re.compile(r"^\s*IP Address\s*:\s*(\S+)\s*$", re.IGNORECASE)


GPU_QUERY_BASE_FIELDS = [
    "index",
    "uuid",
    "serial",
    "name",
    "pci.bus_id",
    "temperature.gpu",
    "power.draw",
    "power.limit",
    "clocks.sm",
    "clocks.mem",
    "clocks.gr",
    "utilization.gpu",
    "pstate",
]

GPU_QUERY_OPTIONAL_FIELDS = [
    "temperature.memory",
    "memory.used",
    "memory.total",
    "memory.free",
    "utilization.memory",
    "clocks.video",
    "pcie.link.gen.current",
    "pcie.link.width.current",
    "pcie.link.gen.max",
    "pcie.link.width.max",
    "pcie.replay_counter",
    "clocks_throttle_reasons.active",
    "clocks_throttle_reasons.gpu_idle",
    "clocks_throttle_reasons.applications_clocks_setting",
    "clocks_throttle_reasons.sw_power_cap",
    "clocks_throttle_reasons.hw_slowdown",
    "clocks_throttle_reasons.hw_thermal_slowdown",
    "clocks_throttle_reasons.hw_power_brake_slowdown",
    "clocks_throttle_reasons.sync_boost",
]

GPU_QUERY_FIELDS = list(GPU_QUERY_BASE_FIELDS)

GPU_INFO_FIELDS = [
    "index",
    "uuid",
    "serial",
    "name",
    "pci.bus_id",
    "power.min_limit",
    "power.default_limit",
    "power.max_limit",
]

SAMPLE_FIELDS = [
    "timestamp_utc",
    "run_id",
    "fan_duty_pct",
    "phase",
    "elapsed_s",
    "stress_running",
    "overtemp",
    "gpu_count",
    "gpu_temp_c_max",
    "gpu_temp_c_avg",
    "gpu_power_w_sum",
    "gpu_power_w_avg",
    "gpu_memory_temp_c_max",
    "gpu_memory_temp_c_avg",
    "gpu_memory_used_mib_sum",
    "gpu_memory_util_pct_avg",
    "gpu_sm_clock_mhz_avg",
    "gpu_mem_clock_mhz_avg",
    "gpu_graphics_clock_mhz_avg",
    "gpu_video_clock_mhz_avg",
    "gpu_util_pct_avg",
    "gpu_throttle_active_count",
    "gpu_throttle_sw_power_cap_count",
    "gpu_throttle_hw_slowdown_count",
    "gpu_throttle_hw_thermal_slowdown_count",
    "gpu_throttle_hw_power_brake_slowdown_count",
    "gpu_pcie_link_json",
    "gpu_throttle_reasons_json",
    "gpu_latest_tflops_sum",
    "gpu_latest_tflops_json",
    "cpu_temp_c_max",
    "cpu_temp_c_avg",
    "cpu_power_w_sum",
    "bmc_cpu_temp_c_max",
    "bmc_cpu_power_w_sum",
    "bmc_gpu_temp_c_max",
    "bmc_gpu_mem_temp_c_max",
    "bmc_inlet_temp_c",
    "bmc_outlet_temp_c",
    "bmc_pcie_temp_c_max",
    "bmc_memory_power_w_sum",
    "bmc_psu_input_power_w_sum",
    "bmc_psu_output_power_w_sum",
    "fan_rpm_avg",
    "fan_rpm_min",
    "fan_rpm_max",
    "fan_power_w_sum",
    "fan_temp_c_max",
    "bmc_total_power_w",
    "bmc_samples_ok",
    "gpu_json",
    "cpu_temps_json",
    "bmc_temps_json",
    "bmc_powers_json",
    "fans_json",
]

SUMMARY_FIELDS = [
    "run_id",
    "fan_duty_pct",
    "started_utc",
    "ended_utc",
    "duration_s",
    "command",
    "return_code",
    "overtemp",
    "max_gpu_temp_c",
    "avg_gpu_temp_c",
    "avg_gpu_power_w_sum",
    "max_gpu_power_w_sum",
    "max_gpu_memory_temp_c",
    "avg_gpu_memory_temp_c_max",
    "avg_gpu_memory_used_mib_sum",
    "avg_gpu_memory_util_pct",
    "avg_gpu_sm_clock_mhz",
    "avg_gpu_video_clock_mhz",
    "avg_gpu_util_pct",
    "gpu_throttle_active_samples",
    "gpu_throttle_sw_power_cap_samples",
    "gpu_throttle_hw_slowdown_samples",
    "gpu_throttle_hw_thermal_slowdown_samples",
    "gpu_throttle_hw_power_brake_slowdown_samples",
    "final_tflops_sum",
    "final_tflops_json",
    "avg_latest_tflops_sum",
    "latest_tflops_sum_max",
    "avg_cpu_temp_c_max",
    "avg_cpu_power_w_sum",
    "avg_bmc_cpu_temp_c_max",
    "avg_bmc_cpu_power_w_sum",
    "max_bmc_gpu_temp_c",
    "avg_bmc_gpu_temp_c_max",
    "max_bmc_gpu_mem_temp_c",
    "avg_bmc_gpu_mem_temp_c_max",
    "avg_bmc_inlet_temp_c",
    "avg_bmc_outlet_temp_c",
    "avg_bmc_pcie_temp_c_max",
    "avg_bmc_memory_power_w_sum",
    "avg_bmc_psu_input_power_w_sum",
    "avg_bmc_psu_output_power_w_sum",
    "avg_fan_rpm",
    "min_fan_rpm",
    "max_fan_rpm",
    "avg_fan_power_w_sum",
    "avg_fan_temp_c_max",
    "avg_bmc_total_power_w",
    "sample_count",
    "output_log",
    "samples_file",
]


@dataclass(frozen=True)
class NumericReading:
    label: str
    value: float


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def first_float(value: object) -> float | None:
    match = FLOAT_RE.search(str(value).strip())
    if match is None:
        return None
    try:
        number = float(match.group(0))
    except ValueError:
        return None
    if math.isnan(number):
        return None
    return number


def parse_number(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in {"N/A", "[N/A]", "NONE", "NOT SUPPORTED"}:
        return None
    try:
        number = float(text)
    except ValueError:
        return first_float(text)
    if math.isnan(number):
        return None
    return number


def format_float(value: float | None, digits: int = 3) -> str:
    if value is None:
        return ""
    return f"{value:.{digits}f}"


def mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def json_compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"", "0", "false", "no", "off"}


def normalize_bmc_url(value: str) -> str:
    base_url = value.strip().rstrip("/")
    if not base_url:
        raise RuntimeError(f"{BMC_URL_ENV} is empty")
    if not re.match(r"^https?://", base_url):
        base_url = f"https://{base_url}"
    return base_url


def parse_bmc_ip_from_lan_print(output: str) -> str | None:
    for line in output.splitlines():
        match = IP_ADDRESS_RE.match(line)
        if match is None:
            continue
        address = match.group(1).strip()
        if address and address not in {"0.0.0.0", "::"}:
            return address
    return None


def lan_print_commands(exe: str) -> list[list[str]]:
    commands = []
    for channel in DEFAULT_LAN_CHANNELS:
        command = [exe, "lan", "print"]
        if channel:
            command.append(channel)
        commands.append(command)
    for command in list(commands):
        commands.append(["sudo", "-n", *command])
    for command in list(commands[: len(commands) // 2]):
        commands.append(["sudo", *command])
    return commands


def discover_bmc_ip() -> str | None:
    exe = shutil.which("ipmitool")
    if exe is None:
        return None

    for command in lan_print_commands(exe):
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=BMC_DISCOVERY_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode != 0:
            continue
        address = parse_bmc_ip_from_lan_print(result.stdout)
        if address is not None:
            return address
    return None


def discover_bmc_url() -> str:
    discovered_ip = discover_bmc_ip()
    if discovered_ip is None:
        raise RuntimeError(f"set --bmc-url/{BMC_URL_ENV}, or allow sudo for `ipmitool lan print`")
    return normalize_bmc_url(discovered_ip)


class InspurBmcClient:
    def __init__(self, base_url: str, verify_tls: bool = False) -> None:
        context = None if verify_tls else ssl._create_unverified_context()
        self.base_url = normalize_bmc_url(base_url)
        self.csrf_token: str | None = None
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        request_headers = {"Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        if self.csrf_token is not None:
            request_headers["X-CSRFTOKEN"] = self.csrf_token

        url = self.base_url + (path if path.startswith("/") else f"/{path}")
        request = urllib.request.Request(
            url,
            data=body,
            headers=request_headers,
            method=method,
        )
        try:
            with self.opener.open(request, timeout=BMC_TIMEOUT) as response:
                text = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"BMC {path} returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"BMC {path} failed: {exc.reason}") from exc
        except OSError as exc:
            raise RuntimeError(f"BMC {path} failed: {exc}") from exc

        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"BMC {path} returned non-JSON data") from exc

    def request_dict(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, object]:
        payload = self.request(method, path, body, headers)
        if not isinstance(payload, dict):
            raise RuntimeError(f"BMC {path} returned unexpected data")
        return payload

    def get_payload(self, path: str) -> object:
        return self.request("GET", path)

    def get_json(self, path: str) -> dict[str, object]:
        return self.request_dict("GET", path)

    def form(self, method: str, path: str, payload: dict[str, object]) -> dict[str, object]:
        body = urllib.parse.urlencode(payload).encode()
        return self.request_dict(
            method,
            path,
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def json(self, method: str, path: str, payload: dict[str, object]) -> dict[str, object]:
        body = json.dumps(payload).encode()
        return self.request_dict(
            method,
            path,
            body=body,
            headers={"Content-Type": "application/json"},
        )


class InspurBmcSession:
    def __init__(self, base_url: str, username: str, password: str, verify_tls: bool) -> None:
        self.base_url = normalize_bmc_url(base_url)
        self.username = username
        self.password = password
        self.verify_tls = verify_tls
        self.client: InspurBmcClient | None = None

    def login(self) -> InspurBmcClient:
        client = InspurBmcClient(self.base_url, self.verify_tls)
        random_tag = client.get_json("/api/randomtag")
        encrypt_ctrl = int(random_tag.get("encrypt_ctrl", 0))
        if encrypt_ctrl != 0:
            raise RuntimeError("BMC requires encrypted login; plain API login is unsupported")

        login = client.form(
            "POST",
            "/api/session",
            {
                "encrypt_flag": encrypt_ctrl,
                "username": self.username,
                "password": self.password,
                "login_tag": random_tag.get("random", ""),
            },
        )
        if login.get("ok") != 0:
            raise RuntimeError(f"BMC login failed: {login.get('error', 'unknown error')}")
        csrf_token = login.get("CSRFToken")
        if not isinstance(csrf_token, str) or not csrf_token:
            raise RuntimeError("BMC login did not return a CSRF token")
        client.csrf_token = csrf_token
        self.client = client
        return client

    def get_client(self) -> InspurBmcClient:
        if self.client is None:
            return self.login()
        return self.client

    def get_payload(self, path: str) -> object | None:
        try:
            return self.get_client().get_payload(path)
        except RuntimeError:
            self.client = None
            return None

    def set_auto(self) -> None:
        for attempt in range(3):
            try:
                self.get_client().json(
                    "PUT",
                    "/api/settings/fans-mode",
                    {"control_mode": "auto", "cooling_mode": "normal"},
                )
                return
            except RuntimeError:
                self.client = None
                if attempt == 2:
                    raise
                time.sleep(1.0)

    def set_manual(self, duty_percent: int) -> None:
        if duty_percent < 0 or duty_percent > 100:
            raise ValueError("fan duty must be between 0 and 100")
        for attempt in range(3):
            try:
                client = self.get_client()
                client.json(
                    "PUT",
                    "/api/settings/fans-mode",
                    {"control_mode": "manual", "cooling_mode": "normal"},
                )
                fan_info = client.get_json("/api/status/fan_info")
                fans = fan_info.get("fans")
                if not isinstance(fans, list):
                    raise RuntimeError("BMC did not return a fan list")

                fan_ids = []
                for fan in fans:
                    if not isinstance(fan, dict):
                        continue
                    if fan.get("is_disable") or fan.get("status") == "Absent":
                        continue
                    fan_id = fan.get("id")
                    if fan_id is not None:
                        fan_ids.append(fan_id)
                if not fan_ids:
                    raise RuntimeError("BMC returned no controllable fans")

                for fan_id in fan_ids:
                    client.json("PUT", f"/api/settings/fan/{fan_id}", {"duty": duty_percent})
                return
            except RuntimeError:
                self.client = None
                if attempt == 2:
                    raise
                time.sleep(1.0)


def create_inspur_bmc_session(
    configured_url: str,
    username: str,
    password: str,
    verify_tls: bool,
) -> InspurBmcSession:
    configured = normalize_bmc_url(configured_url) if configured_url.strip() else None
    errors = []
    tried_urls = []

    def try_login(base_url: str) -> InspurBmcSession | None:
        tried_urls.append(base_url)
        session = InspurBmcSession(base_url, username, password, verify_tls)
        try:
            session.login()
        except RuntimeError as exc:
            errors.append(f"{base_url}: {exc}")
            return None
        if configured != session.base_url:
            print(f"Using BMC URL {session.base_url}", flush=True)
        return session

    if configured is not None:
        session = try_login(configured)
        if session is not None:
            return session

    try:
        discovered = discover_bmc_url()
    except RuntimeError as exc:
        if configured is None:
            raise
        errors.append(str(exc))
    else:
        if discovered not in tried_urls:
            session = try_login(discovered)
            if session is not None:
                return session

    raise RuntimeError("BMC login failed for all candidate URLs: " + "; ".join(errors))


def safe_label(label: object) -> str:
    return " ".join(str(label).strip().split())


def sensor_available(sensor: dict[str, object]) -> bool:
    accessible = sensor.get("accessible")
    if accessible not in (None, 0, "0"):
        return False
    return sensor.get("sensor_state", 1) not in (0, "0", "N/A", "na")


def bmc_sensor_unit_kind(unit: object) -> str | None:
    text = str(unit).strip().lower()
    if "watt" in text or text == "w":
        return "power"
    if "deg" in text or "celsius" in text or text in {"c", "℃"} or "°c" in text:
        return "temperature"
    return None


def parse_bmc_sensors(payload: object | None) -> tuple[list[NumericReading], list[NumericReading]]:
    temps: list[NumericReading] = []
    powers: list[NumericReading] = []
    if not isinstance(payload, list):
        return temps, powers
    for sensor in payload:
        if not isinstance(sensor, dict):
            continue
        if not sensor_available(sensor):
            continue
        value = first_float(sensor.get("reading", ""))
        if value is None:
            continue
        label = safe_label(sensor.get("name", "sensor"))
        kind = bmc_sensor_unit_kind(sensor.get("unit", ""))
        if kind == "temperature":
            temps.append(NumericReading(label, value))
        elif kind == "power":
            powers.append(NumericReading(label, value))
    return temps, powers


def parse_bmc_fans(payload: object | None) -> list[dict[str, object]]:
    if not isinstance(payload, dict):
        return []
    fans = payload.get("fans")
    if not isinstance(fans, list):
        return []

    parsed = []
    for fan in fans:
        if not isinstance(fan, dict):
            continue
        if fan.get("is_disable") or fan.get("status") == "Absent":
            continue
        rpm = first_float(fan.get("speed_rpm", ""))
        parsed.append(
            {
                "id": fan.get("id"),
                "name": fan.get("fan_name") or fan.get("name") or fan.get("id") or "fan",
                "rpm": rpm,
                "status": fan.get("status"),
                "raw": fan,
            }
        )
    return parsed


def run_checked(cmd: list[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def query_nvidia_smi(fields: list[str]) -> list[dict[str, str]]:
    cmd = [
        "nvidia-smi",
        "--query-gpu=" + ",".join(fields),
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = run_checked(cmd, timeout=10.0)
    except FileNotFoundError as exc:
        raise RuntimeError("nvidia-smi is not in PATH") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise RuntimeError(f"nvidia-smi query failed: {detail}") from exc

    rows = []
    for raw in csv.reader(proc.stdout.splitlines()):
        if len(raw) != len(fields):
            continue
        rows.append({field: value.strip() for field, value in zip(fields, raw)})
    return rows


def build_gpu_query_fields() -> list[str]:
    """Use optional nvidia-smi fields only when this driver supports them."""
    supported = list(GPU_QUERY_BASE_FIELDS)
    unsupported = []
    for field in GPU_QUERY_OPTIONAL_FIELDS:
        try:
            query_nvidia_smi(["index", field])
        except RuntimeError:
            unsupported.append(field)
            continue
        supported.append(field)
    if unsupported:
        print(
            "nvidia-smi optional fields unavailable: " + ", ".join(unsupported),
            file=sys.stderr,
        )
    return supported


def parse_gpu_selection(value: str, visible_count: int) -> list[int] | None:
    value = value.strip().lower()
    if value == "all":
        return None
    gpus = [int(item) for item in value.split(",") if item.strip()]
    if not gpus:
        raise ValueError("--gpus must be 'all' or comma-separated GPU indices")
    for gpu in gpus:
        if gpu < 0 or gpu >= visible_count:
            raise ValueError(f"invalid GPU index {gpu}; visible count is {visible_count}")
    return gpus


def filter_gpu_rows(rows: list[dict[str, str]], selected_gpus: list[int] | None) -> list[dict[str, str]]:
    if selected_gpus is None:
        return rows
    wanted = {str(gpu) for gpu in selected_gpus}
    return [row for row in rows if row.get("index") in wanted]


def throttle_reason_active(value: object) -> bool | None:
    text = str(value or "").strip().lower()
    if not text or text in {"n/a", "[n/a]", "not supported", "[not supported]"}:
        return None
    if text in {"active", "yes", "true", "1", "0x1", "0x0000000000000001"}:
        return True
    if text in {"not active", "no", "false", "0", "0x0", "0x0000000000000000"}:
        return False
    return None


def normalize_gpu_row(row: dict[str, str]) -> dict[str, object]:
    throttle_reasons = {
        key.replace("clocks_throttle_reasons.", ""): row.get(key, "")
        for key in row
        if key.startswith("clocks_throttle_reasons.")
    }
    pcie_link = {
        "gen_current": row.get("pcie.link.gen.current", ""),
        "width_current": row.get("pcie.link.width.current", ""),
        "gen_max": row.get("pcie.link.gen.max", ""),
        "width_max": row.get("pcie.link.width.max", ""),
        "replay_counter": row.get("pcie.replay_counter", ""),
    }
    return {
        "index": row.get("index", ""),
        "uuid": row.get("uuid", ""),
        "serial": row.get("serial", ""),
        "name": row.get("name", ""),
        "pci_bus_id": row.get("pci.bus_id", ""),
        "temperature_c": parse_number(row.get("temperature.gpu")),
        "memory_temperature_c": parse_number(row.get("temperature.memory")),
        "power_draw_w": parse_number(row.get("power.draw")),
        "power_limit_w": parse_number(row.get("power.limit")),
        "memory_used_mib": parse_number(row.get("memory.used")),
        "memory_total_mib": parse_number(row.get("memory.total")),
        "memory_free_mib": parse_number(row.get("memory.free")),
        "memory_utilization_pct": parse_number(row.get("utilization.memory")),
        "sm_clock_mhz": parse_number(row.get("clocks.sm")),
        "mem_clock_mhz": parse_number(row.get("clocks.mem")),
        "graphics_clock_mhz": parse_number(row.get("clocks.gr")),
        "video_clock_mhz": parse_number(row.get("clocks.video")),
        "utilization_pct": parse_number(row.get("utilization.gpu")),
        "pcie_link": pcie_link,
        "throttle_reasons": throttle_reasons,
        "pstate": row.get("pstate", ""),
        "raw": row,
    }


def read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return None


def read_cpu_temps() -> list[NumericReading]:
    readings: list[NumericReading] = []
    try:
        import psutil  # type: ignore[import-not-found]

        sensors = psutil.sensors_temperatures() or {}
        for group, entries in sensors.items():
            for idx, sensor in enumerate(entries):
                current = getattr(sensor, "current", None)
                value = parse_number(current)
                if value is None or value <= 1.0 or value >= 127.0:
                    continue
                label = getattr(sensor, "label", "") or f"{group},{idx}"
                combined = f"{group}:{label}".lower()
                if any(token in combined for token in ("cpu", "core", "package", "k10temp", "zenpower")):
                    readings.append(NumericReading(safe_label(f"{group}:{label}"), value))
        if readings:
            return readings
    except Exception:
        pass

    fallback: list[NumericReading] = []
    cpu_like: list[NumericReading] = []
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_input")):
        raw = read_text(path)
        value = parse_number(raw)
        if value is None:
            continue
        value = value / 1000.0 if value > 1000 else value
        if value <= 1.0 or value >= 127.0:
            continue
        hwmon_dir = os.path.dirname(path)
        chip = read_text(os.path.join(hwmon_dir, "name")) or os.path.basename(hwmon_dir)
        sensor_id = re.search(r"temp(\d+)_input$", path)
        label_path = ""
        if sensor_id:
            label_path = os.path.join(hwmon_dir, f"temp{sensor_id.group(1)}_label")
        label = read_text(label_path) if label_path else None
        reading = NumericReading(safe_label(f"{chip}:{label or os.path.basename(path)}"), value)
        fallback.append(reading)
        combined = reading.label.lower()
        if any(token in combined for token in ("cpu", "core", "package", "k10temp", "zenpower")):
            cpu_like.append(reading)
    return cpu_like or fallback


class RaplPowerReader:
    def __init__(self) -> None:
        self.paths = self.discover_paths()
        self.last: dict[str, tuple[int, float]] = {}
        self.max_range: dict[str, int | None] = {}
        for path in self.paths:
            max_text = read_text(os.path.join(path, "max_energy_range_uj"))
            max_value = int(max_text) if max_text and max_text.isdigit() else None
            self.max_range[path] = max_value

    @staticmethod
    def discover_paths() -> list[str]:
        candidates = sorted(glob.glob("/sys/class/powercap/intel-rapl:*"))
        paths = []
        for path in candidates:
            if not re.search(r"intel-rapl:\d+$", path):
                continue
            if os.path.exists(os.path.join(path, "energy_uj")):
                paths.append(path)
        return paths

    def sample(self) -> list[NumericReading]:
        now = time.monotonic()
        readings = []
        for path in self.paths:
            raw = read_text(os.path.join(path, "energy_uj"))
            if raw is None:
                continue
            try:
                current = int(raw)
            except ValueError:
                continue
            previous = self.last.get(path)
            self.last[path] = (current, now)
            if previous is None:
                continue
            previous_value, previous_time = previous
            elapsed = now - previous_time
            if elapsed <= 0:
                continue
            delta = current - previous_value
            if delta < 0:
                max_range = self.max_range.get(path)
                if max_range:
                    delta += max_range
            if delta < 0:
                continue
            name = read_text(os.path.join(path, "name")) or os.path.basename(path)
            readings.append(NumericReading(safe_label(name), delta / elapsed / 1_000_000.0))
        return readings


class StressOutput:
    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.lines: list[str] = []
        self.latest_tflops: dict[str, float] = {}
        self.lock = threading.Lock()

    def record_text(self, text: str) -> None:
        with self.lock:
            self.lines.append(text)
            recent_text = "".join(self.lines)[-8192:]
            for match in GPU_PROGRESS_RE.finditer(recent_text):
                self.latest_tflops[match.group("gpu")] = float(match.group("tflops"))

    def reader(self, stream: Any) -> None:
        with self.log_path.open("w", encoding="utf-8") as handle:
            for line in iter(stream.readline, ""):
                handle.write(line)
                handle.flush()
                print(line, end="")
                self.record_text(line)

    def reader_fd(self, fd: int) -> None:
        with self.log_path.open("w", encoding="utf-8") as handle:
            try:
                while True:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace")
                    handle.write(text)
                    handle.flush()
                    print(text, end="")
                    self.record_text(text)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def text(self) -> str:
        with self.lock:
            return "".join(self.lines)

    def latest_snapshot(self) -> dict[str, float]:
        with self.lock:
            return dict(self.latest_tflops)

    def reset_latest(self) -> None:
        with self.lock:
            self.latest_tflops = {}


def start_logged_process(
    command: list[str], env: dict[str, str], output: StressOutput
) -> tuple[subprocess.Popen[Any], threading.Thread]:
    master_fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            close_fds=True,
        )
    finally:
        os.close(slave_fd)
    reader_thread = threading.Thread(target=output.reader_fd, args=(master_fd,), daemon=True)
    reader_thread.start()
    return proc, reader_thread


def parse_final_tflops(output: str) -> dict[str, dict[str, float | int]]:
    result: dict[str, dict[str, float | int]] = {}
    for match in GPU_FINAL_RE.finditer(output):
        gpu = match.group("gpu")
        result[gpu] = {
            "tflops": float(match.group("tflops")),
            "iterations": int(match.group("iterations")),
            "seconds": float(match.group("seconds")),
        }
    return result


def append_csv(path: Path, row: dict[str, object], fields: list[str]) -> None:
    exists = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        if not exists:
            writer.writeheader()
        writer.writerow({field: row.get(field, "") for field in fields})


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def parse_duties(value: str) -> list[int]:
    duties = [int(item) for item in value.split(",") if item.strip()]
    if not duties:
        raise ValueError("--fan-duties cannot be empty")
    for duty in duties:
        if duty < 0 or duty > 100:
            raise ValueError("fan duties must be between 0 and 100")
    return duties


def default_stress_binary(kind: str) -> str:
    if kind == "gpu_burn":
        return DEFAULT_GPU_BURN if os.path.exists(DEFAULT_GPU_BURN) else "gpu_burn"
    return DEFAULT_GPU_STRESS if os.path.exists(DEFAULT_GPU_STRESS) else "./gpu_stress"


def build_stress_command(args: argparse.Namespace, selected_gpus: list[int] | None) -> tuple[list[str], dict[str, str]]:
    env: dict[str, str] = {}
    if args.stress_command:
        return shlex.split(args.stress_command), env

    binary = args.stress_binary or default_stress_binary(args.stress_kind)
    if args.stress_kind == "gpu_stress":
        gpu_arg = "all" if selected_gpus is None else ",".join(str(gpu) for gpu in selected_gpus)
        return [
            binary,
            "--gpus",
            gpu_arg,
            "--seconds",
            str(args.stress_seconds),
            "--precision",
            args.precision,
            "--n",
            str(args.n),
            "--batch",
            str(args.batch),
            "--report-interval",
            str(args.report_interval),
        ], env

    if args.stress_kind == "gpu_burn":
        cmd = [binary]
        if selected_gpus is not None:
            if len(selected_gpus) == 1:
                cmd.extend(["-i", str(selected_gpus[0])])
            else:
                env["CUDA_VISIBLE_DEVICES"] = ",".join(str(gpu) for gpu in selected_gpus)
        cmd.append(str(args.stress_seconds))
        return cmd, env

    raise ValueError(f"unsupported stress kind: {args.stress_kind}")


def wrap_nsys_command(cmd: list[str], args: argparse.Namespace, run_id: str) -> list[str]:
    if not args.nsys_profile:
        return cmd
    output_prefix = args.out_dir / f"nsys_{run_id}"
    wrapped = [
        "nsys",
        "profile",
        "-o",
        str(output_prefix),
        "--force-overwrite=true",
        "--trace=cuda,nvtx,osrt",
        "--sample=cpu",
        "--cuda-memory-usage=true",
        "--gpu-metrics-devices=all",
    ]
    if args.nsys_sudo:
        wrapped.insert(0, "sudo")
    return wrapped + cmd


def terminate_process(proc: subprocess.Popen[str], timeout: float = 10.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
        proc.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def aggregate_bmc_values(readings: list[NumericReading], keyword: str) -> list[float]:
    keyword = keyword.lower()
    return [reading.value for reading in readings if keyword in reading.label.lower()]


def aggregate_bmc_matching(
    readings: list[NumericReading], include: tuple[str, ...], exclude: tuple[str, ...] = ()
) -> list[float]:
    values = []
    for reading in readings:
        label = reading.label.lower()
        if all(token in label for token in include) and not any(token in label for token in exclude):
            values.append(reading.value)
    return values


def count_active_gpu_reason(gpu_rows: list[dict[str, object]], reason: str) -> int:
    count = 0
    for row in gpu_rows:
        reasons = row.get("throttle_reasons")
        if not isinstance(reasons, dict):
            continue
        if throttle_reason_active(reasons.get(reason)) is True:
            count += 1
    return count


def collect_sample(
    run_id: str,
    fan_duty: int,
    phase: str,
    start_time: float,
    selected_gpus: list[int] | None,
    bmc: InspurBmcSession | None,
    rapl: RaplPowerReader,
    latest_tflops: dict[str, float],
    stress_running: bool,
    overtemp: bool,
) -> dict[str, object]:
    gpu_rows = [normalize_gpu_row(row) for row in filter_gpu_rows(query_nvidia_smi(GPU_QUERY_FIELDS), selected_gpus)]
    gpu_temps = [value for row in gpu_rows if (value := row.get("temperature_c")) is not None]
    gpu_memory_temps = [value for row in gpu_rows if (value := row.get("memory_temperature_c")) is not None]
    gpu_powers = [value for row in gpu_rows if (value := row.get("power_draw_w")) is not None]
    gpu_memory_used = [value for row in gpu_rows if (value := row.get("memory_used_mib")) is not None]
    gpu_memory_utils = [value for row in gpu_rows if (value := row.get("memory_utilization_pct")) is not None]
    gpu_sm_clocks = [value for row in gpu_rows if (value := row.get("sm_clock_mhz")) is not None]
    gpu_mem_clocks = [value for row in gpu_rows if (value := row.get("mem_clock_mhz")) is not None]
    gpu_graphics_clocks = [value for row in gpu_rows if (value := row.get("graphics_clock_mhz")) is not None]
    gpu_video_clocks = [value for row in gpu_rows if (value := row.get("video_clock_mhz")) is not None]
    gpu_utils = [value for row in gpu_rows if (value := row.get("utilization_pct")) is not None]
    gpu_pcie_links = {
        str(row.get("index", "")): row.get("pcie_link")
        for row in gpu_rows
        if row.get("pcie_link")
    }
    gpu_throttle_reasons = {
        str(row.get("index", "")): row.get("throttle_reasons")
        for row in gpu_rows
        if row.get("throttle_reasons")
    }

    cpu_temps = read_cpu_temps()
    cpu_temp_values = [reading.value for reading in cpu_temps]
    cpu_power_values = [reading.value for reading in rapl.sample()]

    bmc_temps: list[NumericReading] = []
    bmc_powers: list[NumericReading] = []
    fans: list[dict[str, object]] = []
    bmc_ok = False
    if bmc is not None:
        sensor_payload = bmc.get_payload("/api/sensors/temAndPowerReading")
        fan_payload = bmc.get_payload("/api/status/fan_info")
        bmc_temps, bmc_powers = parse_bmc_sensors(sensor_payload)
        fans = parse_bmc_fans(fan_payload)
        bmc_ok = sensor_payload is not None or fan_payload is not None

    fan_rpms = [float(fan["rpm"]) for fan in fans if fan.get("rpm") is not None]
    bmc_cpu_temps = aggregate_bmc_values(bmc_temps, "cpu")
    bmc_cpu_powers = aggregate_bmc_values(bmc_powers, "cpu")
    bmc_gpu_temps = aggregate_bmc_matching(bmc_temps, ("gpu",), ("mem",))
    bmc_gpu_mem_temps = aggregate_bmc_matching(bmc_temps, ("gpu", "mem"))
    bmc_inlet_temps = aggregate_bmc_values(bmc_temps, "inlet")
    bmc_outlet_temps = aggregate_bmc_values(bmc_temps, "outlet")
    bmc_pcie_temps = aggregate_bmc_values(bmc_temps, "pcie")
    fan_powers = aggregate_bmc_values(bmc_powers, "fan")
    fan_temps = aggregate_bmc_values(bmc_temps, "fan")
    memory_powers = aggregate_bmc_values(bmc_powers, "memory")
    psu_input_powers = aggregate_bmc_matching(bmc_powers, ("psu",), ("pout",))
    psu_output_powers = aggregate_bmc_matching(bmc_powers, ("psu", "pout"))
    total_powers = [
        reading.value
        for reading in bmc_powers
        if "total" in reading.label.lower() or "system" in reading.label.lower()
    ]

    latest_sum = sum(latest_tflops.values()) if latest_tflops else None
    return {
        "timestamp_utc": utc_now(),
        "run_id": run_id,
        "fan_duty_pct": fan_duty,
        "phase": phase,
        "elapsed_s": format_float(time.monotonic() - start_time),
        "stress_running": int(stress_running),
        "overtemp": int(overtemp),
        "gpu_count": len(gpu_rows),
        "gpu_temp_c_max": format_float(max(gpu_temps) if gpu_temps else None),
        "gpu_temp_c_avg": format_float(mean(gpu_temps)),
        "gpu_power_w_sum": format_float(sum(gpu_powers) if gpu_powers else None),
        "gpu_power_w_avg": format_float(mean(gpu_powers)),
        "gpu_memory_temp_c_max": format_float(max(gpu_memory_temps) if gpu_memory_temps else None),
        "gpu_memory_temp_c_avg": format_float(mean(gpu_memory_temps)),
        "gpu_memory_used_mib_sum": format_float(sum(gpu_memory_used) if gpu_memory_used else None),
        "gpu_memory_util_pct_avg": format_float(mean(gpu_memory_utils)),
        "gpu_sm_clock_mhz_avg": format_float(mean(gpu_sm_clocks)),
        "gpu_mem_clock_mhz_avg": format_float(mean(gpu_mem_clocks)),
        "gpu_graphics_clock_mhz_avg": format_float(mean(gpu_graphics_clocks)),
        "gpu_video_clock_mhz_avg": format_float(mean(gpu_video_clocks)),
        "gpu_util_pct_avg": format_float(mean(gpu_utils)),
        "gpu_throttle_active_count": count_active_gpu_reason(gpu_rows, "active"),
        "gpu_throttle_sw_power_cap_count": count_active_gpu_reason(gpu_rows, "sw_power_cap"),
        "gpu_throttle_hw_slowdown_count": count_active_gpu_reason(gpu_rows, "hw_slowdown"),
        "gpu_throttle_hw_thermal_slowdown_count": count_active_gpu_reason(gpu_rows, "hw_thermal_slowdown"),
        "gpu_throttle_hw_power_brake_slowdown_count": count_active_gpu_reason(gpu_rows, "hw_power_brake_slowdown"),
        "gpu_pcie_link_json": json_compact(gpu_pcie_links),
        "gpu_throttle_reasons_json": json_compact(gpu_throttle_reasons),
        "gpu_latest_tflops_sum": format_float(latest_sum),
        "gpu_latest_tflops_json": json_compact(latest_tflops),
        "cpu_temp_c_max": format_float(max(cpu_temp_values) if cpu_temp_values else None),
        "cpu_temp_c_avg": format_float(mean(cpu_temp_values)),
        "cpu_power_w_sum": format_float(sum(cpu_power_values) if cpu_power_values else None),
        "bmc_cpu_temp_c_max": format_float(max(bmc_cpu_temps) if bmc_cpu_temps else None),
        "bmc_cpu_power_w_sum": format_float(sum(bmc_cpu_powers) if bmc_cpu_powers else None),
        "bmc_gpu_temp_c_max": format_float(max(bmc_gpu_temps) if bmc_gpu_temps else None),
        "bmc_gpu_mem_temp_c_max": format_float(max(bmc_gpu_mem_temps) if bmc_gpu_mem_temps else None),
        "bmc_inlet_temp_c": format_float(max(bmc_inlet_temps) if bmc_inlet_temps else None),
        "bmc_outlet_temp_c": format_float(max(bmc_outlet_temps) if bmc_outlet_temps else None),
        "bmc_pcie_temp_c_max": format_float(max(bmc_pcie_temps) if bmc_pcie_temps else None),
        "bmc_memory_power_w_sum": format_float(sum(memory_powers) if memory_powers else None),
        "bmc_psu_input_power_w_sum": format_float(sum(psu_input_powers) if psu_input_powers else None),
        "bmc_psu_output_power_w_sum": format_float(sum(psu_output_powers) if psu_output_powers else None),
        "fan_rpm_avg": format_float(mean(fan_rpms)),
        "fan_rpm_min": format_float(min(fan_rpms) if fan_rpms else None),
        "fan_rpm_max": format_float(max(fan_rpms) if fan_rpms else None),
        "fan_power_w_sum": format_float(sum(fan_powers) if fan_powers else None),
        "fan_temp_c_max": format_float(max(fan_temps) if fan_temps else None),
        "bmc_total_power_w": format_float(max(total_powers) if total_powers else None),
        "bmc_samples_ok": int(bmc_ok),
        "gpu_json": json_compact(gpu_rows),
        "cpu_temps_json": json_compact([reading.__dict__ for reading in cpu_temps]),
        "bmc_temps_json": json_compact([reading.__dict__ for reading in bmc_temps]),
        "bmc_powers_json": json_compact([reading.__dict__ for reading in bmc_powers]),
        "fans_json": json_compact(fans),
    }


def sample_float(rows: list[dict[str, object]], field: str) -> list[float]:
    values = []
    for row in rows:
        value = parse_number(row.get(field))
        if value is not None:
            values.append(value)
    return values


def count_positive_samples(rows: list[dict[str, object]], field: str) -> int:
    return sum(1 for value in sample_float(rows, field) if value > 0)


def summarize_run(
    run_id: str,
    fan_duty: int,
    started_utc: str,
    ended_utc: str,
    duration_s: float,
    command: list[str],
    return_code: int | None,
    overtemp: bool,
    samples: list[dict[str, object]],
    final_tflops: dict[str, dict[str, float | int]],
    log_path: Path,
    samples_path: Path,
) -> dict[str, object]:
    final_sum = sum(float(item["tflops"]) for item in final_tflops.values()) if final_tflops else None
    gpu_temp_max_values = sample_float(samples, "gpu_temp_c_max")
    gpu_temp_avg_values = sample_float(samples, "gpu_temp_c_avg")
    gpu_power_sum_values = sample_float(samples, "gpu_power_w_sum")
    gpu_memory_temp_max_values = sample_float(samples, "gpu_memory_temp_c_max")
    latest_tflops_values = sample_float(samples, "gpu_latest_tflops_sum")
    fan_rpm_avg_values = sample_float(samples, "fan_rpm_avg")
    fan_rpm_min_values = sample_float(samples, "fan_rpm_min")
    fan_rpm_max_values = sample_float(samples, "fan_rpm_max")

    return {
        "run_id": run_id,
        "fan_duty_pct": fan_duty,
        "started_utc": started_utc,
        "ended_utc": ended_utc,
        "duration_s": format_float(duration_s),
        "command": " ".join(shlex.quote(part) for part in command),
        "return_code": "" if return_code is None else return_code,
        "overtemp": int(overtemp),
        "max_gpu_temp_c": format_float(max(gpu_temp_max_values) if gpu_temp_max_values else None),
        "avg_gpu_temp_c": format_float(mean(gpu_temp_avg_values)),
        "avg_gpu_power_w_sum": format_float(mean(gpu_power_sum_values)),
        "max_gpu_power_w_sum": format_float(max(gpu_power_sum_values) if gpu_power_sum_values else None),
        "max_gpu_memory_temp_c": format_float(max(gpu_memory_temp_max_values) if gpu_memory_temp_max_values else None),
        "avg_gpu_memory_temp_c_max": format_float(mean(gpu_memory_temp_max_values)),
        "avg_gpu_memory_used_mib_sum": format_float(mean(sample_float(samples, "gpu_memory_used_mib_sum"))),
        "avg_gpu_memory_util_pct": format_float(mean(sample_float(samples, "gpu_memory_util_pct_avg"))),
        "avg_gpu_sm_clock_mhz": format_float(mean(sample_float(samples, "gpu_sm_clock_mhz_avg"))),
        "avg_gpu_video_clock_mhz": format_float(mean(sample_float(samples, "gpu_video_clock_mhz_avg"))),
        "avg_gpu_util_pct": format_float(mean(sample_float(samples, "gpu_util_pct_avg"))),
        "gpu_throttle_active_samples": count_positive_samples(samples, "gpu_throttle_active_count"),
        "gpu_throttle_sw_power_cap_samples": count_positive_samples(samples, "gpu_throttle_sw_power_cap_count"),
        "gpu_throttle_hw_slowdown_samples": count_positive_samples(samples, "gpu_throttle_hw_slowdown_count"),
        "gpu_throttle_hw_thermal_slowdown_samples": count_positive_samples(samples, "gpu_throttle_hw_thermal_slowdown_count"),
        "gpu_throttle_hw_power_brake_slowdown_samples": count_positive_samples(samples, "gpu_throttle_hw_power_brake_slowdown_count"),
        "final_tflops_sum": format_float(final_sum),
        "final_tflops_json": json_compact(final_tflops),
        "avg_latest_tflops_sum": format_float(mean(latest_tflops_values)),
        "latest_tflops_sum_max": format_float(max(latest_tflops_values) if latest_tflops_values else None),
        "avg_cpu_temp_c_max": format_float(mean(sample_float(samples, "cpu_temp_c_max"))),
        "avg_cpu_power_w_sum": format_float(mean(sample_float(samples, "cpu_power_w_sum"))),
        "avg_bmc_cpu_temp_c_max": format_float(mean(sample_float(samples, "bmc_cpu_temp_c_max"))),
        "avg_bmc_cpu_power_w_sum": format_float(mean(sample_float(samples, "bmc_cpu_power_w_sum"))),
        "max_bmc_gpu_temp_c": format_float(max(sample_float(samples, "bmc_gpu_temp_c_max")) if sample_float(samples, "bmc_gpu_temp_c_max") else None),
        "avg_bmc_gpu_temp_c_max": format_float(mean(sample_float(samples, "bmc_gpu_temp_c_max"))),
        "max_bmc_gpu_mem_temp_c": format_float(max(sample_float(samples, "bmc_gpu_mem_temp_c_max")) if sample_float(samples, "bmc_gpu_mem_temp_c_max") else None),
        "avg_bmc_gpu_mem_temp_c_max": format_float(mean(sample_float(samples, "bmc_gpu_mem_temp_c_max"))),
        "avg_bmc_inlet_temp_c": format_float(mean(sample_float(samples, "bmc_inlet_temp_c"))),
        "avg_bmc_outlet_temp_c": format_float(mean(sample_float(samples, "bmc_outlet_temp_c"))),
        "avg_bmc_pcie_temp_c_max": format_float(mean(sample_float(samples, "bmc_pcie_temp_c_max"))),
        "avg_bmc_memory_power_w_sum": format_float(mean(sample_float(samples, "bmc_memory_power_w_sum"))),
        "avg_bmc_psu_input_power_w_sum": format_float(mean(sample_float(samples, "bmc_psu_input_power_w_sum"))),
        "avg_bmc_psu_output_power_w_sum": format_float(mean(sample_float(samples, "bmc_psu_output_power_w_sum"))),
        "avg_fan_rpm": format_float(mean(fan_rpm_avg_values)),
        "min_fan_rpm": format_float(min(fan_rpm_min_values) if fan_rpm_min_values else None),
        "max_fan_rpm": format_float(max(fan_rpm_max_values) if fan_rpm_max_values else None),
        "avg_fan_power_w_sum": format_float(mean(sample_float(samples, "fan_power_w_sum"))),
        "avg_fan_temp_c_max": format_float(mean(sample_float(samples, "fan_temp_c_max"))),
        "avg_bmc_total_power_w": format_float(mean(sample_float(samples, "bmc_total_power_w"))),
        "sample_count": len(samples),
        "output_log": str(log_path),
        "samples_file": str(samples_path),
    }


def sample_phase(
    args: argparse.Namespace,
    run_id: str,
    fan_duty: int,
    phase: str,
    duration_s: float,
    start_time: float,
    selected_gpus: list[int] | None,
    bmc: InspurBmcSession | None,
    rapl: RaplPowerReader,
    output: StressOutput,
    proc: subprocess.Popen[str],
    samples_path: Path,
    kept_samples: list[dict[str, object]],
) -> bool:
    end_time = time.monotonic() + duration_s
    overtemp = False
    while proc.poll() is None and time.monotonic() < end_time:
        sample = collect_sample(
            run_id,
            fan_duty,
            phase,
            start_time,
            selected_gpus,
            bmc,
            rapl,
            output.latest_snapshot(),
            stress_running=True,
            overtemp=overtemp,
        )
        append_csv(samples_path, sample, SAMPLE_FIELDS)
        if phase == "measure":
            kept_samples.append(sample)

        gpu_temp = parse_number(sample.get("gpu_temp_c_max"))
        if gpu_temp is not None and gpu_temp >= args.max_gpu_temp:
            overtemp = True
            print(
                f"Over-temperature: GPU max {gpu_temp:.1f}C >= {args.max_gpu_temp:.1f}C; stopping stress",
                flush=True,
            )
            if bmc is not None:
                try:
                    bmc.set_manual(100)
                except Exception as exc:
                    print(f"Warning: failed to force fans to 100%: {exc}", file=sys.stderr)
            terminate_process(proc)
            break

        gpu_mem_temps = [
            value
            for value in (
                parse_number(sample.get("gpu_memory_temp_c_max")),
                parse_number(sample.get("bmc_gpu_mem_temp_c_max")),
            )
            if value is not None
        ]
        gpu_mem_temp = max(gpu_mem_temps) if gpu_mem_temps else None
        if gpu_mem_temp is not None and gpu_mem_temp >= args.max_gpu_mem_temp:
            overtemp = True
            print(
                f"Over-temperature: GPU memory max {gpu_mem_temp:.1f}C >= {args.max_gpu_mem_temp:.1f}C; stopping stress",
                flush=True,
            )
            if bmc is not None:
                try:
                    bmc.set_manual(100)
                except Exception as exc:
                    print(f"Warning: failed to force fans to 100%: {exc}", file=sys.stderr)
            terminate_process(proc)
            break

        remaining = end_time - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(args.sample_interval, remaining))
    return overtemp


def run_continuous_sweep(
    args: argparse.Namespace,
    duties: list[int],
    selected_gpus: list[int] | None,
    bmc: InspurBmcSession | None,
    summary_path: Path,
    samples_path: Path,
) -> bool:
    log_path = args.out_dir / "stress_continuous.log"
    command, extra_env = build_stress_command(args, selected_gpus)
    command = wrap_nsys_command(command, args, "continuous")
    print("\n=== continuous GPU load ===", flush=True)
    print("$ " + " ".join(shlex.quote(part) for part in command), flush=True)

    if bmc is not None:
        bmc.set_manual(duties[0])

    rapl = RaplPowerReader()
    rapl.sample()
    stress_start_time = time.monotonic()
    output = StressOutput(log_path)
    env = os.environ.copy()
    env.update(extra_env)
    proc, reader_thread = start_logged_process(command, env, output)

    any_overtemp = False
    try:
        for duty in duties:
            run_id = f"fan{duty:03d}"
            print(f"\n=== {run_id}: fan duty {duty}% ===", flush=True)
            if bmc is not None:
                bmc.set_manual(duty)

            if args.settle_seconds > 0:
                print(f"Settling under load for {args.settle_seconds}s", flush=True)
                any_overtemp = sample_phase(
                    args,
                    run_id,
                    duty,
                    "settle",
                    args.settle_seconds,
                    stress_start_time,
                    selected_gpus,
                    bmc,
                    rapl,
                    output,
                    proc,
                    samples_path,
                    [],
                )
                if any_overtemp or proc.poll() is not None:
                    break

            point_started_utc = utc_now()
            point_start = time.monotonic()
            point_samples: list[dict[str, object]] = []
            output.reset_latest()
            any_overtemp = sample_phase(
                args,
                run_id,
                duty,
                "measure",
                args.point_seconds,
                stress_start_time,
                selected_gpus,
                bmc,
                rapl,
                output,
                proc,
                samples_path,
                point_samples,
            )
            point_ended_utc = utc_now()
            duration_s = time.monotonic() - point_start
            summary = summarize_run(
                run_id,
                duty,
                point_started_utc,
                point_ended_utc,
                duration_s,
                command,
                proc.poll(),
                any_overtemp,
                point_samples,
                {},
                log_path,
                samples_path,
            )
            append_csv(summary_path, summary, SUMMARY_FIELDS)
            if any_overtemp or proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            terminate_process(proc)
        reader_thread.join(timeout=5.0)

    return any_overtemp


def run_one_fan_point(
    args: argparse.Namespace,
    fan_duty: int,
    selected_gpus: list[int] | None,
    bmc: InspurBmcSession | None,
    summary_path: Path,
    samples_path: Path,
) -> bool:
    run_id = f"fan{fan_duty:03d}"
    log_path = args.out_dir / f"stress_{run_id}.log"
    command, extra_env = build_stress_command(args, selected_gpus)
    command = wrap_nsys_command(command, args, run_id)
    print(f"\n=== {run_id}: fan duty {fan_duty}% ===", flush=True)
    print("$ " + " ".join(shlex.quote(part) for part in command), flush=True)

    if bmc is not None and not args.dry_run:
        bmc.set_manual(fan_duty)
    if args.settle_seconds > 0 and not args.dry_run:
        print(f"Settling for {args.settle_seconds}s", flush=True)
        time.sleep(args.settle_seconds)

    if args.dry_run:
        return False

    rapl = RaplPowerReader()
    rapl.sample()
    started_utc = utc_now()
    start_time = time.monotonic()
    output = StressOutput(log_path)
    env = os.environ.copy()
    env.update(extra_env)
    proc, reader_thread = start_logged_process(command, env, output)

    samples: list[dict[str, object]] = []
    overtemp = False
    try:
        while proc.poll() is None:
            sample = collect_sample(
                run_id,
                fan_duty,
                "measure",
                start_time,
                selected_gpus,
                bmc,
                rapl,
                output.latest_snapshot(),
                stress_running=True,
                overtemp=overtemp,
            )
            samples.append(sample)
            append_csv(samples_path, sample, SAMPLE_FIELDS)
            gpu_temp = parse_number(sample.get("gpu_temp_c_max"))
            if gpu_temp is not None and gpu_temp >= args.max_gpu_temp:
                overtemp = True
                print(
                    f"Over-temperature: GPU max {gpu_temp:.1f}C >= {args.max_gpu_temp:.1f}C; stopping stress",
                    flush=True,
                )
                if bmc is not None:
                    try:
                        bmc.set_manual(100)
                    except Exception as exc:
                        print(f"Warning: failed to force fans to 100%: {exc}", file=sys.stderr)
                terminate_process(proc)
                break

            gpu_mem_temps = [
                value
                for value in (
                    parse_number(sample.get("gpu_memory_temp_c_max")),
                    parse_number(sample.get("bmc_gpu_mem_temp_c_max")),
                )
                if value is not None
            ]
            gpu_mem_temp = max(gpu_mem_temps) if gpu_mem_temps else None
            if gpu_mem_temp is not None and gpu_mem_temp >= args.max_gpu_mem_temp:
                overtemp = True
                print(
                    f"Over-temperature: GPU memory max {gpu_mem_temp:.1f}C >= {args.max_gpu_mem_temp:.1f}C; stopping stress",
                    flush=True,
                )
                if bmc is not None:
                    try:
                        bmc.set_manual(100)
                    except Exception as exc:
                        print(f"Warning: failed to force fans to 100%: {exc}", file=sys.stderr)
                terminate_process(proc)
                break
            time.sleep(args.sample_interval)
    finally:
        if proc.poll() is None:
            terminate_process(proc)
        reader_thread.join(timeout=5.0)

    try:
        final_sample = collect_sample(
            run_id,
            fan_duty,
            "measure",
            start_time,
            selected_gpus,
            bmc,
            rapl,
            output.latest_snapshot(),
            stress_running=False,
            overtemp=overtemp,
        )
        samples.append(final_sample)
        append_csv(samples_path, final_sample, SAMPLE_FIELDS)
    except Exception as exc:
        print(f"Warning: final sample failed: {exc}", file=sys.stderr)

    ended_utc = utc_now()
    duration_s = time.monotonic() - start_time
    final_tflops = parse_final_tflops(output.text())
    summary = summarize_run(
        run_id,
        fan_duty,
        started_utc,
        ended_utc,
        duration_s,
        command,
        proc.returncode,
        overtemp,
        samples,
        final_tflops,
        log_path,
        samples_path,
    )
    append_csv(summary_path, summary, SUMMARY_FIELDS)
    return overtemp


def write_metadata(args: argparse.Namespace, selected_gpus: list[int] | None) -> None:
    safe_args = vars(args).copy()
    safe_args["bmc_password"] = "***" if safe_args.get("bmc_password") else ""
    safe_args["selected_gpus"] = selected_gpus if selected_gpus is not None else "all"
    safe_args["created_utc"] = utc_now()
    with (args.out_dir / "run_meta.json").open("w", encoding="utf-8") as handle:
        json.dump(safe_args, handle, ensure_ascii=False, indent=2, default=str)


def apply_final_fan_mode(bmc: InspurBmcSession | None, mode: str, dry_run: bool) -> None:
    if bmc is None or dry_run or mode == "keep":
        return
    if mode == "auto":
        bmc.set_auto()
        return
    if mode == "full":
        bmc.set_manual(100)
        return
    raise ValueError(f"unsupported final fan mode: {mode}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Set BMC fan duty in 10% steps, stress GPUs, and collect GPU/CPU/fan telemetry."
    )
    parser.add_argument(
        "--bmc-url",
        default=os.environ.get(BMC_URL_ENV, ""),
        help="Inspur BMC base URL; optional when ipmitool can discover the local BMC IP",
    )
    parser.add_argument("--bmc-username", default=os.environ.get(BMC_USERNAME_ENV, ""), help="BMC username")
    parser.add_argument("--bmc-password", default=os.environ.get(BMC_PASSWORD_ENV, ""), help="BMC password")
    parser.add_argument(
        "--bmc-verify-tls",
        action="store_true",
        default=env_flag(BMC_VERIFY_TLS_ENV, default=False),
        help="verify BMC HTTPS certificate",
    )
    parser.add_argument(
        "--fan-duties",
        default="100,90,80,70,60,50,40,30,20,10",
        help="comma-separated fan duties to test; default is descending 100..10",
    )
    parser.add_argument(
        "--load-mode",
        choices=("continuous", "per-duty"),
        default="continuous",
        help="continuous keeps one GPU load running while sweeping fans; per-duty restarts stress for each duty",
    )
    parser.add_argument(
        "--point-seconds",
        type=float,
        default=60.0,
        help="measurement seconds per fan duty in continuous mode",
    )
    parser.add_argument("--settle-seconds", type=float, default=30.0, help="wait after changing fan duty")
    parser.add_argument("--sample-interval", type=float, default=1.0, help="telemetry sample interval in seconds")
    parser.add_argument("--max-gpu-temp", type=float, default=80.0, help="abort a point when any GPU reaches this C")
    parser.add_argument(
        "--max-gpu-mem-temp",
        type=float,
        default=90.0,
        help="abort a point when NVIDIA/BMC GPU memory temperature reaches this C",
    )
    parser.add_argument("--final-fan", choices=("auto", "full", "keep"), default="auto", help="fan mode after a normal run")
    parser.add_argument(
        "--overtemp-final-fan",
        choices=("auto", "full", "keep"),
        default="full",
        help="fan mode after over-temperature or interruption",
    )

    parser.add_argument("--gpus", default="all", help="all or comma-separated GPU indices")
    parser.add_argument("--stress-kind", choices=("gpu_stress", "gpu_burn"), default="gpu_stress")
    parser.add_argument("--stress-binary", default="", help="override stress binary path")
    parser.add_argument("--stress-command", default="", help="custom command string; overrides stress-kind options")
    parser.add_argument("--stress-seconds", type=int, default=600, help="stress command duration; per-duty mode uses this per fan duty")
    parser.add_argument("--precision", choices=("fp32", "tf32", "fp16"), default="tf32")
    parser.add_argument("--n", type=int, default=32768, help="gpu_stress GEMM size")
    parser.add_argument("--batch", type=int, default=8, help="gpu_stress GEMM batch")
    parser.add_argument("--report-interval", type=int, default=10, help="gpu_stress progress report interval")

    parser.add_argument("--nsys-profile", action="store_true", help="wrap each stress run in nsys profile")
    parser.add_argument("--nsys-sudo", action="store_true", help="run nsys through sudo")
    parser.add_argument("--out-dir", type=Path, default=None, help="output directory")
    parser.add_argument("--dry-run", action="store_true", help="print run plan without touching BMC or starting stress")
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> list[int]:
    if args.sample_interval <= 0:
        parser.error("--sample-interval must be positive")
    if args.point_seconds <= 0:
        parser.error("--point-seconds must be positive")
    if args.settle_seconds < 0:
        parser.error("--settle-seconds cannot be negative")
    if args.max_gpu_temp <= 0:
        parser.error("--max-gpu-temp must be positive")
    if args.max_gpu_mem_temp <= 0:
        parser.error("--max-gpu-mem-temp must be positive")
    if args.stress_seconds <= 0 or args.n <= 0 or args.batch <= 0:
        parser.error("--stress-seconds, --n, and --batch must be positive")
    duties = parse_duties(args.fan_duties)
    if args.out_dir is None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        args.out_dir = Path("results") / f"fan_gpu_sweep_{stamp}"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if args.load_mode == "continuous" and not args.stress_command:
        required_seconds = int(math.ceil(len(duties) * (args.point_seconds + args.settle_seconds) + 5))
        if args.stress_seconds < required_seconds:
            print(
                f"Extending --stress-seconds from {args.stress_seconds} to {required_seconds} "
                "to cover the continuous fan sweep",
                flush=True,
            )
            args.stress_seconds = required_seconds
    return duties


def main() -> int:
    global GPU_QUERY_FIELDS

    parser = build_parser()
    args = parser.parse_args()
    duties = validate_args(parser, args)

    if not args.dry_run and (not args.bmc_username or not args.bmc_password):
        parser.error(
            f"set --bmc-username/--bmc-password or {BMC_USERNAME_ENV}/{BMC_PASSWORD_ENV}; "
            f"--bmc-url/{BMC_URL_ENV} is optional when ipmitool can discover the local BMC IP"
        )

    static_rows: list[dict[str, str]] = []
    selected_gpus: list[int] | None = None
    if not args.dry_run:
        static_rows = query_nvidia_smi(GPU_INFO_FIELDS)
        if not static_rows:
            raise RuntimeError("nvidia-smi did not report any GPUs")
        GPU_QUERY_FIELDS = build_gpu_query_fields()
        args.gpu_query_fields = GPU_QUERY_FIELDS
        selected_gpus = parse_gpu_selection(args.gpus, len(static_rows))
        write_csv(args.out_dir / "gpu_info.csv", filter_gpu_rows(static_rows, selected_gpus), GPU_INFO_FIELDS)
    else:
        args.gpu_query_fields = GPU_QUERY_FIELDS
        selected_gpus = None if args.gpus.strip().lower() == "all" else [int(item) for item in args.gpus.split(",") if item.strip()]

    bmc = None
    if not args.dry_run and args.bmc_username and args.bmc_password:
        try:
            bmc = create_inspur_bmc_session(args.bmc_url, args.bmc_username, args.bmc_password, args.bmc_verify_tls)
        except RuntimeError as exc:
            parser.error(str(exc))
        args.bmc_url = bmc.base_url

    write_metadata(args, selected_gpus)
    summary_path = args.out_dir / "summary.csv"
    samples_path = args.out_dir / "samples.csv"
    print(f"Output directory: {args.out_dir}")
    print(f"Fan duties: {duties}")
    print(f"GPUs: {args.gpus}")
    print(f"Load mode: {args.load_mode}")

    any_overtemp = False
    interrupted = False
    try:
        if args.dry_run:
            if args.load_mode == "continuous":
                cmd, _env = build_stress_command(args, selected_gpus)
                cmd = wrap_nsys_command(cmd, args, "continuous")
                print("continuous stress -> " + " ".join(shlex.quote(part) for part in cmd))
                for duty in duties:
                    print(
                        f"fan {duty}% -> settle {args.settle_seconds:g}s, "
                        f"measure {args.point_seconds:g}s"
                    )
            else:
                for duty in duties:
                    cmd, _env = build_stress_command(args, selected_gpus)
                    cmd = wrap_nsys_command(cmd, args, f"fan{duty:03d}")
                    print(f"fan {duty}% -> " + " ".join(shlex.quote(part) for part in cmd))
            return 0

        if args.load_mode == "continuous":
            any_overtemp = run_continuous_sweep(args, duties, selected_gpus, bmc, summary_path, samples_path)
            if any_overtemp:
                print("Stopping sweep because the temperature limit was reached", flush=True)
        else:
            for duty in duties:
                overtemp = run_one_fan_point(args, duty, selected_gpus, bmc, summary_path, samples_path)
                any_overtemp = any_overtemp or overtemp
                if overtemp:
                    print("Stopping sweep because the temperature limit was reached", flush=True)
                    break
    except KeyboardInterrupt:
        interrupted = True
        any_overtemp = True
        print("Interrupted; stopping stress and applying safe fan mode", file=sys.stderr)
    finally:
        final_mode = args.overtemp_final_fan if any_overtemp or interrupted else args.final_fan
        try:
            apply_final_fan_mode(bmc, final_mode, args.dry_run)
        except Exception as exc:
            print(f"Warning: failed to apply final fan mode {final_mode}: {exc}", file=sys.stderr)

    print(f"\nSummary CSV: {summary_path}")
    print(f"Samples CSV: {samples_path}")
    return 1 if any_overtemp or interrupted else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
