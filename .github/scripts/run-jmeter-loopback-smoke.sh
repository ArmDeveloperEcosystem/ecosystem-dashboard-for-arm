#!/usr/bin/env bash

set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "usage: $0 <jmeter-binary> <expected-version> <work-directory>" >&2
  exit 2
fi

jmeter_binary=$1
expected_version=$2
work_directory=$3

if [ ! -x "$jmeter_binary" ]; then
  echo "JMeter binary is not executable: $jmeter_binary" >&2
  exit 1
fi

mkdir -p "$work_directory/server"
printf '%s\n' 'arm-jmeter-smoke-ok' > "$work_directory/server/health.txt"

version_output=$($jmeter_binary --version 2>&1)
reported_version=$(printf '%s\n' "$version_output" | grep -oE '[0-9]+(\.[0-9]+)+' | sed -n '1p' || true)
if [ "$reported_version" != "$expected_version" ]; then
  echo "expected JMeter $expected_version but binary reported ${reported_version:-unknown}" >&2
  exit 1
fi

port_file="$work_directory/server.port"
server_log="$work_directory/server.log"
python3 -u - "$work_directory/server" "$port_file" > "$server_log" 2>&1 <<'PY' &
import functools
import http.server
import pathlib
import socketserver
import sys

directory = sys.argv[1]
port_file = pathlib.Path(sys.argv[2])
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
with socketserver.TCPServer(("127.0.0.1", 0), handler) as server:
    port_file.write_text(str(server.server_address[1]), encoding="utf-8")
    server.serve_forever()
PY
server_pid=$!

cleanup() {
  kill "$server_pid" >/dev/null 2>&1 || true
  wait "$server_pid" >/dev/null 2>&1 || true
}
trap cleanup EXIT

for _ in $(seq 1 50); do
  if [ -s "$port_file" ]; then
    break
  fi
  if ! kill -0 "$server_pid" >/dev/null 2>&1; then
    cat "$server_log" >&2 || true
    exit 1
  fi
  sleep 0.1
done

if [ ! -s "$port_file" ]; then
  echo "loopback HTTP server did not publish a port" >&2
  cat "$server_log" >&2 || true
  exit 1
fi

port=$(cat "$port_file")
case "$port" in
  ''|*[!0-9]*)
    echo "loopback HTTP server returned an invalid port" >&2
    exit 1
    ;;
esac

cat > "$work_directory/smoke.jmx" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<jmeterTestPlan version="1.2" properties="5.0" jmeter="${expected_version}">
  <hashTree>
    <TestPlan guiclass="TestPlanGui" testclass="TestPlan" testname="Arm64 loopback smoke" enabled="true">
      <boolProp name="TestPlan.functional_mode">false</boolProp>
      <boolProp name="TestPlan.serialize_threadgroups">false</boolProp>
    </TestPlan>
    <hashTree>
      <ThreadGroup guiclass="ThreadGroupGui" testclass="ThreadGroup" testname="Single request" enabled="true">
        <intProp name="ThreadGroup.num_threads">1</intProp>
        <intProp name="ThreadGroup.ramp_time">1</intProp>
        <boolProp name="ThreadGroup.same_user_on_next_iteration">true</boolProp>
        <stringProp name="ThreadGroup.on_sample_error">stoptest</stringProp>
        <elementProp name="ThreadGroup.main_controller" elementType="LoopController" guiclass="LoopControlPanel" testclass="LoopController" testname="Loop Controller" enabled="true">
          <boolProp name="LoopController.continue_forever">false</boolProp>
          <stringProp name="LoopController.loops">1</stringProp>
        </elementProp>
      </ThreadGroup>
      <hashTree>
        <HTTPSamplerProxy guiclass="HttpTestSampleGui" testclass="HTTPSamplerProxy" testname="GET loopback health" enabled="true">
          <stringProp name="HTTPSampler.domain">127.0.0.1</stringProp>
          <stringProp name="HTTPSampler.port">${port}</stringProp>
          <stringProp name="HTTPSampler.protocol">http</stringProp>
          <stringProp name="HTTPSampler.path">/health.txt</stringProp>
          <boolProp name="HTTPSampler.follow_redirects">true</boolProp>
          <boolProp name="HTTPSampler.auto_redirects">false</boolProp>
          <stringProp name="HTTPSampler.method">GET</stringProp>
          <boolProp name="HTTPSampler.use_keepalive">true</boolProp>
          <boolProp name="HTTPSampler.postBodyRaw">false</boolProp>
        </HTTPSamplerProxy>
        <hashTree>
          <ResponseAssertion guiclass="AssertionGui" testclass="ResponseAssertion" testname="Response body assertion" enabled="true">
            <collectionProp name="Asserion.test_strings">
              <stringProp name="arm-jmeter-smoke-ok">arm-jmeter-smoke-ok</stringProp>
            </collectionProp>
            <stringProp name="Assertion.custom_message">Expected loopback response body</stringProp>
            <stringProp name="Assertion.test_field">Assertion.response_data</stringProp>
            <boolProp name="Assertion.assume_success">false</boolProp>
            <intProp name="Assertion.test_type">2</intProp>
          </ResponseAssertion>
          <hashTree/>
        </hashTree>
      </hashTree>
    </hashTree>
  </hashTree>
</jmeterTestPlan>
EOF

results="$work_directory/results.jtl"
log_file="$work_directory/jmeter.log"
if ! timeout --kill-after=10s 2m "$jmeter_binary" \
  -n \
  -t "$work_directory/smoke.jmx" \
  -l "$results" \
  -Jjmeter.save.saveservice.output_format=csv \
  -Jjmeter.save.saveservice.print_field_names=true \
  -Jjmeter.save.saveservice.successful=true \
  -Jjmeter.save.saveservice.response_code=true \
  -Jjmeter.save.saveservice.label=true \
  > "$log_file" 2>&1; then
  cat "$log_file" >&2 || true
  exit 1
fi

python3 - "$results" <<'PY'
import csv
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
with path.open(newline="", encoding="utf-8") as stream:
    rows = list(csv.DictReader(stream))

if len(rows) != 1:
    raise SystemExit(f"expected exactly one JMeter sample, found {len(rows)}")

sample = rows[0]
if sample.get("label") != "GET loopback health":
    raise SystemExit(f"unexpected sample label: {sample.get('label')!r}")
if sample.get("success", "").lower() != "true":
    raise SystemExit(f"JMeter sample failed: {sample}")
if sample.get("responseCode") != "200":
    raise SystemExit(f"unexpected response code: {sample.get('responseCode')!r}")
PY

echo "JMeter $expected_version completed one successful Arm64 loopback HTTP sample"
