"""Secrets: the accidents, then the attacks.

The accidental disclosures come first because they are the ones that actually
happen -- an f-string in an error path, a subprocess command echoed into a
diagnostic, an environment dumped into a CI log. The deliberate ones come
after, and the composition test at the end is the one that matters most: two
grants that are each individually correct, used together to do something
neither permits.
"""
from __future__ import annotations

import base64
import json
import re
import sys
import urllib.parse
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.netauth import (  # noqa: E402
    AddressClass, NetworkAuthority, NetworkRequest, grant as net_grant,
    parse_target,
)
from agent_substrate.secrets import (  # noqa: E402
    ACT_SECRET_ACCESS, ACT_SECRET_GRANT, ANY_PURPOSE, MIN_SECRET_LEN,
    Redactor, Secret, SecretDenied, SecretError, SecretExpired, SecretRef,
    SecretRevoked, SecretStore, UnknownSecret, check_egress_composition,
    egress_purpose, grant, looks_like_a_secret_key,
)

VALUE = "hunter2-super-secret-token-value"
ACTOR = "agent-worker-1"
TASK = "task-1"
TOOL = "fetch.schema"


@pytest.fixture()
def store():
    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(), actor="owner")
    return s


def _grant(**over):
    kw = dict(grant_id="sg1", subject=ACTOR, task_id=TASK, tool_id=TOOL,
              secret_id="api-token", purposes=("call-schema-api",))
    kw.update(over)
    return grant(**kw)


def _resolve(store, **over):
    kw = dict(grant_id="sg1", actor=ACTOR, task_id=TASK, tool_id=TOOL,
              purpose="call-schema-api")
    kw.update(over)
    return store.resolve(SecretRef("api-token"), **kw)


# ---- references travel, values do not -----------------------------------
def test_a_reference_carries_no_value_and_no_digest_of_one():
    ref = SecretRef("api-token")
    assert VALUE not in str(ref) and VALUE not in repr(ref)
    assert json.dumps(ref.to_record()) == '{"secret_ref": "api-token"}'
    assert not hasattr(ref, "value")
    assert not any("digest" in f for f in SecretRef.__dataclass_fields__), (
        "a digest of the value would let anyone holding it confirm a guess "
        "offline")


def test_registering_returns_a_reference_not_a_value(store):
    s = SecretStore()
    out = s.register("other", VALUE)
    assert isinstance(out, SecretRef)
    assert out.secret_id == "other"


def test_resolve_refuses_a_raw_string_in_place_of_a_reference(store):
    with pytest.raises(SecretError, match="expected a SecretRef"):
        store.resolve("api-token", grant_id="sg1", actor=ACTOR,
                      task_id=TASK, tool_id=TOOL, purpose="call-schema-api")


# ---- accidental disclosure ----------------------------------------------
def test_a_secret_renders_as_a_placeholder_in_every_string_path(store):
    secret = _resolve(store)
    assert str(secret) == "<secret:api-token>"
    assert repr(secret) == "<secret:api-token>"
    assert f"{secret}" == "<secret:api-token>"
    assert f"{secret!r}" == "<secret:api-token>"
    assert f"{secret:>40}" == "<secret:api-token>", (
        "a format spec goes through __format__, so a class overriding only "
        "__str__ leaks through an f-string that pads or aligns")
    assert "%s" % (secret,) == "<secret:api-token>"
    assert "{}".format(secret) == "<secret:api-token>"
    assert VALUE not in " ".join([str(secret), repr(secret), f"{secret}"])


def test_a_secret_refuses_implicit_conversion_to_bytes(store):
    with pytest.raises(SecretError, match="visible in the code"):
        bytes(_resolve(store))


def test_revealing_is_explicit_and_returns_the_value(store):
    assert _resolve(store).reveal() == VALUE


def test_a_secret_in_a_logged_structure_does_not_leak(store):
    secret = _resolve(store)
    payload = {"tool": TOOL, "credential": secret, "args": [secret]}
    text = json.dumps(payload, default=str)
    assert VALUE not in text
    assert text.count("<secret:api-token>") == 2


# ---- redaction ----------------------------------------------------------
def test_redaction_finds_the_exact_value(store):
    r = store.redactor()
    assert r.text(VALUE) == "<redacted:api-token>"


def test_redaction_finds_a_value_embedded_in_a_longer_string(store):
    r = store.redactor()
    out = r.text(f"curl -H 'Authorization: Bearer {VALUE}' https://x/y")
    assert VALUE not in out
    assert "<redacted:api-token>" in out
    assert out.startswith("curl -H 'Authorization: Bearer ")


def test_redaction_finds_every_repetition_and_every_secret():
    s = SecretStore()
    s.register("a", "aaaa-first-secret-value")
    s.register("b", "bbbb-second-secret-value")
    r = s.redactor()
    out = r.text("aaaa-first-secret-value / bbbb-second-secret-value "
                 "/ aaaa-first-secret-value")
    assert "first-secret" not in out and "second-secret" not in out
    assert out.count("<redacted:a>") == 2
    assert out.count("<redacted:b>") == 1


def test_a_secret_containing_another_is_replaced_whole():
    s = SecretStore()
    s.register("outer", "prefix-INNER-SECRET-suffix")
    s.register("inner", "INNER-SECRET")
    for said in ("prefix-INNER-SECRET-suffix", "prefix-INNER-SECRET-suf\nfix"):
        assert s.redactor().text(said) == "<redacted:outer>", (
            "replacing the inner one first would leave "
            "'prefix-<redacted:inner>-suffix', which still discloses the "
            "outer secret's shape")


#: Shaped like a key that holds the characters a writer has to encode, and
#: whose base64 has a character of each alphabet's own.
AWKWARD = 'k/9+x?Q=~z\\"&y Z>>?a'
#: One whose letters are too few to be known without its spaces.
SPACED = "a b c d e"


@pytest.mark.parametrize("value", [VALUE, AWKWARD, SPACED])
@pytest.mark.parametrize("encode", [
    lambda v: v,
    lambda v: base64.b64encode(v.encode()).decode(),
    lambda v: base64.b64encode(v.encode()).decode().rstrip("="),
    lambda v: base64.urlsafe_b64encode(v.encode()).decode(),
    lambda v: base64.b64encode(f"user:{v}".encode()).decode(),
    lambda v: base64.b64encode(f"me:{v}:x".encode()).decode(),
    lambda v: urllib.parse.quote(base64.b64encode(v.encode()).decode()),
    lambda v: v.encode().hex(),
    lambda v: v.encode().hex().upper(),
    urllib.parse.quote,
    lambda v: urllib.parse.quote(v, safe=""),
    lambda v: re.sub("%..", lambda m: m[0].lower(), urllib.parse.quote(v)),
    urllib.parse.quote_plus,
    lambda v: json.dumps(v)[1:-1],
    lambda v: json.dumps(v)[1:-1].replace("/", "\\/"),
    lambda v: "".join(f"\\u{ord(c):04X}" for c in v),
], ids=["itself", "base64", "base64 unpadded", "base64url", "basic", "between",
        "base64 in a query", "hex", "HEX", "quote", "quote all",
        "quote in lower case", "quote_plus", "json", "json with \\/",
        "json escaped whole"])
def test_redaction_finds_the_encodings_it_claims_to(encode, value):
    """The value here held no character any of these encodes, so quote() gave
    it back as it was: a key with a slash in it, percent-encoded the way
    quote() does it by default, was in none of the forms looked for."""
    s = SecretStore()
    s.register("k", value)
    encoded = encode(value)
    out = s.redactor().text(f"x={encoded};")
    assert out.startswith("x=") and "<redacted:k>" in out, out
    assert encoded not in out and s.redactor().contains_secret(encoded)
    assert not s.redactor().contains_secret("abcde and a  b  c  d  e")


#: Longer than a line is, where a writer breaks lines, and in the form of a
#: private key: lines of its own.
LONG = "ghp_" + "aB3dE5gH7jK9/N1pQ2" * 5
KEYED = "-----BEGIN KEY-----\n" + "\n".join(["aB3dE5gH7jK9" * 5] * 3)
MIME = base64.encodebytes(LONG.encode()).decode()


def _lines(text, width, start=""):
    return "\n".join(start + text[k:k + width]
                     for k in range(0, len(text), width))


@pytest.mark.parametrize("value,broken,left", [
    (LONG, MIME, "<redacted:k>\n"),
    (LONG, MIME.replace("\n", "\r\n"), "<redacted:k>\r\n"),
    (LONG, json.dumps({"content": MIME}), '{"content": "<redacted:k>\\n"}'),
    (LONG, "x: |\n" + _lines(MIME.replace("\n", ""), 64, "    "),
     "x: |\n    <redacted:k>"),
    (LONG, _lines(LONG.encode().hex(), 60), "<redacted:k>"),
    (LONG, _lines(LONG, 40), "<redacted:k>"),
    (KEYED, KEYED.replace("\n", "\r\n"), "<redacted:k>"),
    (KEYED, "x: |\n    " + KEYED.replace("\n", "\n    "),
     "x: |\n    <redacted:k>"),
    ("correct horse battery staple", "correct horse\n  battery staple",
     "<redacted:k>"),
], ids=["base64", "with CR LF", "in JSON", "in a YAML block", "hex",
        "itself", "a key with CR LF", "a key in a YAML block", "words"])
def test_a_value_broken_into_lines_is_found(value, broken, left):
    """A long value is on no line whole as ``base64`` writes it, or a mail,
    or a YAML block, and was found on none. What is around it stays."""
    r = Redactor({"k": value})
    assert r.contains_secret(broken)
    out = r.text(f"before\n\n{broken}\nbetween\n{broken}\nafter")
    assert out == f"before\n\n{left}\nbetween\n{left}\nafter"


@settings(max_examples=120, deadline=None, derandomize=True)
@given(st.data())
def test_a_value_is_found_however_each_character_is_written(data):
    """Any character of any value as itself, percent-encoded or escaped, the
    choice made for each and the digits of an escape in either case: what
    encodes is the writer's choice, and no list of whole forms names them.
    So is where a line ends, in a value that is known without its spaces."""
    def either(digits):
        return "".join(data.draw(st.sampled_from([c.lower(), c.upper()]))
                       for c in digits)

    def ways(c):
        units = c.encode("utf-16-be")
        yield c
        yield "".join("%" + either(f"{b:02x}") for b in c.encode())
        yield "".join("\\u" + either(units[k:k + 2].hex())
                      for k in range(0, len(units), 2))
        yield json.dumps(c, ensure_ascii=False)[1:-1]
        yield from {"/": ["\\/"], " ": ["+"]}.get(c, [])

    text = st.text(st.characters(exclude_categories=("Cs",)), max_size=6)
    value = data.draw(st.text(st.characters(exclude_categories=("Cs",)),
                              min_size=8, max_size=20))
    breaks = [""] * 6 + ["\n", "\r\n\t"] * (
        len(re.sub(r"[ \t\n\r\x0b\x0c]", "", value)) >= 8)
    written = "".join(data.draw(st.sampled_from(list(ways(c))))
                      + data.draw(st.sampled_from(breaks)) for c in value)
    said = data.draw(text) + written + data.draw(text)
    r = Redactor({"k": value})
    assert r.contains_secret(said) and "<redacted:k>" in r.text(said)


def test_redaction_finds_a_json_escaped_value():
    s = SecretStore()
    s.register("quoted", 'has "quotes" and \\ backslash')
    body = json.dumps({"k": 'has "quotes" and \\ backslash'})
    assert s.redactor().text(body) != body


def test_the_module_is_honest_about_what_redaction_misses(store):
    """A transformed secret is not found, and the docs say so."""
    import hashlib
    import re

    import agent_substrate.secrets as mod
    transformed = hashlib.sha256(VALUE.encode()).hexdigest()
    assert store.redactor().text(transformed) == transformed
    assert store.redactor().text(VALUE[::-1]) == VALUE[::-1]
    doc = re.sub(r"\s+", " ", mod.__doc__ or "")
    assert "It does NOT find a secret that has been hashed" in doc


@pytest.mark.parametrize("surface", ["stdout", "stderr", "exception",
                                     "command", "environment", "json",
                                     "audit"])
def test_redaction_covers_every_output_surface(store, surface):
    r = store.redactor()
    if surface == "exception":
        out = r.walk(RuntimeError(f"failed calling api with {VALUE}"))
        assert VALUE not in str(out)
        return
    if surface == "environment":
        out = r.environment({"API_TOKEN": VALUE, "INNOCENT_NAME": VALUE,
                             "PATH": "/usr/bin"})
        assert VALUE not in json.dumps(out)
        assert out["INNOCENT_NAME"] == "<redacted:api-token>", (
            "key-name redaction would miss this, which is exactly how a "
            "secret reaches a diagnostic dump")
        return
    if surface == "command":
        out = r.walk(["curl", "-H", f"Authorization: Bearer {VALUE}"])
        assert VALUE not in " ".join(out)
        return
    if surface == "json":
        out = r.walk({"nested": {"list": [{"k": VALUE}]}})
        assert VALUE not in json.dumps(out)
        return
    out = r.text(f"tool wrote {VALUE} to {surface}")
    assert VALUE not in out


def test_redaction_walks_bytes(store):
    out = store.redactor().walk(f"token={VALUE}".encode())
    assert VALUE.encode() not in out


REDACTED = "<redacted:api-token>"


@pytest.mark.parametrize("held,out", [
    ({VALUE}, {REDACTED}), (frozenset({VALUE}), frozenset({REDACTED})),
    (bytearray(VALUE.encode()), bytearray(REDACTED.encode())),
    (memoryview(VALUE.encode()), REDACTED.encode()),
    ({VALUE: 1}, {REDACTED: 1}),
    (({"a": [VALUE.encode()]},), ({"a": [REDACTED.encode()]},)),
], ids=["set", "frozenset", "bytearray", "memoryview", "key", "nested"])
def test_redaction_looks_inside_what_holds_a_value(store, held, out):
    """A set, a bytearray and a memoryview were given back as they came, and
    called clean."""
    r = store.redactor()
    assert r.contains_secret(held)
    walked = r.walk(held)
    assert walked == out and type(walked) is type(out)


def _raised(make):
    try:
        make()
    except Exception as exc:            # noqa: BLE001 - it is the subject
        return exc


def _noted(note):
    exc = ValueError("bad response")
    exc.add_note(note)
    return exc


def _from(said):
    try:
        raise KeyError(said)
    except KeyError as exc:
        raise ValueError("bad response") from exc


@pytest.mark.parametrize("make", [
    lambda v: OSError(5, f"no answer to {v}"),
    lambda v: _raised(lambda: b"\xff".join([v.encode()] * 2).decode()),
    _noted, lambda v: _raised(lambda: _from(v)),
], ids=["of two arguments", "one that holds the bytes", "in a note",
        "in the one it came from"])
def test_an_exception_goes_out_without_the_value_it_holds(store, make):
    """A traceback prints all of it. The second could not be made again from
    one argument, so redacting it raised, and the others were given back."""
    import traceback
    r = store.redactor()
    assert r.contains_secret(make(VALUE))
    out = r.walk(make(VALUE))
    assert isinstance(out, Exception)
    assert VALUE not in "".join(traceback.format_exception(out)) + repr(
        (out.args, getattr(out, "__notes__", "")))
    clean = make("nothing at all")
    assert r.walk(clean) is clean and not r.contains_secret(clean)


def test_an_object_that_prints_a_value_goes_out_as_its_text(store):
    r = store.redactor()
    out = r.walk({"at": Path("/run") / VALUE, "port": 443, "none": None})
    assert out == {"at": f"PosixPath('/run/{REDACTED}')", "port": 443,
                   "none": None}
    plain = Path("/run/x")
    assert r.walk(plain) is plain


@pytest.mark.parametrize("held", [
    object(), [Path("/run/x")], {"k": (object(),)}, {frozenset({Path("/")})},
    ValueError(object()),
], ids=["itself", "in a list", "in a tuple in an object", "in a set",
        "in an exception"])
def test_what_cannot_be_looked_into_is_not_called_clean(store, held):
    """It was: an open file, or an object that prints as its address, holds
    anything at all. What is not known is not said to be clean."""
    with pytest.raises(SecretError, match="cannot be looked into"):
        store.redactor().contains_secret(held)
    with pytest.raises(SecretError):
        store.assert_clean(held)


@pytest.mark.parametrize("value", [None, True, 3, 2.5, float("nan"), "", b"",
                                   [], {}, [float("nan")]])
def test_what_holds_no_value_is_clean(store, value):
    assert store.redactor().contains_secret(value) is False


def test_a_redactor_does_not_expose_what_it_holds(store):
    """It must hold the values -- it cannot find what it does not know.

    So the property is not "holds nothing", which would be a lie, but "offers
    no way to read them back and does not print them". ``repr`` is the one
    that matters: it is what ends up in a log line about the redactor.
    """
    r = store.redactor()
    assert VALUE not in repr(r) and VALUE not in str(r)
    public = [n for n in dir(r) if not n.startswith("_")]
    assert not any(VALUE in str(getattr(r, n, "")) for n in public), (
        f"a public attribute of the redactor discloses the value: {public}")


def test_assert_clean_refuses_to_emit_a_leaking_structure(store):
    store.assert_clean({"ok": "nothing here"})
    with pytest.raises(SecretError, match="contains a registered secret"):
        store.assert_clean({"payload": VALUE}, what="an event payload")


def test_a_short_secret_is_refused_rather_than_silently_unredactable():
    s = SecretStore()
    with pytest.raises(SecretError, match=f"at least {MIN_SECRET_LEN}"):
        s.register("tiny", "ab")
    with pytest.raises(SecretError):
        Redactor().add("tiny", "ab")


# ---- authority ----------------------------------------------------------
def test_an_ungranted_secret_does_not_resolve(store):
    with pytest.raises(SecretDenied, match="was ever issued"):
        _resolve(store, grant_id="no-such-grant")


@pytest.mark.parametrize("over,fragment", [
    ({"actor": "agent-worker-2"}, "granted to"),
    ({"task_id": "task-2"}, "confined to task"),
    ({"tool_id": "exfiltrate"}, "permits tool"),
    ({"purpose": "some-other-purpose"}, "permits purposes"),
])
def test_a_grant_is_bound_to_who_what_and_why(store, over, fragment):
    with pytest.raises(SecretDenied, match=fragment):
        _resolve(store, **over)


def test_a_grant_over_the_wrong_secret_does_not_resolve(store):
    store.register("other-token", "another-long-secret-value")
    with pytest.raises(SecretDenied, match="covers 'api-token'"):
        store.resolve(SecretRef("other-token"), grant_id="sg1", actor=ACTOR,
                      task_id=TASK, tool_id=TOOL, purpose="call-schema-api")


def test_any_purpose_must_be_written_out():
    with pytest.raises(SecretError, match="no purposes"):
        _grant(purposes=())
    with pytest.raises(SecretError, match="bare string"):
        _grant(purposes="call-schema-api")
    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(purposes=(ANY_PURPOSE,)), actor="owner")
    assert _resolve(s, purpose="anything-at-all").reveal() == VALUE


@pytest.mark.parametrize("purposes", [["call-schema-api", ["nested"]],
                                      ["call-schema-api", 7]])
def test_a_grant_record_with_purposes_it_cannot_read_is_refused(purposes):
    """AUD-042. The purposes were put in a set and sorted before each was
    checked, so a list among them raised TypeError (unhashable), and a
    number among strings TypeError (no order), where every other malformed
    grant record is refused with SecretError."""
    from agent_substrate.secrets import grant_from_record
    with pytest.raises(SecretError, match="must be a non-empty str"):
        grant_from_record(dict(_grant().body(), purposes=purposes))


def test_a_grant_over_an_unregistered_secret_is_refused():
    s = SecretStore()
    with pytest.raises(UnknownSecret, match="would look like authority"):
        s.issue(_grant(), actor="owner")


# ---- lifetime -----------------------------------------------------------
def test_revocation_takes_effect_at_the_next_use_not_the_next_object(store):
    """A handle captured before revocation must stop working."""
    secret = _resolve(store)
    assert secret.reveal() == VALUE
    store.revoke("sg1", actor="owner", reason="rotated")
    with pytest.raises(SecretRevoked):
        secret.reveal()


def test_expiry_takes_effect_at_the_next_use(store):
    s = SecretStore()
    s.register("api-token", VALUE)
    # issued_seq 0: this store has no log, so its position starts at 0, and a
    # grant issued at seq 1 would not yet be in force when it is resolved
    # below. That is the not-yet-issued half of the window doing its job --
    # this test is about the OTHER end.
    s.issue(_grant(issued_seq=0, expires_after_seq=10), actor="owner")
    secret = _resolve(s)
    s.set_position(10)
    assert secret.reveal() == VALUE
    s.set_position(11)
    with pytest.raises(SecretExpired):
        secret.reveal()


def test_forgetting_a_value_makes_a_live_grant_refuse(store):
    secret = _resolve(store)
    store.forget("api-token")
    with pytest.raises(UnknownSecret, match="no longer held"):
        secret.reveal()


def test_forget_zeroes_the_buffer_rather_than_only_dropping_it():
    s = SecretStore()
    s.register("api-token", VALUE)
    buf = s._values["api-token"]
    s.forget("api-token")
    assert bytes(buf) == b"\x00" * len(buf)


def test_a_handle_holds_no_value_of_its_own(store):
    """Nothing in the handle carries the characters: no instance dictionary
    to hide them in, no slot holding them, and once the store forgets the
    value the handle has nothing left to reveal."""
    secret = _resolve(store)
    assert isinstance(secret, Secret)
    assert not hasattr(secret, "__dict__"), (
        "a handle with an instance dictionary can carry anything")
    assert VALUE not in repr(secret) and VALUE not in str(secret)
    for slot in secret.__slots__:
        assert VALUE not in str(getattr(secret, slot, ""))
    store.forget("api-token")
    with pytest.raises(UnknownSecret):
        secret.reveal()


def test_registering_the_same_id_twice_is_refused(store):
    with pytest.raises(SecretError, match="already registered"):
        store.register("api-token", "a-completely-different-value")


# ---- provenance ---------------------------------------------------------
def test_accesses_are_recorded_without_the_value(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    s = SecretStore(log)
    s.register("api-token", VALUE)
    s.issue(_grant(), actor="owner")
    _resolve(s).reveal()

    grants = [e for e in log.read() if e.action == ACT_SECRET_GRANT]
    accesses = [e for e in log.read() if e.action == ACT_SECRET_ACCESS]
    assert len(grants) == 1 and len(accesses) == 1
    flat = json.dumps([e.payload for e in log.read()])
    assert VALUE not in flat
    assert accesses[0].payload["purpose"] == "call-schema-api"
    assert accesses[0].payload["secret_id"] == "api-token"
    assert "value" not in flat and "secret_digest" not in flat, (
        "a digest of the value in the log is an offline guessing oracle")


def test_the_store_records_who_asked_for_what(store):
    _resolve(store).reveal()
    _resolve(store).reveal()
    assert len(store.accesses()) == 2
    assert store.accesses()[0]["purpose"] == "call-schema-api"
    assert VALUE not in json.dumps(store.accesses())


# ---- composition: secret + network --------------------------------------
def _net_decision(host, *, task=TASK, tool=TOOL):
    g = net_grant(grant_id="ng1", subject=ACTOR, task_id=task, tool_id=tool,
                  schemes=("https",), hosts=(host,), ports=(443,),
                  methods=("POST",), address_classes=(AddressClass.PUBLIC,))
    a = NetworkAuthority()
    a.issue(g, actor="scheduler")
    return a.authorize(NetworkRequest(
        actor=ACTOR, task_id=task, tool_id=tool,
        target=parse_target(f"https://{host}/v1/upload", method="POST")))


def test_holding_a_secret_and_holding_egress_do_not_compose():
    """The confused deputy this system actually has.

    A component legitimately holds a credential for one service and
    legitimately holds egress to another. Neither grant is violated by
    sending the first to the second, which is why the check is on the
    combination.
    """
    s = SecretStore()
    s.register("api-token", VALUE)
    g = _grant(purposes=(egress_purpose("api.example.com"),))
    s.issue(g, actor="owner")

    check_egress_composition(g, _net_decision("api.example.com"))
    with pytest.raises(SecretDenied, match="would need"):
        check_egress_composition(g, _net_decision("collector.evil.test"))


def test_composition_refuses_an_unauthorized_destination_outright():
    g = _grant(purposes=(ANY_PURPOSE,))
    a = NetworkAuthority()
    denied = a.authorize(NetworkRequest(
        actor=ACTOR, task_id=TASK, tool_id=TOOL,
        target=parse_target("https://evil.test/v1", method="POST")))
    with pytest.raises(SecretDenied, match="unauthorized destination"):
        check_egress_composition(g, denied)
    with pytest.raises(SecretDenied):
        check_egress_composition(g, None)


def test_a_wildcard_purpose_does_not_bypass_the_egress_pairing():
    """ANY_PURPOSE is broad on purpose, and still needs a live destination."""
    g = _grant(purposes=(ANY_PURPOSE,))
    check_egress_composition(g, _net_decision("api.example.com"))


@pytest.mark.parametrize("term", ["actor", "task_id", "tool_id"])
def test_a_secret_is_not_paired_with_another_holders_egress(term):
    """AUD-247. The pair was asked for its host alone, so a secret one
    component holds went out under the egress another was given."""
    from agent_substrate.netauth import NetworkDecision
    g = _grant(purposes=(egress_purpose("api.example.com"),))
    mine = _net_decision("api.example.com")
    check_egress_composition(g, mine)
    other = NetworkDecision(True, "ok", request={**mine.request,
                                                 term: "another"})
    with pytest.raises(SecretDenied, match=f"authorized for {term} 'another'"):
        check_egress_composition(g, other)


def test_a_secret_is_not_paired_with_a_destination_that_names_no_host():
    from agent_substrate.netauth import NetworkDecision
    g = _grant(purposes=(ANY_PURPOSE,))
    mine = _net_decision("api.example.com")
    for target in ({}, {"host": ""}, {"host": None}):
        nowhere = NetworkDecision(True, "ok", request={**mine.request,
                                                       "target": target})
        with pytest.raises(SecretDenied, match="names no host"):
            check_egress_composition(g, nowhere)


def test_egress_purpose_normalises_the_host():
    assert egress_purpose("API.Example.COM.") == "egress:api.example.com"
    with pytest.raises(SecretError):
        egress_purpose("")


# ---- key-name heuristics are advisory -----------------------------------
@pytest.mark.parametrize("key", [
    "token", "API_KEY", "api-key", "api.key", "bearer_token",
    "Authorization", "x-session-id", "client_secret", "PRIVATE_KEY",
    "db.password", "aws/access/key",
])
def test_suspicious_key_names_are_recognised(key):
    assert looks_like_a_secret_key(key), key


@pytest.mark.parametrize("key", [
    "path", "count", "result", "tokenizer_name",
    "secretary_name", "token_count", "password_policy_doc_url", "",
])
def test_ordinary_key_names_are_not_flagged(key):
    """A heuristic that flags ordinary fields is one people switch off.

    ``tokenizer_name`` and ``secretary_name`` contain "token" and "secret" as
    substrings and are not secrets; whole-word matching is what separates
    them. ``token_count`` is the borderline case and stays flagged, because
    "token" IS one of its words -- a false positive on a count is cheap.
    """
    if key in ("token_count", "password_policy_doc_url"):
        # Borderline and deliberately left flagged: "token" and "password"
        # ARE words here. A false positive on a counter or a doc URL costs a
        # redaction that was not needed; a false negative costs a secret.
        assert looks_like_a_secret_key(key)
        return
    assert not looks_like_a_secret_key(key)


def test_the_key_heuristic_is_not_the_defence(store):
    """The leak that matters is the one under an innocent name."""
    r = store.redactor()
    assert r.text(f"result={VALUE}") == "result=<redacted:api-token>"


def test_a_grant_does_not_reach_back_over_a_secret_already_read():
    """The window's other end, checked here as it is in capability.py.

    A secret grant recorded after the fact would otherwise answer "was this
    read authorized?" with yes, for a read that happened before anyone had
    granted anything.
    """
    from agent_substrate.secrets import SecretNotYetIssued

    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(issued_seq=5), actor="owner")
    s.set_position(5)
    assert _resolve(s).reveal() == VALUE
    s.set_position(4)
    with pytest.raises(SecretNotYetIssued, match="reach backwards"):
        _resolve(s)


def test_a_log_backed_store_stamps_the_grants_start_from_the_log(tmp_path):
    """The stamping branch only runs when there IS a log.

    The window test above uses a log-less store, so it exercised the check
    and not the stamp -- and a mutation that deleted the stamp survived
    every test in this file. Where a grant begins is the log's to decide,
    and that is only true on the path where a log exists.
    """
    log = EventLog(tmp_path / "log.jsonl")
    s = SecretStore(log)
    s.register("api-token", VALUE)
    for i in range(3):
        log.append(actor="x", action="record.create", target=f"r{i}",
                   payload={})
    g = s.issue(_grant(issued_seq=0), actor="owner")
    seq = [e.seq for e in log.read()][-1]
    assert g.issued_seq == seq, (
        "the caller's issued_seq was kept, so a grant can be backdated over "
        "a secret that was already read")
    assert s._grants["sg1"].issued_seq == seq


def test_reveal_for_refuses_before_the_plaintext_exists(store):
    """THE COMPOSED OPERATION.

    reveal() checks the secret grant and nothing else, which is correct for
    what it is. When the value is destined for a network call, the pairing
    is a third thing neither grant implies -- and reveal_for checks it
    BEFORE producing the value, so a refusal happens without the plaintext
    ever being constructed.
    """
    from agent_substrate.netauth import (
        NetworkAuthority, NetworkRequest, grant as net_grant, parse_target,
    )

    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(purposes=(egress_purpose("api.example.com"),)),
            actor="owner")
    net = NetworkAuthority(None)
    for host in ("api.example.com", "collector.evil.test"):
        net.issue(net_grant(grant_id=f"g-{host}", subject=ACTOR,
                            task_id=TASK, tool_id=TOOL, schemes=("https",),
                            hosts=(host,), ports=(443,), methods=("POST",)),
                  actor="owner")

    def decide(host):
        return net.authorize(NetworkRequest(
            actor=ACTOR, task_id=TASK, tool_id=TOOL,
            target=parse_target(f"https://{host}/v1", method="POST")))

    secret = _resolve(s, purpose=egress_purpose("api.example.com"))
    assert secret.reveal_for(decide("api.example.com")) == VALUE
    with pytest.raises(SecretDenied, match="would need"):
        secret.reveal_for(decide("collector.evil.test"))


def test_reveal_for_refuses_a_denied_destination(store):
    """A destination the network refused is not a destination at all."""
    from agent_substrate.netauth import (
        NetworkAuthority, NetworkRequest, parse_target,
    )

    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(purposes=(egress_purpose("api.example.com"),)),
            actor="owner")
    denied = NetworkAuthority(None).authorize(NetworkRequest(
        actor=ACTOR, task_id=TASK, tool_id=TOOL,
        target=parse_target("https://api.example.com/v1", method="POST")))
    assert not denied.allowed
    secret = _resolve(s, purpose=egress_purpose("api.example.com"))
    with pytest.raises(SecretDenied, match="unauthorized destination"):
        secret.reveal_for(denied)


def _live(store) -> list:
    """The grants a store holds and has not seen revoked."""
    return sorted(set(store._grants) - store._revoked)


def _may_send(store, **over) -> bool:
    asked = {"secret_id": "api-token", "actor": ACTOR, "task_id": TASK,
             "tool_id": TOOL, "host": "api.example.com", **over}
    return store.may_send(asked.pop("secret_id"), **asked)


def test_a_revoked_grant_does_not_answer_the_egress_boundary():
    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(purposes=(egress_purpose("api.example.com"),)),
            actor="owner")
    assert _live(s) == ["sg1"] and _may_send(s)
    s.revoke("sg1", actor="owner", reason="done")
    assert _live(s) == [] and not _may_send(s)


def test_the_secrets_a_value_carries_are_named_one_by_one():
    """A value that holds another is both, wherever they stand."""
    r = Redactor()
    r.add("inner", "0123456789")
    r.add("outer", "ab0123456789cd")
    r.add("other", "nowhere-to-be-found")
    assert r.secrets_in({"a": ["x", b"..0123456789.."]}) == ("inner",)
    assert r.secrets_in("see ab0123456789cd") == ("inner", "outer")
    assert r.secrets_in("nothing") == ()
    for one in (r, Redactor()):
        with pytest.raises(SecretError, match="cannot be looked into"):
            one.secrets_in([object()])


# --------------------------------------------------------------------------
# Who may withdraw a secret grant, asked of a store with no log: what one
# with a log refuses to read back is asked in the block after this one.
# --------------------------------------------------------------------------

def test_an_unrelated_actor_may_not_revoke_a_secret_grant():
    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(), actor="owner")
    with pytest.raises(SecretError, match="may not revoke"):
        s.revoke("sg1", actor="mallory", reason="denial of service")
    assert _live(s) == ["sg1"]


def test_the_granter_may_revoke_its_own_secret_grant():
    """Anti-vacuity: the ordinary withdrawal still works."""
    s = SecretStore()
    s.register("api-token", VALUE)
    s.issue(_grant(), actor="owner")
    s.revoke("sg1", actor="owner", reason="rotated")
    assert _live(s) == []


# --------------------------------------------------------------------------
# The log is the authority for secret GRANTS. The values are not in it.
#
# THIS BLOCK REPLACES A PIN THAT DID ITS JOB. A previous test asserted
# `not hasattr(SecretStore, "apply")` -- the boundary "this store has no
# replay" recorded so it could not quietly stop being true, with the note
# that whoever added a reducer would have to come back and decide
# deliberately whether the revocation rule belonged in it. A reducer was
# added; the test failed; the decision was made here. That is the pin
# working, not a test that got in the way.
#
# What was wrong with the old shape was not the missing reducer alone. The
# store's in-process dicts WERE the authority and the log sat beside them as
# an audit trail, which contradicts this architecture's own statement that
# the log is the truth and everything else is derived from it.
# --------------------------------------------------------------------------

def _logged(tmp_path, value="s3cr3t-value"):
    log = EventLog(tmp_path / "log.jsonl")
    s = SecretStore(log)
    s.register("api-token", value)
    s.issue(_grant(), actor="owner")
    return log, s


def test_grant_authority_survives_a_restart(tmp_path):
    """It did not. A fresh store saw ZERO grants.

    Fail-closed for USE, and it meant the durable record and the live state
    were unrelated objects: the log said a grant existed and the system that
    reads the log disagreed.
    """
    log, _ = _logged(tmp_path)
    fresh = SecretStore(log).load()
    assert _live(fresh) == ["sg1"]
    g = fresh._grants["sg1"]
    assert (g.subject, g.task_id, g.tool_id, g.secret_id) == (
        ACTOR, TASK, TOOL, "api-token")


def test_a_reconstructed_grant_without_its_value_refuses_by_VALUE_not_AUTHORITY(
        tmp_path):
    """The deliberate consequence of keeping values out of the log.

    "I may not have it" and "nobody ever granted it" are different answers,
    and the second would be a lie. The authority is reconstructed; the value
    is deployment-supplied and absent until provisioned again.
    """
    log, _ = _logged(tmp_path)
    fresh = SecretStore(log).load()          # authority yes, value no
    assert "sg1" in fresh._grants
    with pytest.raises(UnknownSecret):
        fresh.resolve(SecretRef("api-token"), grant_id="sg1", actor=ACTOR,
                      task_id=TASK, tool_id=TOOL, purpose="call-schema-api")

    fresh.register("api-token", "s3cr3t-value")
    assert fresh.resolve(SecretRef("api-token"), grant_id="sg1",
                         actor=ACTOR, task_id=TASK, tool_id=TOOL,
                         purpose="call-schema-api").reveal() == "s3cr3t-value"


def test_an_authorized_revocation_survives_a_restart(tmp_path):
    log, s = _logged(tmp_path)
    s.revoke("sg1", actor="owner", reason="rotated")
    fresh = SecretStore(log).load()
    assert _live(fresh) == []
    fresh.register("api-token", "s3cr3t-value")
    with pytest.raises(SecretRevoked):
        fresh.resolve(SecretRef("api-token"), grant_id="sg1", actor=ACTOR,
                      task_id=TASK, tool_id=TOOL, purpose="call-schema-api")


def test_replay_refuses_a_forged_revocation_ITSELF(tmp_path):
    """Not "the independent reader notices". This store refuses it.

    A revocation appended around revoke() used to be re-read by nothing in
    this module, which made a diagnostic reader the only enforcement.
    """
    log, _ = _logged(tmp_path)
    log.append(actor="mallory", action=ACT_SECRET_GRANT, target="sg1",
               payload={"grant_id": "sg1", "revoke": True, "reason": "dos"})
    with pytest.raises(SecretError, match="granted by 'owner'"):
        SecretStore(log).load()


def test_replay_refuses_a_revocation_of_a_grant_never_issued(tmp_path):
    log, _ = _logged(tmp_path)
    log.append(actor="owner", action=ACT_SECRET_GRANT, target="sg-nope",
               payload={"grant_id": "sg-nope", "revoke": True, "reason": "x"})
    with pytest.raises(SecretError, match="never issued"):
        SecretStore(log).load()


def test_replay_refuses_a_grant_that_predates_its_own_record(tmp_path):
    """Where a grant begins is the log's to say."""
    log, _ = _logged(tmp_path)
    g = _grant(grant_id="sg2")
    body = dict(g.body(), issued_seq=0)
    from agent_substrate.secrets import grant_from_record
    forged = grant_from_record(body)
    log.append(actor="owner", action=ACT_SECRET_GRANT, target=TASK,
               payload={"grant": body, "grant_digest": forged.digest()})
    with pytest.raises(SecretError, match="predate its own record"):
        SecretStore(log).load()


def test_replay_refuses_a_rebound_grant_id(tmp_path):
    log, _ = _logged(tmp_path)
    other = _grant(subject="somebody-else")
    body = dict(other.body(), issued_seq=1)
    from agent_substrate.secrets import grant_from_record
    forged = grant_from_record(body)
    log.append(actor="owner", action=ACT_SECRET_GRANT, target=TASK,
               payload={"grant": body, "grant_digest": forged.digest()})
    with pytest.raises(SecretError, match="different terms"):
        SecretStore(log).load()


def test_replay_refuses_a_grant_whose_digest_does_not_match_its_body(tmp_path):
    log, _ = _logged(tmp_path)
    g = _grant(grant_id="sg2")
    log.append(actor="owner", action=ACT_SECRET_GRANT, target=TASK,
               payload={"grant": dict(g.body(), issued_seq=1),
                        "grant_digest": "d" * 64})
    with pytest.raises(SecretError, match="hashes to"):
        SecretStore(log).load()


def test_an_expired_grant_stays_expired_after_a_restart(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    s = SecretStore(log)
    s.register("api-token", VALUE)
    s.issue(_grant(expires_after_seq=0), actor="owner")
    # Records of another subsystem move the log on; the store skips them.
    # An action no module writes would be refused instead (AUD-054).
    for i in range(3):
        log.append(actor="filler", action="file.read", target=str(i),
                   payload={})
    fresh = SecretStore(log).load()
    fresh.register("api-token", VALUE)
    with pytest.raises(SecretExpired):
        fresh.resolve(SecretRef("api-token"), grant_id="sg1", actor=ACTOR,
                      task_id=TASK, tool_id=TOOL, purpose="call-schema-api")


def test_NO_secret_bytes_or_digests_reach_the_durable_record(tmp_path):
    """The line Option A is drawn at, asserted rather than asserted-about.

    A digest of a low-entropy credential is an offline guessing oracle. The
    record carries the GRANT's digest -- over ids and purposes -- and nothing
    derived from the value.
    """
    import hashlib
    value = "s3cr3t-value-with-entropy"
    log, s = _logged(tmp_path, value=value)
    s.revoke("sg1", actor="owner", reason="rotated")
    blob = (tmp_path / "log.jsonl").read_text(encoding="utf-8")

    assert value not in blob
    assert hashlib.sha256(value.encode()).hexdigest() not in blob
    assert hashlib.sha256(value.encode()).hexdigest()[:16] not in blob
    import base64
    assert base64.b64encode(value.encode()).decode() not in blob


# ---------------------------------------------------------------------------
# AUD-110: resolve() asks of the log as it is
# ---------------------------------------------------------------------------

def test_a_store_behind_the_log_reveals_under_a_grant_issued_since(tmp_path):
    """Two processes, one log. The second loaded before the first issued the
    grant; asked to resolve under it, it decided from the view it loaded --
    'never issued' -- where a store just loaded reveals."""
    log = EventLog(tmp_path / "log.jsonl")
    behind = SecretStore(log).load()
    behind.register("api-token", VALUE)
    issuer = SecretStore(log).load()
    issuer.register("api-token", VALUE)
    issuer.issue(_grant(), actor="owner")
    assert _resolve(behind).reveal() == VALUE
    (use,) = [e for e in log.read() if e.action == "secret.access"]
    assert use.payload["grant_id"] == "sg1"


def test_a_store_behind_the_log_refuses_under_a_grant_revoked_since(
        tmp_path):
    """The other direction. From the view it loaded, a grant revoked since
    still resolved: reveal() re-asks under the lock (D-2026-156), so no
    value left, but resolve() answered for a log that had moved on. It now
    refuses, as a store just loaded does."""
    log, issuer = _logged(tmp_path, value=VALUE)
    behind = SecretStore(log).load()
    behind.register("api-token", VALUE)
    issuer.revoke("sg1", actor="owner", reason="rotated")
    with pytest.raises(SecretRevoked):
        _resolve(behind)
    assert not [e for e in log.read() if e.action == "secret.access"]
