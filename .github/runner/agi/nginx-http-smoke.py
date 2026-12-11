#!/usr/bin/env python3
"""Start the built NGINX, verify loopback HTTP, and stop it within one sandbox call."""

import argparse
import http.client
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import tempfile
import time


def smoke(binary, work_root, startup_timeout=10):
    binary = str(Path(binary).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="nginx-http-", dir=work_root) as folder:
        root = Path(folder)
        # The short bind-to-launch race fails the check rather than using another server.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        token = "nginx-arm-ok-" + secrets.token_hex(16)
        (root / "nginx.conf").write_text(
            "daemon off;\nmaster_process off;\npid nginx.pid;\n"
            "error_log error.log notice;\nevents { worker_connections 32; }\n"
            "http { access_log off; server {\n"
            f"listen 127.0.0.1:{port};\n"
            # A regex location exercises the statically built PCRE dependency too.
            f'location ~ ^/agi-probe$ {{ return 200 "{token}"; }}\n'
            "location / { return 404; }\n} }\n",
            encoding="utf-8",
        )
        with (root / "process.log").open("w+b") as log:
            command = [binary, "-p", folder + "/", "-c", "nginx.conf"]
            try:
                subprocess.run(command + ["-t"], stdout=log, stderr=log,
                               check=True, timeout=5)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                log.seek(0)
                print(log.read(8192).decode(errors="replace"))
                raise
            process = subprocess.Popen(command, stdout=log, stderr=log,
                                       start_new_session=True)
            graceful = False
            try:
                deadline = time.monotonic() + startup_timeout
                while True:
                    if process.poll() is not None:
                        raise RuntimeError(f"NGINX exited early: {process.returncode}")
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                    try:
                        connection.request("GET", "/agi-probe")
                        response = connection.getresponse()
                        body = response.read(4096)
                        if response.status != 200 or body != token.encode():
                            raise RuntimeError("HTTP status or response body did not match")
                        if process.poll() is not None:
                            raise RuntimeError("NGINX exited during the HTTP check")
                        break
                    except (OSError, http.client.HTTPException):
                        if time.monotonic() >= deadline:
                            raise RuntimeError("NGINX HTTP startup timed out") from None
                        time.sleep(0.05)
                    finally:
                        connection.close()
                process.send_signal(signal.SIGQUIT)
                graceful = process.wait(timeout=5) == 0
                if not graceful:
                    raise RuntimeError(f"NGINX shutdown failed: {process.returncode}")
            finally:
                if process.poll() is None:
                    # This also runs on assertion failure; the outer sandbox kills
                    # any remaining processes belonging to the package account.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=5)
                if not graceful:
                    log.seek(0)
                    print(log.read(8192).decode(errors="replace"))
                    error_log = root / "error.log"
                    if error_log.exists():
                        with error_log.open() as errors:
                            print(errors.read(8192))
        print("NGINX_HTTP_OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("work_root")
    args = parser.parse_args()
    smoke(args.binary, args.work_root)
