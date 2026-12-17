#!/usr/local/bin/python3 -I
"""Fixed Docker smoke tests. Accept no host code, addresses or command arguments."""

import errno
import hashlib
import json
import os
import resource
import socket
import sys
import time
from pathlib import Path


def isolation() -> None:
    assert os.getuid() == os.getgid() == 65534
    # Docker Desktop also exposes inactive tunnel devices. Check IFF_UP and routing.
    active = {
        name
        for _, name in socket.if_nameindex()
        if int(Path("/sys/class/net", name, "flags").read_text(), 16) & 1
    }
    assert active == {"lo"}
    assert len(Path("/proc/net/route").read_text().splitlines()) == 1
    for family, address in [(socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")]:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            # UDP connect consults the kernel route table without sending a datagram.
            assert probe.connect_ex((address, 9)) == errno.ENETUNREACH
    assert not Path("/var/run/docker.sock").exists()
    assert set(os.environ) <= {
        "HOME",
        "PATH",
        "HOSTNAME",
        "LANG",
        "GPG_KEY",
        "PYTHON_VERSION",
        "PYTHON_SHA256",
        "LC_CTYPE",
    }
    status = Path("/proc/self/status").read_text()
    assert "Seccomp:\t2" in status and "NoNewPrivs:\t1" in status
    assert "CapEff:\t0000000000000000" in status
    for target in ["/", "/inputs"]:
        assert os.statvfs(target).f_flag & os.ST_RDONLY
        try:
            Path(target, "denied").touch()
        except OSError as exc:
            assert exc.errno in {errno.EROFS, errno.EACCES}
        else:
            raise RuntimeError("unexpected write")
    for folder in ("/tmp", "/work"):
        assert os.statvfs(folder).f_flag & os.ST_NOEXEC
        marker = Path(folder, "marker")
        assert not marker.exists()
        marker.write_bytes(b"ok")
    group = Path("/sys/fs/cgroup")
    assert int((group / "memory.max").read_text()) == 128 * 1024**2
    assert int((group / "memory.swap.max").read_text()) == 0
    assert int((group / "pids.max").read_text()) == 2
    quota, period = map(int, (group / "cpu.max").read_text().split())
    assert quota == period
    assert resource.getrlimit(resource.RLIMIT_CPU) == (2, 2)
    print("isolated")


def verify() -> None:
    raw = Path("/inputs/cases.json").read_bytes()
    rows = json.loads(raw)
    # Independent known answers, in cents. Reject any other ordering or payload.
    expected = []
    for amounts, total, excess in [
        ([5000, 5000], 10000, 0),
        ([10000, 10000], 20000, 10000),
        (None, None, None),
    ]:
        expected.append(
            {
                "input": {
                    "captured_amounts_cents": amounts,
                    "order_total_cents": 10000,
                    "refunded_total_cents": 0,
                },
                "expected": {
                    "captured_total_cents": total,
                    "net_collected_cents": total,
                    "overpayment_cents": excess,
                    "remaining_cents": 0 if amounts else None,
                    "status": "reconciled" if amounts else "review",
                },
            }
        )
    if (
        rows != expected
        or raw != json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    ):
        sys.exit(2)
    print(json.dumps({"status": "pass", "cases_sha256": hashlib.sha256(raw).hexdigest()}))


if __name__ == "__main__":
    if not __debug__:
        sys.exit(3)
    match sys.argv[1:]:
        case []:
            verify()
        case ["isolation"]:
            isolation()
        case ["overflow"]:
            print("x" * 8192)
        case ["timeout"]:
            if os.fork() == 0:
                print("child ready", flush=True)
                time.sleep(20)
            else:
                os.wait()
        case _:
            sys.exit(4)
