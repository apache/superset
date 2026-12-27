# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
import ipaddress
import subprocess
import sys
import textwrap
from unittest.mock import MagicMock, patch

import pytest

from superset.utils.network import (
    get_ssrf_safe_requester,
    is_safe_host,
    is_safe_ip,
    PeerValidatingHTTPAdapter,
    SSRFProtectionError,
)


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        # Public → safe
        ("93.184.216.34", True),
        ("8.8.8.8", True),
        ("2606:2800:220:1:248:1893:25c8:1946", True),
        # Loopback → unsafe
        ("127.0.0.1", False),
        ("::1", False),
        # RFC-1918 private ranges → unsafe
        ("10.0.0.1", False),
        ("172.16.0.1", False),
        ("192.168.0.1", False),
        # Link-local / IMDS → unsafe
        ("169.254.169.254", False),
        # CGNAT (RFC 6598) → unsafe
        ("100.100.100.200", False),
        # Multicast → unsafe, despite ip.is_global being True for these
        ("224.0.0.1", False),
        ("ff02::1", False),
        # IPv4-mapped IPv6 → unwrapped and checked against IPv4 ranges
        ("::ffff:127.0.0.1", False),
        ("::ffff:8.8.8.8", True),
    ],
)
def test_is_safe_ip(ip: str, expected: bool) -> None:
    """`is_safe_ip` must classify individual addresses directly, independent
    of hostname resolution."""
    assert is_safe_ip(ipaddress.ip_address(ip)) is expected


@pytest.mark.parametrize(
    ("resolved_ip", "expected"),
    [
        # Public IPs → safe
        ("93.184.216.34", True),  # example.com
        ("8.8.8.8", True),  # Google DNS
        ("2606:2800:220:1:248:1893:25c8:1946", True),  # example.com IPv6
        # Loopback → unsafe
        ("127.0.0.1", False),
        ("::1", False),
        # RFC-1918 private ranges → unsafe
        ("10.0.0.1", False),
        ("10.255.255.255", False),
        ("172.16.0.1", False),
        ("172.31.255.255", False),
        ("192.168.0.1", False),
        ("192.168.255.255", False),
        # Link-local / IMDS → unsafe
        ("169.254.169.254", False),  # AWS/GCP/Azure metadata
        ("169.254.0.1", False),
        # 0.0.0.0/8 → unsafe
        ("0.0.0.1", False),
        # IPv4 multicast (224.0.0.0/4) → unsafe; ip.is_global returns True for
        # multicast in Python, so the explicit blocklist entry is the only guard.
        ("224.0.0.1", False),
        ("239.255.255.255", False),
        # IPv6 private → unsafe
        ("fc00::1", False),
        ("fe80::1", False),
        # IPv6 multicast (ff00::/8) → unsafe
        ("ff02::1", False),
        ("ff0e::1", False),
    ],
)
def test_is_safe_host_ip_classification(resolved_ip: str, expected: bool) -> None:
    """Hosts resolving to private/internal IPs must be rejected."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[(None, None, None, None, (resolved_ip, 0))],
    ):
        assert is_safe_host("any-hostname") is expected


def test_is_safe_host_unresolvable_returns_false() -> None:
    """Unresolvable hostnames must return False (fail-closed)."""
    import socket

    with patch(
        "superset.utils.network.socket.getaddrinfo",
        side_effect=socket.gaierror("Name or service not known"),
    ):
        assert is_safe_host("nonexistent.invalid") is False


def test_is_safe_host_empty_results_returns_false() -> None:
    """An empty getaddrinfo result must return False (fail-closed)."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[],
    ):
        assert is_safe_host("empty-result.example.com") is False


def test_is_safe_host_malformed_sockaddr_returns_false() -> None:
    """A sockaddr that cannot be parsed as an IP address must return False."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[(None, None, None, None, ("not-an-ip", 0))],
    ):
        assert is_safe_host("malformed") is False


def test_is_safe_host_rejects_if_any_ip_is_private() -> None:
    """A hostname that resolves to both a public and a private IP (split-DNS
    or multi-homed host) must be rejected — all resolved IPs must be safe."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[
            (None, None, None, None, ("8.8.8.8", 0)),
            (None, None, None, None, ("10.0.0.1", 0)),  # private — must fail
        ],
    ):
        assert is_safe_host("dual-homed.example.com") is False


@pytest.mark.parametrize(
    "mapped_ip",
    [
        "::ffff:127.0.0.1",  # loopback via IPv4-mapped IPv6
        "::ffff:10.0.0.1",  # RFC-1918 via IPv4-mapped IPv6
        "::ffff:169.254.169.254",  # link-local via IPv4-mapped IPv6
    ],
)
def test_is_safe_host_rejects_ipv4_mapped_ipv6(mapped_ip: str) -> None:
    """IPv4-mapped IPv6 addresses must be unwrapped and checked against the
    IPv4 unsafe networks — not treated as safe IPv6 addresses."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[(None, None, None, None, (mapped_ip, 0, 0, 0))],
    ):
        assert is_safe_host("mapped") is False


def test_is_safe_host_rejects_cgnat_range() -> None:
    """100.64.0.0/10 (RFC 6598 shared address space) must be rejected."""
    with patch(
        "superset.utils.network.socket.getaddrinfo",
        return_value=[(None, None, None, None, ("100.100.100.200", 0))],
    ):
        assert is_safe_host("cgnat-host") is False


def test_peer_validating_connection_blocks_rebound_peer() -> None:
    """
    A hostname that passes ``is_safe_host`` at validation time and then
    re-resolves to an internal address by the time the connection is opened
    (DNS rebinding) must be rejected before any request bytes are sent --
    mirrors the equivalent test for webhook dispatch and dataset-import
    data-URI fetches, which use the same pattern.
    """
    from urllib3.connection import HTTPConnection

    from superset.utils.network import _PeerValidatingHTTPConnection

    sock = MagicMock()
    sock.getpeername.return_value = ("169.254.169.254", 80)

    with patch.object(
        HTTPConnection, "connect", lambda self: setattr(self, "sock", sock)
    ):
        conn = _PeerValidatingHTTPConnection("rebinder.example.com")
        with pytest.raises(SSRFProtectionError):
            conn.connect()


def test_peer_validating_connection_allows_public_peer() -> None:
    """A connection whose actual peer resolves to a public address is
    allowed through unmodified."""
    from urllib3.connection import HTTPConnection

    from superset.utils.network import _PeerValidatingHTTPConnection

    sock = MagicMock()
    sock.getpeername.return_value = ("93.184.216.34", 80)  # example.com, public

    with patch.object(
        HTTPConnection, "connect", lambda self: setattr(self, "sock", sock)
    ):
        conn = _PeerValidatingHTTPConnection("example.com")
        conn.connect()  # should not raise


def test_get_ssrf_safe_requester_returns_plain_requests_when_allowed() -> None:
    """
    With ``allow_unsafe_hosts=True`` (an explicit, documented operator
    opt-in), the plain ``requests`` module is returned -- no peer pinning.
    """
    import requests

    assert get_ssrf_safe_requester(allow_unsafe_hosts=True) is requests


def test_get_ssrf_safe_requester_ignores_environment_proxies() -> None:
    """
    An environment proxy would route the request through a ProxyManager whose
    pools bypass the peer-validating connection classes (and whose peer is the
    proxy, not the target), leaving the rebinding check inactive -- so the
    protected session must not honour HTTP(S)_PROXY.
    """
    assert get_ssrf_safe_requester().trust_env is False


def test_get_ssrf_safe_requester_pins_peer_by_default() -> None:
    """
    By default, ``get_ssrf_safe_requester`` returns a session whose adapters
    validate the connected peer address rather than the plain ``requests``
    module.
    """
    requester = get_ssrf_safe_requester()
    assert isinstance(requester.get_adapter("http://x/"), PeerValidatingHTTPAdapter)
    assert isinstance(requester.get_adapter("https://x/"), PeerValidatingHTTPAdapter)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("0.0.0.1", False),
        ("255.255.255.255", False),
        ("64:ff9b::7f00:1", False),
        ("64:ff9b::a9fe:a9fe", False),
        ("64:ff9b::808:808", True),
        ("64:ff9b:1::808:808", False),
        ("::127.0.0.1", False),
        ("::8.8.8.8", False),
        ("2002:7f00:1::1", False),
        ("2002:0808:0808::1", False),
        ("2001:0:4136:e378:8000:63bf:3fff:fdd2", False),
    ],
)
def test_address_forms(address: str, expected: bool) -> None:
    """Pin the policy for each supported address representation."""
    assert is_safe_ip(ipaddress.ip_address(address)) is expected


def test_public_embedded_address_does_not_allow_6to4() -> None:
    """Public embedded IPv4 addresses do not enable this address form."""
    address: ipaddress.IPv6Address = ipaddress.IPv6Address("2002:808:808::1")
    assert address.sixtofour == ipaddress.IPv4Address("8.8.8.8")
    assert is_safe_ip(ipaddress.IPv4Address("8.8.8.8"))
    assert not is_safe_ip(address)


def test_public_resolution_deduplicates_and_rejects_any_unsafe_answer() -> None:
    from superset.utils.network import NonPublicAddressError, resolve_public_addresses

    answers: list[tuple[int, int, int, str, tuple[str, int]]] = [
        (2, 1, 6, "", ("8.8.8.8", 443))
    ] * 2
    with patch("superset.utils.network.socket.getaddrinfo", return_value=answers):
        assert resolve_public_addresses("fixture.test", 443, timeout=1) == ["8.8.8.8"]
    answers.append((2, 1, 6, "", ("127.0.0.1", 443)))
    with (
        patch("superset.utils.network.socket.getaddrinfo", return_value=answers),
        pytest.raises(NonPublicAddressError),
    ):
        resolve_public_addresses("fixture.test", 443, timeout=1)


def test_pinned_connection_does_not_repeat_dns_lookup() -> None:
    from contextvars import Token

    from superset.utils.network import (
        _PinnedHTTPSConnection,
        ConnectionDeadline,
        PROVIDER_DEADLINE,
    )

    bound: MagicMock = MagicMock()
    bound.remaining.return_value = 1
    connection: _PinnedHTTPSConnection = _PinnedHTTPSConnection("fixture.test", 443)
    assert connection._dns_host == "fixture.test"
    assert callable(connection._new_conn)
    with (
        patch(
            "superset.utils.network.socket.getaddrinfo",
            side_effect=[
                [(2, 1, 6, "", ("8.8.8.8", 443))],
                [(2, 1, 6, "", ("127.0.0.1", 443))],
            ],
        ) as resolve,
        patch("superset.utils.network._connect_address") as connect,
    ):
        token: Token[ConnectionDeadline | None] = PROVIDER_DEADLINE.set(bound)
        try:
            assert connection._new_conn() is connect.return_value
        finally:
            PROVIDER_DEADLINE.reset(token)
    resolve.assert_called_once()
    connect.assert_called_once_with(("8.8.8.8", 443), 1, connection.socket_options)
    bound.watch.assert_called_once_with(connect.return_value)
    assert (
        connection.host == "fixture.test"
    )  # Original hostname remains available to TLS.


def test_failed_socket_registration_closes_connected_socket() -> None:
    from contextvars import Token

    from urllib3.exceptions import NewConnectionError

    from superset.utils.network import (
        _PinnedHTTPSConnection,
        ConnectionDeadline,
        PROVIDER_DEADLINE,
    )

    bound: MagicMock = MagicMock()
    bound.remaining.return_value = 1
    bound.watch.side_effect = OSError("descriptor limit")
    connection: _PinnedHTTPSConnection = _PinnedHTTPSConnection("fixture.test", 443)
    with (
        patch("superset.utils.network._resolve_addresses", return_value=["8.8.8.8"]),
        patch("superset.utils.network._connect_address") as connect,
    ):
        token: Token[ConnectionDeadline | None] = PROVIDER_DEADLINE.set(bound)
        try:
            with pytest.raises(NewConnectionError):
                connection._new_conn()
        finally:
            PROVIDER_DEADLINE.reset(token)
        connect.return_value.close.assert_called_once()


def test_empty_resolution_fails_without_connecting() -> None:
    from superset.utils.network import resolve_public_addresses

    with (
        patch("superset.utils.network.socket.getaddrinfo", return_value=[]),
        patch("superset.utils.network._connect_address") as connect,
    ):
        with pytest.raises(OSError, match="No destination address"):
            resolve_public_addresses("fixture.test", 443, timeout=1)
        connect.assert_not_called()


@pytest.mark.parametrize("option_fails", [False, True])
def test_pinned_connect_applies_socket_options_before_connect(
    option_fails: bool,
) -> None:
    import socket

    from superset.utils.network import _connect_address

    with patch("superset.utils.network.socket.socket") as factory:
        sock: MagicMock = factory.return_value
        if option_fails:
            sock.setsockopt.side_effect = OSError("option rejected")
            with pytest.raises(OSError, match="option rejected"):
                _connect_address(
                    ("127.0.0.1", 443), 1, [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)]
                )
            sock.connect.assert_not_called()
            sock.close.assert_called_once()
        else:
            assert (
                _connect_address(
                    ("127.0.0.1", 443), 1, [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)]
                )
                is sock
            )
            assert [call[0] for call in sock.mock_calls] == [
                "settimeout",
                "setsockopt",
                "connect",
            ]
            sock.setsockopt.assert_called_once_with(
                socket.IPPROTO_TCP, socket.TCP_NODELAY, 1
            )


def test_resolver_bounds_timed_out_queued_submissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeouts retain their slots until workers drain the submitted lookups.

    One lookup is held inside getaddrinfo and a second waits behind it in the
    queue. Both callers time out, and neither slot comes back until the test
    releases the worker. The test waits for the worker to enter getaddrinfo;
    each slot-holding lookup gets a generous 0.5 s to start, not 10 ms.
    """
    from concurrent.futures import Future, ThreadPoolExecutor
    from threading import BoundedSemaphore, Event

    from superset.utils import network

    entered: Event = Event()
    release: Event = Event()
    slots: BoundedSemaphore = BoundedSemaphore(2)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots, raising=False)

    def resolve(*args: object) -> list[tuple[None, None, None, None, tuple[str, int]]]:
        entered.set()
        release.wait(30)  # Watchdog only: the test sets release itself.
        return [(None, None, None, None, ("8.8.8.8", 443))]

    monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
    executor: ThreadPoolExecutor
    caller: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor, ThreadPoolExecutor(1) as caller:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        submit: MagicMock
        with patch.object(executor, "submit", wraps=executor.submit) as submit:
            try:
                running: Future[list[str]] = caller.submit(
                    network.resolve_public_addresses, "fixture.test", 443, timeout=0.5
                )
                assert entered.wait(5)  # The only worker is busy resolving.
                # Queued behind the running lookup, then abandoned by its caller.
                with pytest.raises(TimeoutError):
                    network.resolve_public_addresses("fixture.test", 443, timeout=0.5)
                _attempt: int
                for _attempt in range(8):
                    with pytest.raises(TimeoutError, match="capacity exhausted"):
                        network.resolve_public_addresses(
                            "fixture.test", 443, timeout=0.01
                        )
                # The running lookup's caller times out too, still in getaddrinfo.
                assert isinstance(running.exception(timeout=5), TimeoutError)
                assert submit.call_count == 2
                # Both callers have given up; their lookups still hold the slots.
                assert not slots.acquire(blocking=False)
            finally:
                release.set()
        executor.shutdown(wait=True)
    # Completion, not the caller timeout, returned both slots.
    assert slots.acquire(blocking=False)
    assert slots.acquire(blocking=False)
    assert not slots.acquire(blocking=False)
    slots.release()
    slots.release()


def test_resolver_submission_failure_returns_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An executor refusing submission must not strand an admission slot."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore

    from superset.utils import network

    slots: BoundedSemaphore = BoundedSemaphore(1)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        executor.shutdown(wait=True)
    monkeypatch.setattr(network, "_RESOLVER", executor)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    with pytest.raises(RuntimeError, match="cannot schedule"):
        network.resolve_public_addresses("fixture.test", 443, timeout=1)
    assert slots.acquire(blocking=False)
    slots.release()


_PUBLIC_ANSWER: list[tuple[None, None, None, None, tuple[str, int]]] = [
    (None, None, None, None, ("8.8.8.8", 443))
]


def test_full_resolver_waits_for_a_slot_within_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup that finds every slot busy proceeds once one frees in time."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore, Timer

    from superset.utils import network

    slots: BoundedSemaphore = BoundedSemaphore(1)
    assert slots.acquire(blocking=False)  # Another lookup holds the only slot.
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *args: _PUBLIC_ANSWER)
    freed: Timer = Timer(0.1, slots.release)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        freed.start()
        try:
            assert network.resolve_public_addresses("fixture.test", 443, timeout=5) == [
                "8.8.8.8"
            ]
        finally:
            freed.join()
    # The waiting lookup's own slot came back when its worker finished.
    assert slots.acquire(blocking=False)
    slots.release()


def test_full_resolver_times_out_at_the_deadline_without_a_free_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Waiting for capacity ends at the caller's deadline, never later."""
    import time
    from threading import BoundedSemaphore

    from superset.utils import network

    slots: BoundedSemaphore = BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    resolve: MagicMock = MagicMock(return_value=_PUBLIC_ANSWER)
    monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
    start: float = time.monotonic()
    with pytest.raises(TimeoutError):
        network.resolve_public_addresses("fixture.test", 443, timeout=0.2)
    elapsed: float = time.monotonic() - start
    assert 0.15 <= elapsed < 2.0
    resolve.assert_not_called()
    # The held slot is still the only one taken; nothing leaked or was added.
    assert not slots.acquire(blocking=False)
    slots.release()
    assert slots.acquire(blocking=False)
    slots.release()


def test_waiting_for_a_slot_and_the_lookup_share_one_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Time spent waiting for capacity is not given back to the lookup."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore, Event, Timer

    from superset.utils import network

    started: Event = Event()
    finish: Event = Event()
    slots: BoundedSemaphore = BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)

    def slow_resolve(*args: object) -> object:
        started.set()
        assert finish.wait(10)
        return _PUBLIC_ANSWER

    monkeypatch.setattr(network.socket, "getaddrinfo", slow_resolve)
    freed: Timer = Timer(0.8, slots.release)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        freed.start()
        start: float = time.monotonic()
        try:
            with pytest.raises(TimeoutError):
                network.resolve_public_addresses("fixture.test", 443, timeout=2.0)
            elapsed: float = time.monotonic() - start
        finally:
            finish.set()
            freed.join()
    # The lookup really ran after waiting, so the shared deadline was exercised.
    assert started.is_set()
    # A per-stage timeout would allow 0.8 s wait + 2.0 s lookup = 2.8 s.
    assert 1.9 <= elapsed < 2.6
    assert slots.acquire(blocking=False)
    slots.release()


def test_lookup_errors_return_their_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore

    from superset.utils import network

    def fail(*args: object) -> object:
        raise socket.gaierror(socket.EAI_NONAME, "no such host")

    slots: BoundedSemaphore = BoundedSemaphore(1)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    monkeypatch.setattr(network.socket, "getaddrinfo", fail)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        _attempt: int
        for _attempt in range(3):
            with pytest.raises(socket.gaierror):
                network.resolve_public_addresses("fixture.test", 443, timeout=1)
    assert slots.acquire(blocking=False)
    slots.release()


def test_interrupted_slot_holder_returns_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exception after admission but before submission frees the slot."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore

    from superset.utils import network

    class Interrupted(BaseException):
        pass

    slots: BoundedSemaphore = BoundedSemaphore(1)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        with (
            patch.object(executor, "submit", side_effect=Interrupted),
            pytest.raises(Interrupted),
        ):
            network.resolve_public_addresses("fixture.test", 443, timeout=1)
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.parametrize(
    ("timeout", "max_wait"),
    [
        (0.3, 0.21),  # Some budget is left: wait only for that.
        (0.05, 0.0),  # Setup used it all: never pass a negative wait.
    ],
)
def test_slot_wait_uses_only_the_budget_left_after_setup(
    monkeypatch: pytest.MonkeyPatch, timeout: float, max_wait: float
) -> None:
    """Time spent before waiting for a slot comes out of the caller's budget."""
    import time
    from threading import BoundedSemaphore

    from superset.utils import network

    class SlowLock:
        def __enter__(self) -> None:
            time.sleep(0.1)  # Setup under the resolver lock takes a while.

        def __exit__(self, *args: object) -> None:
            return None

    waits: list[float | None] = []

    class FullSlots(BoundedSemaphore):
        def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
            waits.append(timeout)
            return False

    monkeypatch.setattr(network, "_RESOLVER_LOCK", SlowLock())
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", FullSlots(1))
    with pytest.raises(TimeoutError):
        network.resolve_public_addresses("fixture.test", 443, timeout=timeout)
    assert len(waits) == 1
    assert waits[0] is not None
    assert 0 <= waits[0] <= max_wait


def test_slot_won_after_the_deadline_is_returned_unused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admission that arrives too late never starts a lookup or keeps a slot."""
    import time
    from threading import BoundedSemaphore

    from superset.utils import network

    class LateSlots(BoundedSemaphore):
        def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
            granted: bool = super().acquire(blocking=False)
            time.sleep(0.15)  # The grant lands after the caller's deadline.
            return granted

    slots: LateSlots = LateSlots(1)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    resolve: MagicMock = MagicMock(return_value=_PUBLIC_ANSWER)
    monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
    with pytest.raises(TimeoutError):
        network.resolve_public_addresses("fixture.test", 443, timeout=0.1)
    resolve.assert_not_called()
    assert BoundedSemaphore.acquire(slots, blocking=False)
    slots.release()


def test_work_queued_by_a_failed_submission_never_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """submit() can queue work and then fail; that work must not run uncounted."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore

    from superset.utils import network

    class ThreadStartFails(ThreadPoolExecutor):
        """
        submit() queues the work item, then starting a worker thread fails.

        Relies on CPython's ThreadPoolExecutor queueing before it calls the
        private _adjust_thread_count(); there is no public seam for this.
        """

        failing: bool = True

        def _adjust_thread_count(self) -> None:
            if self.failing:
                raise RuntimeError("can't start new thread")
            super()._adjust_thread_count()

    slots: BoundedSemaphore = BoundedSemaphore(1)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    resolve: MagicMock = MagicMock(return_value=_PUBLIC_ANSWER)
    monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
    executor: ThreadStartFails
    with ThreadStartFails(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        _attempt: int
        for _attempt in range(3):
            with pytest.raises(RuntimeError, match="new thread"):
                network.resolve_public_addresses("fixture.test", 443, timeout=5)
        assert slots.acquire(blocking=False)  # Each failure returned its slot.
        slots.release()
        executor.failing = False
        assert network.resolve_public_addresses("fixture.test", 443, timeout=5) == [
            "8.8.8.8"
        ]
    # The worker drained the three abandoned items too, without resolving them.
    assert resolve.call_count == 1
    assert slots.acquire(blocking=False)
    slots.release()


def test_failed_submission_leaves_a_running_lookup_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If an idle worker starts the lookup before submit() fails, it keeps the slot."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore, Event

    from superset.utils import network

    running: Event = Event()
    finish: Event = Event()

    def resolve(*args: object) -> object:
        running.set()
        assert finish.wait(5)
        return _PUBLIC_ANSWER

    class FailsAfterWorkerStarts(ThreadPoolExecutor):
        failing: bool = False

        def _adjust_thread_count(self) -> None:
            if self.failing:
                assert running.wait(5)  # The existing idle worker took the item.
                raise RuntimeError("can't start new thread")
            super()._adjust_thread_count()

    slots: BoundedSemaphore = BoundedSemaphore(2)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    executor: FailsAfterWorkerStarts
    with FailsAfterWorkerStarts(2) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        monkeypatch.setattr(network.socket, "getaddrinfo", lambda *a: _PUBLIC_ANSWER)
        # Start one idle worker; the pool may then add a second on next submit.
        assert network.resolve_public_addresses("fixture.test", 443, timeout=5)
        monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
        executor.failing = True
        with pytest.raises(RuntimeError, match="new thread"):
            network.resolve_public_addresses("fixture.test", 443, timeout=5)
        # The running lookup still holds its slot: only one is free.
        assert slots.acquire(blocking=False)
        assert not slots.acquire(blocking=False)
        slots.release()
        finish.set()
    # Once it finished, both slots are back and none was returned twice.
    assert slots.acquire(blocking=False)
    assert slots.acquire(blocking=False)
    slots.release()
    slots.release()


def test_resolver_lock_is_not_held_while_submitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    submit() may start a worker thread, which yields to the hub under gevent.

    A native lock (built before monkey-patching, e.g. with preload_app) held
    across that yield blocks the whole gevent worker.
    """
    from concurrent.futures import Future, ThreadPoolExecutor
    from threading import BoundedSemaphore
    from typing import Any

    from superset.utils import network

    held: list[bool] = []

    class Probe(ThreadPoolExecutor):
        def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
            held.append(network._RESOLVER_LOCK.locked())
            return super().submit(fn, *args, **kwargs)

    monkeypatch.setattr(network, "_RESOLVER_SLOTS", BoundedSemaphore(1))
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *args: _PUBLIC_ANSWER)
    executor: Probe
    with Probe(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        assert network.resolve_public_addresses("fixture.test", 443, timeout=5) == [
            "8.8.8.8"
        ]
    assert held == [False]


def test_fork_reset_leaves_resolver_slots_to_first_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    gunicorn forks, then the gevent worker monkey-patches threading.

    Slots built in the fork hook would predate the patch, so the hook leaves
    them unset and the first lookup builds them.
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore

    from superset.utils import network

    built: list[int] = []

    class Probe(BoundedSemaphore):
        def __init__(self, value: int) -> None:
            built.append(value)
            super().__init__(value)

    for name in ("_RESOLVER", "_RESOLVER_LOCK", "_RESOLVER_SLOTS"):
        monkeypatch.setattr(network, name, getattr(network, name))
    monkeypatch.setattr(network, "BoundedSemaphore", Probe)
    network._reset_resolver_after_fork()
    assert network._RESOLVER_SLOTS is None
    assert built == []

    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *args: _PUBLIC_ANSWER)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        assert network.resolve_public_addresses("fixture.test", 443, timeout=5) == [
            "8.8.8.8"
        ]
    assert built == [network._RESOLVER_LIMIT]
    assert isinstance(network._RESOLVER_SLOTS, Probe)


def test_full_resolver_yields_to_slot_holders_under_gevent() -> None:
    """
    A lookup waiting for a slot must not block the gevent worker's OS thread.

    The module is imported and the fork hook runs before monkey-patching, as
    under gunicorn; the greenlet holding the last slot must still get to
    release it while another lookup waits for one. A native lock here would
    block until the deadline instead.
    """
    pytest.importorskip("gevent")
    script: str = textwrap.dedent("""
        from superset.utils import network

        network._reset_resolver_after_fork()

        from gevent import monkey

        monkey.patch_all()

        import gevent

        assert network._resolve_addresses(
            "127.0.0.1", 443, 1, public_only=False
        ) == ["127.0.0.1"]
        slots = network._RESOLVER_SLOTS
        for _ in range(network._RESOLVER_LIMIT):
            assert slots.acquire(blocking=False)

        def release_later():
            gevent.sleep(0.1)
            slots.release()

        gevent.spawn(release_later)
        assert network._resolve_addresses(
            "127.0.0.1", 443, 3, public_only=False
        ) == ["127.0.0.1"]
    """)
    result: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603 -- fixed local test script, no external input
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_queued_lookup_past_its_deadline_never_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup a worker reaches only after its caller gave up skips resolution."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import BoundedSemaphore, Event, Thread

    from superset.utils import network

    running: Event = Event()
    finish: Event = Event()
    resolved: list[object] = []

    def resolve(host: object, *args: object) -> object:
        resolved.append(host)
        running.set()
        assert finish.wait(5)
        return _PUBLIC_ANSWER

    slots: BoundedSemaphore = BoundedSemaphore(2)
    monkeypatch.setattr(network, "_RESOLVER_SLOTS", slots)
    monkeypatch.setattr(network.socket, "getaddrinfo", resolve)
    executor: ThreadPoolExecutor
    with ThreadPoolExecutor(1) as executor:
        monkeypatch.setattr(network, "_RESOLVER", executor)
        # Occupy the only worker so the next lookup waits in the queue.
        busy: Thread = Thread(
            target=network.resolve_public_addresses,
            args=("busy.test", 443),
            kwargs={"timeout": 5},
        )
        busy.start()
        try:
            assert running.wait(5)
            with pytest.raises(TimeoutError):
                network.resolve_public_addresses("expired.test", 443, timeout=0.05)
            # The item was queued and still holds its slot, so the worker's
            # own deadline check is what decides it.
            assert not slots.acquire(blocking=False)
        finally:
            finish.set()
            busy.join(5)
    # The worker drained the expired item without resolving it, and its slot
    # came back with the busy lookup's.
    assert resolved == ["busy.test"]
    assert slots.acquire(blocking=False)
    assert slots.acquire(blocking=False)
    slots.release()
    slots.release()
