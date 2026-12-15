"""Offline Tests 1-5 smoke prequalification, not runner attestation or dashboard evidence."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile


PROGRAMS = {"gzip": Path("/usr/bin/gzip"), "openssl": Path("/usr/bin/openssl")}
TIMEOUT_SECONDS = 10


class ProbeError(Exception):
    """A safe, fixed diagnostic suitable for the JSON report."""


def executable(package: str, system: str) -> Path:
    binary = PROGRAMS[package]
    if system == "Darwin" and package == "openssl":
        # Apple's /usr/bin/openssl is usually LibreSSL. Never search the caller's PATH.
        for prefix in ("/opt/homebrew", "/usr/local"):
            candidate = Path(prefix) / "opt/openssl@3/bin/openssl"
            if candidate.is_file():
                binary = candidate
                break
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ProbeError("installed executable missing or not executable")
    return binary


def is_arm64_elf(header: bytes) -> bool:
    if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
        return False
    kind, machine, version = struct.unpack_from("<HHI", header, 16)
    # ET_EXEC or a position-independent executable, EM_AARCH64.
    return kind in (2, 3) and machine == 183 and version == 1


def parse_version(package: str, output: bytes) -> tuple[str, str]:
    product = rb"(Apple gzip|gzip)" if package == "gzip" else rb"(OpenSSL)"
    match = re.match(product + rb" ([0-9]+(?:\.[0-9]+)+[a-z]*)(?:\s|$)", output)
    if not match or len(match[2]) > 64:
        raise ProbeError("unexpected implementation or invalid package version")
    return match[1].decode("ascii"), match[2].decode("ascii")


def check_certificate(run: Callable[..., bytes]) -> None:
    run(
        "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes",
        "-keyout", "private.key", "-out", "certificate.pem", "-days", "1",
        "-subj", "/C=US/ST=TX/L=Austin/O=Arm/CN=arm64.openssl.test",
    )
    x509 = ("x509", "-in", "certificate.pem", "-noout")
    subject = run(*x509, "-subject", "-nameopt", "RFC2253")
    attributes = subject.partition(b"=")[2].strip().split(b",")
    if b"CN=arm64.openssl.test" not in attributes:
        raise ProbeError("unexpected certificate common name")
    public = run("pkey", "-in", "private.key", "-pubout")
    if not public or public != run(*x509, "-pubkey"):
        raise ProbeError("certificate and key do not match")


def smoke(package: str) -> dict:
    """Fail fast; checks absent from a test's group were not attempted."""
    host = os.uname()
    arm64 = host.sysname == "Linux" and host.machine in ("aarch64", "arm64")
    checks: dict[str, dict[str, str]] = {f"test{i}": {} for i in range(1, 6)}
    report = {
        "package": package,
        "package_version": None,
        "implementation": None,
        "system": host.sysname,
        "machine": host.machine,
        "scope": "linux-arm64-prequalification" if arm64 else "host-only",
        "publishable": False,
        "checks": checks,
        "status": "failed",
    }

    @contextmanager
    def check(number: int, name: str):
        group = checks[f"test{number}"]
        group[name] = "failed"
        yield
        group[name] = "passed"

    def run(*args: str, data: bytes = b"") -> bytes:
        return subprocess.run(
            [binary, *args],
            cwd=work,
            env={"HOME": str(work), "TMPDIR": str(work), "LC_ALL": "C"},
            input=data,
            stdout=subprocess.PIPE,
            # Apple gzip prints its version on stderr even on success.
            stderr=subprocess.STDOUT if args == ("--version",) else subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            check=True,
        ).stdout

    try:
        if os.geteuid() == 0:
            raise ProbeError("run as a non-root user")
        with check(1, "binary"):
            binary = executable(package, host.sysname)

        # Check the actual program before running it, retaining the workflow test IDs.
        arch_test = 5 if package == "gzip" else 4
        if arm64:
            with check(arch_test, "linux_arm64_elf"), binary.open("rb") as stream:
                if not is_arm64_elf(stream.read(64)):
                    raise ProbeError("expected an AArch64 ELF64 executable")
        else:
            checks[f"test{arch_test}"]["linux_arm64_elf"] = "skipped"

        with tempfile.TemporaryDirectory(prefix="package-smoke-") as tmp:
            work = Path(tmp)
            with check(2, "version"):
                output = run("--version" if package == "gzip" else "version")
                product, version = parse_version(package, output)
                report.update(implementation=product, package_version=version)

            if package == "gzip":
                plain, archive = work / "test.txt", work / "test.txt.gz"
                payload = b"Hello World\n"
                with check(3, "compress_file"):
                    plain.write_bytes(payload)
                    run(plain.name)
                    if plain.exists() or not archive.is_file():
                        raise ProbeError("compression did not replace the source file")
                with check(4, "decompress_file"):
                    run("-d", archive.name)
                    if archive.exists() or not plain.is_file() or plain.read_bytes() != payload:
                        raise ProbeError("file round trip failed")
                with check(5, "pipe_round_trip"):
                    message = b"Pipe Test\n"
                    if run("-d", data=run(data=message)) != message:
                        raise ProbeError("pipe round trip failed")
            else:
                with check(3, "cipher_commands"):
                    if not run("list", "-cipher-commands").strip():
                        raise ProbeError("empty cipher command list")
                with check(5, "certificate"):
                    check_certificate(run)
        report["status"] = "passed"
    except ProbeError as exc:
        report["error"] = str(exc)
    except subprocess.TimeoutExpired:
        report["error"] = "command timed out"
    except subprocess.CalledProcessError as exc:
        report["error"] = f"command exited with status {exc.returncode}"
    except OSError as exc:
        report["error"] = f"local I/O failure (errno {exc.errno})"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--package", required=True, choices=PROGRAMS)
    report = smoke(parser.parse_args().package)
    print(json.dumps(report))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
