"""External models, held to their rules without their runtimes: the FMU
bundle's own invariants and the time it answers at, the catalog's admission
of an external model, the FMI boundary's reading of an archive and of its
description, and the governed FMU tool's refusal of bytes nobody cited and
its run of the bytes it checked."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scientific import catalog  # noqa: E402
from scientific.checks import fmu_rc2  # noqa: E402
from scientific.quantity import Quantity, ResolutionClass as RC  # noqa: E402
from scientific.result import Output, OutputStatus  # noqa: E402

GOOD_CLAIM = {"observation_kind": "SIMULATION_RESULT",
              "authority": "NON_AUTHORITATIVE",
              "scientific_model": "thermal.rc2_network"}


def _outs(e_in=36000.0, e_out=1000.0, e_st=35000.0, r=1e-3):
    def q(v, u):
        return Quantity(v, u, resolution=r,
                        resolution_class=RC.DISCRETIZATION_ESTIMATE,
                        resolution_basis="test")
    return [Output("T1", OutputStatus.OK, q(310.0, "K")),
            Output("T2", OutputStatus.OK, q(305.0, "K")),
            Output("E_in", OutputStatus.OK, q(e_in, "J")),
            Output("E_out", OutputStatus.OK, q(e_out, "J")),
            Output("E_stored", OutputStatus.OK, q(e_st, "J"))]


def _inv(outs, claim=GOOD_CLAIM):
    return {i.invariant_id: i.holds for i in fmu_rc2._invariants(outs, claim)}


def test_a_balanced_fmu_result_holds_its_invariants():
    assert _inv(_outs()) == {"finite": True, "energy_balance": True,
                             "claim_boundary": True}


def test_an_unbalanced_fmu_result_fails_its_energy_invariant():
    assert _inv(_outs(e_st=34000.0))["energy_balance"] is False


def test_the_balance_bound_comes_from_the_declared_resolutions():
    # a gap of 0.02 J: inside 3 x (3 x 0.01) J, outside 3 x (3 x 0.001) J
    assert _inv(_outs(e_st=34999.98, r=1e-2))["energy_balance"] is True
    assert _inv(_outs(e_st=34999.98, r=1e-3))["energy_balance"] is False


@pytest.mark.parametrize("claim", [
    dict(GOOD_CLAIM, authority="AUTHORITATIVE"),
    dict(GOOD_CLAIM, observation_kind="MEASUREMENT"), {}])
def test_a_broken_claim_boundary_fails_its_invariant(claim):
    assert _inv(_outs(), claim)["claim_boundary"] is False


def test_a_failed_output_fails_finite():
    outs = _outs()
    outs[0] = Output("T1", OutputStatus.FAILED, reason="non-finite")
    inv = _inv(outs)
    assert inv["finite"] is False and "energy_balance" not in inv


class _B:
    def __init__(self, mid="fmi.thermal_rc2", ver="1.0.0", impl="a" * 64,
                 arch="a" * 64, auth="NON_AUTHORITATIVE"):
        self.model_id, self.model_version = mid, ver
        self.implementation_digest = impl
        self.provenance = {"fmi": {"archive_sha256": arch,
                                   "claim_boundary": {"authority": auth}}}


def test_an_external_model_is_admitted_by_the_catalog_table():
    assert catalog.external_model_problems(_B()) == []
    assert "not an admitted external model" in \
        catalog.external_model_problems(_B(mid="fmi.other"))[0]
    assert catalog.external_model_problems(_B(arch="b" * 64))
    assert catalog.external_model_problems(_B(auth="AUTHORITATIVE"))


def test_the_governed_fmu_tool_refuses_bytes_nobody_cited(tmp_path,
                                                          monkeypatch):
    from scientific import _governed_fmu as GF

    class WS:
        @staticmethod
        def assert_in_workspace(path, what=""):
            return Path(path)
    f = tmp_path / "x.fmu"
    f.write_bytes(b"fmu bytes")
    import hashlib
    good = hashlib.sha256(b"fmu bytes").hexdigest()
    assert GF._cited(WS, str(f), good, "FMU") == b"fmu bytes"
    with pytest.raises(SystemExit, match="not the FMU cited"):
        GF._cited(WS, str(f), "0" * 64, "FMU")


def test_the_fmu_check_states_the_closed_form_as_its_agreement():
    """AUD-025: what the FMU check states it agrees on is the closed form's
    answer at each output, with the resolution, class and basis the closed
    form states -- the check's side of its criterion. The bundle is the
    closed form's own, carrying the FMU's identity and claim boundary: no
    FMI runtime is needed to hold what the check says it compared."""
    import dataclasses
    from scientific.models.thermal_rc2 import ThermalRC2Model
    ref = ThermalRC2Model().run({"t_end_s": 3600.0})
    # the FMU's own answer: each output off the closed form's, with an
    # error of its own, so the check's side can be told from the FMU's
    outs = []
    for o in ref.outputs:
        q = o.quantity
        outs.append(dataclasses.replace(o, quantity=Quantity(
            q.value * (1 + 1e-9), q.unit, resolution=1e-3 * abs(q.value),
            resolution_class=RC.DISCRETIZATION_ESTIMATE,
            resolution_basis="the FMU's two-step estimate (test)")))
    b = dataclasses.replace(
        ref, outputs=tuple(outs), model_id=fmu_rc2.FMU_MODEL_ID,
        model_version=fmu_rc2.FMU_MODEL_VERSION,
        provenance={**ref.provenance, "fmi": {"claim_boundary": {
            "authority": "NON_AUTHORITATIVE",
            "scientific_model": fmu_rc2.REF_MODEL_ID}}})
    r = fmu_rc2.run_check(b, verifier_id="test")
    assert r.status is not None and r.agreement
    got = dict(r.agreement)
    assert set(got) == set(fmu_rc2.OUTPUTS)
    for name in fmu_rc2.OUTPUTS:                 # the two sides differ
        mine = b.output(name).quantity
        assert (mine.value, mine.resolution) != (
            ref.output(name).quantity.value,
            ref.output(name).quantity.resolution)
    for name in fmu_rc2.OUTPUTS:
        q, rq = got[name], ref.output(name).quantity
        assert (q.value, q.unit, q.resolution, q.resolution_class,
                q.resolution_basis) == (rq.value, rq.unit, rq.resolution,
                                        rq.resolution_class,
                                        rq.resolution_basis), name


def test_the_governed_fmu_tool_runs_the_bytes_it_checked(tmp_path,
                                                         monkeypatch):
    """AUD-149: the tool hashed the cited archive, then handed the FMI
    boundary and the runtime the workspace path to read again. A file put
    there after the check ran under the cited digest. Here a writer swaps
    the archive the moment the check is done; what the runtime is given to
    load must still be the bytes that were cited."""
    import hashlib
    import json
    import types

    import scientific
    from scientific import _governed_fmu as GF
    cited, other = b"the cited archive", b"another archive"
    fmu = tmp_path / "model.fmu"
    fmu.write_bytes(cited)
    rec = tmp_path / "build.json"
    rec.write_bytes(json.dumps(
        {"fmu_sha256": hashlib.sha256(cited).hexdigest()}).encode())
    fake = types.SimpleNamespace(
        assert_in_workspace=lambda path, what="": Path(path))
    monkeypatch.setitem(sys.modules, "scientific.workspace", fake)
    monkeypatch.setattr(scientific, "workspace", fake, raising=False)
    given = {}

    class Ran(Exception):
        pass

    def runtime(path, *args, **kwargs):
        fmu.write_bytes(other)              # the writer, after the check
        given["bytes"] = Path(path).read_bytes()
        raise Ran

    monkeypatch.setattr(fmu_rc2, "fmu_bundle", runtime)
    inputs = {"fmu_path": str(fmu),
              "fmu_sha256": hashlib.sha256(cited).hexdigest(),
              "build_record_path": str(rec),
              "build_record_sha256": hashlib.sha256(
                  rec.read_bytes()).hexdigest(),
              "parameters": {}, "step_s": 1.0, "runtime_python": "python",
              "out_dir": "out"}
    with pytest.raises(Ran):
        GF.main(["_governed_fmu.py", json.dumps(inputs)])
    assert given["bytes"] == cited


# ---- the FMI boundary, read without a compiler (AUD-150, AUD-151) --------

FB = fmu_rc2.FB
_BINARY = f"binaries/{FB.PLATFORM}/thermal_rc2.so"


def _fmu(md=None, deflated=False) -> bytes:
    """An archive the boundary admits: the repository's own model
    description and a stand-in for the binary, which nothing here runs."""
    import io
    import zipfile
    xml = (ROOT / "integrations/fmi/thermal_rc2/modelDescription.xml"
           ).read_bytes()
    buf = io.BytesIO()
    method = zipfile.ZIP_DEFLATED if deflated else zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, "w", method) as z:
        z.writestr("modelDescription.xml", md(xml) if md else xml)
        z.writestr(_BINARY, b"\x7fELF" * 64)
    return buf.getvalue()


def _describe(tmp_path, raw: bytes):
    path = tmp_path / "x.fmu"
    path.write_bytes(raw)
    return FB.describe(path)


def test_the_boundary_admits_the_archive_these_tests_change(tmp_path):
    d = _describe(tmp_path, _fmu())
    assert d.claim["authority"] == "NON_AUTHORITATIVE"
    assert FB.contract_differences(d, fmu_rc2.FMI_VARIABLES) == []


def _utf16(xml: bytes, byte_order_mark: bool = True) -> bytes:
    text = xml.decode("utf-8").replace('encoding="UTF-8"',
                                       'encoding="UTF-16"', 1)
    return text.encode("utf-16" if byte_order_mark else "utf-16-le")


_ROOT_TAG = b"<fmiModelDescription"
_ENTITY = b'<!DOCTYPE fmiModelDescription [<!ENTITY e "x">]>\n'
_LATE_DOCTYPE = (b" " * 5000 + b'<!DOCTYPE fmiModelDescription [<!ATTLIST '
                 b'fmiModelDescription author CDATA "the DTD">]>\n')


@pytest.mark.parametrize("md, why", [
    (lambda d: _utf16(d), "requires UTF-8"),
    (lambda d: _utf16(d, byte_order_mark=False), "requires UTF-8"),
    (lambda d: _utf16(d.replace(_ROOT_TAG, _ENTITY + _ROOT_TAG, 1)),
     "requires UTF-8"),
    (lambda d: d.replace(_ROOT_TAG, _LATE_DOCTYPE + _ROOT_TAG, 1),
     "DOCTYPE"),
], ids=["utf16", "utf16_without_a_byte_order_mark",
        "utf16_declaring_an_entity", "a_doctype_past_4096_bytes"])
def test_the_boundary_refuses_what_its_checks_cannot_read(tmp_path, md, why):
    """AUD-150: the DOCTYPE and entity refusals and the UTF-8 rule read the
    bytes as UTF-8, and the DOCTYPE refusal read only the first 4096 of
    them. A UTF-16 description crossed all three -- the parser read its
    entities and expanded them -- and a UTF-8 one with its DOCTYPE further
    in had the DTD's default attributes applied. Each was admitted."""
    with pytest.raises(FB.FmuRefused, match=why):
        _describe(tmp_path, _fmu(md))


def _header(raw: bytes, name: str, central: bool) -> int:
    """Where the central-directory or local header naming NAME starts."""
    import struct
    sig, fixed, at = ((b"PK\x01\x02", 46, 28) if central
                      else (b"PK\x03\x04", 30, 26))
    i = 0
    while True:
        i = raw.index(sig, i)
        n = struct.unpack_from("<H", raw, i + at)[0]
        if raw[i + fixed:i + fixed + n] == name.encode():
            return i
        i += 4


def _damaged(how: str) -> bytes:
    import struct
    raw = bytearray(_fmu(deflated=how == "deflate"))
    md = "modelDescription.xml"
    if how in ("crc", "deflate"):
        i = _header(bytes(raw), _BINARY, central=False)
        n, m = struct.unpack_from("<HH", raw, i + 26)
        if how == "crc":                  # a stored byte changed
            raw[i + 30 + n + m] ^= 0xFF
        else:                             # a reserved deflate block type
            raw[i + 30 + n + m] = 0xFF
    elif how == "magic":                  # a local header's signature
        raw[_header(bytes(raw), md, central=False) + 3] = 0
    elif how == "encrypted":              # flag bit 0, and no password
        raw[_header(bytes(raw), md, central=True) + 8] |= 0x01
    elif how == "method":                 # compression method 99
        struct.pack_into("<H", raw,
                         _header(bytes(raw), md, central=True) + 10, 99)
    elif how == "name":                   # flagged UTF-8, and not UTF-8
        i = _header(bytes(raw), _BINARY, central=True)
        raw[i + 9] |= 0x08
        raw[i + 46] = 0xFF
    return bytes(raw)


@pytest.mark.parametrize("how", ["crc", "deflate", "magic", "encrypted",
                                 "method", "name"])
def test_a_damaged_archive_is_refused_not_raised(tmp_path, how):
    """AUD-151: describe says it raises FmuRefused on anything outside the
    boundary. Only an archive whose directory zipfile could not open was
    refused; a member that could not be read raised zipfile's, zlib's or
    the interpreter's own error, and so did a name the directory could not
    decode."""
    with pytest.raises(FB.FmuRefused,
                       match="cannot be read|not a zip archive"):
        _describe(tmp_path, _damaged(how))


def test_no_damage_to_an_archive_escapes_the_boundary(tmp_path):
    """AUD-151, swept: 400 archives, stored and deflated, each with one to
    three bytes changed at seeded places. Each is admitted or refused;
    no other exception leaves describe."""
    import random
    rng = random.Random(151)
    bases = [_fmu(), _fmu(deflated=True)]
    seen = {"admitted": 0, "refused": 0}
    for _ in range(400):
        raw = bytearray(rng.choice(bases))
        for _ in range(rng.randint(1, 3)):
            raw[rng.randrange(len(raw))] = rng.randrange(256)
        try:
            _describe(tmp_path, bytes(raw))
            seen["admitted"] += 1
        except FB.FmuRefused:
            seen["refused"] += 1
    assert seen["refused"] > seen["admitted"], seen


# ---- the time an FMU bundle answers at (AUD-152) -------------------------

def _bundle(tmp_path, monkeypatch, t_end: float, step: float):
    import hashlib
    path = tmp_path / "x.fmu"
    path.write_bytes(_fmu())
    record = {"fmu_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "compiler": "test", "flags": [], "platform": FB.PLATFORM}

    def runner(request, *, exe=None):
        # what integrations/fmi/fmpy_runner.py does: a whole number of
        # steps of h, and the time it reached
        h = request["step"]
        n = int(round(request["t_end"] / h))
        return {"t_end": n * h, "runtime": {"fmpy": "test", "python": "test"},
                "outputs": {k: 300.0 for k in fmu_rc2.OUTPUTS}}

    monkeypatch.setattr(fmu_rc2, "run_runner", runner)
    return fmu_rc2.fmu_bundle(path, {"t_end_s": t_end}, step_s=step,
                              build_record=record)


@pytest.mark.parametrize("t_end, step", [(3600.0, 7.0), (90.0, 20.0)])
def test_an_fmu_bundle_answers_only_at_the_time_it_states(
        tmp_path, monkeypatch, t_end, step):
    """AUD-152: the runner takes round(t_end / h) steps. At a step of 7 s
    for 3600 s the two runs ended at 3598 s and 3601.5 s, and the bundle
    stated both as at 3600 s, its Richardson estimate taken across 3.5 s;
    at 20 s for 90 s the coarse run ended at 80 s, the fine one at 90 s."""
    with pytest.raises(ValueError, match="must divide") as refused:
        _bundle(tmp_path, monkeypatch, t_end, step)
    assert type(refused.value).__name__ == "RunRefused"


def test_an_fmu_bundle_is_made_when_the_step_divides_the_time(
        tmp_path, monkeypatch):
    b = _bundle(tmp_path, monkeypatch, 3600.0, 60.0)
    assert b.parameters["t_end_s"] == 3600.0


def test_the_acceptance_campaign_runs_only_steps_that_end_at_its_time():
    """AUD-152, in tools/fmi_acceptance.py: its step-size campaign ran
    at 480 s for 3600 s, which the runner takes as round(7.5) = 8 steps, to
    3840 s; that error and the first observed order were stated as at
    3600 s. The verdict reads the finest pair."""
    import importlib.util
    import math
    spec = importlib.util.spec_from_file_location(
        "fmi_acceptance_under_test", ROOT / "tools" / "fmi_acceptance.py")
    fa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fa)
    for h in fa.P3_STEPS:
        n = int(round(fa.T_END / h))       # the runner's step count
        assert math.isclose(n * h, fa.T_END, rel_tol=1e-12, abs_tol=0.0), h
    assert fa.P3_STEPS[-2:] == (120.0, 60.0)
