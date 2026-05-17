#!/usr/bin/env python3
"""Run fan_gpu_sweep.py concurrently on multiple SSH hosts."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import re
import shlex
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path


DEFAULT_FORWARD_ENVS = (
    "S_TUI_BMC_USERNAME",
    "S_TUI_BMC_PASSWORD",
    "S_TUI_BMC_VERIFY_TLS",
)

SUMMARY_FIELDS = [
    "host",
    "run_id",
    "fan_duty_pct",
    "duration_s",
    "return_code",
    "overtemp",
    "max_gpu_temp_c",
    "max_gpu_memory_temp_c",
    "avg_gpu_power_w_sum",
    "avg_gpu_util_pct",
    "avg_latest_tflops_sum",
    "latest_tflops_sum_max",
    "avg_fan_rpm",
    "sample_count",
    "summary_file",
]


@dataclass(frozen=True)
class HostResult:
    host: str
    label: str
    returncode: int
    out_dir: Path


def parse_hosts(value: str) -> list[str]:
    hosts = [item.strip() for item in value.split(",") if item.strip()]
    if not hosts:
        raise argparse.ArgumentTypeError("--hosts cannot be empty")
    return hosts


def safe_label(value: str) -> str:
    label = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return label.strip("._-") or "host"


def strip_separator(args: list[str]) -> list[str]:
    if args and args[0] == "--":
        return args[1:]
    return args


def shell_export(name: str, value: str) -> str:
    return f"export {name}={shlex.quote(value)}"


def build_remote_script(
    project_dir: Path,
    python: str,
    sweep_script: str,
    out_dir: Path,
    fan_args: list[str],
    env_values: dict[str, str],
) -> str:
    command = [python, sweep_script, "--out-dir", str(out_dir), *fan_args]
    lines = [
        "set -euo pipefail",
        f"cd {shlex.quote(str(project_dir))}",
        # Let fan_gpu_sweep.py use per-host BMC auto-discovery unless explicitly forwarded.
        "unset S_TUI_BMC_URL",
    ]
    lines.extend(shell_export(name, value) for name, value in sorted(env_values.items()))
    lines.append("exec " + " ".join(shlex.quote(part) for part in command))
    return "\n".join(lines) + "\n"


def stream_process_output(label: str, proc: subprocess.Popen[str], lock: threading.Lock) -> None:
    assert proc.stdout is not None
    for line in proc.stdout:
        with lock:
            print(f"[{label}] {line}", end="", flush=True)


def run_host(
    host: str,
    out_dir: Path,
    args: argparse.Namespace,
    fan_args: list[str],
    env_values: dict[str, str],
    print_lock: threading.Lock,
) -> HostResult:
    label = safe_label(host)
    remote_script = build_remote_script(
        args.project_dir,
        args.python,
        args.sweep_script,
        out_dir,
        fan_args,
        env_values,
    )

    if args.preview:
        with print_lock:
            print(f"\n[{label}] ssh command preview")
            print(" ".join(shlex.quote(part) for part in ["ssh", *args.ssh_option, host, "bash", "-s"]))
            print(remote_script.rstrip())
        return HostResult(host=host, label=label, returncode=0, out_dir=out_dir)

    ssh_command = ["ssh", *args.ssh_option, host, "bash", "-s"]
    with print_lock:
        print(f"[{label}] starting: {' '.join(shlex.quote(part) for part in ssh_command)}", flush=True)

    proc = subprocess.Popen(
        ssh_command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None
    proc.stdin.write(remote_script)
    proc.stdin.close()
    stream_process_output(label, proc, print_lock)
    returncode = proc.wait()

    with print_lock:
        print(f"[{label}] finished with return code {returncode}", flush=True)
    return HostResult(host=host, label=label, returncode=returncode, out_dir=out_dir)


def collect_summary(project_dir: Path, results: list[HostResult], out_root: Path) -> Path | None:
    rows: list[dict[str, str]] = []
    for result in results:
        summary_path = project_dir / result.out_dir / "summary.csv"
        if not summary_path.exists():
            rows.append(
                {
                    "host": result.host,
                    "return_code": str(result.returncode),
                    "summary_file": str(summary_path),
                }
            )
            continue

        with summary_path.open(newline="", encoding="utf-8") as handle:
            summary_rows = list(csv.DictReader(handle))
        if not summary_rows:
            rows.append(
                {
                    "host": result.host,
                    "return_code": str(result.returncode),
                    "summary_file": str(summary_path),
                }
            )
            continue

        row = {field: summary_rows[-1].get(field, "") for field in SUMMARY_FIELDS}
        row["host"] = result.host
        row["return_code"] = str(result.returncode)
        row["summary_file"] = str(summary_path)
        rows.append(row)

    if not rows:
        return None

    summary_out = project_dir / out_root / "multi_host_summary.csv"
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    with summary_out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows({field: row.get(field, "") for field in SUMMARY_FIELDS} for row in rows)
    return summary_out


def print_summary_table(project_dir: Path, summary_path: Path) -> None:
    with summary_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        return

    columns = [
        "host",
        "return_code",
        "overtemp",
        "max_gpu_temp_c",
        "max_gpu_memory_temp_c",
        "avg_latest_tflops_sum",
        "avg_fan_rpm",
        "sample_count",
    ]
    widths = {
        column: max(len(column), *(len(row.get(column, "")) for row in rows))
        for column in columns
    }
    print("\nSummary")
    print("  ".join(column.ljust(widths[column]) for column in columns))
    print("  ".join("-" * widths[column] for column in columns))
    for row in rows:
        print("  ".join(row.get(column, "").ljust(widths[column]) for column in columns))
    try:
        display_path = summary_path.relative_to(project_dir)
    except ValueError:
        display_path = summary_path
    print(f"\nMulti-host summary CSV: {display_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run fan_gpu_sweep.py concurrently on SSH hosts from a shared project directory.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--hosts", type=parse_hosts, required=True, help="comma-separated SSH hosts")
    parser.add_argument(
        "--out-root",
        type=Path,
        default=None,
        help="shared output root; each host writes to <out-root>/<host>",
    )
    parser.add_argument("--project-dir", type=Path, default=Path(__file__).resolve().parent, help="shared project path")
    parser.add_argument("--sweep-script", default="./fan_gpu_sweep.py", help="fan_gpu_sweep.py path under project-dir")
    parser.add_argument("--python", default="python3", help="remote Python executable")
    parser.add_argument(
        "--ssh-option",
        action="append",
        default=[],
        help="extra ssh option, repeatable; example: --ssh-option=-oBatchMode=yes",
    )
    parser.add_argument(
        "--forward-env",
        action="append",
        default=list(DEFAULT_FORWARD_ENVS),
        help="local environment variable name to forward through SSH stdin; repeatable",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="explicit remote environment variable; repeatable",
    )
    parser.add_argument("--preview", action="store_true", help="print remote commands without running them")
    parser.add_argument(
        "fan_args",
        nargs=argparse.REMAINDER,
        help="arguments passed to fan_gpu_sweep.py after --",
    )
    return parser


def env_from_args(args: argparse.Namespace) -> dict[str, str]:
    env_values = {
        name: os.environ[name]
        for name in args.forward_env
        if name in os.environ and os.environ[name] != ""
    }
    for item in args.env:
        if "=" not in item:
            raise ValueError(f"--env expects NAME=VALUE, got {item!r}")
        name, value = item.split("=", 1)
        if not name:
            raise ValueError("--env variable name cannot be empty")
        env_values[name] = value
    return env_values


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    args.project_dir = args.project_dir.resolve()
    fan_args = strip_separator(args.fan_args)

    if "--out-dir" in fan_args:
        parser.error("pass --out-root to this wrapper instead of forwarding --out-dir")

    if args.out_root is None:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        args.out_root = Path("results") / f"multi_host_{stamp}"

    env_values = env_from_args(args)
    results: list[HostResult] = []
    result_lock = threading.Lock()
    print_lock = threading.Lock()

    def worker(host: str) -> None:
        label = safe_label(host)
        out_dir = args.out_root / label
        try:
            result = run_host(host, out_dir, args, fan_args, env_values, print_lock)
        except Exception as exc:
            with print_lock:
                print(f"[{label}] failed before completion: {exc}", file=sys.stderr, flush=True)
            result = HostResult(host=host, label=label, returncode=1, out_dir=out_dir)
        with result_lock:
            results.append(result)

    threads = [threading.Thread(target=worker, args=(host,), daemon=False) for host in args.hosts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    results.sort(key=lambda item: args.hosts.index(item.host))

    if not args.preview:
        summary_path = collect_summary(args.project_dir, results, args.out_root)
        if summary_path is not None:
            print_summary_table(args.project_dir, summary_path)

    return 1 if any(result.returncode != 0 for result in results) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        raise SystemExit(130)
