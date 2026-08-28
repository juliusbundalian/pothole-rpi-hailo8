#!/usr/bin/env python3
"""Verify the exact Raspberry Pi 5, Trixie, and Hailo-8 hardware target."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import platform
import re
import subprocess
import sys
from typing import Callable, Sequence


CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    message: str


def inspect_platform(system: str, machine: str) -> CheckResult:
    system_ok = system.strip().lower() == "linux"
    machine_ok = machine.strip().lower() in {"aarch64", "arm64"}
    if system_ok and machine_ok:
        return CheckResult("platform", True, f"Linux ARM64 ({machine})")
    return CheckResult(
        "platform",
        False,
        f"requires Linux ARM64; detected {system or 'unknown'} {machine or 'unknown'}. "
        "Install 64-bit Raspberry Pi OS Trixie",
    )


def inspect_pi_model(text: str) -> CheckResult:
    model = text.replace("\0", "").strip()
    if re.search(r"\bRaspberry Pi 5\b", model, flags=re.IGNORECASE):
        return CheckResult("raspberry-pi", True, model)
    return CheckResult(
        "raspberry-pi",
        False,
        f"requires Raspberry Pi 5; detected {model or 'unknown model'}. "
        "Move this bundle to a Raspberry Pi 5",
    )


def _os_release_value(text: str, key: str) -> str | None:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name == key:
            return value.strip().strip("\"'")
    return None


def inspect_os_release(text: str) -> CheckResult:
    codename = _os_release_value(text, "VERSION_CODENAME") or _os_release_value(
        text, "DEBIAN_CODENAME"
    )
    if codename is not None and codename.lower() == "trixie":
        return CheckResult("operating-system", True, "Raspberry Pi OS/Debian Trixie")
    return CheckResult(
        "operating-system",
        False,
        f"requires Trixie; detected {codename or 'unknown codename'}. "
        "Install or upgrade to Raspberry Pi OS Trixie",
    )


_HAILO_ARCHITECTURE = re.compile(
    r"(?im)^\s*(?:board\s+name|device\s+architecture)\s*:\s*(.+?)\s*$"
)
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x1b\x07]*(?:\x07|\x1b\\))")


def inspect_hailo(text: str) -> CheckResult:
    # Some hailortcli builds emit colour/reset sequences even when stdout is a
    # pipe.  Strip those invisible bytes before comparing the identifiers.
    architectures = _HAILO_ARCHITECTURE.findall(_ANSI_ESCAPE.sub("", text))
    normalized = [re.sub(r"[^a-z0-9]+", "", value.casefold()) for value in architectures]
    if normalized and all(value == "hailo8" for value in normalized):
        return CheckResult("hailo", True, "exact Hailo-8 detected")
    detected = ", ".join(architectures) or "unknown accelerator"
    return CheckResult(
        "hailo",
        False,
        f"AI HAT+ 26 TOPS runtime requires Hailo-8 (not Hailo-8L); detected {detected}",
    )


_FIRMWARE_VERSION = re.compile(r"(?im)^\s*firmware\s+version\s*:\s*(.+?)\s*$")


def inspect_firmware(text: str) -> CheckResult:
    match = _FIRMWARE_VERSION.search(text)
    if match is not None and match.group(1).strip():
        return CheckResult("hailo-firmware", True, match.group(1).strip())
    return CheckResult(
        "hailo-firmware",
        False,
        "firmware version was not reported; reinstall hailo-all with ./setup.sh",
    )


def _run_text_command(
    name: str,
    command: list[str],
    runner: CommandRunner,
    timeout: float,
    recovery: str,
) -> tuple[str | None, CheckResult | None]:
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, CheckResult(
            name,
            False,
            f"{' '.join(command)} timed out after {timeout:g}s; {recovery}",
        )
    except OSError as exc:
        return None, CheckResult(
            name,
            False,
            f"could not run {' '.join(command)}: {exc}; {recovery}",
        )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip() or "no diagnostic output"
        return None, CheckResult(
            name,
            False,
            f"{' '.join(command)} failed with exit {completed.returncode}: "
            f"{detail}; {recovery}",
        )
    return completed.stdout.strip(), None


def check_hailo_command(
    *,
    runner: CommandRunner = subprocess.run,
    timeout: float = 10.0,
) -> CheckResult:
    command = ["hailortcli", "fw-control", "identify"]
    output, error = _run_text_command(
        "hailo",
        command,
        runner,
        timeout,
        "run ./setup.sh and reboot",
    )
    return error or inspect_hailo(output or "")


def _check_version_command(
    name: str,
    command: list[str],
    *,
    runner: CommandRunner,
    timeout: float,
) -> CheckResult:
    output, error = _run_text_command(
        name,
        command,
        runner,
        timeout,
        "reinstall hailo-all with ./setup.sh and reboot",
    )
    if error is not None:
        return error
    version = (output or "").splitlines()[0].strip()
    if not version:
        return CheckResult(
            name,
            False,
            "version output was empty; reinstall hailo-all with ./setup.sh",
        )
    return CheckResult(name, True, version)


def _read_text(path: Path, label: str) -> tuple[str | None, CheckResult | None]:
    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as exc:
        return None, CheckResult(label, False, f"could not read {path}: {exc}")


def run_hardware_checks(
    *,
    system: str | None = None,
    machine: str | None = None,
    model_path: Path = Path("/proc/device-tree/model"),
    os_release_path: Path = Path("/etc/os-release"),
    runner: CommandRunner = subprocess.run,
    timeout: float = 10.0,
) -> tuple[CheckResult, ...]:
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    results = [inspect_platform(system or platform.system(), machine or platform.machine())]
    if not results[-1].ok:
        return tuple(results)
    model_text, model_error = _read_text(model_path, "raspberry-pi")
    results.append(model_error or inspect_pi_model(model_text or ""))
    if not results[-1].ok:
        return tuple(results)
    release_text, release_error = _read_text(os_release_path, "operating-system")
    results.append(release_error or inspect_os_release(release_text or ""))
    if not results[-1].ok:
        return tuple(results)
    identify_output, identify_error = _run_text_command(
        "hailo",
        ["hailortcli", "fw-control", "identify"],
        runner,
        timeout,
        "run ./setup.sh and reboot",
    )
    results.append(identify_error or inspect_hailo(identify_output or ""))
    if not results[-1].ok:
        return tuple(results)
    results.append(
        _check_version_command(
            "hailo-driver",
            ["modinfo", "-F", "version", "hailo_pci"],
            runner=runner,
            timeout=timeout,
        )
    )
    results.append(
        CheckResult(
            "hailo-firmware",
            False,
            "firmware identity was unavailable; run ./setup.sh and reboot",
        )
        if identify_error is not None
        else inspect_firmware(identify_output or "")
    )
    results.append(
        _check_version_command(
            "hailort-runtime",
            ["hailortcli", "--version"],
            runner=runner,
            timeout=timeout,
        )
    )
    return tuple(results)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="hailortcli timeout in seconds (default: 10)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 0 < args.timeout <= 120:
        print("error: timeout must be in (0, 120] seconds", file=sys.stderr)
        return 2
    results = run_hardware_checks(timeout=args.timeout)
    for result in results:
        status = "ok" if result.ok else "FAIL"
        print(f"[{status}] {result.name}: {result.message}")
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "CheckResult",
    "check_hailo_command",
    "inspect_hailo",
    "inspect_firmware",
    "inspect_os_release",
    "inspect_pi_model",
    "inspect_platform",
    "run_hardware_checks",
]
