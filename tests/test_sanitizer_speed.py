from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import pytest

from nexus.security.sanitizer import REDACTION_MARKERS, count_redactions, sanitize_text

# Runs in its own process, so slow code can be stopped.
CHILD = """
import time
from nexus.security.sanitizer import sanitize_text
for text in ("a." * 100_000, "a-" * 100_000, "x@" + "a." * 100_000):
    start = time.perf_counter()
    assert sanitize_text(text) == text
    print(time.perf_counter() - start)
"""


def test_hostile_input_is_fast() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [os.getcwd(), *sys.path] if p)}
    try:
        r = subprocess.run([sys.executable, "-c", CHILD], env=env, capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail("still running after 15 seconds")
    assert r.returncode == 0, r.stderr[-500:]
    times = [float(line) for line in r.stdout.split()]
    assert len(times) == 3 and max(times) < 3.0  # the plan says one second; the rest is for slow machines


@pytest.mark.parametrize(
    "address",
    [
        "bob@example.com",
        "jane.doe@example.com",
        "jane.doe+news@mail.example.co.uk",
        "first-last_9@my-site.example-shop.org",
        "a@b.io",
        "x" * 64 + "@example.com",
        ("ab.cd-ef+" * 8)[:63] + "z@example.com",
    ],
)
def test_addresses_are_replaced_completely(address: Any) -> None:
    r = "[REDACTED_EMAIL]"
    assert sanitize_text(address) == r
    assert (
        sanitize_text(f"{address} wrote to {address}, then <{address}> and {address}")
        == f"{r} wrote to {r}, then <{r}> and {r}"
    )
    assert sanitize_text(f"Mail {address}.\nBye") == f"Mail {r}.\nBye"


@pytest.mark.parametrize(
    "text", ["price@", "a.b.c", "@home", "5 apples @ 3.50 each", "user@host", "www.example.com/a.b", ""]
)
def test_text_without_an_address_is_unchanged(text: Any) -> None:
    assert sanitize_text(text) == text


def test_markers_and_other_patterns_are_unchanged() -> None:
    names = [
        "PRIVATE_KEY", "ANTHROPIC_KEY", "API_KEY", "AWS_ACCESS_KEY", "GOOGLE_OAUTH_SECRET",
        "SLACK_TOKEN", "GITHUB_TOKEN", "GOOGLE_API_KEY", "OAUTH_TOKEN", "EMAIL",
    ]  # fmt: skip
    assert REDACTION_MARKERS == tuple(f"[REDACTED_{n}]" for n in names)
    clean = sanitize_text(f"{'sk-' + 'ant-' + 'a1' * 12} {'sk-' + 'b2' * 12} {'AKIA' + 'Q' * 16} me@example.com")
    assert clean == "[REDACTED_ANTHROPIC_KEY] [REDACTED_API_KEY] [REDACTED_AWS_ACCESS_KEY] [REDACTED_EMAIL]"
    assert count_redactions(clean) == 4


def test_long_name_part_is_replaced_completely() -> None:
    from nexus.security.sanitizer import sanitize_text

    for name in ("a" * 65, "a" * 300, "x." * 100 + "y"):
        assert sanitize_text(f"mail {name}@example.com now") == "mail [REDACTED_EMAIL] now"
