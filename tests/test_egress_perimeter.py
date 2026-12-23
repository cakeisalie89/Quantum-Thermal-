"""The egress perimeter: what an address is, who may contract a host, and a
malformed record refused in the reducer's own words (AUD-057 to AUD-059).

AUD-057. A grant permits address classes, PUBLIC only by default, because
reaching an inside network from a governed tool is a different act. The
classifier called the shared address space, 100.64.0.0/10, PUBLIC, though
the classes say it is PRIVATE; and it classified an IPv4 address carried in
IPv6 by its IPv6 flags, so that where the interpreter reads those flags as
IPv6 (CPython 3.12.3, this container's) ``::ffff:127.0.0.1`` read as
PRIVATE rather than LOOPBACK. CPython 3.12.13 and 3.13.17 read the address
carried, so a test below puts the older flags back (D-2026-195). Both the decision and
the socket guard ask the classifier.

AUD-058. Three malformed network records raised KeyError out of the
reducer, where its refusals are NetworkError.

AUD-059. A service contract narrows what a grant permits on the hosts it
claims. Anyone could register one, under a role registry too, and a request
was decided by the first registered service, by name, among those claiming
its host -- so a wider contract under a name that sorts first lifted a
narrower one's operations and budget.

No test here makes a connection. Where the socket guard is exercised, the
name resolves to the address under test and ``socket.socket.connect`` is
replaced before the guard keeps it as the original: a connection the guard
lets through is recorded, not made.

AUD-206, AUD-207. The URL judged is parsed again by whatever makes the
request. A backslash inside a host ends it for ``requests`` and stays in it
for ``urlsplit``, so a wildcard grant covered a request to another host; and
an escaped ``..`` was a name like any other, so a grant on ``/v1`` covered
``/v1/%2e%2e/admin``.
"""
from __future__ import annotations

import posixpath
import random
import re
import socket
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as RC  # noqa: E402
from agent_substrate import roles as R  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.netauth import (  # noqa: E402
    ACT_NET_GRANT, ACT_SERVICE_REGISTER, AddressClass, EgressGrant,
    GuardedConnection, MalformedTarget, NetworkAuthority, NetworkError,
    NetworkRequest, ServiceOperation, classify_address, grant, parse_target,
    service, socket_guard)
from agent_substrate.reconstruct import reconstruct_subsystems  # noqa: E402

ACTOR, TASK, TOOL = "worker", "t1", "tool"
HOST = "api.example.org"


# ------------------------------------------------- AUD-057: the address
@pytest.mark.parametrize("addr, cls", [
    ("100.64.0.0", "PRIVATE"),
    ("100.64.0.1", "PRIVATE"),
    ("100.100.100.100", "PRIVATE"),
    ("100.127.255.255", "PRIVATE"),
    ("100.63.255.255", "PUBLIC"),           # just outside, either side
    ("100.128.0.0", "PUBLIC"),
    ("::ffff:127.0.0.1", "LOOPBACK"),
    ("::ffff:0.0.0.0", "SPECIAL"),
    ("::ffff:10.0.0.1", "PRIVATE"),
    ("::ffff:169.254.169.254", "PRIVATE"),
    ("::ffff:100.64.0.1", "PRIVATE"),
    ("::ffff:93.184.216.34", "PUBLIC"),
    ("93.184.216.34", "PUBLIC"),            # and the classes as they were
    ("127.0.0.1", "LOOPBACK"),
    ("10.0.0.1", "PRIVATE"),
    ("0.0.0.0", "SPECIAL"),
    ("fec0::1", "PRIVATE"),                 # AUD-205: site-local
    ("feff:ffff::1", "PRIVATE"),
    ("2606:2800:220:1::1", "PUBLIC"),
])
def test_an_address_is_classified_by_where_it_reaches(addr, cls):
    assert classify_address(addr).value == cls


def _older_ipv6_flags(monkeypatch) -> None:
    """The flags of an interpreter that reads an IPv4 address carried in
    IPv6 as IPv6 (D-2026-195). CPython 3.12.3, this container's, says
    ``::ffff:127.0.0.1`` is not loopback and ``::ffff:0.0.0.0`` is not
    unspecified; 3.12.13 and 3.13.17 answer as the IPv4 address carried,
    and where they do, the test above holds whether or not the classifier
    reads the address carried."""
    import ipaddress
    monkeypatch.setattr(ipaddress.IPv6Address, "is_loopback",
                        property(lambda self: int(self) == 1))
    monkeypatch.setattr(ipaddress.IPv6Address, "is_unspecified",
                        property(lambda self: int(self) == 0))
    assert not ipaddress.ip_address("::ffff:127.0.0.1").is_loopback
    assert not ipaddress.ip_address("::ffff:0.0.0.0").is_unspecified


@pytest.mark.parametrize("addr, cls", [
    ("::ffff:127.0.0.1", "LOOPBACK"),
    ("::ffff:0.0.0.0", "SPECIAL"),
    ("::1", "LOOPBACK"),                    # IPv6's own, as they were
    ("::", "SPECIAL"),
])
def test_a_mapped_address_is_classified_alike_on_any_interpreter(
        monkeypatch, addr, cls):
    _older_ipv6_flags(monkeypatch)
    assert classify_address(addr).value == cls


def _auth(classes=(AddressClass.PUBLIC,), *, unpinned=False):
    a = NetworkAuthority()
    a.issue(grant(grant_id="g1", subject=ACTOR, task_id=TASK, tool_id=TOOL,
                  schemes=("https",), hosts=(HOST,), ports=(443,),
                  methods=("GET",), address_classes=classes,
                  allow_unpinned_addresses=unpinned), actor="issuer")
    return a


def _req(resolved=None, path="/v1/data"):
    return NetworkRequest(actor=ACTOR, task_id=TASK, tool_id=TOOL,
                          target=parse_target(f"https://{HOST}{path}"),
                          resolved_address=resolved)


@pytest.mark.parametrize("addr", ["100.64.0.1", "100.127.255.254"])
def test_a_public_grant_does_not_reach_shared_address_space(addr):
    d = _auth().authorize(_req(addr))
    assert d.allowed is False
    assert "PRIVATE" in d.reason
    assert _auth().authorize(_req("100.128.0.1")).allowed is True


def test_a_private_grant_does_not_reach_loopback_by_a_mapped_address():
    a = _auth((AddressClass.PRIVATE,))
    assert a.authorize(_req("::ffff:127.0.0.1")).allowed is False
    assert a.authorize(_req("::ffff:0.0.0.0")).allowed is False
    assert a.authorize(_req("::ffff:10.0.0.1")).allowed is True


def _steer(monkeypatch, addr, family=socket.AF_INET) -> list:
    """HOST resolves to ``addr`` alone, and no connection leaves the test."""
    made: list = []
    real = socket.getaddrinfo

    def resolve(name, port, fam=0, socktype=0, proto=0, flags=0):
        if name != HOST:
            return real(name, port, fam, socktype, proto, flags)
        sockaddr = ((addr, port) if family == socket.AF_INET
                    else (addr, port, 0, 0))
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "",
                 sockaddr)]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket.socket, "connect",
                        lambda sock, address: made.append(address))
    return made


def _through_the_guard(a, family=socket.AF_INET) -> str:
    d = a.authorize(_req())
    assert d.allowed, d.reason
    s = socket.socket(family, socket.SOCK_STREAM)
    try:
        with socket_guard(a, actor=ACTOR, task_id=TASK, tool_id=TOOL,
                          allowed=d):
            s.connect((HOST, 443))
        return "CONNECTED"
    except GuardedConnection as exc:
        return f"REFUSED: {exc}"
    finally:
        s.close()


@pytest.mark.parametrize("addr, verdict", [
    ("100.64.0.1", "REFUSED"),
    ("93.184.216.34", "CONNECTED"),
])
def test_the_guard_does_not_connect_a_public_grant_to_shared_address_space(
        monkeypatch, addr, verdict):
    made = _steer(monkeypatch, addr)
    out = _through_the_guard(_auth(unpinned=True))
    assert out.startswith(verdict), out
    assert made == ([] if verdict == "REFUSED" else [(addr, 443)])


def _ipv6_sockets() -> bool:
    try:
        socket.socket(socket.AF_INET6, socket.SOCK_STREAM).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6_sockets(), reason="no IPv6 sockets here")
@pytest.mark.parametrize("classes, verdict", [
    ((AddressClass.PRIVATE,), "REFUSED"),
    ((AddressClass.LOOPBACK,), "CONNECTED"),
])
def test_the_guard_classifies_a_mapped_address_as_what_it_reaches(
        monkeypatch, classes, verdict):
    made = _steer(monkeypatch, "::ffff:127.0.0.1", socket.AF_INET6)
    out = _through_the_guard(_auth(classes, unpinned=True), socket.AF_INET6)
    assert out.startswith(verdict), out
    assert len(made) == (verdict == "CONNECTED")


# --------------------------------------------- AUD-058: the reducer's words
@pytest.mark.parametrize("action, payload, words", [
    (ACT_NET_GRANT, {"revoke": True}, "a revocation names no egress grant"),
    (ACT_NET_GRANT, {"revoke": True, "grant_id": ["g1"]},
     "a revocation names no egress grant"),
    (ACT_NET_GRANT, {"grant_id": "g1"},
     "network.grant carries no grant record"),
    (ACT_SERVICE_REGISTER, {}, "network.service carries no service record"),
])
def test_a_malformed_network_record_is_refused_in_the_reducers_words(
        tmp_path, action, payload, words):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="someone", action=action, target="t", payload=payload)
    with pytest.raises(NetworkError, match=rf"seq \d+: {words}"):
        NetworkAuthority(log).load()
    assert reconstruct_subsystems(log).anomalies, "the second reader notes it"


# ------------------------------------------ AUD-059: who contracts a host
REG = R.RoleRegistry([
    R.RoleGrant("g-eve", "eve", R.EGRESS_ISSUER, (f"egress:{HOST}",)),
    R.RoleGrant("g-ivy", "ivy", R.EGRESS_ISSUER,
                ("egress:other.example.org",)),
])


def _svc(sid="zz-contract", hosts=(HOST,), path="/v1/read", quota=1):
    return service(service_id=sid, hosts=hosts,
                   operations=(ServiceOperation("GET", path),),
                   quota_per_task=quota)


def _governed(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    a = NetworkAuthority(log, roles=REG).load()
    a.issue(EgressGrant(grant_id="eg1", subject=ACTOR, task_id=TASK,
                        tool_id=TOOL, schemes=("https",), hosts=(HOST,),
                        ports=(443,), methods=("GET",),
                        allow_unpinned_addresses=True), actor="eve")
    return log, a


def _written_around(log, svc, actor):
    log.append(actor=actor, action=ACT_SERVICE_REGISTER,
               target=svc.service_id,
               payload={"service": svc.body(),
                        "service_digest": svc.digest()})


def test_only_an_egress_issuer_over_its_hosts_contracts_a_host(tmp_path):
    log, a = _governed(tmp_path)
    # in the writer's words, not of a record the log does not have (AUD-229)
    with pytest.raises(NetworkError, match="^" + R.NOT_GRANTED):
        a.register_service(_svc(), actor="mallory")
    with pytest.raises(NetworkError, match="^" + R.OUT_OF_SCOPE):
        a.register_service(_svc(), actor="ivy")
    a.register_service(_svc(), actor="eve")                 # the control
    a.register_service(_svc(sid="other", hosts=("other.example.org",)),
                       actor="ivy")
    again = NetworkAuthority(EventLog(log.path), roles=REG).load()
    assert again.services() == ("other", "zz-contract")


def test_a_contract_nobody_may_make_is_refused_by_both_readers(tmp_path):
    log, _ = _governed(tmp_path)
    _written_around(log, _svc(sid="rogue"), "mallory")
    with pytest.raises(NetworkError, match=R.NOT_GRANTED):
        NetworkAuthority(EventLog(log.path), roles=REG).load()
    sub = reconstruct_subsystems(log, roles=REG)
    assert "rogue" not in sub.services
    assert any(R.NOT_GRANTED in x for x in sub.anomalies), sub.anomalies


@pytest.mark.parametrize("a, b, overlap", [
    (HOST, HOST, True),
    ("API.Example.org.", HOST, True),
    (HOST, "other.example.org", False),
    ("*.example.org", HOST, True),
    ("*.example.org", "example.org", False),
    ("*.example.org", "*.api.example.org", True),
    ("*.org", "*.example.org", True),
    ("*.a.org", "*.b.org", False),
])
def test_when_two_host_patterns_overlap(a, b, overlap):
    from agent_substrate.netauth import patterns_overlap
    from agent_substrate.reconstruct import _sub_hosts_overlap
    assert patterns_overlap(a, b) is overlap
    assert patterns_overlap(b, a) is overlap
    assert _sub_hosts_overlap(a, b) is overlap
    assert _sub_hosts_overlap(b, a) is overlap


def test_a_second_contract_for_a_contracted_host_is_refused(tmp_path):
    """The displacement, as it was: a wider contract under a name that sorts
    first decided instead of the narrower one in force."""
    log, a = _governed(tmp_path)
    a.register_service(_svc(), actor="eve")
    assert a.authorize(_req(path="/v1/admin")).allowed is False
    wider = _svc(sid="aa-anything", path="/", quota=1000)
    with pytest.raises(NetworkError, match="decided by one contract"):
        a.register_service(wider, actor="eve")
    a.register_service(_svc(), actor="eve")       # the same, again: not two
    _written_around(log, wider, "eve")
    with pytest.raises(NetworkError, match="decided by one contract"):
        NetworkAuthority(EventLog(log.path), roles=REG).load()
    sub = reconstruct_subsystems(log, roles=REG)
    assert set(sub.services) == {"zz-contract"}
    assert any("decided by one contract" in x for x in sub.anomalies)


def test_one_host_one_contract_holds_with_no_role_registry(tmp_path):
    a = NetworkAuthority(EventLog(tmp_path / "log.jsonl")).load()
    a.register_service(_svc(hosts=("*.example.org",)), actor="anyone")
    with pytest.raises(NetworkError, match="decided by one contract"):
        a.register_service(_svc(sid="aa"), actor="anyone")
    local = NetworkAuthority()                       # and with no log at all
    local.register_service(_svc(), actor="anyone")
    with pytest.raises(NetworkError, match="decided by one contract"):
        local.register_service(_svc(sid="aa"), actor="anyone")


# -------------------------------- AUD-206, AUD-207: one URL, two readings
def _allowed(url, **over):
    """Whether an authority whose one grant is on ``*.allowed.test``, under
    ``/v1``, allows a request to ``url``."""
    kw = dict(grant_id="g", subject=ACTOR, task_id=TASK, tool_id=TOOL,
              schemes=("https",), hosts=("*.allowed.test",), ports=(443,),
              methods=("GET",), paths=("/v1",))
    a = NetworkAuthority(None)
    a.issue(grant(**{**kw, **over}), actor="owner")
    return a.authorize(NetworkRequest(actor=ACTOR, task_id=TASK, tool_id=TOOL,
                                      target=parse_target(url))).allowed


#: To ``urlsplit`` each is a name below allowed.test. requests ends the first
#: at its backslash, as the URL standard does, and goes to evil.test; curl
#: 7.80.0 to 7.83.0 decoded the second and did the same (CVE-2022-27780). No
#: resolver holds the rest, and what a client makes of one is the client's.
APART = ["evil.test\\.allowed.test", "evil.test%2f.allowed.test",
         "evil.test%5c.allowed.test", "evil.test%23.allowed.test",
         "evil.test%00.allowed.test", "evil.test\x00.allowed.test",
         "evil.test .allowed.test", "evil.test;.allowed.test",
         "evil.test,.allowed.test", "evil.test|.allowed.test",
         "evil.test\x7f.allowed.test", ".allowed.test", "a..allowed.test",
         "a.allowed.test..", "\u00e4.allowed.test",
         "evil.test\uff3c.allowed.test"]


@pytest.mark.parametrize("host", APART)
def test_a_host_two_clients_read_apart_is_refused(host):
    with pytest.raises(MalformedTarget, match="no name every client reads"):
        _allowed(f"https://{host}/v1")


@pytest.mark.parametrize("host", ["a.allowed.test", "A-1_b.Allowed.TEST.",
                                  "xn--4ca.allowed.test"])
def test_control_a_host_name_is_taken(host):
    assert _allowed(f"https://{host}/v1")


@pytest.mark.parametrize("host", ["10.0.0.7", "[::1]", "[fe80::1%25eth0]"])
def test_control_an_address_is_no_name_and_is_taken(host):
    assert parse_target(f"https://{host}/v1").literal_address


def test_a_url_the_parse_takes_has_one_host():
    """Read again by a client that ends a host where RFC 3986 and the URL
    standard between them do, and by one that decodes it first."""
    rng, taken = random.Random(206), 0
    parts = ["evil.test", "a", "allowed", "test", ".", ".", ".", "\\", "%2f",
             "%5C", "%", " ", "@", ":", "#", "?", "/", ";", "-", "_", "\t",
             "\u3002", "\uff0f", "[", "]", "443"]
    for _ in range(4000):
        host = "".join(rng.choices(parts, k=rng.randint(1, 5)))
        url = f"https://{host}.allowed.test/v1"
        try:
            target = parse_target(url)
        except MalformedTarget:
            continue
        taken += 1
        for read in (url, unquote(url)):
            there = re.match(r"https://([^\\/?#]*)",
                             read.replace("\t", "")).group(1)
            assert there.lower().split(":")[0] == target.host, (url, target)
    assert taken > 300, taken


#: Under /v1 as written, and above it to something: once decoded, as RFC 3986
#: has %2e and requests sends it, or as nginx reads %2F; decoded twice; with
#: a backslash for a slash, as browsers read one; or with a segment's
#: parameters dropped, as Tomcat drops them.
CLIMBS = ["/v1/../admin", "/v1/..", "/v1/%2e%2e/admin", "/v1/%2E%2e/admin",
          "/v1/.%2e/admin", "/v1/%2e./admin", "/v1/x/%2e%2e/%2e%2e/admin",
          "/v1/..%2fadmin", "/v1/x%2F..%2f..%2fadmin", "/v1/%252e%252e/admin",
          "/v1/%25252e%25252e%25252fadmin", "/v1/..\\admin",
          "/v1/x\\..\\..\\admin", "/v1/%5c..%5cadmin", "/v1/..;/admin",
          "/v1/..;a=b/admin", "/v1/..%3b/admin"]
STAYS = ["/v1", "/v1/", "/v1/x", "/v1/%2e/x", "/v1/a%20b", "/v1/.../x",
         "/v1/..x/y", "/v1/x..", "/v1/a;b=..", "/v1/50%25", "/v1/%zz",
         "/v1/x%2fy", "/v1/%E4%BD%A0", "/v1/x%", "/v1/%2"]


def _under(path) -> tuple:
    """What a grant on /v1, a contract for it and the second reader say."""
    g = grant(grant_id="g", subject=ACTOR, task_id=TASK, tool_id=TOOL,
              schemes=("https",), hosts=(HOST,), ports=(443,),
              methods=("GET",), paths=("/v1",))
    s = service(service_id="s", hosts=(HOST,), quota_per_task=1,
                operations=(ServiceOperation("GET", "/v1"),))
    return (g.covers_path(path), not s.permits("GET", path),
            RC._sub_path_under("/v1", path))


@pytest.mark.parametrize("path", CLIMBS)
def test_a_path_that_climbs_on_some_reading_is_under_no_prefix(path):
    assert _under(path) == (False, False, False)
    assert not _allowed(f"https://a.allowed.test{path}")


@pytest.mark.parametrize("path", STAYS)
def test_control_a_path_that_climbs_on_none_is_under_its_prefix(path):
    assert _under(path) == (True, True, True)


def test_a_covered_path_stays_under_its_prefix_however_it_is_read():
    """Each way of reading it resolved by the standard library, which the
    rule does not ask; and the three that match paths agree on every one."""
    rng, covered = random.Random(207), 0
    parts = ["/", "/", "/", "..", ".", "%2e", "%2E", "%2f", "%5c", "%25",
             "2e", "25", "\\", ";", "%3b", "x", "v1", "%", "%c0%ae"]
    for _ in range(6000):
        path = "/v1" + "".join(rng.choices(parts, k=rng.randint(1, 8)))
        said = _under(path)
        assert len(set(said)) == 1, (path, said)
        if not said[0]:
            continue
        covered += 1
        for _ in range(9):                  # 8 parts nest no deeper
            for read in (path, path.replace("\\", "/")):
                for seen in (read, re.sub(r";[^/]*", "", read)):
                    there = posixpath.normpath(seen)
                    assert there == "/v1" or there.startswith("/v1/"), (
                        path, there)
            path = unquote(path)
    assert covered > 300, covered
