"""A recorded egress request, read back (AUD-202).

``NetworkAuthority.record`` decides under the lock and writes what it
decided. Nothing asked a record another writer appended: the authority's
replay counted any allowed one against its task's budget, and the second
reader asked only whether the grant it cited was in force. An allowed call by
one actor in another's name, or to a host no grant covered, read back clean.

Each forgery here is a record an authority wrote with one thing changed, so
what refuses it is the rule it breaks and nothing else.
"""
from __future__ import annotations

import copy
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.netauth import (  # noqa: E402
    ACT_NET_REQUEST, MAX_URL_LEN, AddressClass, MalformedTarget,
    NetworkAuthority, NetworkError, NetworkRequest, ServiceOperation,
    classify_address, grant, parse_target, service,
)

ACTOR, TASK, TOOL = "agent-1", "task-1", "fetch"
HOST = "api.example.com"


def _grant(**over):
    kw = dict(grant_id="g1", subject=ACTOR, task_id=TASK, tool_id=TOOL,
              schemes=("https",), hosts=(HOST, "*.cdn.example.com",
                                         "other.test"),
              ports=(443, 8443), methods=("GET", "POST"), paths=("/v1",))
    kw.update(over)
    return grant(**kw)


def _req(url=f"https://{HOST}/v1/records", method="GET", *, resolved=None):
    return NetworkRequest(actor=ACTOR, task_id=TASK, tool_id=TOOL,
                          target=parse_target(url, method=method),
                          resolved_address=resolved)


def _world(tmp_path, *grants, quota=3):
    """A contract over one host, and the grants, each really issued."""
    a = NetworkAuthority(EventLog(tmp_path / "log.jsonl")).load()
    a.register_service(
        service(service_id="registrar", hosts=(HOST,), quota_per_task=quota,
                operations=(ServiceOperation("GET", "/v1"),
                            ServiceOperation("POST", "/v1/records"))),
        actor="scheduler")
    for g in grants or (_grant(),):
        a.issue(g, actor="scheduler")
    return a


def _record(a, req=None, **kw):
    """The payload the authority wrote for one request."""
    req = req or _req()
    a.record(req, a.authorize(req, **kw), actor=ACTOR)
    return copy.deepcopy(a.log.read()[-1].payload)


def _primary(a) -> NetworkAuthority:
    return NetworkAuthority(EventLog(a.log.path)).load()


def _second(a):
    return rc.reconstruct_subsystems(EventLog(a.log.path))


def _both(p, key, value):
    """The request changed, and the decision on it with it."""
    for r in (p["request"], p["decision"]["request"]):
        (r["target"] if key in r["target"] else r)[key] = value


def _elsewhere(p):
    _both(p, "host", "evil.test")
    p["decision"]["authorized_host"] = "evil.test"
    p["service_id"] = p["decision"]["service_id"] = None
    p["decision"]["service_digest"] = None


def _apart(p):
    """A name below the wildcard to one client, evil.test to another."""
    _both(p, "host", "evil.test\\.cdn.example.com")
    p["decision"]["authorized_host"] = "evil.test\\.cdn.example.com"
    p["service_id"] = p["decision"]["service_id"] = None
    p["decision"]["service_digest"] = None


def _port(p):
    _both(p, "port", 444)
    p["decision"]["authorized_port"] = 444


def _cleartext(p):
    _both(p, "scheme", "http")
    p["decision"]["authorized_scheme"] = "http"


def _address(p):
    _both(p, "resolved_address", "169.254.169.254")
    p["decision"].update(authorized_address="169.254.169.254",
                         address_mode="PINNED")


def _task(p):
    _both(p, "task_id", "task-2")
    p["task_id"] = "task-2"


def _query(p):
    for r in (p["request"], p["decision"]["request"]):
        r["target"]["has_query"] = "key=1"


def _uncontracted(p):
    """Under the grant's path and not under the contract's."""
    _both(p, "method", "POST")


#: what is changed, then what the authority's replay says and what the
#: second reader says: each rule in its reader's own words.
FORGED = {
    "in another's name": (
        lambda p: _both(p, "actor", "agent-2"),
        "a request is recorded by whoever makes it",
        "the requester is who recorded it"),
    "a call spent on another task": (
        lambda p: p.update(task_id="task-2"),
        "is recorded under 'task-2'", "is recorded against 'task-2'"),
    "a decision on another request": (
        lambda p: p["request"]["target"].update(host="evil.test"),
        "is not the decision on it", "with a decision that is not on it"),
    "a refusal recorded as allowed": (
        lambda p: p["decision"].update(allowed=False),
        "is not the decision on it", "is not the one stated"),
    "a service the decision does not name": (
        lambda p: p.update(service_id=None),
        "is not the decision on it", "is not the one stated"),
    "no word on whether it was allowed": (
        lambda p: p.update(allowed="yes"),
        "does not say whether it was allowed", "whether it was allowed"),
    "no decision": (
        lambda p: p.update(decision=None),
        "carries no request, no decision", "is not a request, the decision"),
    "a grant never issued": (
        lambda p: p["decision"].update(grant_id="g9"),
        "was ever issued", "which this log never issued"),
    "no grant": (
        lambda p: p["decision"].update(grant_id=None),
        "names no grant", "which this log never issued"),
    "another tool": (
        lambda p: _both(p, "tool_id", "shell"),
        "permits tool 'fetch'", r"does not cover this request \(tool\)"),
    "a host outside the grant": (
        _elsewhere, "does not cover host 'evil.test'",
        r"does not cover this request \(host\)"),
    "a host two clients read apart": (
        _apart, "is no name every client reads alike",
        "which is no host name"),
    "a port outside the grant": (
        _port, "permits ports", r"does not cover this request \(port\)"),
    "a scheme outside the grant": (
        _cleartext, "permits schemes",
        r"does not cover this request \(scheme\)"),
    "a method outside the grant": (
        lambda p: _both(p, "method", "DELETE"),
        "no contracted operation", r"does not cover this request \(method\)"),
    "an operation outside the contract": (
        _uncontracted, "no contracted operation",
        "has no contracted operation POST '/v1/admin'"),
    "an address of another class": (
        _address, "permits address classes",
        r"does not cover this request \(address\)"),
    "other terms of the grant": (
        lambda p: p["decision"].update(grant_digest="0" * 64),
        "states grant_digest other than", "states other terms than"),
    "another host authorized": (
        lambda p: p["decision"].update(authorized_host="evil.test"),
        "states authorized_host other than", "states other terms than"),
    "a query by what it says": (
        _query, "is not in the form the parse writes one in",
        "says something else of a query than that there was one"),
    "a field no decision has": (
        lambda p: p["decision"].update(approved=True),
        "states approved other than", "states other terms than"),
}


@pytest.mark.parametrize("name", FORGED)
def test_a_forged_allowed_request_is_refused_by_both_readers(tmp_path, name):
    change, primary, second = FORGED[name]
    a = _world(tmp_path)
    url = f"https://{HOST}/v1/admin" if change is _uncontracted else None
    p = _record(a, _req(url) if url else None)
    change(p)
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match=primary):
        _primary(a)
    recon = _second(a)
    assert len(recon.anomalies) == 1, recon.anomalies
    with pytest.raises(AssertionError, match=second):
        assert not recon.anomalies, recon.anomalies[0]
    assert recon.service_calls == {("registrar", TASK): 1}, (
        "a call the second reader refuses was spent")


def test_another_task_s_grant_covers_nothing(tmp_path):
    """The record is whole, and about the task it says; the grant is not."""
    a = _world(tmp_path)
    p = _record(a)
    _task(p)
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target="task-2",
                 payload=p)
    with pytest.raises(NetworkError, match="is confined to task 'task-1'"):
        _primary(a)
    assert any("does not cover this request (task)" in x
               for x in _second(a).anomalies)


def test_a_request_appended_by_another_actor_is_refused(tmp_path):
    """The record is the requester's own, and somebody else's append."""
    a = _world(tmp_path)
    p = _record(a)
    a.log.append(actor="mallory", action=ACT_NET_REQUEST, target=TASK,
                 payload=p)
    with pytest.raises(NetworkError, match="was appended by 'mallory'"):
        _primary(a)
    assert any("was appended by 'mallory'" in x for x in _second(a).anomalies)


def test_a_grant_covers_its_subject_s_requests_alone(tmp_path):
    """An actor recording its own request under a grant to another."""
    a = _world(tmp_path)
    p = _record(a)
    _both(p, "actor", "agent-2")
    a.log.append(actor="agent-2", action=ACT_NET_REQUEST, target=TASK,
                 payload=p)
    with pytest.raises(NetworkError, match="was granted to 'agent-1'"):
        _primary(a)
    assert any("does not cover this request (subject)" in x
               for x in _second(a).anomalies)


def test_a_call_past_the_budget_is_refused_by_both_readers(tmp_path):
    a = _world(tmp_path, quota=2)
    p = _record(a)
    _record(a)
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match="at its 2-call budget"):
        _primary(a)
    assert any("past its 2-call budget" in x for x in _second(a).anomalies)


def test_a_call_recorded_past_its_grant_is_refused(tmp_path):
    """Judged where the record stands, not at the last one either reader
    folded, where the grant was still in force."""
    a = _world(tmp_path, _grant(expires_after_seq=2))
    p = _record(a)                                     # at 2, the last
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match="expired after seq 2"):
        _primary(a)
    assert any("expired after seq 2" in x for x in _second(a).anomalies)


@pytest.mark.parametrize("path", ["/v1/../admin", "/v1/%2e%2e/admin"])
def test_a_path_that_climbs_is_covered_by_nothing(tmp_path, path):
    a = _world(tmp_path)
    p = _record(a, _req("https://other.test/v1/x"))
    _both(p, "path", path)
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match="does not cover path"):
        _primary(a)
    assert any("does not cover this request (path)" in x
               for x in _second(a).anomalies)


def test_a_url_past_the_bound_is_refused_by_both_readers(tmp_path):
    a = _world(tmp_path)
    p = _record(a, _req(LONG))
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    _primary(a)
    assert not _second(a).anomalies                       # at the bound
    _both(p, "path", p["request"]["target"]["path"] + "a")
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match="above the 8192 bound"):
        _primary(a)
    assert any("is for a URL longer than any" in x
               for x in _second(a).anomalies)


def test_a_result_answers_no_forged_request(tmp_path):
    """An egress nobody authorized has nothing for a result to answer."""
    a = _world(tmp_path)
    req = _req("https://other.test/v1/x")
    p = _record(a, req)
    a.record_result(req, actor=ACTOR, outcome="OK", status=200)
    _elsewhere(p)
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    a.record_result(_req("https://evil.test/v1/x"), actor=ACTOR,
                    outcome="OK", status=200)
    found = _second(a).anomalies
    assert len(found) == 2 and "no allowed request" in found[1], found


# ---- what an authority records, both take ----------------------------------
LONG = f"https://{HOST}/v1/" + "a" * (MAX_URL_LEN - len(f"https://{HOST}/v1/"))
HONEST = {
    "a contracted call": _req(),
    "a contracted write": _req(method="POST"),
    "another port": _req(f"https://{HOST}:8443/v1/x"),
    "a host as it was typed": _req("HTTPS://API.Example.COM./v1/x"),
    "a name below a wildcard": _req("https://a.b.cdn.example.com/v1"),
    "a dot in the path": _req("https://other.test/v1/./x//y/"),
    "a query, said and not shown": _req("https://other.test/v1?q=1#f"),
    "a resolved address": _req("https://other.test/v1",
                               resolved="93.184.216.34"),
    "a URL at the bound": _req(LONG),
    "a refusal": _req("https://evil.test/v1"),
    "a refused method": _req(f"https://{HOST}/v1/x", "DELETE"),
}


@pytest.mark.parametrize("name", HONEST)
def test_control_what_an_authority_records_both_readers_take(tmp_path, name):
    a = _world(tmp_path)
    p = _record(a, HONEST[name])
    assert p["allowed"] is ("refus" not in name), p["decision"]["reason"]
    assert _primary(a).calls_made("registrar", TASK) == a.calls_made(
        "registrar", TASK) == int(p["service_id"] is not None
                                  and p["allowed"])
    recon = _second(a)
    assert not recon.anomalies, recon.anomalies
    assert sum(recon.service_calls.values()) == a.calls_made("registrar",
                                                             TASK)


@pytest.mark.parametrize("url,resolved,over", [
    ("https://[::1]:8443/v1", None,
     dict(hosts=("::1",), address_classes=(AddressClass.LOOPBACK,))),
    ("https://10.0.0.7/v1", None,
     dict(hosts=("10.0.0.7",), address_classes=(AddressClass.PRIVATE,))),
    ("https://other.test/v1", "93.184.216.34",
     dict(addresses=("93.184.216.34",))),
    ("https://other.test/anywhere", None, dict(paths=())),
])
def test_control_an_address_a_pin_and_a_whole_host(tmp_path, url, resolved,
                                                   over):
    a = _world(tmp_path, _grant(**over))
    p = _record(a, _req(url, resolved=resolved))
    assert p["allowed"], p["decision"]["reason"]
    _primary(a)
    recon = _second(a)
    assert not recon.anomalies, recon.anomalies


@pytest.mark.parametrize("over", [
    dict(host="API.example.com"), dict(host="api.example.com/x"),
    dict(host="u@api.example.com"), dict(path="/v1?q"), dict(path="v1"),
    dict(literal_address="api.example.com"), dict(port=True),
    dict(port="443"), dict(method="get"), dict(direction="INGRESS"),
    dict(extra=1), dict(host=None), dict(has_query="q"),
    dict(has_query=None), dict(has_query=False), dict(query="q")])
def test_a_target_no_url_parses_to_is_not_read_back(over):
    """Refused in the reader's words, whatever it is then matched with."""
    from agent_substrate.netauth import target_from_record
    rec = _req().target.to_record()
    assert target_from_record(rec) == _req().target
    with pytest.raises(NetworkError):
        target_from_record({**rec, **over})


def test_a_pin_is_not_satisfied_by_an_address_nobody_resolved(tmp_path):
    a = _world(tmp_path, _grant(addresses=("93.184.216.34",)))
    p = _record(a, _req("https://other.test/v1", resolved="93.184.216.34"))
    _both(p, "resolved_address", None)
    p["decision"].update(authorized_address=None,
                         address_mode="UNPINNED_ACCEPTED")
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    with pytest.raises(NetworkError, match="carries no resolved address"):
        _primary(a)
    assert any("does not cover this request (address)" in x
               for x in _second(a).anomalies)


# ---- the writer writes only what the readers take --------------------------
def test_nobody_records_another_s_request(tmp_path):
    a = _world(tmp_path)
    before = len(a.log.read())
    with pytest.raises(NetworkError, match="may not record the egress"):
        a.record(_req(), a.authorize(_req()), actor="mallory")
    assert len(a.log.read()) == before


def test_a_request_is_not_recorded_with_the_decision_on_another(tmp_path):
    a = _world(tmp_path)
    before = len(a.log.read())
    with pytest.raises(NetworkError, match="is on another request"):
        a.record(_req("https://evil.test/v1"), a.authorize(_req()),
                 actor=ACTOR)
    assert len(a.log.read()) == before


@pytest.mark.parametrize("over", [
    dict(host="API.example.com"), dict(path="/v1/\t"),
    dict(host="evil.test\\.cdn.example.com"),
    dict(path="/v1/" + "a" * MAX_URL_LEN)])
def test_a_request_in_a_form_replay_refuses_is_not_recorded(tmp_path, over):
    """A target made by hand, which a grant's matching takes. Written, it
    was a record no authority could load the history past."""
    from dataclasses import replace
    a = _world(tmp_path)
    req = replace(_req("https://other.test/v1/x"),
                  target=replace(_req("https://other.test/v1/x").target,
                                 **over))
    decision, before = a.authorize(req), len(a.log.read())
    assert decision.allowed, decision.reason
    # as the target it is, not as a record the log does not have (AUD-229)
    with pytest.raises(MalformedTarget):
        a.record(req, decision, actor=ACTOR)
    assert len(a.log.read()) == before
    _primary(a)


def test_what_is_recorded_is_the_decision_made_under_the_lock(tmp_path):
    """Not the caller's object: a field of it changed since would be a
    record no reader takes."""
    from dataclasses import replace
    a = _world(tmp_path)
    given = replace(a.authorize(_req()), authorized_port=1)
    assert a.record(_req(), given, actor=ACTOR).authorized_port == 443
    _primary(a)
    assert not _second(a).anomalies


# ---- the two readers against each other -------------------------------------
#: For each field, what some grant below covers, then what none does or no
#: parse writes.
POOL = {
    "scheme": (["https"], ["http", "HTTPS", "", None, 1]),
    "host": ([HOST, HOST + ".", "x.cdn.example.com", "a.b.cdn.example.com",
              "other.test", "10.0.0.7", "::1", "x_1-y.cdn.example.com"],
             ["API.example.com", "cdn.example.com", "*.cdn.example.com",
              "evil.test", "evil/x.cdn.example.com", "u@x.cdn.example.com",
              "x:1.cdn.example.com", "x\t.cdn.example.com", "[x]", "", None,
              "a" * 260 + ".cdn.example.com", 7, HOST + "..",
              "evil.test\\.cdn.example.com", "x..cdn.example.com",
              "evil.test%2f.cdn.example.com", "\u00e4.cdn.example.com"]),
    "port": ([443, 8443], [80, 0, 65536, -1, True, "443", 443.0, None]),
    "path": (["/v1", "/v1/", "/v1/records", "/v1/x", "/v1/./x", "/v1/x//y",
              "/v1/ ", "/v1/%2e/x%2fy", "/v1/..x/a;b=..", "/v1/%zz%"],
             ["/v1/x/../y", "/v1/..", "//v1/x", "///v1/x", "/v10", "/", "v1",
              "", "/v1?x", "/v1#x", "/v1/\n", None, 3, "/v1/%2E%2e/admin",
              "/v1/x%252f..;a%5cy", "/v1/" + "a" * MAX_URL_LEN]),
    "method": (["GET", "POST"], ["DELETE", "get", "BREW", "", None]),
    "direction": (["EGRESS"], ["INGRESS", None]),
    "resolved_address": ([None, "93.184.216.34", "10.0.0.7", "127.0.0.1",
                          "::ffff:127.0.0.1", "100.64.0.1", "",
                          "2606:2800:220:1::1"],
                         ["0.0.0.0", "169.254.169.254", "224.0.0.1", "x",
                          5]),
    "actor": ([ACTOR], ["agent-2", "", None]),
    "tool_id": ([TOOL], ["shell", "", None]),
    "literal_address": ([None], ["10.0.0.7", HOST, "::1", 1]),
    "has_query": ([True], [False, "q=1", "", None, 1]),
}
GRANT_ROWS = (
    _grant(paths=()),
    _grant(grant_id="g2", hosts=("10.0.0.7", "::1", "*.example.com"),
           address_classes=(AddressClass.PRIVATE, AddressClass.LOOPBACK),
           paths=("/v1/x",)),
    _grant(grant_id="g3", addresses=("93.184.216.34",)),
)


def _as_if_allowed(rng, a, honest):
    """An allowed record whole in every other way: the request changed in a
    few fields, mostly to what a grant covers, and the decision written to
    agree with it."""
    p = copy.deepcopy(honest)
    r = p["request"]
    t = r["target"]
    g = a._grants[rng.choice(("g1", "g1", "g1", "g1", "g2", "g3"))]
    for key in rng.sample(sorted(POOL), rng.randint(1, 4)):
        value = rng.choice(POOL[key][rng.random() < 0.2])
        (r if key in r else t)[key] = value
        if key == "host":
            t["literal_address"] = value if value in ("10.0.0.7",
                                                      "::1") else None
    svc = a.service_for(t["host"])
    addr = r["resolved_address"] or t["literal_address"]
    p["service_id"] = svc and svc.service_id
    p["decision"] = {
        "allowed": True, "reason": "forged", "grant_id": g.grant_id,
        "grant_digest": g.digest(), "request": copy.deepcopy(r),
        "pinned_addresses": list(g.addresses),
        "authorized_host": t["host"], "authorized_port": t["port"],
        "authorized_scheme": t["scheme"], "authorized_address": addr,
        "address_mode": "UNPINNED_ACCEPTED" if addr is None else "PINNED",
        "service_id": svc and svc.service_id,
        "service_digest": svc and svc.digest()}
    return p


@pytest.mark.parametrize("addr, taken", [
    ("93.184.216.34", True), ("93.184.216.35", False), (None, False)])
def test_a_grant_pinned_to_an_address_is_used_at_no_other(tmp_path, addr,
                                                          taken):
    """A public address, of the class the grant permits, and not the one it
    names: recorded as allowed, in a record whole in every other way."""
    a = _world(tmp_path, _grant(addresses=("93.184.216.34",)))
    p = _record(a, _req(resolved="93.184.216.34"))
    assert p["allowed"] is True and _second(a).anomalies == []
    _both(p, "resolved_address", addr)
    p["decision"].update(authorized_address=addr, address_mode=(
        "UNPINNED_ACCEPTED" if addr is None else "PINNED"))
    a.log.append(actor=ACTOR, action=ACT_NET_REQUEST, target=TASK, payload=p)
    noted = _second(a).anomalies
    if taken:
        _primary(a)
        assert noted == []
        return
    with pytest.raises(NetworkError):
        _primary(a)
    assert len(noted) == 1 and "(address)" in noted[0], noted


def test_both_readers_take_and_refuse_the_same_records(tmp_path):
    """Records whole but for what they ask, written as if allowed: the
    authority's replay refuses exactly the ones the second reader notes, and
    neither refusal is an exception out of a reader's own rule."""
    rng = random.Random(209)
    a = _world(tmp_path, *GRANT_ROWS, quota=10_000)
    honest = _record(a)
    primary = _primary(a)
    for _ in range(600):
        p = _as_if_allowed(rng, a, honest)
        who = p["request"]["actor"]
        a.log.append(actor=who if isinstance(who, str) and who else ACTOR,
                     action=ACT_NET_REQUEST, target=TASK, payload=p)
    refused = {}
    for ev in a.log.read()[-600:]:
        try:
            primary.apply(ev)
        except NetworkError as exc:
            refused[ev.seq] = str(exc)
    recon = _second(a)
    noted = {int(x.split(":")[0].split()[1]): x for x in recon.anomalies}
    assert not [x for x in recon.anomalies if "could not be read" in x]
    odd = {s: (refused.get(s), noted.get(s))
           for s in refused.keys() ^ noted.keys()}
    assert not odd, odd
    assert 150 < len(refused) < 450, len(refused)      # neither is idle
    assert recon.service_calls == primary._service_calls


@pytest.mark.parametrize("addr", [
    "0.0.0.0", "10.1.2.3", "100.64.0.1", "127.0.0.1", "169.254.169.254",
    "172.16.0.1", "192.0.2.1", "192.168.1.1", "198.18.0.1", "203.0.113.9",
    "224.0.0.1", "239.1.1.1", "240.0.0.1", "255.255.255.255",
    "93.184.216.34", "8.8.8.8", "::", "::1", "::ffff:127.0.0.1",
    "::ffff:100.64.0.1", "::ffff:8.8.8.8", "::ffff:808:808", "fe80::1%eth0",
    "fc00::1", "fec0::1", "ff02::1", "2001:db8::1", "2606:2800:220:1::1",
    "4000::1", "64:ff9b::1", "64:ff9b::10.0.0.7", "2002:a00:7::1", "100::1",
    "::2", "192.0.0.8", "192.0.0.9", "2001:4:112::1", "2001:3::", "2001::1",
    "223.255.255.255", "1:2:3:4:5:6:7:8", "2a00:1450:4001:81b::200e"])
def test_both_readers_class_an_address_alike(addr):
    """One by the interpreter's flags, the other by a table of its own."""
    assert rc._sub_address_class(addr) == classify_address(addr).value


def test_two_services_whose_names_join_alike_have_a_budget_each(tmp_path):
    """AUD-353. Service ``a`` called for task ``b/c`` and service ``a/b``
    for task ``c`` were one count to the second reader, which kept it under
    the two names joined: a history nothing is wrong with read as a budget
    overspent."""
    a = NetworkAuthority(EventLog(tmp_path / "log.jsonl")).load()
    called = (("a", "one.example.com", "b/c"), ("a/b", "two.example.com", "c"))
    for sid, host, task in called:
        a.register_service(service(
            service_id=sid, hosts=(host,), quota_per_task=1,
            operations=(ServiceOperation("GET", "/x"),)), actor="scheduler")
        a.issue(grant(grant_id=f"g-{sid}", subject="w", task_id=task,
                      tool_id="fetch", schemes=("https",), hosts=(host,),
                      ports=(443,), methods=("GET",)), actor="scheduler")
        req = NetworkRequest(actor="w", task_id=task, tool_id="fetch",
                             target=parse_target(f"https://{host}/x",
                                                 method="GET"))
        assert a.record(req, a.authorize(req), actor="w").allowed
    recon = rc.reconstruct_subsystems(a.log)
    assert recon.anomalies == []
    assert recon.service_calls == a._service_calls == {
        (sid, task): 1 for sid, _, task in called}
