from __future__ import annotations

import sys
import threading
import tracemalloc
from typing import Any

import pytest
from starlette.requests import Request

from nexus.api.ratelimit import hashed, ip_and_credential_key, ip_key


def _request(ip: Any, auth: Any = None, forwarded: Any = None) -> Any:
    headers = [(b"authorization", auth.encode())] if auth else []
    if forwarded:
        headers.append((b"x-forwarded-for", forwarded.encode()))
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (ip, 1234)})


def _own(ip: Any, auth: Any) -> Any:
    return f"{ip}|{hashed(auth)}"


def test_default_is_twenty_credentials_per_address() -> None:
    key = ip_and_credential_key()
    got = [key(_request("203.0.113.9", f"Bearer {i}")) for i in range(30)]
    assert got == [_own("203.0.113.9", f"Bearer {i}") for i in range(20)] + ["203.0.113.9|other"] * 10


def test_known_header_keeps_its_key_after_the_maximum() -> None:
    key = ip_and_credential_key(max_credentials_per_ip=2)
    for _ in range(3):  # repeating a header does not use up the budget
        assert key(_request("10.0.0.1", "a")) == _own("10.0.0.1", "a")
    assert key(_request("10.0.0.1", "b")) == _own("10.0.0.1", "b")
    for junk in ("c", "d", "c"):
        assert key(_request("10.0.0.1", junk)) == "10.0.0.1|other"
    assert key(_request("10.0.0.1", "a")) == _own("10.0.0.1", "a")
    assert key(_request("10.0.0.1", "b")) == _own("10.0.0.1", "b")


def test_addresses_are_counted_separately_and_no_header_gives_the_address() -> None:
    key = ip_and_credential_key(1, max_credentials_per_ip=1)
    for address in ("198.51.100.1", "198.51.100.2"):
        assert key(_request("10.0.0.1", "a", address)) == _own(address, "a")
        assert key(_request("10.0.0.1", "b", address)) == f"{address}|other"
        assert key(_request("10.0.0.1", None, address)) == address
    assert ip_key()(_request("10.0.0.1", "a")) == "10.0.0.1"


def test_oldest_address_is_forgotten_after_ten_thousand() -> None:
    key = ip_and_credential_key(max_credentials_per_ip=1)
    key(_request("first", "a"))
    for i in range(9_000):
        key(_request(f"ip{i}", "a"))
    # "last" is remembered from here on; "first" is not touched again until it must be gone.
    key(_request("last", "a"))
    for i in range(9_000, 10_050):
        key(_request(f"ip{i}", "a"))
    assert key(_request("last", "b")) == "last|other"
    assert key(_request("first", "b")) == _own("first", "b")


def test_junk_headers_do_not_fill_the_memory() -> None:
    key = ip_and_credential_key(max_credentials_per_ip=5)
    for i in range(50):
        key(_request("10.0.0.1", f"warm {i}"))
    tracemalloc.start()
    try:
        for i in range(20_000):
            key(_request("10.0.0.1", f"junk {i}"))
        grown = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert grown < 500_000


def test_threads_never_get_more_than_the_maximum() -> None:
    key = ip_and_credential_key(max_credentials_per_ip=20)
    results, errors, start = [], [], threading.Barrier(8)

    def work(n: Any) -> None:
        try:
            start.wait(10)
            results.extend([key(_request("10.0.0.1", f"{n}-{i}")) for i in range(300)])
        except Exception as e:
            errors.append(e)

    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    finally:
        sys.setswitchinterval(before)
    assert errors == [] and len(results) == 2400
    assert len(set(results) - {"10.0.0.1|other"}) == 20


def test_replaced_tokens_free_their_place(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr("nexus.api.ratelimit.time.monotonic", lambda: now[0])
    key = ip_and_credential_key(max_credentials_per_ip=2, credential_idle_seconds=3600)
    key(_request("10.0.0.1", "old"))
    key(_request("10.0.0.1", "active"))
    now[0] = 3000.0
    assert key(_request("10.0.0.1", "active")) == _own("10.0.0.1", "active")
    assert key(_request("10.0.0.1", "new")) == "10.0.0.1|other"
    now[0] = 3600.0  # "old" was not used for an hour, "active" was
    assert key(_request("10.0.0.1", "new")) == _own("10.0.0.1", "new")
    assert key(_request("10.0.0.1", "active")) == _own("10.0.0.1", "active")
    assert key(_request("10.0.0.1", "newer")) == "10.0.0.1|other"


def test_credential_limits_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ip_and_credential_key(max_credentials_per_ip=0)
    with pytest.raises(ValueError):
        ip_and_credential_key(credential_idle_seconds=0)
