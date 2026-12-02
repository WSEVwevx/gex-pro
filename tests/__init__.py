"""Tests never touch the network: any connection beyond this computer fails here as a network error would.

Audit 1 Dec 2026: eight test modules reached Yahoo (the measured futures basis, heatmap candles) and CFTC
(positioning) through live code paths. They passed either way, but on GitHub the answer could change a result.
`python -m unittest discover -s tests` imports this package as soon as any module imports `tests.util`, which is
before the first test runs. `ATTEMPTS` lists the hosts that were refused.
"""
import socket

ATTEMPTS: list = []
_LOCAL = ("localhost", "::1", "", None)


def _local(host) -> bool:
    return host in _LOCAL or str(host).startswith("127.")


_getaddrinfo = socket.getaddrinfo
_connect = socket.socket.connect


def _guarded_getaddrinfo(host, *a, **k):
    if not _local(host):
        ATTEMPTS.append(str(host))
        raise OSError(f"network is off in tests ({host})")
    return _getaddrinfo(host, *a, **k)


def _guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _local(host):
        ATTEMPTS.append(str(host))
        raise OSError(f"network is off in tests ({host})")
    return _connect(self, address)


socket.getaddrinfo = _guarded_getaddrinfo
socket.socket.connect = _guarded_connect
