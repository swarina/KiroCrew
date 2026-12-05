"""Throwaway probe for #43656. Not for the PR."""
from __future__ import annotations

import select
import socket
import struct
import time

import pytest
from test_remote_git_proxy_serve import WAIT, proxy  # noqa: F401

from kiro_crew.remote_session import git_proxy
from kiro_crew.testing.wait import wait_until

WINDOW = git_proxy.UPLOAD_WINDOW
LOG: list[str] = []


def _note(msg):
    LOG.append(f"{time.monotonic():.3f} {msg}")


@pytest.mark.parametrize("park_first", [False, True], ids=["as_in_main", "park_first"])
def test_probe(proxy, monkeypatch, park_first):  # noqa: F811
    monkeypatch.setattr(git_proxy, "CREDIT_POLL_SECS", 0.05)
    real_alive = git_proxy.Handler._client_alive
    state = {"calls": 0, "last": None}

    def spy(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            peek = None
            if readable:
                try:
                    peek = len(self.connection.recv(1, socket.MSG_PEEK))
                except OSError as exc:
                    peek = type(exc).__name__
            seen = (bool(readable), peek)
        except (OSError, ValueError) as exc:
            seen = ("select:" + type(exc).__name__, None)
        result = real_alive(self)
        state["calls"] += 1
        if (seen, result) != state["last"]:
            _note(f"alive call {state['calls']}: readable={seen[0]} peek={seen[1]} -> {result}")
            state["last"] = (seen, result)
        return result

    monkeypatch.setattr(git_proxy.Handler, "_client_alive", spy)
    calls = {"entered": 0, "returned": 0}
    real_wc = proxy.gateway.wait_credit

    def counted(rid, alive):
        calls["entered"] += 1
        try:
            real_wc(rid, alive)
        finally:
            calls["returned"] += 1
            _note(f"wait_credit returned ({calls['returned']})")

    monkeypatch.setattr(proxy.gateway, "wait_credit", counted)

    size = git_proxy.CHUNK * (WINDOW + 4)
    conn = socket.create_connection(("127.0.0.1", proxy.port), timeout=WAIT)
    try:
        head = (
            "POST /github.com/o/r/git-receive-pack HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{proxy.port}\r\n"
            f"Authorization: Bearer {'ab' * 32}\r\n"
            f"Content-Length: {size}\r\n\r\n"
        )
        conn.sendall(head.encode() + b"p" * (git_proxy.CHUNK * (WINDOW + 1)))
        req, *_ = [proxy.out.next() for _ in range(1 + WINDOW)]
        _note(f"frames in; waits entered={calls['entered']} returned={calls['returned']}")
        if park_first:
            wait_until(
                lambda: calls["entered"] == WINDOW + 1 and calls["returned"] == WINDOW,
                describe=lambda: f"credit waits: {calls}",
            )
            _note("parked")
    finally:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()
        _note("reset sent")
    try:
        got = proxy.out.next()
        _note(f"next frame: {got}")
        assert got == {"t": "cancel", "id": req["id"]}
    finally:
        print("\n".join(LOG))
