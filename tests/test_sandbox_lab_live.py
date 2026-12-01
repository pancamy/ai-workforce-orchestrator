"""Opt-in experimental container probes; never exercises the production gate."""

import json
import os

import pytest

from workforce.execution.sandbox_lab import run_python

IMAGE = os.environ.get("WORKFORCE_SANDBOX_LAB_IMAGE")
pytestmark = pytest.mark.skipif(
    not IMAGE, reason="Set WORKFORCE_SANDBOX_LAB_IMAGE to a trusted local digest-pinned Python image"
)


def test_container_has_no_host_file_network_or_root_write(tmp_path):
    sentinel = tmp_path / "host-sentinel.txt"
    sentinel.write_text("private-test-sentinel", encoding="utf-8")
    code = f"""
import json, os, socket
result = {{'uid': os.getuid(), 'sentinel': os.path.exists({str(sentinel)!r})}}
try:
    open('/workforce-sandbox-probe', 'w').write('x')
    result['root_write'] = True
except OSError:
    result['root_write'] = False
try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.connect(('192.0.2.1', 9))
    result['external_route'] = True
except OSError:
    result['external_route'] = False
print(json.dumps(result))
"""
    assert IMAGE is not None
    result = run_python(code, IMAGE, timeout=20)
    assert not result.timed_out and result.exit_code == 0, result.stderr
    assert result.cleanup_error is None
    actual = json.loads(result.stdout)
    assert actual == {"uid": 65534, "sentinel": False, "root_write": False, "external_route": False}
    assert sentinel.read_text(encoding="utf-8") == "private-test-sentinel"


def test_busy_process_times_out_and_is_cleaned_up():
    assert IMAGE is not None
    result = run_python("while True: pass", IMAGE, timeout=2)
    assert result.timed_out
    assert result.cleanup_error is None