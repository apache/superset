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
import os
import platform
import socket
import subprocess
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from threading import BoundedSemaphore, Lock
from typing import Any, Protocol

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError

# Networks that must never be reached via user-supplied hostnames.
# Includes loopback, RFC-1918 private ranges, link-local (covers cloud
# metadata endpoints such as 169.254.169.254), shared address space
# (RFC 6598, 100.64.0.0/10), multicast (ip.is_global returns True for
# multicast addresses in Python, so explicit blocking is required), and
# IPv6 equivalents.
_SSRF_UNSAFE_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),  # IPv4 multicast — is_global is True in Python
    ipaddress.ip_network("::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("2001::/32"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),  # IPv6 multicast
)

_NAT64: ipaddress.IPv6Network = ipaddress.IPv6Network("64:ff9b::/96")

PORT_TIMEOUT = 5
PING_TIMEOUT = 5


class SSRFProtectionError(ConnectionError):
    """
    Raised when an outbound request's connected peer is not a public,
    globally-routable address. Subclasses ``ConnectionError`` so it's
    already covered by any caller that catches connection failures broadly
    (and, when raised from within an active ``requests``/``urllib3``
    connection attempt, surfaces to callers as a
    ``requests.exceptions.ConnectionError``, since ``requests`` wraps
    whatever a connection class raises during ``connect()``).
    """


def _raise_for_unsafe_peer(conn: HTTPConnection) -> None:
    """
    Validate that a connection's actual peer is publicly routable.

    An upfront ``is_safe_host`` check resolves and validates the hostname
    once, ahead of time; the connection opened here is resolved
    independently and may reach a different address (DNS rebinding via a
    low-TTL record), so the check has to be repeated against the address
    actually connected to.
    """
    sock = conn.sock
    if sock is None:
        return
    peer = sock.getpeername()[0]
    if not is_safe_ip(ipaddress.ip_address(peer)):
        raise SSRFProtectionError("Request target host is not allowed.")


class _PeerValidatingHTTPConnection(HTTPConnection):
    """HTTP connection that validates the peer address on connect."""

    def connect(self) -> None:
        super().connect()
        _raise_for_unsafe_peer(self)


class _PeerValidatingHTTPSConnection(HTTPSConnection):
    """HTTPS connection that validates the peer address after the handshake."""

    def connect(self) -> None:
        super().connect()
        _raise_for_unsafe_peer(self)


class _PeerValidatingHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _PeerValidatingHTTPConnection


class _PeerValidatingHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PeerValidatingHTTPSConnection


class PeerValidatingHTTPAdapter(HTTPAdapter):
    """
    Transport adapter that routes requests through connection classes which
    validate the connected peer address, closing the TOCTOU window between
    an upfront ``is_safe_host`` check and the connection ``send()`` actually
    opens.

    Mirrors the peer-validation approach already used for webhook alert/
    report dispatch (``superset.reports.notifications.webhook``) and
    dataset-import data URIs
    (``superset.commands.dataset.importers.v1.utils``); factored out here so
    other outbound-request call sites (e.g. OAuth2 token/authorization
    endpoints) can reuse it instead of re-implementing it.
    """

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        # Assign a new dict rather than mutating the manager's dict in
        # place -- the attribute otherwise aliases urllib3's module-global
        # default scheme-to-pool-class mapping.
        self.poolmanager.pool_classes_by_scheme = {
            "http": _PeerValidatingHTTPConnectionPool,
            "https": _PeerValidatingHTTPSConnectionPool,
        }


def get_ssrf_safe_requester(allow_unsafe_hosts: bool = False) -> Any:
    """
    Return a ``requests``-compatible object (the ``requests`` module, or a
    ``Session``) for making an outbound request to a host that isn't fully
    operator-controlled.

    The returned session's transport re-validates the actually-connected
    peer address on every request, closing the TOCTOU window an upfront
    ``is_safe_host`` check alone leaves open. Pass ``allow_unsafe_hosts=True``
    for deployments that intentionally target internal hosts (the caller is
    still expected to have made that an explicit, documented opt-in).
    """
    if allow_unsafe_hosts:
        return requests
    session = requests.Session()
    # Ignore HTTP(S)_PROXY / NO_PROXY from the environment. A proxied request
    # goes through Requests' separately built ProxyManager, whose pools never
    # use the peer-validating connection classes installed below -- and the
    # peer we'd see there is the proxy itself, not the target -- so the
    # rebinding check would be silently inactive. Deployments that must route
    # these calls through a proxy opt in via ``allow_unsafe_hosts`` (which
    # returns the plain ``requests`` module and honours the environment).
    session.trust_env = False
    adapter = PeerValidatingHTTPAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def is_safe_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """
    Return True if a single IP address is public and globally routable.

    IPv4-mapped IPv6 addresses and addresses in the well-known NAT64 prefix
    ``64:ff9b::/96`` are checked using their embedded IPv4 address and refused
    when that address is unsafe. Local-use translation (``64:ff9b:1::/48``),
    IPv4-compatible (``::/96``), 6to4 and Teredo forms are refused outright.
    Operator-specific NAT64 prefixes are not detected: recognizing them
    requires knowledge of the operator's prefix configuration.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip.sixtofour:
            return False
    return ip.is_global and not any(ip in net for net in _SSRF_UNSAFE_NETWORKS)


def is_safe_host(host: str) -> bool:
    """
    Return True if ``host`` resolves exclusively to public, globally-routable
    IP addresses.

    Returns False if any resolved address falls within a private, loopback,
    link-local, or otherwise non-routable range.  An unresolvable host also
    returns False.

    Name resolution here is independent of the resolution performed when a
    connection is later opened, so callers that go on to fetch from ``host``
    should also validate the connected peer address (see ``is_safe_ip``).
    """
    try:
        results = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    if not results:
        return False
    for _, _, _, _, sockaddr in results:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            return False
        if not is_safe_ip(ip):
            return False
    return True


def is_port_open(host: str, port: int) -> bool:
    """
    Test if a given port in a host is open.
    """
    # pylint: disable=invalid-name
    for res in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        af, _, _, _, sockaddr = res
        s = socket.socket(af, socket.SOCK_STREAM)
        try:
            s.settimeout(PORT_TIMEOUT)
            s.connect(sockaddr)
            s.shutdown(socket.SHUT_RDWR)
            return True
        except OSError as _:
            continue
        finally:
            s.close()
    return False


def is_hostname_valid(host: str) -> bool:
    """
    Test if a given hostname can be resolved.
    """
    try:
        socket.getaddrinfo(host, None)
        return True
    except socket.gaierror:
        return False


def is_host_up(host: str) -> bool:
    """
    Ping a host to see if it's up.

    Note that if we don't get a response the host might still be up,
    since many firewalls block ICMP packets.
    """
    param = "-n" if platform.system().lower() == "windows" else "-c"
    command = ["ping", param, "1", host]
    try:
        output = subprocess.call(command, timeout=PING_TIMEOUT)  # noqa: S603
    except subprocess.TimeoutExpired:
        return False

    return output == 0


class ConnectionDeadline(Protocol):
    """A caller-owned deadline; socket code does not choose request policy."""

    def remaining(self) -> float: ...
    def watch(self, sock: socket.socket) -> None: ...


PROVIDER_DEADLINE: ContextVar[ConnectionDeadline | None] = ContextVar(
    "provider_connection_deadline", default=None
)
_RESOLVER: ThreadPoolExecutor | None = None
_RESOLVER_LOCK: Lock = Lock()
_RESOLVER_LIMIT: int = 8
# Built on first use, like the executor, so a gevent worker that patches
# threading after import or fork gets a semaphore built from patched locks.
_RESOLVER_SLOTS: BoundedSemaphore | None = None


class NonPublicAddressError(OSError):
    """Resolution included an address refused by the shared destination rules."""


class _SlotClaim:
    """
    One admission slot that exactly one side returns.

    The worker claims it on starting the lookup and returns it on finishing,
    so queued and running lookups both count. A caller that fails or is
    interrupted around submission takes it back only if no worker has claimed
    it yet; a work item it leaves queued then finds the claim gone and skips.
    """

    def __init__(self, slots: BoundedSemaphore) -> None:
        self._slots: BoundedSemaphore = slots
        self._lock: Lock = Lock()
        self._claimed: bool = False

    def _claim(self) -> bool:
        with self._lock:
            if self._claimed:
                return False
            self._claimed = True
            return True

    def reclaim(self) -> None:
        """Caller side: return the slot unless a worker already owns it."""
        if self._claim():
            self._slots.release()

    def lookup(self, host: str, port: int, deadline: float) -> Any:
        """Worker side: resolve only with the slot, and always return it."""
        if not self._claim():
            raise TimeoutError
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError
            return socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        finally:
            self._slots.release()


def _resolve_addresses(
    host: str, port: int, timeout: float, *, public_only: bool
) -> list[str]:
    """Bound waiting and pin the complete answer set before any connection."""
    global _RESOLVER, _RESOLVER_SLOTS  # pylint: disable=global-statement
    if timeout <= 0:
        raise TimeoutError
    deadline: float = time.monotonic() + timeout
    with _RESOLVER_LOCK:  # Held only to create the slots once.
        if _RESOLVER_SLOTS is None:
            _RESOLVER_SLOTS = BoundedSemaphore(_RESOLVER_LIMIT)
        slots: BoundedSemaphore = _RESOLVER_SLOTS
    claim: _SlotClaim = _SlotClaim(slots)
    # A full pool means slow, not unreachable: wait for a slot, but only for the
    # caller's own time. The slot count still bounds queued plus running lookups.
    if not slots.acquire(timeout=max(deadline - time.monotonic(), 0)):
        raise TimeoutError("Provider DNS capacity exhausted")
    try:
        if deadline <= time.monotonic():
            raise TimeoutError("Provider DNS capacity exhausted")
        with _RESOLVER_LOCK:  # Held only to create the executor once.
            if _RESOLVER is None:
                _RESOLVER = ThreadPoolExecutor(_RESOLVER_LIMIT, "provider-dns")
            resolver: ThreadPoolExecutor = _RESOLVER
        # submit() is not deadline-bounded: it takes the executor's own locks and
        # may start a worker thread. The worker, the wait below and every later
        # transport stage re-check the deadline.
        # Never cancel timed-out submissions: cancellation leaves the work item
        # queued. The worker returns the slot when it finishes.
        lookup: Future[Any] = resolver.submit(claim.lookup, host, port, deadline)
    except BaseException:
        claim.reclaim()
        raise
    answers: Any = lookup.result(timeout=max(deadline - time.monotonic(), 0))
    addresses: list[str] = list(dict.fromkeys(str(info[4][0]) for info in answers))
    if not addresses:
        raise OSError("No destination address")
    if public_only and not all(
        is_safe_ip(ipaddress.ip_address(address)) for address in addresses
    ):
        raise NonPublicAddressError
    return addresses


def resolve_public_addresses(host: str, port: int, *, timeout: float) -> list[str]:
    """Resolve once within timeout; reject the entire host if any answer is unsafe."""
    return _resolve_addresses(host, port, timeout, public_only=True)


def _connect_address(
    address: tuple[str, int],
    timeout: float,
    socket_options: list[tuple[int, int, int | bytes]] | None,
) -> socket.socket:
    """Connect to a numeric address without invoking a second resolver."""
    family: socket.AddressFamily = (
        socket.AF_INET6
        if ipaddress.ip_address(address[0]).version == 6
        else socket.AF_INET
    )
    sock: socket.socket = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        option: tuple[int, int, int | bytes]
        for option in socket_options or []:
            sock.setsockopt(*option)
        sock.connect(address)
        return sock
    except BaseException:
        sock.close()
        raise


class _PinnedHTTPConnection(HTTPConnection):
    _dns_host: str  # urllib3 keeps the configured hostname here for resolution.
    public_only: bool = True

    def _new_conn(self) -> socket.socket:
        bound: ConnectionDeadline | None = PROVIDER_DEADLINE.get()
        if bound is None:
            raise RuntimeError("Pinned connections require a deadline")
        addresses: list[str] = _resolve_addresses(
            self._dns_host, self.port, bound.remaining(), public_only=self.public_only
        )
        error: OSError = OSError("No reachable address")
        address: str
        for address in addresses:
            try:
                sock: socket.socket = _connect_address(
                    (address, self.port), bound.remaining(), self.socket_options
                )
                try:
                    bound.watch(sock)  # Duplicate before TLS wrapping.
                except BaseException:
                    sock.close()
                    raise
                return sock
            except OSError as exc:
                error = exc
        # Keep the explicit ``from``: failure classification follows only
        # explicit links, so an implicit chain would hide a timeout.
        raise NewConnectionError(self, "Destination could not be reached") from error


class _PinnedHTTPSConnection(_PinnedHTTPConnection, HTTPSConnection):
    """HTTPS retains the original host for SNI and certificate verification."""


class _InternalHTTPConnection(_PinnedHTTPConnection):
    public_only: bool = False


class _InternalHTTPSConnection(_InternalHTTPConnection, HTTPSConnection):
    pass


class _PinnedHTTPPool(HTTPConnectionPool):
    ConnectionCls: type[HTTPConnection] = _PinnedHTTPConnection


class _PinnedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls: type[HTTPSConnection] = _PinnedHTTPSConnection


class _InternalHTTPPool(HTTPConnectionPool):
    ConnectionCls: type[HTTPConnection] = _InternalHTTPConnection


class _InternalHTTPSPool(HTTPSConnectionPool):
    ConnectionCls: type[HTTPSConnection] = _InternalHTTPSConnection


class PinnedHTTPAdapter(HTTPAdapter):
    """Direct connections with checked addresses and a caller-owned deadline."""

    def __init__(self, *, public_only: bool) -> None:
        self.public_only: bool = public_only
        super().__init__(max_retries=0)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        # Assign a new mapping; urllib3's original dictionary is shared globally.
        self.poolmanager.pool_classes_by_scheme = {
            "http": _PinnedHTTPPool if self.public_only else _InternalHTTPPool,
            "https": _PinnedHTTPSPool if self.public_only else _InternalHTTPSPool,
        }


def _reset_resolver_after_fork() -> None:
    """Discard executor state and locks whose owning threads do not survive fork."""
    global _RESOLVER, _RESOLVER_LOCK, _RESOLVER_SLOTS  # pylint: disable=global-statement
    _RESOLVER = None
    _RESOLVER_LOCK = Lock()
    _RESOLVER_SLOTS = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_resolver_after_fork)
