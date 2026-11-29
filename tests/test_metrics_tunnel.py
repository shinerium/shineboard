# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright 2026 The Shinerium Authors
# Part of ShineBoard, the Shinerium sessions' board.

"""deploy/metrics-tunnel.sh against a real sshd (tests/metrics_tunnel_test.sh),
where the machine allows it: root, namespaces and an sshd."""

import pathlib
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).with_name("metrics_tunnel_test.sh")


def test_metrics_tunnel():
    run = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, timeout=300)
    if run.stdout.startswith("SKIP"):
        pytest.skip(run.stdout.strip())
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.count("PASS:") == 4, run.stdout
