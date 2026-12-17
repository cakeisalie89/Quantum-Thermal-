"""The generic end-to-end demonstration: run for real, and its judge held to
what a demonstration must show -- above all that the negative twin is
REJECTED.

Without the FEniCSx and FMI runtimes the demonstration runs its generic
leg only: the slab result is checked against the series solution, which the
admission policy does not admit on (an ANALYTIC_REFERENCE), so the honest
outcome there is REJECTED. With both runtimes (HARNESS_FENICSX_PYTHON,
HARNESS_FMI_PYTHON; REQUIRED under HARNESS_INTEGRATIONS_REQUIRED) the full
demonstration runs, FEniCSx admits the slab result, and the fault FMU is
the twin that must be refused.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import harness_demo as HD  # noqa: E402


@pytest.fixture(scope="module")
def generic():
    return HD.run(fenicsx=None, fmi=None, required=set())


def test_the_generic_leg_runs_end_to_end(generic):
    leg = generic["legs"]["slab"]
    assert generic["accepted"], generic["why"]
    assert leg["checks"] == {"thermal.slab_series": "PASS"}
    assert leg["decision"]["state"] == "REJECTED"
    assert leg["decision"]["rejection"]["problems"] == [
        "the report is not an independent check"]
    assert leg["decision"]["proposer"] == HD.AGENT
    assert leg["hdf5"]["sha256"]
    rec = generic["reconstruction"]
    assert rec["generic_consistency_findings"] == {}
    assert rec["second_reader_anomalies"] == []
    assert rec["proposals_reconstructed"] == 1
    assert generic["crate"]["problems"] == [] and generic["crate"]["files"]
    r41 = generic["recovery"]
    assert r41["mode"] == "CHECKPOINT_ASSISTED" and r41["healthy"]
    assert r41["agrees_with_full_replay"] and r41["prefix_verified"] is False
    assert all(c["path"] and c["source_sha256"]
               for c in generic["context"]["citations"])
    # the smaller scope says it is the smaller scope
    assert generic["scope"] == {"fenicsx_check": False, "fmu_legs": False,
                                "required": []}
    assert "fmu" not in generic["legs"]


def test_the_demonstration_builds_and_verifies_a_release_candidate(generic):
    """Step 8 at the scope a run without an OIDC identity has: integrity
    and provenance established, the signature NOT checked here and saying
    so, and the gate refusing to admit a digest-only verification."""
    rel = generic["release"]
    assert rel["levels"]["ARTIFACT_INTEGRITY"] == "ESTABLISHED"
    assert rel["levels"]["PROVENANCE_STRUCTURE"] == "ESTABLISHED"
    assert rel["levels"]["SIGNATURE_VERIFIED"] == "NOT_CHECKED"
    assert rel["release_authorized"] is False
    assert rel["gate"]["admitted"] is False
    assert "never admits" in rel["gate"]["reason"]
    assert rel["signature"]["status"] == "NOT_CHECKED_HERE"
    assert rel["source_tree"].startswith("MATCHES ")


def test_the_demonstration_refuses_every_hostile_input(generic):
    hostile = generic["hostile"]
    assert set(hostile) == {"tampered_release_candidate", "forged_admission",
                            "proposer_as_reviewer",
                            "decision_under_a_withdrawn_policy"}
    assert all(c["refused"] and c["reason"] for c in hostile.values()), \
        hostile
    assert "not the signed digest" in \
        hostile["tampered_release_candidate"]["reason"] or \
        "manifest" in hostile["tampered_release_candidate"]["reason"]
    assert "cannot decide" in hostile["proposer_as_reviewer"]["reason"]
    assert "withdrawn" in \
        hostile["decision_under_a_withdrawn_policy"]["reason"]
    assert hostile["forged_admission"]["second_reader_flags_it"]


def test_a_demonstration_compared_with_itself_is_byte_identical(generic,
                                                                tmp_path):
    a = tmp_path / "a.json"
    a.write_text(json.dumps(generic))
    res = HD.compare(a, a)
    assert res["status"] == "BYTE_IDENTICAL"
    assert res["scopes"] == [generic["scope"]] * 2


def test_runs_of_different_scope_are_not_called_a_reproduction(
        generic, tmp_path, capsys):
    """The comparison names the scope each run had, and two demonstrations
    of different scope do not pass as one reproduced: the same slab bytes
    with and without the FEniCSx check are not the same demonstration."""
    a = tmp_path / "a.json"
    a.write_text(json.dumps(generic))
    b = tmp_path / "b.json"
    b.write_text(json.dumps({**generic, "scope": {**generic["scope"],
                                                  "fenicsx_check": True}}))
    assert HD.main(["compare", str(a), str(a)]) == 0
    assert HD.main(["compare", str(a), str(b)]) == 1
    assert "fenicsx_check" in capsys.readouterr().out


def _full():
    return {"legs": {
        "slab": {"checks": {"thermal.slab_series": "PASS",
                            "thermal.slab_fenicsx": "PASS"},
                 "decision": {"state": "VERIFIED"}},
        "fmu": {"decision": {"state": "VERIFIED", "report_status": "PASS"}},
        "fmu_negative_twin": {
            "decision": {"state": "REJECTED", "report_status": "FAIL"},
            "invariants": {"finite": True, "energy_balance": True,
                           "claim_boundary": True}}},
        "reconstruction": {"generic_consistency_findings": {},
                           "second_reader_anomalies": []},
        "crate": {"problems": []},
        "recovery": {"mode": "CHECKPOINT_ASSISTED", "healthy": True,
                     "agrees_with_full_replay": True,
                     "prefix_verified": False},
        "release": {"highest_established": "PROVENANCE_STRUCTURE",
                    "release_authorized": False,
                    "gate": {"admitted": False}},
        "hostile": {
            "tampered_release_candidate": {"refused": True},
            "forged_admission": {"refused": True,
                                 "second_reader_flags_it": True},
            "proposer_as_reviewer": {"refused": True},
            "decision_under_a_withdrawn_policy": {"refused": True}}}


def _crate(tmp_path, monkeypatch):
    monkeypatch.setattr(HD, "ROOT", tmp_path)
    base = tmp_path / "demo"
    (base / "fmu_good").mkdir(parents=True)
    (base / "slab_bundle.h5").write_bytes(b"h5 bytes")
    (base / "fmu_good" / "build_record.json").write_text("{}")
    rep = HD.crate(base, {"legs": {"slab": {"decision": {
        "state": "REJECTED"}}}})
    doc = json.loads((base / "ro-crate-metadata.json").read_text())
    return base, rep, doc


def test_the_demonstration_crate_uses_only_terms_a_context_defines(
        tmp_path, monkeypatch):
    """AUD-164. The crate said it conforms to RO-Crate 1.1 and keyed each
    file's digest as sha256 under the bare 1.1 context, which does not
    define it: the defect D-2026-122 fixed in the repository's crate."""
    monkeypatch.syspath_prepend(str(ROOT))
    import ro_crate_tools as RT
    _, rep, doc = _crate(tmp_path, monkeypatch)
    ctx = doc["@context"] if isinstance(doc["@context"], list) \
        else [doc["@context"]]
    local = {k for c in ctx if isinstance(c, dict) for k in c}
    used: set = set()

    def keys(o):
        if isinstance(o, dict):
            used.update(k for k in o if not k.startswith("@"))
            for v in o.values():
                keys(v)
        elif isinstance(o, list):
            for x in o:
                keys(x)
    keys(doc["@graph"])
    assert "sha256" in used
    assert used - RT.CONTEXT_TERMS - local == set()
    assert rep["problems"] == [] and rep["files"] == 2


def test_the_demonstration_crate_check_sees_what_is_wrong(tmp_path,
                                                          monkeypatch):
    """AUD-164. The check compared each file's digest with the digest it had
    just computed, and could not fail. Read back from disk, a crate with a
    key no context defines, one stating a file that has since changed, and
    one leaving a file out are each refused."""
    base, _, doc = _crate(tmp_path, monkeypatch)
    assert HD.crate_problems(base, doc) == []
    bare = dict(doc, **{"@context": "https://w3id.org/ro/crate/1.1/context"})
    assert any("sha256" in p for p in HD.crate_problems(base, bare))
    (base / "slab_bundle.h5").write_bytes(b"H5 BYTES")    # same size
    assert any(p.startswith("slab_bundle.h5")
               for p in HD.crate_problems(base, doc))
    (base / "slab_bundle.h5").write_bytes(b"h5 bytes")
    (base / "late.json").write_text("{}")
    assert any("late.json" in p for p in HD.crate_problems(base, doc))


def test_the_judge_accepts_a_complete_demonstration():
    assert HD.judge(_full(), "py", "py") == (True, [])


@pytest.mark.parametrize("path, value, why", [
    (("legs", "fmu_negative_twin", "decision", "state"), "VERIFIED",
     "NEGATIVE TWIN WAS NOT REJECTED"),
    (("legs", "fmu_negative_twin", "decision", "report_status"), "PASS",
     "did not FAIL"),
    (("legs", "fmu_negative_twin", "invariants", "energy_balance"), False,
     "only the independent check"),
    (("legs", "fmu", "decision", "state"), "REJECTED", "good FMU"),
    (("legs", "slab", "decision", "state"), "REJECTED", "slab decided"),
    (("legs", "slab", "checks", "thermal.slab_fenicsx"), "FAIL",
     "slab checks"),
    (("reconstruction", "second_reader_anomalies"), ["x"],
     "reconstruction"),
    (("reconstruction", "generic_consistency_findings"), {"E": ["x"]},
     "reconstruction"),
    (("crate", "problems"), ["a.h5"], "crate"),
    (("recovery", "mode"), "FULL_REPLAY", "restart"),
    (("recovery", "agrees_with_full_replay"), False, "restart"),
    (("recovery", "healthy"), False, "restart"),
    (("release", "highest_established"), "RELEASE_AUTHORIZED",
     "release candidate"),
    (("release", "gate", "admitted"), True, "release candidate"),
    (("hostile", "forged_admission", "refused"), False,
     "HOSTILE INPUT WAS NOT REFUSED"),
    (("hostile", "proposer_as_reviewer", "refused"), False,
     "HOSTILE INPUT WAS NOT REFUSED"),
    (("hostile", "forged_admission", "second_reader_flags_it"), False,
     "second reader did not flag"),
])
def test_the_judge_refuses_an_incomplete_demonstration(path, value, why):
    rep = copy.deepcopy(_full())
    d = rep
    for k in path[:-1]:
        d = d[k]
    d[path[-1]] = value
    ok, reasons = HD.judge(rep, "py", "py")
    assert not ok and any(why in r for r in reasons), reasons


def test_a_required_runtime_that_is_missing_fails_the_demonstration():
    with pytest.raises(HD.DemoFailed, match="FEniCSx is required"):
        HD.run(fenicsx=None, fmi=None, required={"fenicsx"})


def _runtimes():
    fem = os.environ.get("HARNESS_FENICSX_PYTHON", "")
    fmi = os.environ.get("HARNESS_FMI_PYTHON", "")
    req = set(filter(None, os.environ.get("HARNESS_INTEGRATIONS_REQUIRED",
                                          "").split(",")))
    if not (fem and fmi):
        if {"fenicsx", "fmi"} <= req:
            pytest.fail("both runtimes are REQUIRED for the full "
                        "demonstration")
        pytest.skip("the full demonstration needs FEniCSx and FMI runtimes")
    return fem, fmi


def test_the_full_demonstration_and_its_negative_twin():
    fem, fmi = _runtimes()
    rep = HD.run(fenicsx=fem, fmi=fmi, required={"fenicsx", "fmi"})
    assert rep["accepted"], rep["why"]
    assert rep["scope"] == {"fenicsx_check": True, "fmu_legs": True,
                            "required": ["fenicsx", "fmi"]}
    assert rep["legs"]["slab"]["decision"]["state"] == "VERIFIED"
    assert rep["legs"]["slab"]["decision"]["report_check"] == \
        "thermal.slab_fenicsx"
    twin = rep["legs"]["fmu_negative_twin"]
    assert twin["decision"]["state"] == "REJECTED"
    assert twin["claim_boundary"]["authority"] == "NON_AUTHORITATIVE"
    assert rep["reconstruction"]["proposals_reconstructed"] == 3


@pytest.mark.parametrize("accepted, want", [(True, 0), (False, 1)])
def test_the_demonstration_exits_by_its_judge(monkeypatch, tmp_path,
                                              accepted, want):
    """Snakemake's harness_demo rule is only as strict as this exit status:
    a demonstration the judge does not accept must fail the target."""
    rep = {"accepted": accepted, "why": [] if accepted else ["twin"],
           "legs": {}, "scope": {"fenicsx_check": False, "fmu_legs": False,
                                 "required": []}}
    monkeypatch.setattr(HD, "run", lambda **kw: rep)
    assert HD.main(["run", "--out", str(tmp_path / "r.json")]) == want
    assert json.loads((tmp_path / "r.json").read_text())["accepted"] is \
        accepted


def test_the_verdict_line_names_the_scope_it_was_reached_in(monkeypatch,
                                                           tmp_path, capsys):
    """An ACCEPTED run without the runtimes demonstrates refusal, not
    admission; the line a reader sees says which it was."""
    small = {"accepted": True, "why": [], "legs": {},
             "scope": {"fenicsx_check": False, "fmu_legs": False,
                       "required": []}}
    monkeypatch.setattr(HD, "run", lambda **kw: small)
    assert HD.main(["run", "--out", str(tmp_path / "r.json")]) == 0
    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert line.startswith("demonstration: ACCEPTED")
    assert "FEniCSx check NOT run" in line and "FMU legs NOT run" in line


def test_a_demonstration_that_raises_fails(monkeypatch, tmp_path):
    def boom(**kw):
        raise HD.DemoFailed("FEniCSx is required")
    monkeypatch.setattr(HD, "run", boom)
    assert HD.main(["run", "--out", str(tmp_path / "r.json")]) == 1
