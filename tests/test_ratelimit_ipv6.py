from __future__ import annotations

from typing import Any

import pytest
from starlette.requests import Request

from nexus.api.ratelimit import client_ip, hashed, ip_and_credential_key, ip_key

AUTH = "Bearer one"


def _keys(address: Any, forwarded: Any = False) -> Any:
    """The ip_key and the address part of the credential key, seen directly or through one trusted proxy."""
    headers = [(b"authorization", AUTH.encode())]
    if forwarded:
        headers.append((b"x-forwarded-for", f"9.9.9.9, {address}".encode()))
    client = ("10.0.0.1" if forwarded else address, 1234)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": client})
    assert client_ip(request, int(forwarded)) == address  # unchanged
    plain = ip_key(int(forwarded))(request)
    address_part, _, credential = ip_and_credential_key(int(forwarded))(request).rpartition("|")
    assert credential == hashed(AUTH)
    return plain, address_part


@pytest.mark.parametrize("forwarded", [False, True])
def test_one_ipv6_network_is_one_caller(forwarded: Any) -> None:
    same = ["2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2:a:b:c:d", "2001:0DB8:0001:0002::7"]
    assert len({_keys(a, forwarded) for a in same}) == 1
    others = ["2001:db8:1:3::1", "2001:db8:1:12::1", "2001:db8:2:2::1", "2001:db9:1:2::1"]
    for part in zip(*(_keys(a, forwarded) for a in [same[0], *others])):
        assert len(set(part)) == 5


@pytest.mark.parametrize("forwarded", [False, True])
@pytest.mark.parametrize(
    "address", ["203.0.113.9", "203.0.113.10", "127.0.0.1", "unknown", "testclient", "not:an:address"]
)
def test_ipv4_and_other_values_are_used_unchanged(address: Any, forwarded: Any) -> None:
    assert _keys(address, forwarded) == (address, address)


@pytest.mark.parametrize("forwarded", [False, True])
@pytest.mark.parametrize("address", ["::ffff:203.0.113.9", "::FFFF:203.0.113.9", "::ffff:cb00:7109"])
def test_ipv4_written_as_ipv6_is_the_ipv4_address(address: Any, forwarded: Any) -> None:
    assert _keys(address, forwarded) == ("203.0.113.9", "203.0.113.9")


def test_request_without_a_client() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": None})
    assert ip_key()(request) == "unknown" and ip_and_credential_key()(request) == "unknown"
