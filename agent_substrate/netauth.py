"""Network authority: egress as a bounded grant, never as an ambient power.

THE DEFAULT IS NO NETWORK

A process that can open a socket can open any socket. Nothing about "this
component only fetches the schema registry" is enforced by anything; it is a
sentence in a design document that the runtime has never read. So egress here
is a :class:`~agent_substrate.capability.Capability`-shaped object: it names a
subject, a task, a tool, an expiry, and exactly which destinations it covers.
Anything not covered is refused, and a component holding a grant for one
destination holds nothing at all for another.

WHAT IS ACTUALLY ENFORCED, AND BY WHAT

Claiming isolation that is not there is worse than claiming none, so the three
layers are named separately and only two of them exist here:

policy layer (enforced by this module)
    :meth:`NetworkAuthority.authorize` refuses any request not covered by a
    live grant. Every caller that routes through it is bounded. A caller that
    does not route through it is not -- this layer binds cooperating code.

process layer (enforced by this module, within its limits)
    :func:`socket_guard` replaces the methods of ``socket.socket`` that name
    a destination, ``connect``, ``connect_ex``, ``sendto`` and ``sendmsg``,
    for the duration of a block, so a connection opened or a datagram sent by
    a LIBRARY the caller never inspected is checked too. This catches the
    realistic case -- a dependency that phones home -- and does not catch a
    determined in-process attacker, who can simply put the original method
    back. Nor does it see a library that opens its own sockets in C, a socket
    that was connected before the block, or a look-up, which tells a resolver
    the name. Said plainly because a guard that is described as stronger than
    it is will be relied on as if it were.

kernel layer (NOT provided)
    Network namespaces, seccomp and firewall rules are the only things that
    can stop a process from reaching the network. This module cannot create
    them, does not pretend to, and a deployment that needs real containment
    must add them outside the process.

HOST MATCHING IS BY LABEL, NEVER BY STRING

``example.com`` as a text prefix matches ``example.com.evil.net``; as a text
suffix it matches ``evil-example.com``. Both are the classic bypass and both
are refused here: a host matches a pattern only when their DNS LABELS match,
right-anchored, and ``*.example.com`` covers strict subdomains WITHOUT
covering the apex. Granting the apex and granting its subdomains are separate
decisions, so making one is not silently making the other.

A URL IS JUDGED AS EVERY CLIENT READS IT, OR REFUSED

What is judged here is parsed again by whatever makes the request, and where
two parsers part, the one judged was not the one made. A host is made of a
name's characters, because a backslash inside it ends it for ``requests`` and
not for ``urlsplit`` (AUD-206). A path that climbs once its escapes are
decoded is under no prefix, because ``%2e%2e`` is ``..`` to most of what will
read it (AUD-207).

WHAT LEAVES IS ASKED ABOUT WHOLE

A credential leaves in a URL as well as in a body. Given a secret store, the
decision asks about the body and the query, which a secret grant can pair with
the destination, and about the host and the path, which nothing can: both are
written down as they are, in this log and by every server on the way. A query
is sent and not written down: the record says that there was one. It has no
digest of it either, for the reason :mod:`agent_substrate.secrets` writes none
of a value: whoever reads the log could try guesses against it. Headers are
the caller's to put in the body it gives: a mapping of both is looked through.
A caller that gives no store has asked none of this.

PORTS AND SCHEMES ARE EXPLICIT

A URL with no port means the scheme's default port, which is a decision, so it
is made once, here, and recorded in the decision. A grant covers the schemes
it names and no others: ``https`` does not imply ``http``, because the whole
point of naming ``https`` was the transport.

MUTATION IS A SEPARATE GRANT

A GET is not automatically harmless -- it can exfiltrate through a query
string -- but a POST is categorically different, and a tool declaring itself
read-only must not be taken at its word. :data:`MUTATING_METHODS` must be
granted explicitly; a grant listing only safe methods cannot be widened by the
request that needs it to be.

DNS REBINDING, HONESTLY

Between "resolve the name" and "connect to the address" the answer can change.
This module closes that window only when the grant PINS the addresses it
permits: the process-layer guard then checks the address actually being
connected to. A grant that does not pin addresses cannot close it, so an
unpinned grant refuses at the socket layer unless its author has explicitly
said ``allow_unpinned_addresses``. That flag is a statement that the
deployment accepts the window, not a default that hides it.
"""
from __future__ import annotations

import contextlib
import ipaddress
import socket
import urllib.parse
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import PurePosixPath

# secrets precedes netauth in the layer order, so this direction is
# the permitted one. It is what makes the confused-deputy check a
# boundary rather than a helper nobody calls.
from . import actions

from .canonical import digest, is_digest
from .events import DecidedWriter, projection_load
from .roles import ACTIONS as ROLE_ACTIONS
from .roles import (EGRESS_ISSUER, RoleError, RoleRefused, RoleView,
                    enforced)

#: Event actions. Constants so a typo cannot create an unread action.
ACT_SERVICE_REGISTER = "network.service"
ACT_NET_GRANT = "network.grant"
ACT_NET_REQUEST = "network.request"
ACT_NET_RESULT = "network.result"

#: Sentinel meaning "this grant does not expire on its own". Revocation still
#: applies; an unexpiring grant is not an unrevocable one.
NEVER_EXPIRES = -1

#: Default ports, applied once so that "no port" is a recorded decision rather
#: than an assumption each caller makes differently.
DEFAULT_PORTS = {"http": 80, "https": 443}

#: Methods that change something on the other side. Never implied.
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Methods that only read. Not "harmless": a query string exfiltrates.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

METHODS = SAFE_METHODS | MUTATING_METHODS

#: Longer than any real hostname; refused rather than parsed.
MAX_HOST_LEN = 253
MAX_URL_LEN = 8192

#: What a host name is made of, lowercased. ``urlsplit`` hands back more: it
#: ends a host at ``/``, ``?`` or ``#``, and leaves a backslash, a percent
#: sign or a space inside one.
HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")

#: A service registration larger than this is refused, for the same reason a
#: policy document is bounded: a contract nobody can read is not a contract.
MAX_SERVICE_OPERATIONS = 128


class NetworkError(Exception):
    """Base class. Every failure here is fail-closed."""


class NetworkDenied(NetworkError):
    """The request is not covered by a live grant.

    Deliberately NOT an :class:`OSError`. Libraries retry on OSError, and a
    refusal that is retried looks like a flaky network instead of a policy
    decision -- which is how a denial ends up in a log nobody reads rather
    than in an exception somebody sees.
    """


class MalformedTarget(NetworkDenied):
    """The destination could not be parsed into something checkable."""


class Direction(str, Enum):
    """Which way the connection goes. Only egress is modelled today."""

    EGRESS = "EGRESS"


class AddressClass(str, Enum):
    """What kind of address a host resolves to. Each is granted separately."""

    PUBLIC = "PUBLIC"
    #: 127.0.0.0/8, ::1, and the names that alias them.
    LOOPBACK = "LOOPBACK"
    #: RFC1918, link-local, unique-local, CGNAT.
    PRIVATE = "PRIVATE"
    #: Multicast, reserved, unspecified.
    SPECIAL = "SPECIAL"


def classify_address(addr: str) -> AddressClass:
    """Classify a literal IP. Raises for anything that is not one.

    Order matters. ``ipaddress`` reports ``0.0.0.0`` as private (it is in
    ``0.0.0.0/8``), which is true and useless: the unspecified address is not
    somewhere a request goes, and calling it private would let a grant that
    permits private ranges cover it. The specific classifications are
    therefore tested first, and the broad ones last.

    An IPv4 address carried in IPv6, ``::ffff:a.b.c.d``, is classified as
    the IPv4 address a connection to it reaches. Read by its IPv6 flags,
    where the interpreter reads them as IPv6 (CPython 3.12.3),
    ``::ffff:127.0.0.1`` was private rather than loopback; 3.12.13 and
    3.13.17 read the address carried, and this answers alike on each
    (D-2026-195). And PUBLIC
    means globally reachable. An address that is none of the classes above
    and still not global -- the shared address space 100.64.0.0/10, which
    carriers, clouds and overlay networks use inside their own perimeter --
    is PRIVATE, as the classes say it is (AUD-057). So is a site-local one,
    fec0::/10, unique-local's deprecated predecessor, which no interpreter's
    flags but its own call anything but global (AUD-205).
    """
    ip = ipaddress.ip_address(addr)
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_unspecified:
        return AddressClass.SPECIAL
    if ip.is_loopback:
        return AddressClass.LOOPBACK
    if ip.is_multicast:
        return AddressClass.SPECIAL
    if ip.is_link_local or ip.is_private or \
            getattr(ip, "is_site_local", False):
        return AddressClass.PRIVATE
    if ip.is_reserved:
        return AddressClass.SPECIAL
    if not ip.is_global:
        return AddressClass.PRIVATE
    return AddressClass.PUBLIC


def _labels(host: str) -> tuple:
    """DNS labels of ``host``, lowercased, trailing dot removed.

    The trailing dot matters: ``example.com.`` and ``example.com`` are the
    same name to a resolver and different strings to a comparison.
    """
    return tuple(host.rstrip(".").lower().split("."))


def _is_host_name(host: str) -> bool:
    """Whether every client reads ``host`` as the one name (AUD-206): labels
    of ASCII letters, digits, ``-`` and ``_``, none of them empty, and at most
    one trailing dot. A name outside ASCII is whatever its client's version of
    IDNA makes of it, so it is written as the A-label it resolves by."""
    return all(label and HOST_CHARS.issuperset(label)
               for label in host.removesuffix(".").split("."))


def path_climbs(path: str) -> bool:
    """Whether ``path`` has a ``..`` segment to anything likely to read it.

    As it is written, and as a client or the far side reads it before it
    routes: its escapes decoded, again while they nest; a backslash taken for
    a slash; a segment's parameters, after a ``;``, dropped. ``%2e`` is ``.``
    by RFC 3986, and ``requests`` sends it as one (AUD-207).
    """
    seen = ""
    while path != seen:
        seen, path = path, urllib.parse.unquote(path)
    return any(part.partition(";")[0] == ".."
               for part in path.replace("\\", "/").split("/"))


def host_matches(pattern: str, host: str) -> bool:
    """Label-wise, right-anchored host matching. Never a string compare.

    ``example.com``   matches only ``example.com``.
    ``*.example.com`` matches ``a.example.com`` and ``a.b.example.com``,
                      and does NOT match ``example.com`` itself.

    Both exclusions are the point: as text, ``example.com`` is a suffix of
    ``evil-example.com`` and a prefix of ``example.com.evil.net``.
    """
    if not isinstance(pattern, str) or not isinstance(host, str):
        return False
    if not pattern or not host:
        return False
    p = _labels(pattern)
    h = _labels(host)
    if p[0] == "*":
        stem = p[1:]
        if not stem:
            return False
        # Strictly longer: a wildcard covers subdomains, not the apex.
        return len(h) > len(stem) and h[-len(stem):] == stem
    return h == p


def patterns_overlap(a: str, b: str) -> bool:
    """Whether some host matches both patterns, by the rule ``host_matches``
    applies (AUD-059). ``*.example.org`` and ``*.api.example.org`` overlap,
    since ``x.api.example.org`` matches both; a wildcard and its own apex do
    not."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    la, lb = _labels(a), _labels(b)
    wild_a, wild_b = la[0] == "*", lb[0] == "*"
    if not wild_a and not wild_b:
        return la == lb
    if wild_a and not wild_b:
        return host_matches(a, b)
    if wild_b and not wild_a:
        return host_matches(b, a)
    sa, sb = la[1:], lb[1:]
    n = min(len(sa), len(sb))
    return n > 0 and sa[-n:] == sb[-n:]


@dataclass(frozen=True)
class Target:
    """A destination, parsed once into the fields a decision is made on."""

    scheme: str
    host: str
    port: int
    path: str
    method: str
    direction: Direction = Direction.EGRESS
    #: Set when the host is a literal IP rather than a name.
    literal_address: str | None = None
    #: What the URL says after its '?'. It is sent, so it is asked about
    #: like a body; and like a body it is not recorded, by digest or at all.
    query: str = field(default="", repr=False)
    #: Whether there was one, which is what the record says. A target read
    #: back from its record has this and not the text.
    has_query: bool = False

    def __post_init__(self):
        if self.query and self.has_query is not True:
            raise MalformedTarget(
                "a target has a query and does not say so, so the log would "
                "have another request than the one asked about")

    def to_record(self) -> dict:
        rec = {"scheme": self.scheme, "host": self.host, "port": self.port,
               "path": self.path, "method": self.method,
               "direction": self.direction.value,
               "literal_address": self.literal_address}
        if self.has_query:
            rec["has_query"] = True
        return rec

    @property
    def is_mutating(self) -> bool:
        return self.method in MUTATING_METHODS


def parse_target(url: str, *, method: str = "GET") -> Target:
    """Parse a URL into a :class:`Target`, refusing everything ambiguous.

    Refusals here are not pedantry. Each one is a documented way of getting a
    request past a check that reads the string differently from the client
    that will eventually make the request:

      * ``https://example.com@evil.com/`` -- userinfo makes the AUTHORITY look
        like the allowed host to a careless reader while the connection goes
        to ``evil.com``;
      * ``https://evil.com\\.example.com/`` -- a name under ``example.com``
        here, and ``evil.com`` to ``requests``, which ends a host at a
        backslash (AUD-206); so is any host with a character no name has;
      * a missing or empty host, so ``host_matches`` has nothing to match;
      * a non-integer or out-of-range port;
      * a scheme this module has no default port for and that was not given
        one explicitly.

    A query is part of what is sent, and is kept: a decision that dropped it
    was on another request than the one made. A fragment is not sent by any
    client, and is dropped.
    """
    if not isinstance(url, str) or not url:
        raise MalformedTarget("target URL must be a non-empty str")
    if len(url) > MAX_URL_LEN:
        raise MalformedTarget(
            f"target URL is {len(url)} bytes, above the {MAX_URL_LEN} bound")
    if not isinstance(method, str):
        raise MalformedTarget(f"method must be a str, got {method!r}")
    method = method.upper()
    if method not in METHODS:
        raise MalformedTarget(
            f"method {method!r} is not one of {sorted(METHODS)}; an unknown "
            "method cannot be classified as safe or mutating, so it is "
            "refused rather than assumed safe")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise MalformedTarget(f"unparseable URL: {exc}") from exc

    scheme = (parts.scheme or "").lower()
    if not scheme:
        raise MalformedTarget(
            "target URL has no scheme; a scheme-relative destination is "
            "decided by the client, not by the grant")
    if "@" in (parts.netloc or ""):
        raise MalformedTarget(
            "target URL carries userinfo before the host; "
            "'https://allowed.example@evil.test/' reads as the allowed host "
            "and connects to the other one")
    try:
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise MalformedTarget(f"invalid host or port: {exc}") from exc
    if not host:
        raise MalformedTarget("target URL has no host")
    if len(host) > MAX_HOST_LEN:
        raise MalformedTarget(
            f"host is {len(host)} bytes, above the {MAX_HOST_LEN} bound")
    if port is None:
        port = DEFAULT_PORTS.get(scheme)
        if port is None:
            raise MalformedTarget(
                f"scheme {scheme!r} has no default port here and the URL "
                "gives none; an unstated port is a decision, and it is not "
                "one this layer will make silently")
    if not 1 <= port <= 65535:
        raise MalformedTarget(f"port {port} is outside 1-65535")

    literal = None
    try:
        ipaddress.ip_address(host)
        literal = host
    except ValueError:
        pass
    if literal is None and not _is_host_name(host):
        raise MalformedTarget(
            f"host {host!r} is no name every client reads alike: a name is "
            "letters, digits, '-' and '_' between single dots, and one "
            "outside ASCII is written as the A-label it resolves by")

    path = parts.path or "/"
    query = parts.query
    return Target(scheme=scheme, host=host.lower(), port=int(port), path=path,
                  method=method, literal_address=literal, query=query,
                  has_query=bool(query))


#: The fields a target's record carries, and the one it carries when the URL
#: had a query.
_TARGET_FIELDS = frozenset({"scheme", "host", "port", "path", "method",
                            "direction", "literal_address"})


def target_from_record(rec) -> Target:
    """A target read back from its record, or a refusal (AUD-202).

    Parsed again from the URL its fields spell, and held to the record that
    parse writes: a host, a port or a path in a form :func:`parse_target`
    never gives is refused here rather than matched against a grant.
    """
    if not isinstance(rec, dict) or \
            set(rec) - {"has_query"} != _TARGET_FIELDS:
        raise MalformedTarget("target record does not carry the fields a "
                              "target has")
    scheme, host, port, path = (rec["scheme"], rec["host"], rec["port"],
                                rec["path"])
    if not all(isinstance(v, str) for v in (scheme, host, path)) or \
            isinstance(port, bool) or not isinstance(port, int):
        raise MalformedTarget("target record's fields are not a target's")
    # A default port is left out, as the URL may have: spelt out, it would
    # make a URL at MAX_URL_LEN one the parse refuses.
    at = "" if DEFAULT_PORTS.get(scheme) == port else f":{port}"
    name = f"[{host}]" if ":" in host else host
    target = replace(parse_target(f"{scheme}://{name}{at}{path}",
                                  method=rec["method"]),
                     has_query="has_query" in rec)
    if digest(target.to_record()) != digest(rec):
        raise MalformedTarget("target record is not in the form the parse "
                              "writes one in")
    return target


def _normalise_hosts(hosts) -> tuple:
    out = set()
    for raw in _seq(hosts, "hosts"):
        if not isinstance(raw, str) or not raw:
            raise NetworkError(
                f"host pattern must be a non-empty str: {raw!r}")
        h = raw.strip().lower().rstrip(".")
        if not h:
            raise NetworkError(f"host pattern {raw!r} is empty after cleanup")
        if h == "*":
            raise NetworkError(
                "'*' as a host pattern grants the entire internet; if that is "
                "genuinely intended it must be written as an explicit list of "
                "what it covers, because a grant over everything is not a "
                "grant")
        labels = h.split(".")
        if any(not part for part in labels):
            raise NetworkError(
                f"host pattern {raw!r} has an empty label; '..' and a leading "
                "dot mean different things to different parsers")
        if "*" in labels[1:]:
            raise NetworkError(
                f"host pattern {raw!r} has a wildcard that is not the "
                "leftmost label; interior wildcards are refused because their "
                "meaning differs between implementations")
        out.add(h)
    if not out:
        raise NetworkError(
            "a grant with no hosts permits nothing and is refused rather than "
            "issued; an empty allowlist is a mistake, not a policy")
    return tuple(sorted(out))


def _normalise_paths(paths) -> tuple:
    """Path prefixes, matched by component. ``()`` means the whole path."""
    out = set()
    # Through _seq like every other list here: iterated bare, a number or
    # null raised TypeError out of the grant's reader and the store's load
    # (AUD-182), and a dict was read as its keys (AUD-180).
    for raw in _seq(paths, "paths"):
        if not isinstance(raw, str) or not raw.startswith("/"):
            raise NetworkError(
                f"path prefix {raw!r} must be an absolute path beginning '/'")
        p = PurePosixPath(raw)
        if any(part in ("..", ".") for part in p.parts):
            raise NetworkError(
                f"path prefix {raw!r} contains '..' or '.'; refused rather "
                "than normalised, because normalising changes the grant")
        out.add(p.as_posix())
    return tuple(sorted(out))


class UnknownService(NetworkDenied):
    """A request names a service nothing registered."""


class QuotaExhausted(NetworkDenied):
    """The service's call budget for this task is spent."""


@dataclass(frozen=True)
class ServiceOperation:
    """One thing a service can be asked to do. Method plus a path prefix."""

    method: str
    path: str

    def to_record(self) -> dict:
        return {"method": self.method, "path": self.path}


@dataclass(frozen=True)
class Service:
    """An external service as a NAMED party with a contract and a budget.

    WHY A GRANT WAS NOT ENOUGH

    An egress grant answers "may this reach that host, on that scheme, with
    that method, under that path". That is authority over a NETWORK
    DESTINATION, and it is the right question when the thing on the other end
    is anonymous. It is the wrong question when the thing on the other end is
    a service somebody depends on, because then three more questions matter
    and a grant could not express any of them:

    * WHICH SERVICE is this, as a name rather than as a hostname? Hosts move,
      and an incident asking "what did we call, and how much" cannot be
      answered by re-deriving it from URLs after the fact.
    * WHAT MAY IT BE ASKED for? A grant covering ``/v1`` covers every
      operation under it, including ones nobody reviewed. A contract
      enumerates them.
    * HOW MUCH? Nothing bounded how many times a governed run could call
      out. A retry loop against somebody else's rate limit is an outage you
      caused, and "the grant permitted it" is true and no comfort.

    A service does not REPLACE the grant. Both must permit a request: the
    grant says the destination is reachable and the service says the
    operation is contracted and the budget is not spent. Either refusing
    refuses.
    """

    service_id: str
    #: Hosts this service is reachable at. A request to a host no registered
    #: service claims is anonymous egress and is decided by the grant alone.
    hosts: tuple
    #: The operations under contract. Empty is refused: a service with no
    #: operations permits nothing, and writing it that way is almost always
    #: a serialization failure rather than an intent.
    operations: tuple
    #: Calls permitted PER TASK. Per task rather than per process, because a
    #: process that restarts should not get a fresh budget for work it was
    #: already partway through.
    quota_per_task: int
    description: str = ""

    def body(self) -> dict:
        return {"service_id": self.service_id, "hosts": list(self.hosts),
                "operations": [o.to_record() for o in self.operations],
                "quota_per_task": self.quota_per_task,
                "description": self.description}

    def digest(self) -> str:
        return digest(self.body())

    def covers_host(self, host: str) -> bool:
        return any(host_matches(p, host) for p in self.hosts)

    def permits(self, method: str, path: str) -> str:
        """"" when the operation is under contract, else why it is not."""
        method = (method or "").upper()
        for op in self.operations:
            if op.method != method:
                continue
            a = PurePosixPath(op.path)
            try:
                target = PurePosixPath(path or "/")
            except (TypeError, ValueError):
                continue
            if path_climbs(path or "/"):
                continue
            if target == a or a in target.parents:
                return ""
        return (f"service {self.service_id!r} has no contracted operation "
                f"{method} {path!r}; it offers "
                f"{sorted({o.method + ' ' + o.path for o in self.operations})}"
                ". A destination being reachable is not the same as an "
                "operation being agreed")


def service(*, service_id: str, hosts, operations, quota_per_task: int,
            description: str = "") -> Service:
    """Construct a service registration, validating what cannot be fixed."""
    if not isinstance(service_id, str) or not service_id:
        raise NetworkError("service_id must be a non-empty str")
    ops = tuple(operations)
    if not ops:
        raise NetworkError(
            f"service {service_id!r} declares no operations. A service that "
            "permits nothing is almost always a serialization failure, and "
            "registering it would put an empty contract in force")
    if len(ops) > MAX_SERVICE_OPERATIONS:
        raise NetworkError(
            f"service {service_id!r} declares {len(ops)} operations, over "
            f"the {MAX_SERVICE_OPERATIONS} bound")
    seen = set()
    out = []
    for op in ops:
        if not isinstance(op, ServiceOperation):
            raise NetworkError(
                f"service {service_id!r}: operations must be "
                f"ServiceOperation, got {op!r}")
        method = _lower_str(op.method, "method", fold=False).upper()
        if not isinstance(op.path, str) or not op.path.startswith("/"):
            raise NetworkError(
                f"service {service_id!r}: operation path {op.path!r} must "
                "start with '/'; a relative prefix matches by accident")
        key = (method, op.path)
        if key in seen:
            raise NetworkError(
                f"service {service_id!r}: duplicate operation {method} "
                f"{op.path}")
        seen.add(key)
        out.append(ServiceOperation(method=method, path=op.path))
    if (not isinstance(quota_per_task, int)
            or isinstance(quota_per_task, bool) or quota_per_task < 1):
        raise NetworkError(
            f"service {service_id!r}: quota_per_task must be an int >= 1, "
            f"got {quota_per_task!r}. A quota of zero registers a service "
            "nothing may call, which is a denial wearing a contract's name")
    return Service(service_id=service_id, hosts=_normalise_hosts(hosts),
                   operations=tuple(sorted(out, key=lambda o: (o.method,
                                                               o.path))),
                   quota_per_task=quota_per_task,
                   description=str(description))


def service_from_record(rec: dict) -> Service:
    """Rebuild a service from a log payload. Same refusals as construction."""
    if not isinstance(rec, dict):
        raise NetworkError(f"service record is {type(rec).__name__}")
    try:
        return service(
            service_id=rec["service_id"], hosts=rec["hosts"],
            operations=tuple(
                ServiceOperation(method=o["method"], path=o["path"])
                for o in rec["operations"]),
            quota_per_task=rec["quota_per_task"],
            description=rec.get("description", ""))
    except (KeyError, TypeError) as exc:
        raise NetworkError(f"service record is malformed: {exc}") from exc


@dataclass(frozen=True)
class EgressGrant:
    """One bounded permission to reach the network. Digest is its identity."""

    grant_id: str
    subject: str
    task_id: str
    tool_id: str
    schemes: tuple
    hosts: tuple
    ports: tuple
    methods: tuple
    #: Path prefixes; empty means the whole path space of the granted hosts.
    paths: tuple = ()
    #: Address classes this grant permits. PUBLIC only, by default: reaching
    #: loopback or a private range from a governed tool is a different act
    #: with different consequences, so it is a different decision.
    address_classes: tuple = (AddressClass.PUBLIC.value,)
    #: Literal addresses this grant pins. When present, the process-layer
    #: guard checks the address actually connected to against this set, which
    #: is what closes the rebinding window.
    addresses: tuple = ()
    #: Explicit acceptance that, with no pinned addresses, the resolve-then-
    #: connect window is open. Never a default.
    allow_unpinned_addresses: bool = False
    issued_seq: int = 0
    expires_after_seq: int = NEVER_EXPIRES
    direction: Direction = Direction.EGRESS

    def body(self) -> dict:
        return {"grant_id": self.grant_id, "subject": self.subject,
                "task_id": self.task_id, "tool_id": self.tool_id,
                "schemes": list(self.schemes), "hosts": list(self.hosts),
                "ports": list(self.ports), "methods": list(self.methods),
                "paths": list(self.paths),
                "address_classes": list(self.address_classes),
                "addresses": list(self.addresses),
                "allow_unpinned_addresses": self.allow_unpinned_addresses,
                "issued_seq": self.issued_seq,
                "expires_after_seq": self.expires_after_seq,
                "direction": self.direction.value}

    def digest(self) -> str:
        return digest(self.body())

    def covers_host(self, host: str) -> bool:
        return any(host_matches(p, host) for p in self.hosts)

    def covers_path(self, path: str) -> bool:
        """Path prefixes match by COMPONENT.

        ``/v1`` does not cover ``/v10``.
        """
        if not self.paths:
            return True
        try:
            target = PurePosixPath(path or "/")
        except (TypeError, ValueError):
            return False
        # ".." only. ``PurePosixPath`` drops a "." segment from ``parts``,
        # so testing for it would be a condition that can never be true --
        # and it need not be: "/v1/./x" resolves inside "/v1" under every
        # reading, so both readings stay within the grant. ".." is the one
        # that climbs OUT, and PurePosixPath keeps it, which is why the
        # component-prefix test below is not sufficient on its own:
        # "/v1" is genuinely among the parents of "/v1/../admin". And it
        # keeps "%2e%2e" as a name like any other, which it is to nothing
        # that will read the path next (AUD-207).
        if path_climbs(path or "/"):
            return False
        for allowed in self.paths:
            a = PurePosixPath(allowed)
            if target == a or a in target.parents:
                return True
        return False


def _seq(value, what: str):
    """A list or tuple of values, nothing else.

    A bare string iterates character by character, and a dict by its keys:
    neither is what a grant or a contract lists, and the dict was read as
    its keys (AUD-180). A number or null is refused here too, in this
    module's words rather than as TypeError (AUD-182).
    """
    if isinstance(value, (str, bytes)):
        raise NetworkError(
            f"{what} must be a sequence of values, not the bare string "
            f"{value!r}; iterating it would produce one entry per character")
    if not isinstance(value, (list, tuple)):
        raise NetworkError(
            f"{what} must be a list of values, not {type(value).__name__}")
    return list(value)


def _lower_str(value, what: str, *, fold: bool = True) -> str:
    """A non-empty string, checked before anything is done to it."""
    if not isinstance(value, str) or not value:
        raise NetworkError(
            f"{what} must be a non-empty str, got "
            f"{type(value).__name__}: {value!r}")
    return value.lower() if fold else value


def grant(*, grant_id: str, subject: str, task_id: str, tool_id: str,
          schemes, hosts, ports, methods, paths=(),
          address_classes=(AddressClass.PUBLIC,), addresses=(),
          allow_unpinned_addresses: bool = False, issued_seq: int = 0,
          expires_after_seq: int = NEVER_EXPIRES) -> EgressGrant:
    """Construct a grant, validating everything that cannot be fixed later."""
    for name, value in (("grant_id", grant_id), ("subject", subject),
                        ("task_id", task_id), ("tool_id", tool_id)):
        if not isinstance(value, str) or not value:
            raise NetworkError(
                f"{name} must be a non-empty str; a grant with no {name} is a "
                "grant with no boundary")
    # Type-checked BEFORE being transformed. Written the other way round
    # first, and a fuzz campaign found it: a record whose "schemes" is a list
    # of lists raised AttributeError from .lower() rather than NetworkError,
    # so the refusal happened by accident and a caller catching NetworkError
    # did not catch it.
    schemes = tuple(sorted({_lower_str(v, "scheme") for v in _seq(schemes,
                                                                 "schemes")}))
    if not schemes:
        raise NetworkError("a grant must name at least one scheme")
    for s in schemes:
        if s not in DEFAULT_PORTS:
            raise NetworkError(
                f"scheme {s!r} is not one this layer can reason about "
                f"({sorted(DEFAULT_PORTS)}); refusing rather than passing an "
                "unknown transport through unchecked")
    # Checked BEFORE set() and sorted(): an unhashable element raises
    # TypeError from inside the builtin, and a caller catching NetworkError
    # does not catch that.
    raw_ports = _seq(ports, "ports")
    for p in raw_ports:
        if isinstance(p, bool) or not isinstance(p, int) \
                or not 1 <= p <= 65535:
            raise NetworkError(f"port {p!r} is not an integer in 1-65535")
    ports = tuple(sorted(set(raw_ports)))
    if not ports:
        raise NetworkError(
            "a grant must name its ports; 'the default port' is a decision "
            "that belongs in the grant, not in whatever client runs later")
    methods = tuple(sorted({_lower_str(v, "method").upper()
                            for v in _seq(methods, "methods")}))
    if not methods:
        raise NetworkError("a grant must name at least one method")
    unknown = [m for m in methods if m not in METHODS]
    if unknown:
        raise NetworkError(
            f"methods {unknown} are not in {sorted(METHODS)}; an unknown "
            "method cannot be classified as safe or mutating")
    raw_classes = _seq(address_classes, "address_classes")
    classes = tuple(sorted({
        c.value if isinstance(c, AddressClass)
        else _lower_str(c, "address class", fold=False)
        for c in raw_classes}))
    if not classes:
        raise NetworkError("a grant must name at least one address class")
    for c in classes:
        if c not in {a.value for a in AddressClass}:
            raise NetworkError(f"unknown address class {c!r}")
    raw_addrs = _seq(addresses, "addresses")
    for a in raw_addrs:
        if not isinstance(a, str):
            raise NetworkError(
                f"pinned address must be a str, got {type(a).__name__}: {a!r}")
        try:
            ipaddress.ip_address(a)
        except ValueError as exc:
            raise NetworkError(
                f"pinned address {a!r} is not an IP address: {exc}") from exc
    addrs = tuple(sorted(set(raw_addrs)))
    if not isinstance(issued_seq, int) or isinstance(issued_seq, bool) \
            or issued_seq < 0:
        raise NetworkError("issued_seq must be a non-negative int")
    if expires_after_seq != NEVER_EXPIRES:
        if (not isinstance(expires_after_seq, int)
                or isinstance(expires_after_seq, bool)):
            raise NetworkError("expires_after_seq must be an int")
        if expires_after_seq < issued_seq:
            raise NetworkError(
                f"grant would expire at {expires_after_seq}, before it was "
                f"issued at {issued_seq}; refusing to create a grant that was "
                "never valid")
    return EgressGrant(
        grant_id=grant_id, subject=subject, task_id=task_id, tool_id=tool_id,
        schemes=schemes, hosts=_normalise_hosts(hosts), ports=ports,
        methods=methods, paths=_normalise_paths(paths),
        address_classes=classes, addresses=addrs,
        allow_unpinned_addresses=bool(allow_unpinned_addresses),
        issued_seq=issued_seq, expires_after_seq=expires_after_seq)


def grant_from_record(rec: dict) -> EgressGrant:
    """Rebuild a grant from a log payload, validating its shape."""
    if not isinstance(rec, dict):
        raise NetworkError(f"grant record is {type(rec).__name__}")
    known = set(EgressGrant.__dataclass_fields__)
    unknown = set(rec) - known
    if unknown:
        raise NetworkError(
            f"grant record carries unknown fields {sorted(unknown)}; refusing "
            "to project a grant this version does not fully understand")
    try:
        return grant(
            grant_id=rec["grant_id"], subject=rec["subject"],
            task_id=rec["task_id"], tool_id=rec["tool_id"],
            schemes=rec["schemes"], hosts=rec["hosts"], ports=rec["ports"],
            methods=rec["methods"], paths=rec.get("paths", ()),
            address_classes=rec.get("address_classes",
                                    (AddressClass.PUBLIC.value,)),
            addresses=rec.get("addresses", ()),
            allow_unpinned_addresses=rec.get("allow_unpinned_addresses",
                                             False),
            issued_seq=rec.get("issued_seq", 0),
            expires_after_seq=rec.get("expires_after_seq", NEVER_EXPIRES))
    except KeyError as exc:
        raise NetworkError(f"grant record missing {exc}") from exc


def _refuse_shown_secret(rec: dict, secrets) -> "NetworkDecision | None":
    """None unless the host or the path holds a registered secret: then the
    refusal, whatever grant there is. Both are written down as they are, in
    this log and by every server on the way, so the refusal names the place,
    and its request has the place withheld."""
    if secrets is None:
        return None
    try:
        redactor = secrets.redactor()
        shown = [k for k in ("host", "path") if redactor.contains_secret(
            rec["target"][k], any_case=k == "host")]
    except Exception:                        # noqa: BLE001 - never a leak
        # What it holds is not known, so neither is written down.
        shown, why = ["host", "path"], _UNASKED
    else:
        why = (f"the {' and the '.join(shown)} of this request holds a "
               "registered secret, which this log and every server on the "
               "way would write down; no grant allows that")
    if not shown:
        return None
    return NetworkDecision(False, why, request={
        **rec, "target": _withhold(rec["target"], shown)})


_UNASKED = ("the secret store could not be consulted about this request; "
            "refusing rather than assuming it carries nothing")


def _refuse_secret_pairing(decision, req, body, secrets):
    """None if what this request sends may go to its destination, else a
    refusing decision.

    Value-based, deliberately: the leak that matters is a credential under an
    innocent name, so this asks what the bytes ARE rather than what they are
    called. The query is asked as the body is: a secret there left for a
    host no grant pairs it with. Each secret found is asked about by itself,
    and by whom it is sent (AUD-247): one grant over any secret, held by
    anybody, let every secret go to the host it named. A request that carries
    no registered secret is not this function's business, and a store that
    was not supplied cannot be consulted.
    """
    if secrets is None:
        return None
    target = req.target
    if target.has_query and not target.query:
        return replace(decision, allowed=False, reason=(
            "this request has a query that is not given, so nobody can say "
            "what it carries; refusing rather than assuming it carries "
            "nothing"))
    try:
        redactor = secrets.redactor()
        carried = {(place, sid) for place, sent in (
            ("query", target.query), ("body", body)) if sent is not None
            for sid in redactor.secrets_in(sent)}
        loose = sorted((place, sid) for place, sid in carried
                       if not secrets.may_send(
                           sid, actor=req.actor, task_id=req.task_id,
                           tool_id=req.tool_id, host=target.host))
    except Exception:                        # noqa: BLE001 - never a leak
        # A store that cannot answer must not turn into permission. It also
        # must not raise out of a function documented as total.
        return replace(decision, allowed=False, reason=_UNASKED)
    if not loose:
        return None
    places = sorted({place for place, _sid in loose})
    named = sorted({sid for _place, sid in loose})
    return replace(decision, allowed=False,
                   reason=(f"the {' and the '.join(places)} carries a "
                           f"registered secret and no secret grant lets "
                           f"{req.actor!r} send {named} to {target.host!r} "
                           "in this task, with this tool; holding a "
                           "credential and holding egress are two grants, "
                           "and using one on the other is a third thing"))


#: What stands in a refused request's record for a host or a path that is
#: not written down. The refusal's reason says why.
WITHHELD = "/<withheld>"


def _withhold(target: dict, places) -> dict:
    """The target's record without these of its host and its path. A host
    that is an address is in the record twice."""
    said = {**target, **{k: WITHHELD for k in places}}
    if "host" in places:
        said["literal_address"] = None
    return said


def _withheld(asked: dict, recorded: dict) -> bool:
    """Whether ``recorded`` is ``asked`` with its host or its path withheld,
    and nothing else changed."""
    target = recorded.get("target")
    return isinstance(target, dict) and {**asked, "target": _withhold(
        asked["target"], [k for k in ("host", "path")
                          if target.get(k) == WITHHELD])} == recorded


@dataclass(frozen=True)
class NetworkRequest:
    """What is being attempted, described independently of who is asking."""

    actor: str
    task_id: str
    tool_id: str
    target: Target
    #: The address the caller resolved the host to, when it has one. Recorded
    #: and checked; never guessed at.
    resolved_address: str | None = None

    def to_record(self) -> dict:
        return {"actor": self.actor, "task_id": self.task_id,
                "tool_id": self.tool_id, "target": self.target.to_record(),
                "resolved_address": self.resolved_address}


def request_from_record(rec) -> NetworkRequest:
    """A request read back from its record, or a refusal (AUD-202)."""
    if not isinstance(rec, dict) or set(rec) != set(
            NetworkRequest.__dataclass_fields__):
        raise NetworkError("request record does not carry the fields a "
                           "request has")
    for name in ("actor", "task_id", "tool_id"):
        if not isinstance(rec[name], str) or not rec[name]:
            raise NetworkError(f"request record's {name} is no non-empty str")
    address = rec["resolved_address"]
    if address is not None and not isinstance(address, str):
        raise NetworkError("request record's resolved_address is no str")
    return NetworkRequest(
        actor=rec["actor"], task_id=rec["task_id"], tool_id=rec["tool_id"],
        target=target_from_record(rec["target"]), resolved_address=address)


@dataclass(frozen=True)
class NetworkDecision:
    """Why egress was permitted or refused, in a form that outlives it."""

    allowed: bool
    reason: str
    grant_id: str | None = None
    grant_digest: str | None = None
    request: dict = field(default_factory=dict)
    #: Addresses the GRANT pins, when it pins any. Audit context: it says
    #: what the deployment was willing to accept, which is not the same as
    #: what this decision authorized. Never the enforcement set -- see
    #: ``authorized_address`` and the note below.
    pinned_addresses: tuple = ()
    #: THE EXACT OPERATION THIS DECISION AUTHORIZED.
    #
    #: THREE LEVELS, AND THE MIDDLE ONE WAS MISSING. A grant is the set of
    #: operations an actor MIGHT request. A decision is one particular
    #: operation authorized at one particular point. The actual connection
    #: must be a realization of the decision -- it is not enough that it
    #: independently satisfies the grant.
    #:
    #: This decision used to carry the grant's SETS: every address the grant
    #: pinned and every port it permitted. So a decision issued for
    #: ``a.example.com:443`` was spendable on ``:8443``, and on any other
    #: pinned address, because both were somewhere inside the parent grant. A
    #: set on a decision is a bearer token for the grant.
    #:
    #: ``authorized_address`` is the resolution this decision was issued for,
    #: or None when the grant waived pinning. A re-resolution to a different
    #: address -- even another the grant pins -- needs a fresh authorization,
    #: which is a function call.
    authorized_host: str = ""
    authorized_port: int = -1
    authorized_scheme: str = ""
    authorized_address: str | None = None
    #: PINNED when the connection's address is checked against
    #: ``authorized_address``; UNPINNED_ACCEPTED when the grant explicitly
    #: waived that and the deployment took the resolve-then-connect window.
    address_mode: str = ""
    #: The registered service this destination belongs to, or None when the
    #: host is not claimed by one. Recorded so an incident asking "what did
    #: we call, and how much" has a name to group by rather than a set of
    #: URLs to re-derive it from.
    service_id: str | None = None
    service_digest: str | None = None

    def to_record(self) -> dict:
        return {"allowed": self.allowed, "reason": self.reason,
                "grant_id": self.grant_id, "grant_digest": self.grant_digest,
                "request": self.request,
                "pinned_addresses": list(self.pinned_addresses),
                "authorized_host": self.authorized_host,
                "authorized_port": self.authorized_port,
                "authorized_scheme": self.authorized_scheme,
                "authorized_address": self.authorized_address,
                "address_mode": self.address_mode,
                "service_id": self.service_id,
                "service_digest": self.service_digest}

    def raise_if_denied(self) -> "NetworkDecision":
        if not self.allowed:
            raise NetworkDenied(self.reason)
        return self


class NetworkAuthority(DecidedWriter):
    """The set of egress grants in force, and the decisions made under them.

    Grants and revocations come from the event log when one is attached, so
    "in force" is a statement about a verified, ordered history rather than
    about a mutable in-memory set.
    """

    def __init__(self, log=None, *, roles=None):
        self.log = log
        #: Optional :class:`~agent_substrate.roles.RoleRegistry` (AUD-017).
        #: When present, an egress grant is issued only by a principal it
        #: grants EGRESS_ISSUER over every host the grant names: decided
        #: before the write and on every replay.
        if roles is not None and log is None:
            raise NetworkError("a role registry is enforced at positions in "
                               "a log; this authority has none")
        self.roles = enforced(log, roles)
        self._role_view = (None if self.roles is None
                           else RoleView(self.roles))
        self._grants: dict = {}
        #: grant_id -> the actor whose record issued it. Only populated in
        #: log-backed mode: with no log there is no record to attribute a
        #: grant to, and revocation there is a local operation on a local
        #: object rather than an authority decision.
        self._granted_by: dict = {}
        self._revoked: set = set()
        self._services: dict = {}
        #: (service_id, task_id) -> calls PERMITTED so far. Counted from the
        #: log rather than from a counter this object owns, so a restart
        #: does not hand a task a fresh budget for work it had already spent.
        self._service_calls: dict = {}
        self._at_seq = 0
        #: set_position() asks about one position; a refresh then folds new
        #: records without moving the position the question is about.
        self._position_pinned = False
        self._reset_fold()

    # ---- projection ----------------------------------------------------
    @projection_load
    def load(self) -> "NetworkAuthority":
        if self.log is None:
            return self
        report, events = self.log.read_verified()
        report.raise_if_bad()
        self._grants = {}
        self._granted_by = {}
        self._revoked = set()
        self._services = {}
        self._service_calls = {}
        self._role_view = None if self.roles is None else RoleView(self.roles)
        self._reset_fold()
        for ev in events:
            self.apply(ev)
        self._set_fold_anchor(report)
        return self

    def _refresh(self) -> None:
        """Fold what other writers appended, and measure expiry from there
        (D-2026-156). A decision about egress NOW is a decision about the log
        now: a grant another process revoked, or a budget it spent, since
        this authority loaded is revoked and spent here too."""
        if self.log is None:
            return
        self._fold_new()
        if not self._position_pinned:
            self._at_seq = max(self._at_seq, self._folded_through)

    @actions.asks_filing("netauth", NetworkError)
    def apply(self, ev, *, commit: bool = True) -> bool:
        """Fold one event, or refuse it. True when it was this authority's.
        Without ``commit`` it is judged and nothing is folded."""
        if commit:
            self._folded(ev)
        if (commit and self._role_view is not None
                and ev.action in ROLE_ACTIONS):
            try:
                self._role_view.fold(ev)
            except RoleError as exc:
                raise NetworkError(str(exc)) from exc
            return False
        if ev.action == ACT_SERVICE_REGISTER:
            rec = ev.payload.get("service")
            if not isinstance(rec, dict):
                # in this reducer's own words, not a KeyError (AUD-058)
                raise NetworkError(f"seq {ev.seq}: network.service carries "
                                   "no service record")
            svc = service_from_record(rec)
            claimed = ev.payload.get("service_digest")
            if claimed != svc.digest():
                raise NetworkError(
                    f"seq {ev.seq}: service registration claims digest "
                    f"{str(claimed)[:12]} but hashes to {svc.digest()[:12]}")
            if digest(rec) != svc.digest():
                # The form register_service() writes, and only that, as for
                # a grant (AUD-106, AUD-186).
                raise NetworkError(
                    f"seq {ev.seq}: service {svc.service_id!r} is not "
                    "recorded in the form its store writes it")
            existing = self._services.get(svc.service_id)
            if existing is not None and existing.digest() != svc.digest():
                # A re-registration with different terms would replace a
                # contract already in force with one nobody reviewed, and
                # every decision made under the old one would afterwards read
                # as though it had been made under the new.
                raise NetworkError(
                    f"seq {ev.seq}: service {svc.service_id!r} is registered "
                    "again with different terms; the contract in force would "
                    "be replaced by one nobody reviewed")
            if existing is None:
                # WHO MAY CONTRACT A HOST, and whether another contract
                # already decides for it (AUD-059), at this position.
                why = self._contract_overlap(svc)
                if why is not None:
                    raise NetworkError(f"seq {ev.seq}: {why}")
                if self._role_view is not None:
                    try:
                        self._require_registrar(ev.actor, svc, ev.seq)
                    except RoleRefused as exc:
                        raise NetworkError(
                            f"seq {ev.seq}: {ev.actor!r} registered service "
                            f"{svc.service_id!r}: {exc}") from exc
            if commit:
                self._services[svc.service_id] = svc
                self._at_seq = ev.seq
            return True
        if ev.action == ACT_NET_REQUEST:
            # QUOTA IS COUNTED FROM THE LOG. A counter this object owned
            # would reset on restart, which is the one moment a task most
            # needs its budget to be the one it had before. And counted from
            # records that spend it: an allowed request is decided again
            # where it stands, not taken at its word (AUD-202).
            p = ev.payload
            spends = self._held_request(ev)
            if not commit:
                return True
            if spends and p["service_id"]:
                key = (p["service_id"], p["task_id"])
                self._service_calls[key] = self._service_calls.get(key, 0) + 1
            self._at_seq = ev.seq
            return True
        if ev.action == ACT_NET_GRANT:
            p = ev.payload
            if p.get("revoke"):
                gid = p.get("grant_id")
                if not isinstance(gid, str) or not gid:
                    # in this reducer's own words, not a KeyError (AUD-058)
                    raise NetworkError(f"seq {ev.seq}: a revocation names no "
                                       "egress grant")
                self._authorize_revoke(ev, gid)
                if not commit:
                    return True
                self._revoked.add(gid)
            else:
                rec = p.get("grant")
                if not isinstance(rec, dict):
                    raise NetworkError(f"seq {ev.seq}: network.grant carries "
                                       "no grant record")
                g = grant_from_record(rec)
                claimed = p.get("grant_digest")
                if claimed != g.digest():
                    raise NetworkError(
                        f"seq {ev.seq}: egress grant claims digest "
                        f"{str(claimed)[:12]} but hashes to "
                        f"{g.digest()[:12]}")
                if digest(rec) != g.digest():
                    # The form issue() writes, and only that: a body in
                    # another form, under the digest of the grant read from
                    # it, was taken as a grant its record does not state
                    # (AUD-106). Its bytes, not Python's equality, in which
                    # 1 is True (AUD-107).
                    raise NetworkError(
                        f"seq {ev.seq}: egress grant {g.grant_id!r} is not "
                        "recorded in the form its store writes it")
                existing = self._grants.get(g.grant_id)
                if existing is not None:
                    if existing.digest() != g.digest():
                        # It USED to overwrite. issue() refuses a duplicate
                        # id, so this path is only reachable by a record that
                        # did not go through it -- and it silently widened a
                        # grant already in force.
                        raise NetworkError(
                            f"seq {ev.seq}: egress grant {g.grant_id!r} was "
                            "issued twice with different terms; the second "
                            "record would replace authority already in force")
                    if commit:
                        self._at_seq = ev.seq   # a replay of the same grant
                    return True
                if g.issued_seq != ev.seq:
                    # The digest binds the CONTENT of the grant, which
                    # includes the start it names -- so a self-consistent
                    # record can still be backdated. Where a grant begins is
                    # the log's to say. See the same check in capability.py.
                    raise NetworkError(
                        f"seq {ev.seq}: egress grant {g.grant_id!r} claims "
                        f"it was issued at seq {g.issued_seq}; a grant is in "
                        "force from where it appears in the log")
                if self._role_view is not None:
                    # WHO MAY ISSUE (AUD-017), at this position.
                    try:
                        self._require_issuer(ev.actor, g, ev.seq)
                    except RoleRefused as exc:
                        raise NetworkError(
                            f"seq {ev.seq}: {ev.actor!r} issued egress grant "
                            f"{g.grant_id!r}: {exc}") from exc
                if not commit:
                    return True
                self._grants[g.grant_id] = g
                # WHO granted it. Kept beside the grant rather than inside
                # it so the grant's digest -- its identity -- does not
                # depend on who recorded it. Without this there was nothing
                # for a revocation to be checked against, which is why
                # revocation was checked against nothing.
                self._granted_by[g.grant_id] = ev.actor
            self._at_seq = ev.seq
            return True
        if ev.action in (ACT_NET_REQUEST, ACT_NET_RESULT):
            self._at_seq = ev.seq
            return True
        why = actions.unknown_refusal(ev)
        if why is not None:
            raise NetworkError(why)
        return False

    def _held_request(self, ev) -> bool:
        """Whether a recorded request was a call: True for an allowed one,
        False for a refusal, and a raise for a record :meth:`record` would
        not have written (AUD-202).

        ``record`` decides under the lock and writes what it decided. A
        record appended around it was folded as it came: anybody's, in
        anybody's name, for a host its grant never covered or a task other
        than the one that asked, and it spent that task's budget.
        """
        p = ev.payload
        req, dec = p.get("request"), p.get("decision")
        allowed = p.get("allowed")
        if not isinstance(req, dict) or not isinstance(dec, dict) or \
                not isinstance(allowed, bool):
            raise NetworkError(
                f"seq {ev.seq}: an egress record carries no request, no "
                "decision, or does not say whether it was allowed")
        if set(p) != {"request", "decision", "service_id", "task_id",
                      "allowed"}:
            raise NetworkError(
                f"seq {ev.seq}: an egress record carries {sorted(p)}, which "
                "are not the fields record() writes")
        if req.get("actor") != ev.actor:
            raise NetworkError(
                f"seq {ev.seq}: an egress request by {req.get('actor')!r} "
                f"was appended by {ev.actor!r}; a request is recorded by "
                "whoever makes it")
        if not ev.target == p.get("task_id") == req.get("task_id"):
            raise NetworkError(
                f"seq {ev.seq}: an egress request made for task "
                f"{req.get('task_id')!r} is recorded under "
                f"{p.get('task_id')!r}; a call is spent by the task it was "
                "made for")
        if dec.get("allowed") is not allowed or \
                dec.get("service_id") != p.get("service_id") or \
                digest(dec.get("request")) != digest(req):
            raise NetworkError(
                f"seq {ev.seq}: the decision recorded with an egress request "
                "is not the decision on it")
        if not allowed:
            return False                    # a refusal spends nothing
        gid = dec.get("grant_id")
        if not isinstance(gid, str):
            raise NetworkError(f"seq {ev.seq}: an allowed egress request "
                               "names no grant")
        here, self._at_seq = self._at_seq, ev.seq
        try:
            fresh = self._decide(request_from_record(req), grant_id=gid)
        except NetworkError as exc:
            raise NetworkError(f"seq {ev.seq}: {exc}") from exc
        finally:
            self._at_seq = here
        if not fresh.allowed:
            raise NetworkError(
                f"seq {ev.seq}: an egress request is recorded as allowed, "
                f"and it is not: {fresh.reason}")
        # The reason is prose, and may be worded otherwise by another
        # version; every other field is what the grant and the contract give.
        held = fresh.to_record()
        other = sorted(k for k in held.keys() | dec.keys()
                       if k != "reason" and (
                           k not in held or k not in dec
                           or digest(held[k]) != digest(dec[k])))
        if other:
            raise NetworkError(
                f"seq {ev.seq}: an allowed egress request states "
                f"{', '.join(other)} other than its grant and its contract "
                "give")
        return True

    # ---- service reads -------------------------------------------------
    def service_for(self, host: str) -> "Service | None":
        """The registered service claiming ``host``, or None.

        None means the host belongs to no service, which is anonymous egress:
        legitimate, decided by the grant alone, and visibly different in the
        record from a call to something somebody agreed a contract with.
        """
        for svc in sorted(self._services.values(),
                          key=lambda s: s.service_id):
            if svc.covers_host(host):
                return svc
        return None

    def services(self) -> tuple:
        return tuple(sorted(self._services, key=str))

    def service(self, service_id: str) -> "Service":
        svc = self._services.get(service_id)
        if svc is None:
            raise UnknownService(
                f"no service {service_id!r} is registered; an unregistered "
                "service has no contract and no budget")
        return svc

    def calls_made(self, service_id: str, task_id: str) -> int:
        """How much of this task's budget for this service is spent."""
        return self._service_calls.get((service_id, task_id), 0)

    # ---- writes --------------------------------------------------------
    def register_service(self, svc: "Service", *, actor: str) -> "Service":
        """Put a service contract in force. It does not exist until this."""
        if not isinstance(svc, Service):
            raise NetworkError(f"expected a Service, got {svc!r}")
        def decide(head_seq: int = -1) -> dict:
            # Against the log as it is (D-2026-156). Decided from the view
            # loaded earlier, a registration another process had made since
            # was invisible, the conflicting one was appended, and every
            # later load() refused the history.
            existing = self._services.get(svc.service_id)
            if existing is not None and existing.digest() != svc.digest():
                raise NetworkError(
                    f"service {svc.service_id!r} is already registered with "
                    "different terms; changing a contract in force would "
                    "make every decision recorded under the old one read as "
                    "though it had been made under the new")
            if existing is None:
                why = self._contract_overlap(svc)
                if why is not None:
                    raise NetworkError(why)
                if self._role_view is not None:
                    try:
                        self._require_registrar(actor, svc, head_seq + 1)
                    except RoleRefused as exc:
                        raise NetworkError(str(exc)) from exc
            return {"actor": actor, "action": ACT_SERVICE_REGISTER,
                    "target": svc.service_id,
                    "payload": {"service": svc.body(),
                                "service_digest": svc.digest()}}

        if self.log is not None:
            self._append_decided(decide)
        else:
            decide()
            self._services[svc.service_id] = svc
        return self._services[svc.service_id]

    def issue(self, g: EgressGrant, *, actor: str) -> EgressGrant:
        if not isinstance(g, EgressGrant):
            raise NetworkError(f"expected an EgressGrant, got {g!r}")

        def unused() -> None:
            if g.grant_id in self._grants:
                raise NetworkError(
                    f"egress grant {g.grant_id!r} already exists; reusing an "
                    "id would make two different grants indistinguishable in "
                    "the log")

        if self.log is None:
            unused()
        if self.log is not None:
            # Stamped, not accepted: a caller that could choose the start
            # could grant egress over traffic that already happened. Stamped
            # under the writer lock, at the position the record is written:
            # read first and appended after, another writer landing between
            # left a grant replay refuses as backdated (D-2026-117).
            stamped: dict = {}

            def decide(head_seq: int) -> dict:
                # an id issued elsewhere since this authority loaded is
                # refused, not stamped again at another position (D-2026-156)
                unused()
                # rebuilt by replay's own constructor, so a stamp that moved
                # the start past the expiry is refused with nothing written
                # rather than appended as a grant every replay refuses
                s = grant_from_record(
                    replace(g, issued_seq=head_seq + 1).body())
                if self._role_view is not None:
                    try:
                        self._require_issuer(actor, s, head_seq + 1)
                    except RoleRefused as exc:
                        raise NetworkError(str(exc)) from exc
                stamped["grant"] = s
                return {"actor": actor, "action": ACT_NET_GRANT,
                        "target": s.task_id,
                        "payload": {"grant": s.body(),
                                    "grant_digest": s.digest(),
                                    "grant_id": s.grant_id}}

            self._append_decided(decide)
            g = stamped["grant"]
        else:
            self._grants[g.grant_id] = g
        return g

    def _require_issuer(self, actor: str, g: EgressGrant, seq: int) -> None:
        """EGRESS_ISSUER over every host ``g`` names, or RoleRefused. A
        grant naming no host is judged as one naming every host."""
        view = self._role_view
        if view is None:
            return
        for value in [f"egress:{h}" for h in g.hosts] or ["egress:*"]:
            view.require(actor, EGRESS_ISSUER, value, seq,
                         what=f"egress grant {g.grant_id!r}: ")

    def _require_registrar(self, actor: str, svc: "Service",
                           seq: int) -> None:
        """EGRESS_ISSUER over every host ``svc`` claims, or RoleRefused
        (AUD-059). A contract decides what may be asked of a host and how
        often, which is authority over egress to it: the authority that
        grants egress to the host is the one that may contract it."""
        view = self._role_view
        if view is None:
            return
        for h in svc.hosts:
            view.require(actor, EGRESS_ISSUER, f"egress:{h}", seq,
                         what=f"service {svc.service_id!r}: ")

    def _contract_overlap(self, svc: "Service") -> str | None:
        """Why ``svc`` may not be put in force beside the contracts already
        in force, or None (AUD-059).

        One host, one contract. A request is decided by the one service
        that claims its host, so a second contract claiming a host the
        first claims would decide instead of it, and whichever sorted first
        would set the operations and the budget -- a wider contract under an
        earlier name lifted a narrower one's limits."""
        for other in sorted(self._services.values(),
                            key=lambda s: s.service_id):
            if other.service_id == svc.service_id:
                continue
            for a in svc.hosts:
                for b in other.hosts:
                    if patterns_overlap(a, b):
                        return (f"service {svc.service_id!r} claims {a!r}, "
                                f"which overlaps {b!r} of service "
                                f"{other.service_id!r}; one host is decided "
                                "by one contract, and a second would decide "
                                "instead of the one in force")
        return None

    def _authorize_revoke(self, ev, grant_id: str) -> None:
        """May ``ev.actor`` withdraw this egress grant? Or raise.

        Issuing was guarded; withdrawing was not, on either path, so one
        appended line took away authority somebody else granted. Egress
        authority is what a task's network access rests on, and a grant
        revoked out from under a running task fails it closed -- correct as
        a direction, and not something an unrelated actor gets to decide.
        """
        granter = self._granted_by.get(grant_id)
        if granter is None:
            raise NetworkError(
                f"seq {ev.seq}: {ev.actor!r} revokes egress grant "
                f"{grant_id!r}, which this log has not issued")
        if ev.actor != granter:
            raise NetworkError(
                f"seq {ev.seq}: {ev.actor!r} revokes egress grant "
                f"{grant_id!r}, granted by {granter!r}. A grant is withdrawn "
                "by whoever made it.")

    def revoke(self, grant_id: str, *, actor: str, reason: str) -> None:
        def decide(head_seq: int = -1) -> dict:
            if grant_id not in self._grants:
                raise NetworkError(f"no egress grant {grant_id!r} to revoke")
            if grant_id in self._revoked:
                raise NetworkError(
                    f"egress grant {grant_id!r} was already revoked")
            granter = self._granted_by.get(grant_id)
            if granter is not None and actor != granter:
                raise NetworkError(
                    f"{actor!r} may not revoke egress grant {grant_id!r}, "
                    f"granted by {granter!r}. A grant is withdrawn by "
                    "whoever made it.")
            return {"actor": actor, "action": ACT_NET_GRANT,
                    "target": grant_id,
                    "payload": {"grant_id": grant_id, "revoke": True,
                                "reason": reason}}

        if self.log is not None:
            self._append_decided(decide)
        else:
            decide()
            self._revoked.add(grant_id)

    def set_position(self, at_seq: int) -> None:
        """Set the log position expiry is measured against."""
        if not isinstance(at_seq, int) or isinstance(at_seq, bool):
            raise NetworkError(f"at_seq must be an int, got {at_seq!r}")
        self._at_seq = at_seq
        self._position_pinned = True

    # ---- the decision --------------------------------------------------
    def authorize(self, req: NetworkRequest, *,
                  grant_id: str | None = None,
                  body=None, secrets=None) -> NetworkDecision:
        """Decide one egress request. Never raises on denial; total.

        With no ``grant_id`` the request is checked against every live grant
        and the first that covers it decides. That is a convenience for
        callers holding several, not a widening: a request covered by none is
        still denied, and each grant is checked in full.

        THE CONFUSED DEPUTY, CHECKED BY VALUE
        -------------------------------------
        Pass a ``secrets`` store, and the ``body`` where there is one, and
        the decision also asks whether what is about to leave carries a
        credential this destination may not receive: the body, the query, and
        the host and the path, which may carry none at all. A credential in
        the first two may go where a secret grant over it, held by this
        request's actor for its task and tool, names the host. What it is not
        given it has not asked about, so headers go in ``body`` too, in a
        mapping of both, or as they will be sent. Neither grant is
        violated on its own -- that is what makes the pairing the thing worth
        checking, and what makes checking either half insufficient.

        This is the BACKSTOP for the composed operation
        (:meth:`Secret.reveal_for`), and it is the stronger of the two
        because it does not depend on the caller having chosen the safe
        method: it looks at what is actually in the body. It is still
        mediation -- a component that builds its own socket never reaches
        this function at all.

        AGAINST THE LOG AS IT IS (D-2026-156). With a log, what other
        writers appended since this authority loaded is folded first: a
        grant revoked elsewhere was otherwise still in force here.
        """
        self._refresh()
        return self._decide(req, grant_id=grant_id, body=body,
                            secrets=secrets)

    def _decide(self, req: NetworkRequest, *, grant_id: str | None = None,
                body=None, secrets=None) -> NetworkDecision:
        """The decision against this authority's state, which the caller
        has brought up to date."""
        candidates = ([grant_id] if grant_id is not None
                      else sorted(self._grants))
        rec = req.to_record()
        refusal = _refuse_shown_secret(rec, secrets)
        if refusal is not None:
            return refusal
        if not candidates:
            return NetworkDecision(
                False, "no egress grant exists; the default is no network",
                request=rec)
        last = "no egress grant covers this request"
        # THE SERVICE HALF, checked before any grant is consulted.
        #
        # Both must permit: the grant says the destination is reachable, the
        # service says the operation is contracted and the budget is not
        # spent. Doing this first means a request to a registered service
        # that is off-contract is refused with the reason that actually
        # applies, rather than with whichever grant happened not to cover it.
        svc = self.service_for(req.target.host)
        if svc is not None:
            why = svc.permits(req.target.method, req.target.path)
            if why:
                return NetworkDecision(
                    False, why, request=rec, service_id=svc.service_id,
                    service_digest=svc.digest())
            used = self._service_calls.get((svc.service_id, req.task_id), 0)
            if used >= svc.quota_per_task:
                return NetworkDecision(
                    False,
                    f"service {svc.service_id!r} has been called "
                    f"{used} time(s) for task {req.task_id!r}, at its "
                    f"{svc.quota_per_task}-call budget. A retry loop against "
                    "somebody else's rate limit is an outage you caused, and "
                    "'the grant permitted it' is true and no comfort",
                    request=rec, service_id=svc.service_id,
                    service_digest=svc.digest())

        for gid in candidates:
            ok, why = self._covers(gid, req)
            if ok:
                g = self._grants[gid]
                tgt = req.target
                addr = req.resolved_address or tgt.literal_address
                decision = NetworkDecision(
                    True, why, grant_id=gid, grant_digest=g.digest(),
                    request=rec, pinned_addresses=g.addresses,
                    # From the REQUEST, not from the grant. This is the
                    # difference between "one operation was authorized" and
                    # "an operation somewhere in this grant was authorized".
                    authorized_host=tgt.host,
                    authorized_port=tgt.port,
                    authorized_scheme=tgt.scheme,
                    authorized_address=addr,
                    address_mode=(MODE_UNPINNED_ACCEPTED if addr is None
                                  else MODE_PINNED),
                    service_id=svc.service_id if svc else None,
                    service_digest=svc.digest() if svc else None)
                refusal = _refuse_secret_pairing(decision, req, body,
                                                 secrets)
                return refusal if refusal is not None else decision
            last = why
        return NetworkDecision(False, last, request=rec)

    def _covers(self, gid: str, req: NetworkRequest) -> tuple:
        """Check one grant against one request. Order is deliberate."""
        g = self._grants.get(gid)
        t = req.target
        if g is None:
            return False, (f"no egress grant {gid!r} was ever issued; a grant "
                           "that does not appear in the log does not exist")
        if gid in self._revoked:
            return False, f"egress grant {gid!r} was revoked"
        if self._at_seq < g.issued_seq:
            # The other end of the window. Without it a grant recorded later
            # answers "was this egress permitted at seq N" for an N before it
            # existed.
            return False, (f"egress grant {gid!r} was issued at seq "
                           f"{g.issued_seq} and the log is at {self._at_seq}; "
                           "a grant does not reach backwards over traffic "
                           "that already happened")
        if (g.expires_after_seq != NEVER_EXPIRES
                and self._at_seq > g.expires_after_seq):
            return False, (f"egress grant {gid!r} expired after seq "
                           f"{g.expires_after_seq}; the log is at "
                           f"{self._at_seq}")
        if g.subject != req.actor:
            return False, (f"egress grant {gid!r} was granted to "
                           f"{g.subject!r}, not {req.actor!r}")
        if g.task_id != req.task_id:
            return False, (f"egress grant {gid!r} is confined to task "
                           f"{g.task_id!r} and cannot be used for "
                           f"{req.task_id!r}")
        if g.tool_id != req.tool_id:
            return False, (f"egress grant {gid!r} permits tool "
                           f"{g.tool_id!r}, not {req.tool_id!r}")
        if g.direction is not t.direction:
            return False, (f"egress grant {gid!r} permits "
                           f"{g.direction.value}, not {t.direction.value}")
        if t.scheme not in g.schemes:
            return False, (f"egress grant {gid!r} permits schemes "
                           f"{list(g.schemes)}, not {t.scheme!r}")
        if not g.covers_host(t.host):
            return False, (f"egress grant {gid!r} does not cover host "
                           f"{t.host!r}; its hosts are {list(g.hosts)}")
        if t.port not in g.ports:
            return False, (f"egress grant {gid!r} permits ports "
                           f"{list(g.ports)}, not {t.port}")
        if t.method not in g.methods:
            extra = (" (a mutating method is never implied by a safe one)"
                     if t.is_mutating else "")
            return False, (f"egress grant {gid!r} permits methods "
                           f"{list(g.methods)}, not {t.method!r}{extra}")
        if not g.covers_path(t.path):
            return False, (f"egress grant {gid!r} does not cover path "
                           f"{t.path!r}; its prefixes are {list(g.paths)}, "
                           "and a path that climbs is under none")
        addr = req.resolved_address or t.literal_address
        if addr is None:
            # AN ABSENT RESOLUTION IS NOT A SATISFIED PIN.
            #
            # Both checks below used to sit behind `if addr is not None`, so a
            # caller that simply omitted resolved_address skipped the address
            # CLASS check and the PINNING check together -- and a grant that
            # pinned exactly one address was satisfied by a request that
            # resolved to nothing. The bypass was one keyword argument.
            #
            # Pinning is refused here, because a pin is a statement about a
            # specific address and there is nothing to compare it to.
            #
            # The CLASS check is a different matter and is NOT refused here.
            # Authorizing by URL before resolving is this module's normal
            # calling convention, and demanding a resolver at authorize()
            # would be a new contract rather than a repair. Instead the class
            # is checked where it can be answered: socket_guard sees the
            # address the connection is actually going to, and classifies it
            # there. Deferred to the layer that has the answer rather than
            # skipped by the layer that does not.
            if g.addresses:
                return False, (
                    f"egress grant {gid!r} pins {list(g.addresses)} and this "
                    "request carries no resolved address; an unresolved "
                    "request cannot be checked against a pin, and skipping "
                    "the check is not passing it")
        else:
            try:
                cls = classify_address(addr)
            except ValueError:
                return False, f"resolved address {addr!r} is not an IP address"
            if cls.value not in g.address_classes:
                return False, (
                    f"egress grant {gid!r} permits address classes "
                    f"{list(g.address_classes)}; {addr} is {cls.value}")
            if g.addresses and addr not in g.addresses:
                return False, (
                    f"egress grant {gid!r} pins {list(g.addresses)}; the host "
                    f"resolved to {addr}, which is the signature of a name "
                    "whose answer changed between the check and the connect")
        return True, (f"egress grant {gid!r} covers {t.method} "
                      f"{t.scheme}://{t.host}:{t.port}{t.path}")

    def record(self, req: NetworkRequest, decision: NetworkDecision, *,
               actor: str) -> NetworkDecision:
        """Append the attempt and its verdict. Denials too.

        Records identity and destination, never payloads or headers: an audit
        trail that carries request bodies is a second copy of every secret the
        request contained. A host and a path are part of the destination, and
        are recorded as they were asked for unless ``authorize`` was given a
        secret store and found one there: then the refusal it returned has
        them withheld, and that is what is written.

        An allowed decision is made again here from the grants, under the
        lock. What the body and the query carry is not asked again: this
        method is not given the store.

        By whoever makes the request, about the request it is given: a record
        in another's name, or carrying the decision on another request, is
        one no replay takes, so it is refused before it is written (AUD-202).
        """
        if actor != req.actor:
            raise NetworkError(
                f"{actor!r} may not record the egress request of "
                f"{req.actor!r}; a request is recorded by whoever makes it")
        asked = req.to_record()
        if decision.request != asked and not (
                not decision.allowed and _withheld(asked, decision.request)):
            raise NetworkError(
                "the decision given is on another request than the one it "
                "would be recorded with")
        if decision.allowed:
            # A Target made by hand may hold what no parse gives, and replay
            # refuses it: refused first, or this history loads no more.
            request_from_record(req.to_record())
        if self.log is None:
            return decision
        recorded: dict = {}

        def decide(head_seq: int) -> dict:
            # DECIDED AGAIN, UNDER THE LOCK (D-2026-156). ``decision`` was
            # reached before the lock: another process may since have
            # revoked its grant or spent the budget. Two authorities each one
            # call under a budget both recorded an allowed call. What is
            # recorded -- and returned, and what the caller must act on --
            # is the decision against the log as it is.
            final = decision
            if decision.allowed:
                # at the position the record is written -- after the head,
                # the last record folded; at the head, a grant expiring there
                # allowed a request recorded past its end (AUD-109) -- then
                # back to any position a caller pinned for its own questions
                saved = self._at_seq
                self._at_seq = max(self._at_seq, head_seq + 1)
                try:
                    fresh = self._decide(req, grant_id=decision.grant_id)
                finally:
                    if self._position_pinned:
                        self._at_seq = saved
                final = fresh
            recorded["decision"] = final
            return {"actor": actor, "action": ACT_NET_REQUEST,
                    "target": req.task_id,
                    # as the decision has it: a host or a path that holds a
                    # secret is withheld there
                    "payload": {"request": final.request,
                                "decision": final.to_record(),
                                # Lifted to the top level because the quota
                                # projection reads them on every event, and
                                # a projection that has to reach into a
                                # nested record to find its own state is
                                # one more shape a forged payload can vary.
                                "service_id": final.service_id,
                                "task_id": req.task_id,
                                "allowed": final.allowed}}

        # apply() folds the record in, so the budget this object reports is
        # the budget the log holds.
        self._append_decided(decide)
        return recorded["decision"]

    def record_result(self, req: NetworkRequest, *, actor: str,
                      outcome: str, status: int | None = None,
                      response_digest: str | None = None,
                      secrets=None) -> None:
        """Record what happened, by classification rather than by content.

        Whether anybody allowed it is not asked: a response to egress nobody
        authorized is a fact to keep, and the independent reader says what
        it is. That the response is named by digest is asked. Its text was
        written where its digest belongs, which is content, and a record
        that reader refuses (AUD-229).

        The destination is written here as it is in the request's record. So
        give the store here as well: what a refusal withheld was otherwise
        written down by the answer to it (AUD-235).
        """
        if response_digest is not None and not is_digest(response_digest):
            raise NetworkError(
                "a response is recorded by its digest; what was given is not "
                "one, and what it said is not kept here")
        asked = req.to_record()
        shown = _refuse_shown_secret(asked, secrets)
        self.log.append(
            actor=actor, action=ACT_NET_RESULT, target=req.task_id,
            payload={"target": (asked if shown is None
                                else shown.request)["target"],
                     "outcome": outcome, "status": status,
                     "response_digest": response_digest})


# ---- the process layer --------------------------------------------------
#: The address of the connection is checked against the one resolution this
#: decision was issued for.
MODE_PINNED = "PINNED"

#: The grant explicitly accepted the resolve-then-connect window, so the
#: address cannot be checked at connect time. THE PORT AND EVERY OTHER
#: DIMENSION STILL CAN. "Unpinned" waives knowing which address a name
#: resolves to; it does not waive which name and port were authorized, and it
#: must never become "any host on an allowed port".
MODE_UNPINNED_ACCEPTED = "UNPINNED_ACCEPTED"


class GuardedConnection(NetworkDenied):
    """A socket connect was refused by the process-layer guard."""


@contextlib.contextmanager
def socket_guard(authority: NetworkAuthority, *, actor: str, task_id: str,
                 tool_id: str, allowed: "NetworkDecision | None" = None):
    """Refuse socket connections, and datagrams, that no live grant permits,
    for a block.

    This is the layer that catches a DEPENDENCY reaching the network -- the
    realistic case, and the one a policy check at the call site cannot see. It
    is not containment: code running inside the block can restore the original
    method, and this docstring says so rather than leaving a reader to assume
    otherwise.

    ``allowed`` is the decision that authorized the intended request. When it
    pins addresses, only those are permitted; when it does not, the connection
    is refused unless the grant behind it explicitly accepted the unpinned
    window. That is the resolve-then-connect gap, closed where it can be and
    declared where it cannot.
    """
    original = socket.socket.connect
    original_ex = socket.socket.connect_ex
    original_to = socket.socket.sendto
    original_msg = socket.socket.sendmsg

    def _realized(allowed, sock, address):
        """Return the address ``sock`` should actually connect to.

        Usually the one handed in. In the unpinned-name case it is the
        VERIFIED endpoint this guard resolved and classified -- so that the
        connection goes where the check looked, and to something this
        particular socket can use. It takes the socket because a permitted
        address class does not make an endpoint usable: family, socket type
        and protocol have to survive the resolution too.
        """
        host, port = _address_parts(address)
        # A DESTINATION IS AN ADDRESS AND A PORT.
        #
        # Both branches below used to check the half of the destination
        # they had a field for and return. The grant's ports ARE checked
        # at the decision -- _covers refuses a target whose port the
        # grant does not permit -- and then the one layer that sees the
        # connection actually being made did not check them, so a grant
        # for :443 permitted a connect to :22 on the same address, and
        # to :6379, and to anything else.
        #
        # Checked once, here, ahead of both branches, because the
        # port is the same question whether or not addresses are
        # pinned. Putting it inside one of them is how the two came to
        # disagree in the first place.
        #
        # The re-authorizing path further down does check the port --
        # it rebuilds a request carrying the real one. But that path is
        # reached only when there is NO authorizing decision, which is
        # the dependency-reached-the-network case. Every connection made
        # UNDER a decision, which is every connection this system means
        # to make, skipped the check entirely.
        # THE CONNECTION MUST REALIZE **THIS** DECISION.
        #
        # Not "must fall somewhere inside the parent grant". A decision
        # used to carry the grant's SETS -- every permitted port, every
        # pinned address -- so one issued for a.example.com:443 was
        # spendable on :8443 and on any other pinned address, and in
        # unpinned mode on an unrelated host entirely. A set on a
        # decision is a bearer token for the grant.
        #
        # The port is the dimension a socket can always observe, so it is
        # checked in both modes, against the ONE port authorized.
        if port != allowed.authorized_port:
            raise GuardedConnection(
                f"connect to {host}:{port} does not realize this "
                f"authorization, which was issued for "
                f"{allowed.authorized_host}:{allowed.authorized_port}. "
                "Another port inside the same grant is another operation, "
                "and it needs its own decision")
        if allowed.address_mode == MODE_PINNED:
            # The one resolution this decision was issued for -- not the
            # set the grant pinned. A re-resolution to a different
            # address, even another the grant pins, is a fresh operation.
            if host != allowed.authorized_address:
                raise GuardedConnection(
                    f"connect to {host}:{port} is not the address this "
                    f"authorization resolved to "
                    f"({allowed.authorized_address}); a name that "
                    "resolves differently at connect time than at check "
                    "time is the rebinding case, not a retry")
            return address
        # UNPINNED_ACCEPTED. What can still be checked, and what cannot.
        #
        # CAN: if the connect target is a NAME rather than an address, it
        # is the same kind of thing the decision authorized and is
        # compared directly. This is what stops "unpinned" becoming "any
        # hostname on an allowed port" -- the waiver is about not knowing
        # which ADDRESS a name resolves to, not about which name was
        # asked for.
        #
        # CANNOT: an IP literal here, against a decision that authorized
        # a name, is exactly the resolve-then-connect window the grant
        # accepted. Checking WHICH permitted address it is would require
        # resolving the name again, and a second resolution is a second
        # answer. Its CLASS is a different question and is checked, both
        # for a literal here and -- since P0-R11 -- for a name, by
        # resolving once below and connecting to what that resolution
        # chose.
        #
        # ALREADY CONSUMED, and not re-establishable from a bare socket
        # call: actor, task, tool, scheme, method and path. They were
        # checked by the authorization that produced this decision. The
        # socket layer sees two numbers and a string; saying so is more
        # useful than a check that pretends to cover them.
        if _maybe_ip(host) is None and host != allowed.authorized_host:
            raise GuardedConnection(
                f"connect to {host}:{port} names a different host than "
                f"this authorization, which was issued for "
                f"{allowed.authorized_host}. Waiving address pinning "
                "waives knowing which address a name resolves to; it does "
                "not waive which name was asked for")
        g = authority._grants.get(allowed.grant_id)
        # THE ADDRESS CLASS, CHECKED WHERE IT CAN BE ANSWERED.
        #
        # _covers classifies the resolved address when the request
        # carries one. When it does not -- the normal case for a caller
        # that authorizes a URL before resolving -- the class went
        # unchecked, so a granted NAME that resolves to loopback or a
        # private range reached it. This layer is holding the address the
        # connection is actually going to, so it can answer the question
        # the authorization could not.
        if g is not None:
            literal = _maybe_ip(host)
            if literal is not None:
                try:
                    cls = classify_address(literal)
                except ValueError:            # pragma: no cover - parsed
                    cls = None
                if cls is not None and cls.value not in g.address_classes:
                    raise GuardedConnection(
                        f"connect to {host}:{port} is a {cls.value} "
                        f"address and grant {allowed.grant_id!r} permits "
                        f"{list(g.address_classes)}; a granted name that "
                        "resolves inside the perimeter is the request "
                        "this class check exists for")
        if g is not None and not g.allow_unpinned_addresses:
            raise GuardedConnection(
                f"connect to {host}:{port} cannot be checked: the grant "
                "pins no addresses and has not accepted the "
                "resolve-then-connect window. Pin addresses, or set "
                "allow_unpinned_addresses on the grant to say the "
                "deployment accepts it.")
        if g is not None and _maybe_ip(host) is None:
            # A NAME, UNPINNED. THE CLASS CHECK ABOVE DID NOT RUN.
            #
            # It is guarded by `literal is not None`, so it answers only
            # for a connect target that was already an IP. The unpinned
            # case is the one where the target is a name -- which is the
            # case this whole branch exists for -- and there the class
            # went unchecked entirely. A grant permitting PUBLIC only
            # reached loopback through `localhost`, reproduced exactly
            # that way.
            #
            # RESOLVING HERE DOES NOT OPEN A SECOND WINDOW; IT CLOSES
            # ONE. The alternative is to resolve, classify, and then hand
            # the NAME back to `original`, which resolves again and may
            # get a different answer -- the rebinding case, created by
            # the check meant to prevent it. So the permitted address
            # this resolution chose is what gets connected to, and the
            # name is not resolved twice.
            #
            # Host and SNI are set by the layer above from the URL it was
            # given, not from what `connect` received, so substituting the
            # verified address preserves them.
            candidate, refusal = _select_candidate(
                _resolve_candidates(host, port, sock),
                g.address_classes, sock)
            if candidate is None:
                raise GuardedConnection(
                    f"connect to {host}:{port} {refusal} "
                    f"(grant {allowed.grant_id!r})")
            # The sockaddr whole, not its first element spliced into the
            # caller's tuple: for IPv6 it carries the flowinfo and scope
            # id the resolver chose, and a link-local address without its
            # scope is not an address.
            return candidate.sockaddr
        return address

    def _check(sock, address):
        """Where ``sock`` may connect, or a refusal. Under the decision that
        was given, or under one made here from what a socket shows.

        THE SECOND IS THE CASE THE GUARD IS FOR: a dependency reached the
        network, and nobody asked first. Its connection was authorized and
        let go at once. A name then went wherever it resolved: past the class
        of address its grant permits, and through the window its grant had
        not accepted (AUD-250). It is held to its decision as any other is.
        """
        if allowed is not None and allowed.allowed:
            return _realized(allowed, sock, address)
        host, port = _address_parts(address)
        req = NetworkRequest(
            actor=actor, task_id=task_id, tool_id=tool_id,
            target=Target(scheme="https", host=host, port=port, path="/",
                          method="GET",
                          literal_address=_maybe_ip(host)),
            resolved_address=_maybe_ip(host))
        decision = authority.authorize(req)
        if not decision.allowed:
            raise GuardedConnection(
                f"connect to {host}:{port} was not authorized: "
                f"{decision.reason}")
        return _realized(decision, sock, address)

    # ONE DECISION PATH, FOUR ENTRY POINTS. `connect` and `connect_ex` differ
    # only in how they report failure to their caller; they must not differ in
    # what they permit. All call the same `_check`, and a mutation attacks
    # each separately so they cannot drift apart silently.
    def guarded_connect(self, address):
        return original(self, _check(self, address))

    def guarded_connect_ex(self, address):
        return original_ex(self, _check(self, address))

    # A DATAGRAM NEEDS NO CONNECTION, and a stream may open with its first
    # bytes: these two name where they send. Telemetry often leaves so, and
    # left with no grant at all (AUD-251). What names no address goes where
    # its socket was connected.
    def guarded_sendto(self, data, flags, address=None):
        if address is None:                     # sendto(data, address)
            return original_to(self, data, _check(self, flags))
        return original_to(self, data, flags, _check(self, address))

    def guarded_sendmsg(self, buffers, ancdata=(), flags=0, address=None):
        if address is None:
            return original_msg(self, buffers, ancdata, flags)
        return original_msg(self, buffers, ancdata, flags,
                            _check(self, address))

    _install(guarded_connect, guarded_connect_ex, guarded_sendto,
             guarded_sendmsg)
    try:
        yield
    finally:
        _install(original, original_ex, original_to, original_msg)


def _install(connect, connect_ex, sendto, sendmsg) -> None:
    # Replacing the class's methods IS the mechanism, so mypy's
    # method-assign is ignored on these four lines and nowhere else; that
    # the guard is installed, judges every connection, and is removed on
    # exit is what tests/test_agent_netauth.py proves (W26 attacks the
    # removal).
    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    # And the two that send where they name, for the same reason (AUD-251).
    socket.socket.sendto = sendto  # type: ignore[method-assign]
    socket.socket.sendmsg = sendmsg  # type: ignore[method-assign]


def _address_parts(address) -> tuple:
    """(host, port) from whatever ``connect`` was handed. Fail closed."""
    if isinstance(address, (bytes, str)):
        # A UNIX-domain path. Not egress, but not something this guard can
        # reason about either, so it is refused rather than waved through.
        raise GuardedConnection(
            f"connect to a non-inet address ({address!r}) is refused; this "
            "guard reasons about host and port, and cannot classify anything "
            "else")
    try:
        host, port = address[0], address[1]
    except (TypeError, IndexError, KeyError) as exc:
        raise GuardedConnection(
            f"connect address {address!r} is not (host, port): {exc}") from exc
    return str(host), int(port)


#: Socket-type bits that describe HOW a socket behaves rather than WHAT it is.
#: ``socket.socket(...).type`` may carry them on Linux, and comparing a type
#: carrying them against ``SOCK_STREAM`` by equality silently fails.
_TYPE_FLAGS = (getattr(socket, "SOCK_NONBLOCK", 0)
               | getattr(socket, "SOCK_CLOEXEC", 0))


def _base_socktype(value: int) -> int:
    """The socket type with behaviour flags masked off."""
    return int(value) & ~_TYPE_FLAGS


@dataclass(frozen=True)
class ResolvedCandidate:
    """One endpoint a name resolved to, with everything needed to use it.

    WHY THIS IS A RECORD AND NOT A ``sockaddr``. The first version of this
    code kept only the sockaddr, having satisfied itself that the address
    CLASS was permitted. A permitted class does not make an endpoint usable:
    a hostname on a dual-stack host resolves to both an IPv6 and an IPv4
    endpoint, and handing the IPv6 one to an ``AF_INET`` socket raises

        TypeError: AF_INET address must be a pair (host, port)

    which is not a governed refusal, it is a crash. The dimensions below are
    exactly the ones the connection needs and the ones that were being
    dropped one line after ``getaddrinfo`` returned them.
    """

    family: int
    socktype: int
    proto: int
    sockaddr: tuple
    address: str
    address_class: str

    def usable_by(self, sock) -> bool:
        """Whether a socket can actually connect to this endpoint.

        ``proto == 0`` on either side means "chosen implicitly", which is
        compatible with whatever the other side names -- refusing that would
        reject ordinary ``socket.socket(AF_INET, SOCK_STREAM)``, whose
        ``proto`` is 0 while ``getaddrinfo`` reports ``IPPROTO_TCP``.
        """
        if sock.family != self.family:
            return False
        if _base_socktype(sock.type) != _base_socktype(self.socktype):
            return False
        return sock.proto == 0 or self.proto == 0 or sock.proto == self.proto

    def describe(self) -> str:
        fam = getattr(self.family, "name", self.family)
        return f"{self.address} ({self.address_class}, {fam})"


def _resolve_candidates(host: str, port: int, sock) -> tuple:
    """Resolve ``host`` ONCE, as the endpoints this socket could use.

    Resolution is parameterized by the socket's own type and protocol -- a
    UDP socket must not be resolved as TCP and then told the answer describes
    its operation -- but deliberately NOT by its family: asking for
    ``AF_UNSPEC`` returns the incompatible answers too, so a refusal can say
    "it resolved to ``::1`` and this socket is AF_INET" instead of failing
    with a bare ``gaierror``.

    A resolution failure is left to propagate as ``socket.gaierror``, exactly
    as it would without this guard. A name that does not resolve is not a
    policy decision.
    """
    infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC,
                               _base_socktype(sock.type), sock.proto)
    out = []
    for family, socktype, proto, _canon, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue                              # pragma: no cover
        host_addr = str(sockaddr[0])              # IPv4/IPv6: a str
        try:
            cls = classify_address(host_addr)
        except ValueError:                        # pragma: no cover - from OS
            continue
        out.append(ResolvedCandidate(family=family, socktype=socktype,
                                     proto=proto, sockaddr=sockaddr,
                                     address=host_addr,
                                     address_class=cls.value))
    return tuple(out)


def _select_candidate(candidates, classes, sock):
    """The endpoint to connect to, or ``None`` with the reason it is not one.

    Returns ``(candidate, refusal)``; exactly one is set.

    WHEN A NAME RESOLVES TO BOTH PERMITTED AND FORBIDDEN ANSWERS, a permitted
    one may be selected. The connection goes to exactly one endpoint and that
    endpoint is inside the grant, so the forbidden answer is never reached.
    The stricter reading -- any forbidden answer poisons the resolution --
    would make a dual-stack host unusable whenever one family maps somewhere
    the grant does not permit, without protecting anything: the address that
    would be connected to is checked either way. Chosen deliberately, and
    ``test_a_mixed_resolution_selects_a_permitted_compatible_candidate``
    is what says so.
    """
    if not candidates:                            # pragma: no cover - gaierror
        return None, "the name resolved to no usable address"
    in_class = [c for c in candidates if c.address_class in classes]
    if not in_class:
        return None, (
            f"resolves to {[c.describe() for c in candidates]} and the grant "
            f"permits {sorted(classes)}; waiving address PINNING waives "
            "knowing WHICH permitted address a name resolves to, not whether "
            "it resolves inside the perimeter at all")
    usable = [c for c in in_class if c.usable_by(sock)]
    if not usable:
        fam = getattr(sock.family, "name", sock.family)
        return None, (
            f"resolves to {[c.describe() for c in in_class]}, which the grant "
            f"permits, but none is usable by this {fam} "
            f"type={_base_socktype(sock.type)} proto={sock.proto} socket. "
            "A permitted address class does not make an endpoint usable, and "
            "connecting to an incompatible one is a crash rather than a "
            "decision")
    return usable[0], ""


def _maybe_ip(host: str) -> str | None:
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        return None
