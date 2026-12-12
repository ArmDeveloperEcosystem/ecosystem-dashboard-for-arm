#!/usr/bin/env python3
"""Stage one short-lived GitHub runner token in private memory-backed storage."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import tempfile
from typing import BinaryIO


STAGE_ROOT = Path("/dev/shm")
MIN_TOKEN_BYTES = 20
MAX_TOKEN_BYTES = 1023
MAX_LEASE_BYTES = 512
LEASE_NAME = re.compile(r"^agi-libkrun-lease-[0-9]+-[A-Za-z0-9_-]{16,64}$")


class StagingError(RuntimeError):
    """Raised when a token cannot be staged without ambiguity."""


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise StagingError("short write while staging registration token")
        view = view[written:]


def _signal_as_error(signum: int, _frame: object) -> None:
    raise StagingError(f"registration token staging interrupted by signal {signum}")


def install_signal_handlers() -> dict[int, object]:
    """Install handlers that unwind through the staging cleanup path."""

    previous: dict[int, object] = {}
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, _signal_as_error)
    return previous


def restore_signal_handlers(previous: dict[int, object]) -> None:
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def _validated_lease_path(lease_path: Path, stage_root: Path) -> Path:
    lease_path = Path(os.path.abspath(lease_path))
    stage_root = Path(os.path.abspath(stage_root))
    if lease_path.parent != stage_root or not LEASE_NAME.fullmatch(lease_path.name):
        raise StagingError("token lease path is outside the closed contract")
    expected_prefix = f"agi-libkrun-lease-{os.geteuid()}-"
    if not lease_path.name.startswith(expected_prefix):
        raise StagingError("token lease is not bound to the current account")
    return lease_path


def _unlink_if_identity(path: Path, identity: tuple[int, int] | None) -> None:
    if identity is None:
        return
    try:
        status = path.lstat()
    except FileNotFoundError:
        return
    if (status.st_dev, status.st_ino) == identity:
        path.unlink()


def _remove_destination(destination: Path | None) -> None:
    if destination is None:
        return
    try:
        parent_status = destination.parent.lstat()
    except FileNotFoundError:
        parent_status = None
    if parent_status is not None and (
        not stat.S_ISDIR(parent_status.st_mode)
        or stat.S_ISLNK(parent_status.st_mode)
        or parent_status.st_uid != os.geteuid()
        or stat.S_IMODE(parent_status.st_mode) != 0o700
    ):
        raise StagingError("refusing to use an untrusted token stage directory")
    try:
        status = destination.lstat()
    except FileNotFoundError:
        status = None
    if status is not None:
        if (
            not stat.S_ISREG(status.st_mode)
            or stat.S_ISLNK(status.st_mode)
            or status.st_uid != os.geteuid()
            or stat.S_IMODE(status.st_mode) != 0o600
        ):
            raise StagingError("refusing to remove an untrusted token stage")
        destination.unlink()
    try:
        destination.parent.rmdir()
    except FileNotFoundError:
        pass


def stage_token(
    stream: BinaryIO,
    stage_root: Path = STAGE_ROOT,
    lease_path: Path | None = None,
) -> Path:
    """Read one bounded token and return its exclusively created private path."""

    if os.geteuid() == 0:
        raise StagingError("registration token staging must use a non-root account")
    root_status = stage_root.lstat()
    if not stat.S_ISDIR(root_status.st_mode) or stat.S_ISLNK(root_status.st_mode):
        raise StagingError("token staging root must be a real directory")
    if lease_path is not None:
        lease_path = _validated_lease_path(lease_path, stage_root)

    token = stream.read(MAX_TOKEN_BYTES + 1)
    if not MIN_TOKEN_BYTES <= len(token) <= MAX_TOKEN_BYTES:
        raise StagingError("registration token length is outside the accepted bound")
    if any(byte < 0x21 or byte > 0x7E for byte in token):
        raise StagingError("registration token must contain printable non-space ASCII")

    directory: Path | None = None
    descriptor: int | None = None
    lease_descriptor: int | None = None
    lease_identity: tuple[int, int] | None = None
    try:
        directory = Path(
            tempfile.mkdtemp(
                prefix=f"agi-libkrun-{os.geteuid()}-",
                dir=str(stage_root),
            )
        )
        os.chmod(directory, 0o700)
        directory_status = directory.lstat()
        if (
            not stat.S_ISDIR(directory_status.st_mode)
            or stat.S_ISLNK(directory_status.st_mode)
            or directory_status.st_uid != os.geteuid()
            or stat.S_IMODE(directory_status.st_mode) != 0o700
        ):
            raise StagingError("private token staging directory is not trustworthy")

        destination = directory / "registration-token"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(destination, flags, 0o600)
        _write_all(descriptor, token)
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        destination_status = os.fstat(descriptor)
        if (
            not stat.S_ISREG(destination_status.st_mode)
            or destination_status.st_uid != os.geteuid()
            or stat.S_IMODE(destination_status.st_mode) != 0o600
            or destination_status.st_size != len(token)
        ):
            raise StagingError("staged token file is not trustworthy")
        os.close(descriptor)
        descriptor = None

        if lease_path is not None:
            lease_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                lease_flags |= os.O_NOFOLLOW
            lease_descriptor = os.open(lease_path, lease_flags, 0o600)
            lease_payload = os.fsencode(destination)
            if not 1 <= len(lease_payload) <= MAX_LEASE_BYTES:
                raise StagingError("token lease payload is outside the accepted bound")
            _write_all(lease_descriptor, lease_payload)
            os.fchmod(lease_descriptor, 0o600)
            os.fsync(lease_descriptor)
            lease_status = os.fstat(lease_descriptor)
            lease_identity = (lease_status.st_dev, lease_status.st_ino)
            if (
                not stat.S_ISREG(lease_status.st_mode)
                or lease_status.st_uid != os.geteuid()
                or stat.S_IMODE(lease_status.st_mode) != 0o600
                or lease_status.st_size != len(lease_payload)
            ):
                raise StagingError("token lease file is not trustworthy")
            os.close(lease_descriptor)
            lease_descriptor = None
        return destination
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        if lease_descriptor is not None:
            lease_status = os.fstat(lease_descriptor)
            lease_identity = (lease_status.st_dev, lease_status.st_ino)
            os.close(lease_descriptor)
        if lease_path is not None:
            _unlink_if_identity(lease_path, lease_identity)
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        raise


def cleanup_lease(
    lease_path: Path,
    stage_root: Path = STAGE_ROOT,
    *,
    missing_ok: bool = False,
) -> None:
    """Remove the exact staged token named by a private lease receipt."""

    if os.geteuid() == 0:
        raise StagingError("registration token cleanup must use a non-root account")
    lease_path = _validated_lease_path(lease_path, stage_root)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(lease_path, flags)
    except FileNotFoundError:
        if missing_ok:
            return
        raise StagingError("token lease does not exist") from None
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 1 <= before.st_size <= MAX_LEASE_BYTES
        ):
            raise StagingError("token lease file is not trustworthy")
        payload = os.read(descriptor, MAX_LEASE_BYTES + 1)
        after = os.fstat(descriptor)
        if len(payload) != before.st_size or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise StagingError("token lease changed while it was read")
    finally:
        os.close(descriptor)

    try:
        destination = Path(os.fsdecode(payload))
    except UnicodeDecodeError as error:
        raise StagingError("token lease is not valid filesystem text") from error
    expected_parent_prefix = f"agi-libkrun-{os.geteuid()}-"
    if (
        destination.name != "registration-token"
        or destination.parent.parent != Path(os.path.abspath(stage_root))
        or not destination.parent.name.startswith(expected_parent_prefix)
        or not re.fullmatch(
            rf"{re.escape(expected_parent_prefix)}[A-Za-z0-9_-]+",
            destination.parent.name,
        )
    ):
        raise StagingError("token lease destination is outside the closed contract")
    _remove_destination(destination)
    lease_status = lease_path.lstat()
    if (
        not stat.S_ISREG(lease_status.st_mode)
        or stat.S_ISLNK(lease_status.st_mode)
        or lease_status.st_uid != os.geteuid()
        or (lease_status.st_dev, lease_status.st_ino)
        != (before.st_dev, before.st_ino)
    ):
        raise StagingError("token lease identity changed before cleanup")
    lease_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lease-file", type=Path)
    parser.add_argument("--cleanup-lease", action="store_true")
    parser.add_argument("--missing-ok", action="store_true")
    arguments = parser.parse_args()
    if arguments.cleanup_lease and arguments.lease_file is None:
        parser.error("--cleanup-lease requires --lease-file")
    if arguments.missing_ok and not arguments.cleanup_lease:
        parser.error("--missing-ok requires --cleanup-lease")

    previous_handlers = install_signal_handlers()
    destination: Path | None = None
    try:
        if arguments.cleanup_lease:
            cleanup_lease(
                arguments.lease_file,
                missing_ok=arguments.missing_ok,
            )
            return 0
        destination = stage_token(
            sys.stdin.buffer,
            lease_path=arguments.lease_file,
        )
        print(destination, flush=True)
    except (OSError, StagingError) as error:
        if arguments.lease_file is not None:
            try:
                cleanup_lease(arguments.lease_file, missing_ok=True)
            except (OSError, StagingError):
                pass
        elif destination is not None:
            try:
                _remove_destination(destination)
            except (OSError, StagingError):
                pass
        print(f"Unable to stage registration token: {error}", file=sys.stderr)
        return 1
    finally:
        restore_signal_handlers(previous_handlers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
