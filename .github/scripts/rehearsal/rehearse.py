"""Bounded, non-publishing Arm64 package rehearsal. No physical runner access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

HERE = Path(__file__).resolve().parent
PACKAGES = json.loads((HERE / "packages.json").read_bytes())
STEPS = ["version", "test1", "test2", "test3", "test4", "test5", "test6"]
BASE = {
    "24.04": "168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391",
    "26.04": "a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd",
}

ROOT = HERE.parents[2]
# These workflows have success paths that do not prove the tested condition.
REVIEW = {"gmp", "gromacs", "in-toto", "memtester", "mopac"}


def locked(package, root=ROOT):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", package) or package not in PACKAGES:
        raise ValueError("Unknown rehearsal package")
    entry = PACKAGES[package]
    deps = (entry["apt"] + " " + entry.get("extra", "")).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*( [a-z0-9][a-z0-9.+-]*)*", deps):
        raise ValueError("Invalid apt list")
    path = root / f".github/workflows/test-{package}.yml"
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular workflow: {package}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["workflow"]:
        raise ValueError(f"Unreviewed workflow: {package}")
    return raw, deps


def plan(request):
    packages = request.split(" ")
    if not 1 <= len(packages) <= 5 or len(set(packages)) != len(packages):
        raise ValueError("Choose one to five distinct packages")
    for package in packages:
        locked(package)
    return {"package": packages, "os": list(BASE)}


def read_workflow(raw, package):
    import yaml

    job, = yaml.safe_load(raw)["jobs"].values()
    named = [s for s in job["steps"] if s.get("id") and "run" in s]
    steps = {s["id"]: s for s in named}
    if len(steps) != len(named):
        raise ValueError("Duplicate workflow step")
    if "if sudo apt-get install -y " + PACKAGES[package]["apt"] + "; then" not in steps["install"]["run"]:
        raise ValueError(f"Unreviewed install: {package}")
    return {name: steps[name] for name in STEPS}


def run(args, body, timeout):
    return subprocess.run(["docker", "--context", "default", *args], input=body,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          timeout=timeout, errors="replace")


def probe_script(steps, deps, prefix, os_version):
    # Exercise only the approved version and test snippets, never a workflow install hook.
    script = f"""set -eu
test "$(. /etc/os-release && printf '%s' "$VERSION_ID")" = "{os_version}"
test "$(uname -m)" = aarch64
test "$(dpkg --print-architecture)" = arm64
cd /tmp
export HOME=/tmp RUNNER_TEMP=/tmp GITHUB_OUTPUT=/tmp/out
"""
    script += "dpkg-query -W -f='DEB|${binary:Package}|${Version}|${Architecture}|${db:Status-Status}\\n' " + deps + "\n"
    for name in STEPS:
        step = steps[name]["run"]
        for key, value in steps[name].get("env", {}).items():
            if not re.fullmatch(r"[A-Z_]+", key):
                raise ValueError("Unexpected environment key")
            match = re.fullmatch(r"\$\{\{ steps\.version\.outputs\.([a-z_]+) \}\}", str(value))
            if match:
                value = "$(sed -n 's/^" + match[1] + "=//p' /tmp/version-outputs)"
            elif value == "${{ steps.version.outcome }}":
                value = "$outcome_version"
            elif key != "VERIFY_BASELINE" or str(value) != "1":
                raise ValueError("Unexpected environment expression")
            step = f'export {key}="{value}"\n' + step
        if name == "test6":
            step = step.replace("${{ steps.version.outputs.version || 'unknown' }}", "$DETECTED")
            step = step.replace("${{ steps.install.outcome }}", "success")
            for key in STEPS[:-1]:
                step = step.replace("${{ steps." + key + ".outcome }}", "$outcome_" + key)
                step = step.replace("${{ steps." + key + ".outputs.status }}", "$status_" + key)
        if "${{" in step or "\nEND_APPROVED_STEP" in step:
            raise ValueError("Unsupported step syntax")
        script += f"""
: > "$GITHUB_OUTPUT"
rc=0
cat > /tmp/step.sh <<'END_APPROVED_STEP'
{step}
END_APPROVED_STEP
timeout -k 3s 60s bash --noprofile --norc -e /tmp/step.sh < /dev/null || rc=$?
outcome_{name}=failure
if [ "$rc" = 0 ]; then outcome_{name}=success; fi
status_{name}=$(sed -n 's/^status=//p' "$GITHUB_OUTPUT")
export status_{name} outcome_{name}
printf '\\n{prefix}|{name}|%s\\n' "$rc"
cat "$GITHUB_OUTPUT"
printf '\\n{prefix}END\\n'
"""
        if name == "version":
            script += """DETECTED=$(sed -n 's/^version=//p' "$GITHUB_OUTPUT")
export DETECTED=${DETECTED:-unknown}
cp "$GITHUB_OUTPUT" /tmp/version-outputs
"""
    return script


def parse(report, result, prefix):
    fields = re.findall("^" + prefix + r"\|(\w+)\|(\d+)\n(.*?)^" + prefix + "END$",
                        result.stdout, re.M | re.S)
    revisions = [line[4:].split("|") for line in result.stdout.splitlines() if line.startswith("DEB|")]
    if result.returncode or [k for k, _, _ in fields] != STEPS or not revisions:
        return "harness"
    if (any(len(r) != 4 or not r[1] or r[2] not in ("arm64", "all") or r[3] != "installed"
            for r in revisions) or
            sorted(r[0].split(":")[0] for r in revisions) != sorted(report["apt"].split())):
        return "metadata"
    report["revisions"] = ["|".join(r[:3]) for r in revisions]
    report["exits"] = {}
    for name, rc, out in fields:
        report["exits"][name] = int(rc)
        def values(key):
            return [x[len(key)+1:] for x in out.splitlines() if x.startswith(key + "=")]
        statuses = values("status")
        if name == "version":
            versions = values("version")
            valid = (rc == "0" and statuses in ([], ["passed"]) and len(versions) == 1
                     and re.search(r"[0-9]", versions[0]) and "warning:" not in versions[0].lower())
            report["version"] = versions[0] if valid else "unknown"
        elif name == "test6":
            decisions = values("decision")
            report["regression"] = (decisions[0] if rc == "0" and statuses == ["skipped"]
                                    and len(decisions) == 1 else "invalid")
        else:
            report["tests"].append(rc == "0" and statuses == ["passed"])
    if 124 in report["exits"].values():
        return "step-timeout"
    if report["version"] == "unknown" or not all(report["tests"]):
        return "baseline"
    if report["regression"] != "not_applicable_package_manager":
        return "regression"


def check(package, os_version):
    raw, deps = locked(package)
    base = BASE[os_version]
    report = dict(os=os_version, package=package, workflow=PACKAGES[package]["workflow"],
                  apt=deps, base=base, tests=[], publishable=False, scope="arm64-container",
                  sha=os.environ["GITHUB_SHA"], run_id=os.environ["GITHUB_RUN_ID"],
                  attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    out = Path("rehearsal-report")
    out.mkdir(mode=0o700)
    log = out / "package.log"
    start = time.monotonic()
    stage = "harness"
    try:
        steps = read_workflow(raw, package)
        marker = secrets.token_hex(16)
        body = probe_script(steps, deps, marker, os_version)
        # Build from a Dockerfile on stdin: no checkout, credentials or build context.
        build = (f"FROM ubuntu:{os_version}@sha256:{base}\n"
                 "RUN apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=2 update -qq && "
                 "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "
                 "python3 file pkg-config ca-certificates\n"
                 "RUN DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=2 "
                 f"install --no-install-recommends -y {deps}\n")
        stage = "installation"
        result = run(["build", "--platform=linux/arm64", "--progress=plain",
                      "--iidfile", str(out / "image-id"), "-"], build, 480)
        (out / "build.log").write_text(result.stdout)
        if result.returncode:
            report["error"] = stage
        else:
            stage = "harness"
            image = (out / "image-id").read_text().strip()
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
                raise ValueError("Invalid image id")
            report["image"] = image
            result = run(["run", "--rm", "--platform=linux/arm64", "--network=none",
                          "--read-only", "--tmpfs=/tmp:exec,nosuid,nodev,size=256m",
                          "--cap-drop=ALL", "--user=1000:1000", "--security-opt=no-new-privileges",
                          "--memory=1500m", "--cpus=2", "--pids-limit=128", "-i",
                          image, "bash", "-s"], body, 460)
            log.write_text(result.stdout)
            error = parse(report, result, marker)
            if error:
                report["error"] = error
            elif package in REVIEW:
                report["error"] = "probe-review-required"
    except subprocess.TimeoutExpired as exc:
        report["error"] = stage + "-timeout"
        log.write_bytes(exc.stdout or b"")
    except (ValueError, OSError, KeyError) as exc:
        report["error"] = "harness"
        log.write_text(str(exc))
    report["elapsed_s"] = round(time.monotonic() - start, 1)
    (out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    verdict = "failed: " + report["error"] if "error" in report else "baseline passed"
    checks = ", ".join(f"T{i}: {'pass' if ok else 'fail'}"
                       for i, ok in enumerate(report["tests"], 1))
    reason = report.get("regression")
    regression = {"not_applicable_package_manager": "skipped (package manager)",
                  "baseline_failed": "skipped (baseline failed)"}.get(reason, "not verified")
    summary = (f"{package} / Ubuntu {os_version} Arm64: {verdict}. "
               f"{checks or 'No baseline results'}. T6: {regression}.")
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(summary + " Container diagnostics only. Not AGI evidence.\n")
    return int("error" in report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "check"])
    args = parser.parse_args()
    if args.command == "plan":
        print(json.dumps(plan(os.environ["REQUESTED_PACKAGES"])))
        return 0
    if (os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("RUNNER_ARCH") != "ARM64"
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("GITHUB_REPOSITORY") != "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
            or os.environ.get("GITHUB_REF") != "refs/heads/main"):
        parser.error("Only the upstream hosted Arm64 manual workflow may run checks")
    return check(os.environ["PACKAGE"], os.environ["OS_VERSION"])


if __name__ == "__main__":
    raise SystemExit(main())
