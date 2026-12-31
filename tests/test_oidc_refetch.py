from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from nexus.api.oidc import GoogleOidcVerifier, OidcRefused

START = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
CALLER = "robot@example.test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))


def _bearer(kid: Any) -> Any:
    claims = {
        "aud": "aud", "iss": "https://accounts.google.com", "email": CALLER, "email_verified": True,
        "iat": int(START.timestamp()) - 60, "exp": int(START.timestamp()) + 86_400,
    }  # fmt: skip
    return "Bearer " + jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": kid})


GOOD = _bearer("k1")


class Lab:
    """A verifier with its own clock (seconds after START) and a counter of key downloads."""

    def __init__(self, mode: Any = "verify", status: Any = 200, pause: Any = None, **options: Any) -> None:
        self.mode, self.status, self.kids = mode, status, ["k1"]
        self.now, self.downloads, self.used = 0.0, 0, 0
        lock = threading.Lock()

        def answer() -> Any:
            with lock:
                self.downloads += 1
            return httpx.Response(self.status, json={"keys": [{**PUBLIC, "kid": k, "alg": "RS256"} for k in self.kids]})

        def handler(request: Any) -> Any:
            if pause:
                pause()
            return answer()

        async def ahandler(request: Any) -> Any:
            await asyncio.sleep(0)
            return answer()

        self.verifier = GoogleOidcVerifier(
            "aud", CALLER,
            clock=lambda: START + timedelta(seconds=self.now),
            http=httpx.Client(transport=httpx.MockTransport(handler)),
            async_http=httpx.AsyncClient(transport=httpx.MockTransport(ahandler)),
            **options,
        )  # fmt: skip

    def check(self, bearer: Any) -> Any:
        self.used += 1
        if self.mode == "averify" or (self.mode == "both" and self.used % 2):
            return asyncio.run(self.verifier.averify(bearer))
        return self.verifier.verify(bearer)

    def flood(self, n: Any) -> Any:
        """Send n different unknown key ids; all must be refused. Returns the downloads they caused."""
        before = self.downloads
        for i in range(n):
            with pytest.raises(OidcRefused) as err:
                self.check(_bearer(f"junk-{self.now}-{i}"))
            assert err.value.status == 403 and err.value.reason == "token signed with an unknown key"
        return self.downloads - before


@pytest.mark.parametrize("mode", ["verify", "averify", "both"])
def test_flood_causes_five_downloads_and_known_keys_keep_working(mode: Any) -> None:
    lab = Lab(mode)
    assert lab.check(GOOD)["email"] == CALLER and lab.downloads == 1
    assert lab.flood(12) == 5
    assert lab.check(GOOD)["email"] == CALLER and lab.downloads == 6


def test_first_download_does_not_count() -> None:
    assert Lab().flood(12) == 6  # one because there are no keys yet, five for unknown ids


@pytest.mark.parametrize("mode", ["verify", "averify"])
def test_new_key_is_found_after_the_period(mode: Any) -> None:
    lab = Lab(mode)
    lab.check(GOOD)
    lab.flood(8)
    lab.kids = ["k1", "k2"]
    lab.now = 61
    assert lab.check(_bearer("k2"))["email"] == CALLER and lab.downloads == 7


def test_any_period_of_sixty_seconds_counts() -> None:
    lab = Lab()
    lab.check(GOOD)
    assert lab.flood(1) == 1
    lab.now = 50
    assert lab.flood(4) == 4
    lab.now = 59
    assert lab.flood(3) == 0
    lab.now = 61  # only the first download is more than 60 seconds ago
    assert lab.flood(5) == 1
    lab.now = 111.5
    assert lab.flood(9) == 4


def test_downloads_for_old_keys_are_not_limited_and_do_not_count() -> None:
    lab = Lab(keys_ttl=timedelta(seconds=8))
    for lab.now in (0, 9, 18, 27, 36, 45):
        assert lab.check(GOOD)["email"] == CALLER
    assert lab.downloads == 6
    assert lab.flood(9) == 5
    lab.now = 54  # the limit is used up, but the keys are too old
    assert lab.check(GOOD)["email"] == CALLER and lab.downloads == 12


def test_downloads_without_any_keys_are_not_limited() -> None:
    lab = Lab(status=500)
    for _ in range(8):
        with pytest.raises(OidcRefused) as err:
            lab.check(GOOD)
        assert err.value.status == 503
    assert lab.downloads == 8
    lab.status = 200
    assert lab.check(GOOD)["email"] == CALLER


def test_threads_share_the_limit() -> None:
    lab = Lab(pause=lambda: threading.Event().wait(0.01))
    lab.check(GOOD)
    tokens, start, seen = [_bearer(f"t{i}") for i in range(16)], threading.Barrier(16), []

    def work(token: Any) -> None:
        start.wait(10)
        try:
            lab.verifier.verify(token)
        except Exception as e:
            seen.append(type(e))

    threads = [threading.Thread(target=work, args=(t,)) for t in tokens]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert seen == [OidcRefused] * 16 and lab.downloads <= 6


def test_requests_at_the_same_time_share_the_limit() -> None:
    lab = Lab()
    lab.check(GOOD)
    tokens = [_bearer(f"t{i}") for i in range(16)]

    async def go() -> Any:
        return await asyncio.gather(*(lab.verifier.averify(t) for t in tokens), return_exceptions=True)

    assert [type(e) for e in asyncio.run(go())] == [OidcRefused] * 16 and lab.downloads <= 6
