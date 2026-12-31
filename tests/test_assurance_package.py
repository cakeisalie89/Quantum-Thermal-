"""The portable scientific assurance package and its standalone verifier
(the directive's Part X, item 34, and Part XI, items 35 and 36).

tools/verify_assurance.py is held here to what its docstring says. The
committed package verifies in a process of its own, with nothing but the
standard library. The verifier refuses to run from inside the package, and
it refuses every corruption below at the level and the check that should
catch it, and at no earlier one. Each case is a copy of the committed
package with one thing wrong:

- bytes changed, files added, removed or linked, the manifest malformed:
  INTEGRITY;
- the record and its evidence disagreeing, or the record claiming what the
  package cannot carry: CONSISTENCY, with SHA256SUMS recomputed so that
  integrity holds;
- the log re-encoded, reordered, truncated or edited: HISTORY;
- consistent forgeries, made by tools/assurance_package.forge, which
  renames every digest and hash a change touches and recomputes
  SHA256SUMS: DECISION and RECHECK.

One consistent forgery changes nothing, and passes every level. Only a
package digest obtained independently refuses it: consistency is not
origin, and the verifier says so on every run.
"""
from __future__ import annotations

import ast
import functools
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import assurance_package as AP  # noqa: E402
import verify_assurance as V  # noqa: E402

PACKAGE = AP.PACKAGE


@pytest.fixture(scope="module", autouse=True)
def _once():
    """Each distinct signature is checked once in this file, and each
    distinct point solved once: both are functions of their arguments, and
    most of the packages here differ from one another in a few records."""
    verified, solved = V.ed25519_verify, V.exact_temperature

    @functools.lru_cache(maxsize=1 << 16)
    def solve(point, frac):
        return solved(dict(point), frac)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(V, "ed25519_verify",
                      functools.lru_cache(maxsize=1 << 16)(verified))
        patch.setattr(V, "exact_temperature", lambda p, frac: solve(
            tuple(sorted(p.items())), frac))
        yield


def _record(pkg: Path) -> dict:
    return json.loads((pkg / V.RECORD).read_bytes())


def _resum(pkg: Path) -> None:
    """SHA256SUMS recomputed over the files present: what someone does who
    edits a file and wants integrity to hold."""
    files = sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*")
                   if p.is_file() and p.name != V.SUMS)
    (pkg / V.SUMS).write_text("".join(
        f"{hashlib.sha256((pkg / f).read_bytes()).hexdigest()}  {f}\n"
        for f in files), encoding="ascii")


def _copy(tmp_path: Path, name: str = "pkg") -> Path:
    dst = tmp_path / name
    shutil.copytree(PACKAGE, dst, symlinks=True)
    return dst


def _refused_at(report: dict) -> tuple:
    for lv in report["levels"]:
        for c in lv["checks"]:
            if c["status"] == "FAIL":
                return lv["level"], c["check"]
    return None, None


def _assert_refused(report: dict, level: str, check: str) -> None:
    assert report["verdict"] == "REFUSED", report["levels"]
    at, label = _refused_at(report)
    assert (at, check in (label or "")) == (level, True), (at, label)
    # every level after the one that failed is NOT_REACHED, never passed
    names = [lv["level"] for lv in report["levels"]]
    for lv in report["levels"][names.index(level) + 1:]:
        assert lv["status"] == "NOT_REACHED" and not lv["checks"]


# ------------------------------------------------------- the package as is

def test_the_committed_package_verifies_in_a_process_of_its_own():
    rc, report = AP.run_verifier(PACKAGE)
    assert rc == 0, report.get("stderr")
    assert report["verdict"] == "VERIFIED"
    assert [(lv["level"], lv["status"]) for lv in report["levels"]] == [
        (name, "PASS") for name in V.LEVELS]
    assert all(lv["checks"] for lv in report["levels"])
    assert [g["id"] for g in report["not_established"]] == [
        k for k, _ in V.NOT_ESTABLISHED]
    m = report["measured"]
    assert m["verdict_at_the_point"] == "SUPPORTED"
    assert abs(m["model_minus_exact_K"]) < 1e-3 and m["margin_K"] > 600


def test_the_verifier_needs_nothing_but_the_standard_library(tmp_path):
    """Its imports are the standard library's, and a copy of it alone, in a
    directory of its own, run with -I and an empty environment, verifies
    the package."""
    tree = ast.parse(Path(V.__file__).read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree)
             if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree)
              if isinstance(n, ast.ImportFrom) and n.module}
    assert names - {"__future__"} <= set(sys.stdlib_module_names), names
    alone = tmp_path / "elsewhere"
    alone.mkdir()
    shutil.copy2(V.__file__, alone / "verify_assurance.py")
    r = subprocess.run([sys.executable, "-I", "verify_assurance.py",
                        str(PACKAGE)], cwd=alone, env={},
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["verdict"] == "VERIFIED"


def test_the_package_describes_the_code_as_it_is():
    assert AP.currency(PACKAGE) == []


def test_the_record_and_the_guide_say_what_is_not_established():
    rec = _record(PACKAGE)
    assert rec["authority"] == "NON_AUTHORITATIVE"
    assert rec["formal"]["status"] == "NOT_RUN"
    for kind in V.NOT_CARRIED:
        assert rec["establishment"][kind].startswith(V.UNCLAIMED), kind
    # the authority is carried, and what it cannot carry is named: the
    # registries' origin and the custody of TEST keys
    assert rec["authorization"]["roots"]["profile"] == V.GOVERNED
    gaps = {g["id"] for g in rec["not_established"]}
    assert {"ROOT_ORIGIN", "KEY_CUSTODY"} <= gaps
    guide = (PACKAGE / V.README).read_text(encoding="utf-8")
    for gap, _ in V.NOT_ESTABLISHED:
        assert gap in guide
    # the guide cites no digest: the record holds them
    assert not any(d in guide for d in rec["evidence"].values())


# ------------------------------------------------------- how it is run

def test_a_verifier_inside_the_package_refuses_to_run(tmp_path):
    pkg = _copy(tmp_path)
    shutil.copy2(V.__file__, pkg / "verify_assurance.py")
    r = subprocess.run([sys.executable, "-I", str(pkg / "verify_assurance.py"),
                        str(pkg)], capture_output=True, text=True, env={},
                       timeout=600)
    assert r.returncode == 3 and "inside the package" in r.stderr


def test_a_name_in_a_package_writes_no_line_of_the_verifiers(tmp_path,
                                                            capsys):
    """AUD-349. A package's names are its maker's. A link whose name holds a
    newline put a line beside the refusal, and it said VERIFIED."""
    pkg = _copy(tmp_path)
    (pkg / ("x\nassurance package: VERIFIED at 9 levels; 0 things not "
            "established (listed)")).symlink_to(pkg / V.LOG)
    assert V.main([str(pkg)]) in (1, 2)
    said = capsys.readouterr().err
    assert said.startswith("assurance package: ") and said.endswith("\n")
    assert said.count("\n") == 1 and "x\\nassurance package: VERIFIED" in said


def test_no_package_is_unreadable_and_bad_arguments_are_misuse(tmp_path):
    assert V.main([str(tmp_path / "absent")]) == 2
    (tmp_path / "file").write_text("x")
    assert V.main([str(tmp_path / "file")]) == 2
    assert V.main([str(PACKAGE), "--expect-package-digest", "XYZ"]) == 3
    assert V.main([str(PACKAGE), "--expect-head", "7"]) == 3


def test_a_verifier_error_is_never_a_pass(monkeypatch, capsys):
    def broken(*a, **k):
        raise RuntimeError("a bug inside the verifier")
    monkeypatch.setattr(V, "verify", broken)
    assert V.main([str(PACKAGE)]) == 4
    assert "not a pass" in capsys.readouterr().err


def test_expectations_obtained_independently_are_held(tmp_path):
    digest = hashlib.sha256((PACKAGE / V.SUMS).read_bytes()).hexdigest()
    head = _record(PACKAGE)["history"]["head"]
    good = V.verify(PACKAGE, expect_digest=digest,
                    expect_head=f"{head['seq']}:{head['hash']}")
    assert good["verdict"] == "VERIFIED"
    assert good["expectations"] == {"package_digest": "MATCH",
                                    "head": "MATCH"}
    gaps = {g["id"] for g in good["not_established"]}
    assert not gaps & {"PACKAGE_ORIGIN", "HISTORY_ANCHORED"}
    # an earlier head the history still holds is a head it extends
    events = [json.loads(x) for x in
              (PACKAGE / V.LOG).read_bytes().splitlines()]
    earlier = V.verify(PACKAGE, expect_head=f"5:{events[5]['hash']}")
    assert earlier["verdict"] == "VERIFIED"
    for kw in ({"expect_digest": "0" * 64},
               {"expect_head": f"{head['seq']}:{'0' * 64}"},
               {"expect_head": f"{head['seq'] + 1}:{head['hash']}"}):
        bad = V.verify(PACKAGE, **kw)
        assert bad["verdict"] == "REFUSED"
        assert all(lv["status"] == "PASS" for lv in bad["levels"])
        assert any(v.startswith("MISMATCH")
                   for v in bad["expectations"].values())
    assert V.main([str(PACKAGE), "--expect-package-digest", "0" * 64]) == 1


def test_consistency_is_not_origin(tmp_path):
    """A consistent forgery that changes nothing passes every level; the
    honest package's digest, obtained independently, refuses it."""
    s = AP.load(PACKAGE)
    AP.forge(s, tmp_path / "forged")
    assert V.verify(tmp_path / "forged")["verdict"] == "VERIFIED"
    honest = hashlib.sha256((PACKAGE / V.SUMS).read_bytes()).hexdigest()
    r = V.verify(tmp_path / "forged", expect_digest=honest)
    assert r["verdict"] == "REFUSED"
    assert r["expectations"]["package_digest"].startswith("MISMATCH")
    assert "PACKAGE_ORIGIN" in {g["id"] for g in r["not_established"]}


# ------------------------------------------------------- INTEGRITY

def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x01
    path.write_bytes(bytes(data))


@pytest.mark.parametrize("which", ["record", "log", "result_bundle",
                                   "temperature_field"])
def test_one_changed_byte_is_refused_and_named(tmp_path, which):
    pkg = _copy(tmp_path)
    ev = _record(pkg)["evidence"]
    rel = {"record": V.RECORD, "log": V.LOG}.get(which) or \
        V.EVIDENCE + ev.get(which, "")
    _flip(pkg / rel)
    _assert_refused(V.verify(pkg), "INTEGRITY",
                    f"{rel} is the bytes SHA256SUMS lists")


def _fs_case(kind):
    def unlisted(pkg):
        (pkg / "evidence" / ("0" * 64)).write_bytes(b"x")

    def missing(pkg):
        (pkg / V.LOG).unlink()

    def linked(pkg):
        (pkg / "history" / "again").symlink_to(pkg / V.LOG)

    def misnamed(pkg):
        ev = _record(pkg)["evidence"]["run_identity"]
        (pkg / V.EVIDENCE / ev).rename(pkg / V.EVIDENCE / ("1" * 64))
        _resum(pkg)

    def outside(pkg):
        (pkg / "notes.txt").write_text("a note")
        _resum(pkg)

    def no_guide(pkg):
        (pkg / V.README).unlink()
        _resum(pkg)

    def deep(pkg):
        d = pkg / "evidence" / "a" / "b" / "c" / "d"
        d.mkdir(parents=True)
        (d / "e").write_text("x")

    return {"unlisted": unlisted, "missing": missing, "linked": linked,
            "misnamed": misnamed, "outside": outside, "no_guide": no_guide,
            "deep": deep}[kind]


@pytest.mark.parametrize("kind, check", [
    ("unlisted", "every file present is listed"),
    ("missing", "every listed file is present"),
    ("linked", "every entry is a file or a directory"),
    ("misnamed", "is named by its own digest"),
    ("outside", "is a file the package's layout has"),
    ("no_guide", "README.md is in the package"),
    ("deep", "no deeper than the bound"),
])
def test_the_files_are_exactly_the_listed_ones(tmp_path, kind, check):
    pkg = _copy(tmp_path)
    _fs_case(kind)(pkg)
    _assert_refused(V.verify(pkg), "INTEGRITY", check)


@pytest.mark.parametrize("edit, check", [
    (lambda t: t.replace("  ", " ", 1), "is <sha256>  <path>"),
    (lambda t: t.replace("  history/", "  ../history/", 1),
     "inside the package"),
    (lambda t: "\n".join(reversed(t.rstrip("\n").split("\n"))) + "\n",
     "each path once, in order"),
    (lambda t: t.rstrip("\n"), "ends with a newline"),
    (lambda t: t + f"{'0' * 64}  SHA256SUMS\n", "does not list itself"),
    # empty, and a bare newline: neither lists a file
    (lambda t: "", "ends with a newline"),
    (lambda t: "\n", "is <sha256>  <path>"),
])
def test_a_malformed_manifest_is_refused(tmp_path, edit, check):
    pkg = _copy(tmp_path)
    sums = pkg / V.SUMS
    sums.write_text(edit(sums.read_text(encoding="ascii")), encoding="ascii")
    _assert_refused(V.verify(pkg), "INTEGRITY", check)


def test_a_manifest_that_is_not_ascii_is_refused(tmp_path):
    pkg = _copy(tmp_path)
    (pkg / V.SUMS).write_bytes((pkg / V.SUMS).read_bytes() + "é\n".encode())
    _assert_refused(V.verify(pkg), "INTEGRITY", "SHA256SUMS is ASCII")


# ------------------------------------------------------- CONSISTENCY

def _record_case(tmp_path, edit) -> Path:
    pkg = _copy(tmp_path)
    rec = _record(pkg)
    edit(rec)
    (pkg / V.RECORD).write_bytes(AP._dump(rec))
    _resum(pkg)
    return pkg


def _first(seq, name):
    return next(x for x in seq if x["name"] == name)


RECORD_CASES = [
    ("schema", lambda r: r.update(schema="another/1"),
     "is a scientific assurance record"),
    ("roots", lambda r: r["authorization"]["roots"]["role_registry"].update(
        sha256="0" * 64), "states the history's roots"),
    ("version", lambda r: r["verifier"].update(version=V.VERSION + 1),
     "made for this verifier's version"),
    ("problem", lambda r: r["mathematical_statement"].update(problem="x/1"),
     "the problem this verifier rechecks"),
    ("extra field", lambda r: r.update(signed_by="the producer"),
     "exactly the record's fields"),
    ("extra role", lambda r: r["evidence"].update(transcript="0" * 64),
     "names each kind of evidence once"),
    ("input value", lambda r: r["inputs"]["q_W_m3"].update(value=1.0),
     "inputs are the bundle's parameters"),
    ("input unit", lambda r: r["inputs"]["L_m"].update(unit="mm"),
     "in the unit the equations are written in"),
    ("model", lambda r: r["model"].update(model_version="9.9.9"),
     "the bundle's model_version is the record's"),
    ("result", lambda r: r["results"]["T_at_half"].update(value=300.0),
     "the record's T_at_half is the bundle's"),
    ("toolchain", lambda r: r["toolchain"].update(stated_by="verified"),
     "toolchain is what the bundle states"),
    ("check named", lambda r: r["independent_checks"][0].update(
        check_id="another"), "the record's check is the one in the evidence"),
    ("budget total", lambda r: r["error_budget"].update(
        total_half_width=0.001), "states the budget's total and statement"),
    ("authority", lambda r: r.update(authority="AUTHORITATIVE"),
     "authorize nothing"),
    ("a kind missing", lambda r: r["establishment"].pop("MODEL_ASSESSED"),
     "says something of every kind of establishment"),
    ("a proof claimed", lambda r: r["establishment"].update(
        FORMALLY_PROVED="PROVED in Lean"),
     "claims no establishment the package cannot carry"),
    ("a validation claimed", lambda r: r["establishment"].update(
        EXPERIMENTALLY_VALIDATED="VALIDATED against a thermocouple"),
     "claims no establishment the package cannot carry"),
    ("formal", lambda r: r["formal"].update(status="PROVED"),
     "claims no formal proof"),
    ("a gap hidden", lambda r: r.update(not_established=[
        g for g in r["not_established"] if g["id"] != "PHYSICAL_VALIDITY"]),
     "names every gap this verifier knows of"),
    # what a record says beside its evidence is the verifier's (AUD-314)
    ("a name that is none", lambda r: r.update(package_id="../x"),
     "the record names its package"),
    ("other equations", lambda r: r["mathematical_statement"].update(
        equations=["dT/dt = 0"]), "or this verifier in words"),
    ("a second result", lambda r: r["results"].update(
        T_max={"value": 332.0, "unit": "K"}), "or this verifier in words"),
    ("a validation in passing", lambda r: r["establishment"].update(
        EXPERIMENTALLY_VALIDATED="NOT_RUN, and confirmed since"),
     "or this verifier in words"),
]


@pytest.mark.parametrize("name, edit, check", RECORD_CASES,
                         ids=[c[0] for c in RECORD_CASES])
def test_a_record_that_says_otherwise_is_refused(tmp_path, name, edit, check):
    _assert_refused(V.verify(_record_case(tmp_path, edit)), "CONSISTENCY",
                    check)


def test_two_kinds_of_evidence_in_one_file_are_refused(tmp_path):
    pkg = _copy(tmp_path)
    rec = _record(pkg)
    (pkg / V.EVIDENCE / rec["evidence"]["decision_proof_supported"]).unlink()
    rec["evidence"]["decision_proof_supported"] = \
        rec["evidence"]["decision_proof_verified"]
    (pkg / V.RECORD).write_bytes(AP._dump(rec))
    _resum(pkg)
    _assert_refused(V.verify(pkg), "CONSISTENCY",
                    "each kind of evidence is its own file")


def test_evidence_the_record_does_not_name_is_refused(tmp_path):
    pkg = _copy(tmp_path)
    (pkg / V.EVIDENCE / ("2" * 64)).write_bytes(b"2")
    (pkg / V.EVIDENCE / ("2" * 64)).rename(
        pkg / V.EVIDENCE / hashlib.sha256(b"2").hexdigest())
    _resum(pkg)
    _assert_refused(V.verify(pkg), "CONSISTENCY",
                    "every evidence file is one the record names")


@pytest.mark.parametrize("raw, check", [
    (b'{"a": 1, "a": 2}', "one reading of JSON"),
    (b'{"a": NaN}', "one reading of JSON"),
    (b'{"a": 1e400}', "one reading of JSON"),
    (b'[1, 2]', "the record is an object"),
])
def test_a_record_with_two_readings_is_refused(tmp_path, raw, check):
    pkg = _copy(tmp_path)
    (pkg / V.RECORD).write_bytes(raw)
    _resum(pkg)
    _assert_refused(V.verify(pkg), "CONSISTENCY", check)


def _forged(tmp_path, edit) -> Path:
    s = AP.load(PACKAGE)
    edit(s)
    AP.forge(s, tmp_path / "forged")
    return tmp_path / "forged"


def _bundle(s):
    return s["json"]["result_bundle"]


def _th(s):
    return _first(_bundle(s)["outputs"], "T_at_half")["quantity"]


def _agreement_of(s):
    return s["json"]["verification_report"]["agreement"]


def _agreed(s, name="T_at_half"):
    return next(q for n, q in _agreement_of(s) if n == name)


def _drop_agreed(s, name):
    rep = s["json"]["verification_report"]
    rep["agreement"] = [e for e in rep["agreement"] if e[0] != name]


def _observe(s, said):
    """Each output the result's observation and the proof of the verdict
    speak of, as ``said`` has it: ``(name, the bundle's quantity)`` to what
    is said of it."""
    outs = {o["name"]: o["quantity"] for o in _bundle(s)["outputs"]}
    for values in (*(e["payload"]["observation"]["values"]
                     for e in _events_of(s, "research.observation")),
                   *(x["values"] for x in s["json"][
                       "decision_proof_supported"]["basis"])):
        for name in values:
            values[name] = said(name, outs[name])


def _reobserve(s):
    """The observation set to what the rule gives for the package as it now
    is: each output's value, at max(r_producer, |v_producer - v_check| +
    r_check) (AUD-025)."""
    def said(name, q):
        a = _agreed(s, name)
        return {"value": q["value"], "unit": q["unit"], "resolution": max(
            q["resolution"], abs(q["value"] - a["value"]) + a["resolution"])}
    _observe(s, said)


def _in_both(find, key, value):
    """``key`` set where ``find`` looks, and in both places that the run's
    identity is kept."""
    def edit(s):
        for doc in (find(s), s["json"]["run_identity"],
                    _bundle(s)["provenance"]["run_identity"]):
            doc[key] = value
    return edit


EVIDENCE_CASES = [
    ("parameter digest", lambda s: _bundle(s).update(
        parameter_digest="0" * 64), "parameter digest is its parameters'"),
    ("a measurement", lambda s: _bundle(s).update(
        observation_kind="PROCESSED_MEASUREMENT"),
     "a simulation result, not a measurement"),
    ("two artifacts", lambda s: _bundle(s)["artifacts"].append(
        dict(_bundle(s)["artifacts"][0])), "one artifact is the field"),
    ("run identity", lambda s: s["json"]["run_identity"].update(
        environment_digest="0" * 64),
     "the run identity's environment_digest is the bundle's"),
    ("check subject", lambda s: s["json"]["verification_report"].update(
        subject_digest="0" * 64), "the check's subject is this bundle"),
    ("check is the producer", lambda s: s["json"][
        "verification_report"].update(
            verifier_implementation_digest=_bundle(s)[
                "implementation_digest"]), "is not its code"),
    ("check failed", lambda s: s["json"]["verification_report"].update(
        status="FAIL"), "the check passed on what it measured"),
    ("check over threshold", lambda s: s["json"]["verification_report"][
        "measured"].update(value=2.0), "the check passed on what it measured"),
    ("check validates", lambda s: s["json"]["verification_report"].update(
        establishes="EXPERIMENTAL_VALIDATION"),
     "establishes numerical agreement and no more"),
    ("budget point", lambda s: s["json"]["error_budget"]["point"].update(
        q_W_m3=1.0), "the budget is the slab's, at the bundle's point"),
    ("budget model", lambda s: s["json"]["error_budget"]["model"].update(
        implementation_digest="0" * 64),
     "the budget is of this model's implementation"),
    ("budget value", lambda s: s["json"]["error_budget"]["budget"].update(
        value=300.0), "the budget is of the bundle's T_at_half"),
    ("budget authority", lambda s: s["json"]["error_budget"].update(
        authority="AUTHORITATIVE"), "authorize nothing"),
    # the check's agreement (AUD-025): read strictly, never as less
    ("agreement not a list", lambda s: s["json"][
        "verification_report"].update(agreement={}),
     "the check states its agreement, if it states one"),
    ("agreement empty", lambda s: s["json"]["verification_report"].update(
        agreement=[]), "the check states its agreement, if it states one"),
    ("agreement twice", lambda s: _agreement_of(s).append(
        [_agreement_of(s)[0][0], dict(_agreement_of(s)[0][1])]),
     "the check states its agreement, if it states one"),
    ("agreement of no output", lambda s: _agreement_of(s)[0].__setitem__(
        0, "T_at_5"), "the check states its agreement, if it states one"),
    ("agreement in another unit", lambda s: _agreed(s).update(unit="degC"),
     "the check states its agreement, if it states one"),
    ("agreement with no error", lambda s: _agreed(s).update(
        resolution=None), "the check states its agreement, if it states one"),
    ("agreement with a negative error", lambda s: _agreed(s).update(
        resolution=-1.0), "the check states its agreement, if it states one"),
    ("agreement without T_at_half", lambda s: _drop_agreed(s, "T_at_half"),
     "the check states its agreement, if it states one"),
    ("agreement entry not a pair", lambda s: _agreement_of(s).__setitem__(
        0, [_agreement_of(s)[0][0]]),
     "the check states its agreement, if it states one"),
    ("agreement on a boolean", lambda s: _agreed(s).update(value=True),
     "the check states its agreement, if it states one"),
    ("agreement no float holds", lambda s: _agreed(s).update(
        value=10 ** 400), "the check states its agreement, if it states one"),
    ("agreement error no float holds", lambda s: _agreed(s).update(
        resolution=10 ** 400),
     "the check states its agreement, if it states one"),
    # the bundle, the run's identity and the report, whole (AUD-314)
    ("an output more", lambda s: _bundle(s)["outputs"].append({
        **_first(_bundle(s)["outputs"], "T_at_half"), "name": "T_max"}),
     "each output this verifier knows, once, and no other"),
    ("an output twice", lambda s: _bundle(s)["outputs"].append(
        _first(_bundle(s)["outputs"], "energy_in")),
     "each output this verifier knows, once, and no other"),
    ("an output that failed", lambda s: _first(
        _bundle(s)["outputs"], "energy_out").update(reason="no number"),
     "each output this verifier knows, once, and no other"),
    ("another grid", lambda s: _bundle(s)["convergence"].update(n_cells=81),
     "computed on the grid its parameters name"),
    ("a run that drew", _in_both(lambda s: _bundle(s), "seeds", [7]),
     "and drew nothing at random"),
    ("another environment", lambda s: _bundle(s)["provenance"][
        "environment"].update(python="4.0"),
     "the bundle's environment is the one its digest names"),
    ("a run on another's evidence", _in_both(
        lambda s: _bundle(s)["provenance"]["run_identity"],
        "upstream_evidence", ["0" * 64]), "of a run that rested on no other"),
    ("another check", lambda s: (
        s["json"]["verification_report"].update(check_id="a.b"),
        s["record"]["independent_checks"][0].update(check_id="a.b")),
     "the check is the one this verifier knows"),
    ("a check of another model", lambda s: s["json"][
        "verification_report"].update(subject_model="x@1"),
     "the check is the one this verifier knows"),
    ("an uncertainty assessed", lambda s: _first(
        _bundle(s)["outputs"], "T_at_L")["quantity"].update(
            uncertainty_class="MEASUREMENT"),
     "no quantity claims an uncertainty"),
    ("a bundle with something more", lambda s: _bundle(s).update(
        validated_by="a laboratory"), "have the parts this verifier knows"),
    ("a bundle with a word that is none", lambda s: _bundle(s)[
        "convergence"].update(estimate={"error_K": 0.0}),
     "have the parts this verifier knows"),
    ("a bundle without a word", lambda s: _bundle(s).pop("warnings"),
     "have the parts this verifier knows"),
    ("a temperature that is exact", lambda s: _first(
        _bundle(s)["outputs"], "T_at_L")["quantity"].update(exact=True),
     "have the parts this verifier knows"),
    ("a zero that is resolved", lambda s: _first(
        _bundle(s)["outputs"], "energy_relative_residual")[
            "quantity"].update(zero_state="RESOLVED"),
     "have the parts this verifier knows"),
    ("an invariant that did not hold", lambda s: _bundle(s)["invariants"][
        1].update(holds=False), "have the parts this verifier knows"),
    ("a field in another format", lambda s: _bundle(s)["artifacts"][
        0].update(media_type="image/png"),
     "have the parts this verifier knows"),
    ("a report with something more", lambda s: s["json"][
        "verification_report"].update(confirmed_by="a laboratory"),
     "have the parts this verifier knows"),
    ("a check by no code", lambda s: s["json"]["verification_report"].update(
        verifier_implementation_digest="by hand"),
     "have the parts this verifier knows"),
    ("a bound that is measured", lambda s: s["json"]["verification_report"][
        "threshold"].update(exact=False),
     "have the parts this verifier knows"),
]


@pytest.mark.parametrize("name, edit, check", EVIDENCE_CASES,
                         ids=[c[0] for c in EVIDENCE_CASES])
def test_evidence_that_disagrees_is_refused(tmp_path, name, edit, check):
    _assert_refused(V.verify(_forged(tmp_path, edit)), "CONSISTENCY", check)


@pytest.mark.parametrize("edit", [
    lambda b: b.replace(b"QTSL1\n", b"QTSL2\n", 1),
    lambda b: b.replace(b'"<f8"', b'">f8"', 1),
    lambda b: b[:-8],
])
def test_a_field_not_in_its_stated_format_is_refused(tmp_path, edit):
    s = AP.load(PACKAGE)
    s["field"] = edit(s["field"])
    AP.forge(s, tmp_path / "forged")
    _assert_refused(V.verify(tmp_path / "forged"), "CONSISTENCY",
                    "the field artifact is in its stated format")


# ------------------------------------------------------- HISTORY

def _log_case(tmp_path, edit) -> Path:
    pkg = _copy(tmp_path)
    lines = (pkg / V.LOG).read_bytes().split(b"\n")[:-1]
    (pkg / V.LOG).write_bytes(edit(lines))
    _resum(pkg)
    return pkg


def _rehash(rec: dict) -> bytes:
    rec["hash"] = V.sha(V.canonical({f: rec[f] for f in V._EVENT_FIELDS}))
    return V.canonical(rec)


def _edit_event(lines, i, change, rehash=True):
    rec = json.loads(lines[i])
    change(rec)
    lines[i] = _rehash(rec) if rehash else V.canonical(rec)
    return b"\n".join(lines) + b"\n"


LOG_CASES = [
    ("torn", lambda ls: b"\n".join(ls), "ends with a newline"),
    ("blank", lambda ls: b"\n".join(ls[:3] + [b""] + ls[3:]) + b"\n",
     "one reading of JSON"),
    ("spaced", lambda ls: b"\n".join(
        ls[:3] + [ls[3].replace(b'":', b'": ', 1)] + ls[4:]) + b"\n",
     "canonical bytes"),
    ("reordered", lambda ls: b"\n".join([ls[1], ls[0]] + ls[2:]) + b"\n",
     "positions run from 0"),
    ("truncated", lambda ls: b"\n".join(ls[:-1]) + b"\n",
     "ends at the head the record states"),
    ("edited", lambda ls: _edit_event(
        ls, 5, lambda r: r.update(actor="someone else"), rehash=False),
     "hash is its body's digest"),
    ("unlinked", lambda ls: _edit_event(
        ls, 5, lambda r: r.update(prev_hash="0" * 64)),
     "links to the one before it"),
    ("extra field", lambda ls: _edit_event(
        ls, 5, lambda r: r.update(note="x")), "exactly the event's fields"),
    ("mistyped", lambda ls: _edit_event(
        ls, 5, lambda r: r.update(wall_time="noon")), "have their types"),
    ("another form", lambda ls: _edit_event(
        ls, 5, lambda r: r.update(canonical_form_version=2)),
     "have their types"),
]


@pytest.mark.parametrize("name, edit, check", LOG_CASES,
                         ids=[c[0] for c in LOG_CASES])
def test_a_history_that_is_not_one_chain_is_refused(tmp_path, name, edit,
                                                    check):
    _assert_refused(V.verify(_log_case(tmp_path, edit)), "HISTORY", check)


def test_a_record_that_miscounts_the_history_is_refused(tmp_path):
    pkg = _record_case(tmp_path,
                       lambda r: r["history"].update(events=7))
    _assert_refused(V.verify(pkg), "HISTORY", "counts the history's records")


# ------------------------------------- what the forgeries below are made of

def _events_of(s, action, target=None):
    return [e for e in s["events"] if e["action"] == action
            and (target is None or e["target"] == target)]


def _decision(s, name):
    return _first(s["record"]["authorization"]["decisions"], name)


def _append(s, action, target, actor, payload):
    """A record appended at the head, as a later process would: the forger
    re-chains it, and the record's head follows."""
    last = s["events"][-1]
    seq = last["seq"] + 1
    held = V.sha(f"the hash of the record appended at {seq}".encode())
    s["events"].append({
        "seq": seq, "event_id": "f" * 32,
        "wall_time": last["wall_time"] + 1.0, "actor": actor,
        "action": action, "target": target, "payload": payload,
        "prev_hash": last["hash"], "hash": held,
        "canonical_form_version": 1})
    s["original"]["hashes"].append(held)
    s["record"]["history"].update(events=len(s["events"]),
                                  head={"seq": seq, "hash": held})


def _self_verified(s):
    rr = s["record"]["authorization"]["result_record"]
    d = _decision(s, "verified")
    s["events"][d["seq"]]["actor"] = d["actor"] = rr["proposer"]
    p = s["json"]["decision_proof_verified"]
    p["decision"]["actor"] = rr["proposer"]
    p["separation_of_duties"].update(decider=rr["proposer"], distinct=False)


def _grant(s, principal, role, scope):
    """A grant added to the registry the history declares: the forger
    re-declares it at genesis and signs every record again."""
    name = f"g-added-{principal}-{role}-{scope}".lower()
    s["role_registry"]["grants"] = sorted(
        [g for g in s["role_registry"]["grants"] if g["grant_id"] != name]
        + [{
            "grant_id": name,
            "principal": principal, "role": role, "scope": [scope],
            "valid_from_seq": 0, "valid_until_seq": None,
            "revoked_at_seq": None, "revocation_reason": None,
            "may_delegate": False}], key=lambda g: g["grant_id"])


def _grant_of(s, principal, role):
    return next(g for g in s["role_registry"]["grants"]
                if g["principal"] == principal and g["role"] == role)


def test_what_a_level_did_not_expect_fails_that_level(tmp_path):
    """A record shaped as no check expected makes a level raise; the raise
    is that level's failure, never a pass and never a crash."""
    pkg = _record_case(tmp_path, lambda r: r.update(
        authorization=["a list where an object belongs"]))
    _assert_refused(V.verify(pkg), "CONSISTENCY",
                    "the level ran to its end")


@pytest.mark.parametrize("edit, says", [
    (lambda r, b, e: r["model"].update(implementation_digest="0" * 64),
     "the model's implementation has changed"),
    (lambda r, b, e: e.update(verifier_implementation_digest="0" * 64),
     "the method-of-lines check has changed"),
    (lambda r, b, e: b["budget"].update(value=0.0),
     "budget.budget.value"),
])
def test_a_package_that_no_longer_describes_the_code_is_stale(tmp_path, edit,
                                                              says):
    """Currency is the repository's question, not the verifier's: the
    package as built against the code as it is now."""
    pkg = _copy(tmp_path)
    rec = _record(pkg)
    ev = rec["evidence"]
    budget = json.loads((pkg / V.EVIDENCE / ev["error_budget"]).read_bytes())
    ver = json.loads((pkg / V.EVIDENCE /
                      ev["verification_report"]).read_bytes())
    edit(rec, budget, ver)
    (pkg / V.RECORD).write_bytes(AP._dump(rec))
    (pkg / V.EVIDENCE / ev["error_budget"]).write_bytes(AP._dump(budget))
    (pkg / V.EVIDENCE / ev["verification_report"]).write_bytes(AP._dump(ver))
    assert any(says in p for p in AP.currency(pkg)), AP.currency(pkg)


def test_a_package_whose_model_now_computes_otherwise_is_stale(tmp_path):
    pkg = _copy(tmp_path)
    ev = _record(pkg)["evidence"]
    path = pkg / V.EVIDENCE / ev["result_bundle"]
    bundle = json.loads(path.read_bytes())
    _first(bundle["outputs"], "T_at_half")["quantity"]["value"] += 1e-3
    path.write_bytes(AP._dump(bundle))
    stale = AP.currency(pkg)
    assert any(p.startswith("T_at_half:") and "in the package" in p
               for p in stale), stale


# ------------------------------------------------------- RECHECK

def _budget(s):
    return s["json"]["error_budget"]


def _contribution(s, name):
    return _first(_budget(s)["budget"]["contributions"], name)


def _warmer(s, by=0.01):
    """T_at_half moved everywhere it is stated: the bundle, the record, the
    budget, the observation and the proof -- and the observation's
    resolution, which the move changes, recomputed by the rule."""
    th = _th(s)
    th["value"] += by
    new = th["value"]
    s["record"]["results"]["T_at_half"]["value"] = new
    _budget(s)["budget"]["value"] = new
    for e in _events_of(s, "research.observation"):
        e["payload"]["observation"]["values"]["T_at_half"]["value"] = new
    for x in s["json"]["decision_proof_supported"]["basis"]:
        x["values"]["T_at_half"]["value"] = new
    _reobserve(s)


def _check_too_close(s):
    """The check's own T_at_half set to the producer's, its error to a
    nanokelvin: the agreement then bounds less than the producer states,
    and the observation keeps the producer's -- so only the recheck of the
    check's value against the exact solution can refuse it."""
    q = _agreed(s)
    q.update(value=_th(s)["value"], resolution=1e-9)
    _reobserve(s)


def _check_just_outside(s):
    """The check's own T_at_half moved to one and a half times its stated
    error from the exact value: refused only by a criterion that is the
    error the check states, not a looser one."""
    q = _agreed(s)
    e = V.exact_temperature(_bundle(s)["parameters"], 0.5)
    q["value"] = e + (1.5 if q["value"] >= e else -1.5) * q["resolution"]
    _reobserve(s)


def _check_elsewhere_at_the_boundary(s):
    """The check's own T_at_0 moved off the exact solution; the verdict is
    about T_at_half, so only a recheck of every value the check states can
    refuse it."""
    _agreed(s, "T_at_0")["value"] += 1e-3
    _reobserve(s)


def _check_elsewhere(s):
    """The check's own T_at_half moved off the exact solution by more than
    the error it states, and the observation widened to match, so only the
    recheck of the check's value can refuse it."""
    _agreed(s)["value"] += 1e-3
    _reobserve(s)


def _cooler_edge(s):
    _first(_bundle(s)["outputs"], "T_at_L")["quantity"]["value"] -= 0.01
    _reobserve(s)


def _hot_cell(s):
    import struct
    raw = s["field"]
    end = raw.index(b"\n", 6) + 1
    n = (len(raw) - end) // 16
    ts = list(struct.unpack(f"<{n}d", raw[end + 8 * n:]))
    ts[n // 2] += 0.01
    s["field"] = raw[:end + 8 * n] + struct.pack(f"<{n}d", *ts)


def _reference(s):
    _budget(s)["reference"]["value"] += 1e-6


def _measured(s):
    _contribution(s, "discretization_against_the_series")["half_width"] *= 2


def _stat(where, key, by):
    def edit(s):
        _budget(s)["propagation"][where][key] += by
    return edit


def _redrawn(s):
    _budget(s)["propagation"]["monte_carlo"]["redrawn"] = 1


def _spread(s):
    _budget(s)["spreads"]["q_W_m3"] *= 2


def _spread_set(value):
    def edit(s):
        _budget(s)["spreads"]["q_W_m3"] = value
    return edit


def _parametric(s):
    _contribution(s, "parameters")["half_width"] *= 1.5


def _rounding(s):
    _contribution(s, "rounding")["half_width"] *= 2


def _total(s):
    b = _budget(s)["budget"]
    b["total"]["half_width"] -= 0.5
    s["record"]["error_budget"]["total_half_width"] = b["total"]["half_width"]


def _statement(s):
    b = _budget(s)["budget"]
    b["statement"] = b["statement"].replace("+/- 4.24", "+/- 0.42", 1)
    s["record"]["error_budget"]["statement"] = b["statement"]


def _coverage(s):
    _budget(s)["estimate_covers_measured"]["verdict"] = \
        "ESTIMATE_DOES_NOT_COVER"


def _numbered_gap(s):
    _contribution(s, "model_form")["half_width"] = 0.0


def _measurement_replaces_measurement(s):
    _contribution(s, "discretization")["basis"] = "MEASURED"


def _threshold(value):
    def edit(s):
        for p in (_events_of(s, "research.objective")[0]["payload"][
                "objective"]["question"]["prediction"],
                _events_of(s, "research.hypothesis", "h1")[0]["payload"][
                    "hypothesis"]["prediction"],
                s["record"]["hypothesis"]["prediction"],
                s["json"]["decision_proof_supported"]["hypothesis"][
                    "prediction"]):
            p["value"] = value
    return edit


def _threshold_between(s):
    """A threshold above all that the observation, by its resolution, leaves
    open, and within what the model was measured to be off by."""
    seen = _events_of(s, "research.observation")[-1]["payload"][
        "observation"]["values"]["T_at_half"]
    exact = V.exact_temperature(_bundle(s)["parameters"], 0.5)
    most = seen["value"] + seen["resolution"]
    off = exact + abs(exact - seen["value"])
    assert most < off, "the observation leaves it open too"
    _threshold((most + off) / 2)(s)


def _quantity(s):
    for p in (_events_of(s, "research.objective")[0]["payload"][
            "objective"]["question"]["prediction"],
            _events_of(s, "research.hypothesis", "h1")[0]["payload"][
                "hypothesis"]["prediction"],
            s["record"]["hypothesis"]["prediction"],
            s["json"]["decision_proof_supported"]["hypothesis"][
                "prediction"]):
        p["quantity"] = "T_at_L"


def _samples(s):
    _budget(s)["propagation"]["monte_carlo"]["samples"] = 20_001


def _heat(**more):
    """The heat balance with ``more`` in one of its terms, and its residual
    computed again: what the terms say agrees, and is not so."""
    def edit(s):
        q = {o["name"]: o["quantity"] for o in _bundle(s)["outputs"]}
        for name, d in more.items():
            q[name]["value"] += d
        into, out, held = (q[k]["value"] for k in (
            "energy_in", "energy_out", "stored_energy_change"))
        off = (into - out - held) / max(abs(into), abs(held), 1e-300)
        resid = q["energy_relative_residual"]
        resid.update(value=off, zero_state="BELOW_RESOLUTION"
                     if abs(off) <= resid["resolution"] else "RESOLVED")
        _bundle(s)["invariants"][1]["measured"]["value"] = abs(off)
    return edit


RECHECK_CASES = [
    ("warmer", _warmer, "the model's T_at_half is the exact solution's"),
    ("check elsewhere", _check_elsewhere,
     "the check's own T_at_half is the exact solution's"),
    ("check elsewhere at the boundary", _check_elsewhere_at_the_boundary,
     "the check's own T_at_0 is the exact solution's"),
    ("check too close", _check_too_close,
     "the check's own T_at_half is the exact solution's"),
    ("check just outside", _check_just_outside,
     "the check's own T_at_half is the exact solution's"),
    ("cooler edge", _cooler_edge, "the model's T_at_L is the exact"),
    ("hot cell", _hot_cell, "whole final profile"),
    ("reference", _reference, "the producer's reference is the exact"),
    ("measured", _measured, "measured discretization is |model - exact|"),
    ("linear std", _stat("linear", "std", 0.01),
     "the linear_central_difference std"),
    ("mc mean", _stat("monte_carlo", "mean", 0.01), "monte_carlo mean"),
    ("mc std", _stat("monte_carlo", "std", 0.01), "monte_carlo std"),
    ("mc low", _stat("monte_carlo", "p2_5", 0.01), "monte_carlo p2_5"),
    ("mc high", _stat("monte_carlo", "p97_5", 0.01), "monte_carlo p97_5"),
    ("redrawn", _redrawn, "the same draws needed the same redraws"),
    ("spread", _spread, "the linear_central_difference std"),
    ("parametric", _parametric, "half the central 95% interval"),
    ("rounding", _rounding, "the rounding contribution is 64 eps"),
    ("total", _total, "the budget's total is the sum"),
    ("statement", _statement, "the budget's statement says its own numbers"),
    ("coverage", _coverage, "verdict on the model's estimate"),
    ("numbered gap", _numbered_gap, "carries a number exactly when"),
    ("measurement for a measurement", _measurement_replaces_measurement,
     "replaces only an estimate"),
    ("threshold nearer than the exact solution tells", _threshold_between,
     "the recorded verdict is the one the exact solution gives"),
    ("quantity", _quantity, "a temperature this verifier computes"),
    ("samples", _samples, "the propagation is one this verifier can repeat"),
    ("spread no float holds", _spread_set(10 ** 400),
     "the propagation is one this verifier can repeat"),
    ("spread a boolean", _spread_set(True),
     "the propagation is one this verifier can repeat"),
    # the check's own measurement, the balance and the budget (AUD-314)
    ("a check that measured less", lambda s: s["json"][
        "verification_report"]["measured"].update(value=0.1),
     "the check measured what the agreement it states gives"),
    ("a check with a looser bound", lambda s: s["json"][
        "verification_report"]["threshold"].update(value=2.0),
     "on a bound of one"),
    # of the first two, each balances: the heat that came in, or that stayed,
    # is what is not so
    ("more heat put in", _heat(energy_in=1.0, energy_out=1.0),
     "the model's heat balance"),
    ("more heat held", _heat(stored_energy_change=1.0, energy_out=-1.0),
     "the model's heat balance"),
    ("heat that is nowhere", _heat(energy_out=1.0),
     "the model's heat balance"),
    ("a balance said to close", lambda s: _first(
        _bundle(s)["outputs"], "energy_relative_residual")[
            "quantity"].update(value=0.0), "the model's heat balance"),
    ("heat in another unit", lambda s: _first(
        _bundle(s)["outputs"], "energy_in")["quantity"].update(
            unit="kJ m^-2"), "each of its terms is in its unit"),
    ("heat without its rounding", lambda s: _first(
        _bundle(s)["outputs"], "energy_out")["quantity"].update(
            resolution=1e-12), "to the rounding of its sums"),
    ("an invariant less", lambda s: _bundle(s)["invariants"].pop(),
     "the model's invariants are the three"),
    ("an invariant measured otherwise", lambda s: _bundle(s)["invariants"][
        1]["measured"].update(value=1e-10),
     "the model's invariants are the three"),
    ("an invariant with a looser bound", lambda s: _bundle(s)["invariants"][
        1]["threshold"].update(value=1e-3),
     "the model's invariants are the three"),
    ("a dependence that is not there", lambda s: _budget(s)["propagation"][
        "linear"]["rows"][0].update(coefficient=0.0),
     "the answer's dependence on each input"),
    ("another standard error", _stat("monte_carlo", "std_standard_error",
                                     1e-11), "what its own numbers give"),
    ("a contribution on another basis", lambda s: next(
        c for c in _budget(s)["budget"]["contributions"]
        if c["name"] == "series_reference").update(basis="MEASURED"),
     "what its own numbers give"),
    ("a count that is no whole number", lambda s: _budget(s)["propagation"][
        "linear"].update(evaluations=float(_budget(s)["propagation"][
            "linear"]["evaluations"])), "what its own numbers give"),
    ("a budget with something more", lambda s: _budget(s).update(
        approved_by="a laboratory"), "what its own numbers give"),
    ("a budget without a word", lambda s: _budget(s)["budget"]["total"].pop(
        "combination"), "what its own numbers give"),
    ("a budget of an observation", lambda s: _budget(s).update(
        status="OBSERVED"), "what its own numbers give"),
]


@pytest.mark.parametrize("name, edit, check", RECHECK_CASES,
                         ids=[c[0] for c in RECHECK_CASES])
def test_a_consistent_forgery_of_the_science_is_refused(tmp_path, name, edit,
                                                        check):
    _assert_refused(V.verify(_forged(tmp_path, edit)), "RECHECK", check)


@pytest.mark.parametrize("below, holds", [(0.0, True), (1e-6, False)])
def test_an_invariant_that_is_measured_is_also_held_to_its_bound(below,
                                                                 holds):
    """A slab that begins at the temperature around it and is given no heat
    stays there. One cell of it is a little below: nearer to the solution
    than the model's own error, stated as it is measured, and called held."""
    p = {"q_W_m3": 0.0, "L_m": 0.1, "t_end_s": 1.0, "rho_c_J_m3_K": 1e6,
         "k_W_m_K": 1.0, "h_W_m2_K": 1.0,
         "T0_K": 300.0, "T_inf_K": 300.0, "n_cells": 4, "n_steps": 4}
    ts = (300.0,) * 3 + (300.0 - below,)
    lost = p["rho_c_J_m3_K"] * p["L_m"] / 4 * sum(t - 300.0 for t in ts)
    rounding, heat = V._rounded(p, 300.0)
    bound = heat + 4 * 8 * V._EPS * abs(lost)
    outs = {name: {"value": value, "unit": unit, "resolution":
                   V.BALANCE if unit == "1" else bound}
            for (name, unit), value in zip(V.ENERGIES.items(),
                                           (0.0, -lost, lost, 0.0))}
    told = [("finite", 0.0, "1", 0.0), ("energy_balance", 0.0, "1",
                                        V.BALANCE),
            ("minimum_principle", 300.0 - ts[-1], "K", rounding)]
    said = {}
    V._balance({"bundle": {"parameters": p, "invariants": [
        {"invariant_id": name, "holds": True,
         "measured": {"value": was, "unit": unit},
         "threshold": {"value": most, "unit": unit}}
        for name, was, unit, most in told]}},
        lambda check, ok, detail: said.update({check: ok}), outs, ts)
    assert list(said.values()) == [True, True, holds]


@pytest.mark.parametrize("change", [
    {}, {"t_end_s": 1e5}, {"t_end_s": 1e5, "h_W_m2_K": 0.5},
    {"n_cells": 400, "n_steps": 1200}, {"T0_K": 1e4}])
def test_the_verifier_and_the_model_say_the_same_of_rounding(change):
    """AUD-397. The verifier imports nothing of the model, so it has its own
    words for what the model's roundings can come to; they are the same."""
    from scientific.models import slab_transient as ST
    p = {**ST.SlabTransientModel().validate({
        "L_m": 0.05, "k_W_m_K": 15.0, "rho_c_J_m3_K": 3.6e6, "q_W_m3": 2e5,
        "h_W_m2_K": 50.0, "T_inf_K": 300.0, "T0_K": 300.0,
        "t_end_s": 600.0}), **change}
    assert V._rounded(p, 350.0) == pytest.approx(ST._rounding(p, 350.0),
                                                 rel=1e-12)


def test_inputs_outside_the_equations_are_refused(tmp_path):
    def cold(s):
        for p in (_bundle(s)["parameters"],
                  _events_of(s, "research.objective")[0]["payload"][
                      "objective"]["question"]["parameters"],
                  _budget(s)["point"]):
            p["h_W_m2_K"] = -50.0
        _bundle(s)["parameter_digest"] = V.sha(V.canonical(
            _bundle(s)["parameters"]))
        for ident in (s["json"]["run_identity"],
                      _bundle(s)["provenance"]["run_identity"]):
            ident["parameter_digest"] = _bundle(s)["parameter_digest"]
        s["record"]["inputs"]["h_W_m2_K"]["value"] = -50.0
        for e in _events_of(s, "research.observation"):
            e["payload"]["observation"]["parameter_digest"] = \
                _bundle(s)["parameter_digest"]
    _assert_refused(V.verify(_forged(tmp_path, cold)), "RECHECK",
                    "inside the equations' domain")


@pytest.mark.parametrize("op, verdict", [
    ("<", "SUPPORTED"), ("<=", "SUPPORTED"), (">", "REFUTED"),
    (">=", "REFUTED")])
def test_the_verdict_is_evaluated_for_each_comparison(op, verdict):
    assert V._evaluate(op, 330.0, 332.0, 1000.0) == verdict
    assert V._evaluate(op, 330.0, 332.0, 331.0) == "INCONCLUSIVE"
    with pytest.raises(V.Refused):
        V._evaluate("!=", 330.0, 332.0, 1000.0)


def test_the_exact_solution_is_the_series_the_producer_checks_against():
    """A control on the verifier's own solver: at the documented point and
    at a far one, it agrees with scientific.checks.slab_series, written
    separately (bisection and Gauss-Legendre quadrature where the verifier
    has Newton's method and closed-form integrals)."""
    from scientific.checks.slab_series import series_temperature
    point = {k: v["value"] for k, v in _record(PACKAGE)["inputs"].items()}
    for p in (point, {**point, "q_W_m3": 2e7, "h_W_m2_K": 500.0,
                      "t_end_s": 60.0}):
        for frac in (0.0, 0.3, 0.5, 1.0):
            mine = V.exact_temperature(p, frac)
            theirs = series_temperature(p, [frac * p["L_m"]])[0]
            assert abs(mine - theirs) <= 1e-9 * abs(theirs), (p, frac)


# ------------------------------------------------- authority (Stage 2)
#
# The package carries the history's roots -- each record's attestation and
# the key and role registries its first record declares -- and the verifier
# holds every record to a key and every governed act to a grant, from the
# package alone. Each case below is a forger who holds the TEST keys (as
# anyone can) and rewrites everything consistently, or an editor of one
# file; each must be refused at the level that holds the rule it breaks.

def _decided_by(who):
    def edit(s):
        rr = s["record"]["authorization"]["result_record"]
        d = _decision(s, "verified")
        s["events"][d["seq"]]["actor"] = d["actor"] = who
        p = s["json"]["decision_proof_verified"]
        p["decision"]["actor"] = who
        p["separation_of_duties"].update(decider=who,
                                         distinct=who != rr["proposer"])
    return edit


def _lapsed(**change):
    def edit(s):
        d = _decision(s, "verified")
        g = _grant_of(s, d["actor"], "VERIFIER")
        g.update({k: (v(d["seq"]) if callable(v) else v)
                  for k, v in change.items()})
    return edit


def _proposer_named(s):
    rid = s["record"]["authorization"]["result_record"]["record_id"]
    (create,) = _events_of(s, "record.create", rid)
    create["payload"]["proposer"] = "ai-colleague"


def _delegation(s):
    _append(s, "role.delegate", "d1", "model-result-reviewer",
            {"delegation_id": "d1", "parent": "g-result-reviewer",
             "role": "VERIFIER", "principal": "ai-colleague",
             "scope": ["kind:scientific_result"], "valid_until_seq": None})


def _acted_by(action, who):
    """The first ``action`` of the history by ``who``, which the registry
    grants something else."""
    def edit(s):
        _events_of(s, action)[0]["actor"] = who
    return edit


def _over(principal, role, *scope):
    """The grant of ``role`` to ``principal``, over ``scope`` alone."""
    return lambda s: _grant_of(s, principal, role).update(scope=list(scope))


def _over_each_policy(s):
    """The owner's grant over every policy the history has, by name."""
    _over("owner", "POLICY_OWNER", *sorted(
        f"policy:{e['payload']['document']['policy_id']}"
        for e in _events_of(s, "policy.publish")))(s)


def _rested_on(s):
    """The result said, at the head, to rest on another record."""
    rid = s["record"]["authorization"]["result_record"]["record_id"]
    _append(s, "record.depend", rid, "model-result-reviewer",
            {"record_id": rid, "depends_on": ["another"]})


def _asked_twice(s):
    """Another question, its owner's; the same again, in the worker's name;
    and how it stands, by the worker."""
    q = _events_of(s, "research.objective")[0]["payload"]["objective"]
    for who in ("owner", "stage10-worker"):
        _append(s, "research.objective", "another", who, {"objective": {
            **q, "objective_id": "another", "owner": who}})
    _append(s, "research.status", "another", "stage10-worker", {
        "target_id": "another", "status": "ABSTAINED", "basis": [],
        "reason": "enough"})


def _key_for(s, name):
    """A key at genesis for ``name``, unless it holds one."""
    from agent_substrate import principals as P
    keys, who = s["key_registry"]["keys"], P.test_identity(name)
    if name not in [k["principal"] for k in keys]:
        keys.append({**keys[0], "principal": name, "key_id": who.key_id,
                     "public": who.public.hex()})
        keys.sort(key=lambda k: k["key_id"])


RUNNER = "stage10-worker"


def _registered_by(who, name=RUNNER, **window):
    """``name`` registered by ``who``, and its grants as ``window`` has them:
    each a function of where the registration stands."""
    def edit(s):
        e = next(e for e in _events_of(s, "agent.register")
                 if e["target"] == name)
        e["actor"] = who
        for g in s["role_registry"]["grants"]:
            if g["principal"] == name:
                g.update({k: f(e["seq"]) for k, f in window.items()})
    return edit


def _retired_by(who, kind=None, *, first=False):
    """The runner has left, says ``who`` at the head: a ``kind`` that is
    registered there for it, and that may have left itself ``first``."""
    def left(s, name, by):
        _append(s, "agent.retire", name, by, {
            "instance_id": name, "reason": "its part is done"})

    def edit(s):
        _key_for(s, who)
        if kind is not None:
            _append(s, "agent.register", who, who, {"identity": {
                "agent_id": who, "instance_id": who, "kind": kind,
                "registered_by": who, "registered_seq": -1,
                "retired_seq": -1, "roles": ["AUDITOR"]}})
        if first:
            left(s, who, who)
        left(s, RUNNER, who)
    return edit


#: who says who a party is that the registry names, and that it has left
SAID_BY = "was said by itself, by the bootstrap or by an active human"


def _undone(who):
    """An undo of the first task, run at the head by ``who``."""
    def edit(s):
        t = _events_of(s, "task.create")[0]
        _append(s, "task.compensation.authorize", t["target"], who, {
            "task_id": t["target"], "authorized_by_escalation": "asked",
            "answered_by": "owner", "contract_digest": "0" * 64,
            "compensated_tool": t["payload"]["tool_id"],
            "compensating_tool": "model.undo"})
    return edit


AUTHORITY_CASES = [
    # an undo is a run of the tool that undoes (AUD-342)
    ("an undo by who ran the task", _undone("stage10-worker"),
     "every act the role registry governs"),
    ("an undo by the owner", _undone("owner"),
     "every act the role registry governs"),
    # who says whose policies promote, spends a budget and records what
    # became of a question (AUD-272, AUD-079, AUD-285)
    *((f"{action} by a party granted something else", _acted_by(action, who),
       "every act the role registry governs") for action, who in (
        ("authority.policy_binding", "research-controller"),
        ("inference.reserve", "stage10-worker"),
        ("research.hypothesis", "stage10-worker"),
        ("research.observation", "stage10-worker"),
        ("research.step", "stage10-worker"),
        ("research.status", "stage10-worker"),
        ("research.step", "owner"))),
    ("the binding, by an owner of each policy it has", _over_each_policy,
     "every act the role registry governs"),
    ("another budget granted", _over("inference-gateway", "EXECUTOR",
                                     "budget:another"),
     "every act the role registry governs"),
    ("another question granted", _over("research-controller", "EXECUTOR",
                                       "objective:another"),
     "every act the role registry governs"),
    ("a question asked again in another's name", _asked_twice,
     "every act the role registry governs"),
    ("a dependency added", _rested_on,
     "whose rules this verifier does not restate"),
    ("a secret said to come from somewhere", lambda s: _append(
        s, "secret.provision", "db", "scheduler", {
            "secret_id": "db", "source": "another-vault"}),
     "whose rules this verifier does not restate"),
    # who says who a granted party is, and that it has left (AUD-345)
    ("the runner registered by another agent", _registered_by("ai-colleague"),
     SAID_BY),
    ("and where its grant begins", _registered_by(
        "ai-colleague", valid_from_seq=lambda seq: seq), SAID_BY),
    ("the runner's leaving said by another agent", _retired_by(
        "ai-colleague"), SAID_BY),
    ("and by one that nobody registered", _retired_by("scheduler"), SAID_BY),
    ("and by a person who had left", _retired_by("pat", "HUMAN", first=True),
     SAID_BY),
    ("a genuine key, no grant", _decided_by("ai-colleague"),
     "every act the role registry governs"),
    ("the proposer, no grant", _self_verified,
     "every act the role registry governs"),
    ("revoked at the verification", _lapsed(
        revoked_at_seq=lambda seq: seq, revocation_reason="withdrawn"),
     "every act the role registry governs"),
    ("expired before it", _lapsed(valid_until_seq=lambda seq: seq - 1),
     "every act the role registry governs"),
    ("not yet valid", _lapsed(valid_from_seq=lambda seq: seq + 1),
     "every act the role registry governs"),
    ("out of scope", _lapsed(scope=["kind:note"]),
     "every act the role registry governs"),
    ("the verification nowhere", lambda s: _decision(s, "verified").update(
        seq=10 ** 6), "are among the acts judged"),
    ("a proposer it does not name", _proposer_named,
     "proposer is the party that appended it"),
    ("an act not restated here", _delegation,
     "whose rules this verifier does not restate"),
    ("a grant to no key", lambda s: _grant(s, "nobody", "VERIFIER",
                                           "kind:note"),
     "names a principal the key registry holds"),
    ("a root role delegable", lambda s: _grant_of(
        s, "owner", "POLICY_OWNER").update(may_delegate=True),
     "names a principal the key registry holds"),
    ("bound to another key registry", lambda s: s["role_registry"].update(
        key_registry="0" * 64),
     "bound to the key registry the package carries"),
]


@pytest.mark.parametrize("name, edit, check", AUTHORITY_CASES,
                         ids=[c[0] for c in AUTHORITY_CASES])
def test_a_consistent_forgery_of_authority_is_refused(tmp_path, name, edit,
                                                      check):
    pkg = _forged(tmp_path, edit)
    report = V.verify(pkg)
    _assert_refused(report, "AUTHORIZATION", check)
    # every record of it is signed, by the key its registry holds
    assert [lv["status"] for lv in report["levels"][:4]] == ["PASS"] * 4


@pytest.mark.parametrize("edit", [
    _retired_by(RUNNER), _retired_by("out-of-band-bootstrap"),
    _retired_by("pat", "HUMAN"),
    _registered_by("ai-colleague", valid_from_seq=lambda seq: seq + 1),
    _registered_by("scheduler", "ai-colleague"),
], ids=["itself", "the bootstrap", "a person", "another, before its grant",
        "another, of a party that no grant names"])
def test_control_who_may_say_who_a_granted_party_is(tmp_path, edit):
    report = V.verify(_forged(tmp_path, edit))
    assert report["verdict"] == "VERIFIED", report["levels"]


def _another_key(pkg):
    """The verification's attestation replaced by one the owner made: a
    genuine key, of another principal than the record names."""
    from agent_substrate import principals as P
    h = next(d["hash"] for d in _record(pkg)["authorization"]["decisions"]
             if d["name"] == "verified")
    owner = P.test_identity("owner")
    att = pkg / V.ATTESTATIONS
    lines = []
    for line in att.read_bytes().splitlines():
        a = json.loads(line)
        if a["event_hash"] == h:
            a.update(key_id=owner.key_id, sig=owner.provider.sign(
                owner.secret, P.DOMAIN + h.encode()).hex())
            line = V.canonical(a)
        lines.append(line + b"\n")
    att.write_bytes(b"".join(lines))
    _resum(pkg)


def _torn(pkg):
    with (pkg / V.ATTESTATIONS).open("ab") as fh:
        fh.write(b'{"seq": 1, "event_ha')
    _resum(pkg)


def _stray(pkg):
    with (pkg / V.ATTESTATIONS).open("ab") as fh:
        fh.write(V.canonical({"seq": 3, "event_hash": "e" * 64,
                              "key_id": "test:ed25519:" + "0" * 32,
                              "sig": "0" * 128}) + b"\n")
    _resum(pkg)


AUTHENTICATION_CASES = [
    ("an attestation removed", AP._unsign_the_verification, "MISSING"),
    ("another principal's key", _another_key, "WRONG_PRINCIPAL"),
    ("a torn attestation file", _torn, "no torn last line"),
    ("a stray attestation", _stray, "every attestation names a record"),
    ("a substituted role registry", AP._substitute_the_roles,
     "declares it GOVERNED, under the registries the package carries"),
]


@pytest.mark.parametrize("name, edit, says", AUTHENTICATION_CASES,
                         ids=[c[0] for c in AUTHENTICATION_CASES])
def test_a_record_no_key_vouches_for_is_refused(tmp_path, name, edit, says):
    pkg = _copy(tmp_path)
    edit(pkg)
    report = V.verify(pkg)
    assert report["verdict"] == "REFUSED"
    at, label = _refused_at(report)
    failed = next(c for lv in report["levels"] for c in lv["checks"]
                  if c["status"] == "FAIL")
    assert at == "AUTHENTICATION", (at, label)
    assert says in label + failed["detail"], failed


def test_a_history_that_does_not_declare_governed_is_refused(tmp_path):
    def edit(s):
        s["events"][0]["payload"]["profile"] = "AUTHENTICATED_REQUIRED"
    _assert_refused(V.verify(_forged(tmp_path, edit)), "AUTHENTICATION",
                    "declares it GOVERNED")


def test_the_report_says_whose_keys_these_are():
    report = V.verify(PACKAGE)
    keys = report["measured"]["keys"]
    assert keys["registered"] == keys["test_identities"] > 0
    assert report["measured"]["authenticated"] == \
        _record(PACKAGE)["history"]["events"]
    gaps = {g["id"] for g in report["not_established"]}
    assert "KEY_CUSTODY" in gaps and "ROOT_ORIGIN" in gaps
    honest = hashlib.sha256((PACKAGE / V.SUMS).read_bytes()).hexdigest()
    anchored = V.verify(PACKAGE, expect_digest=honest)
    gaps = {g["id"] for g in anchored["not_established"]}
    assert "ROOT_ORIGIN" not in gaps and "KEY_CUSTODY" in gaps


@pytest.mark.parametrize("how", [
    "an unknown role", "a scope outside the namespaces", "a root role "
    "delegable", "a revocation with no reason", "an end before its start",
    "a grant twice"])
def test_a_role_registry_the_producer_refuses_is_refused(how):
    """The restated reader refuses each document the producer's does."""
    from agent_substrate import roles as R
    doc = json.loads((PACKAGE / V.ROLE_REGISTRY).read_bytes())
    keys = json.loads((PACKAGE / V.KEY_REGISTRY).read_bytes())
    principals = {k["principal"] for k in keys["keys"]}
    g = doc["grants"][0]
    if how == "an unknown role":
        g["role"] = "AUDITOR"
    elif how == "a scope outside the namespaces":
        g["scope"] = ["host:example.org"]
    elif how == "a root role delegable":
        g.update(role="POLICY_OWNER", may_delegate=True)
    elif how == "a revocation with no reason":
        g["revoked_at_seq"] = 3
    elif how == "an end before its start":
        g.update(valid_from_seq=5, valid_until_seq=2)
    else:
        doc["grants"].append(dict(g))
    with pytest.raises(R.RoleError):
        R.RoleRegistry.from_document(doc, principals=principals)
    with pytest.raises(V.Refused):
        V.read_role_registry(doc, principals=principals,
                             key_digest=V.sha(V.canonical(keys)))


def test_a_second_declaration_is_refused(tmp_path):
    """A history declares its profile once, as its first record."""
    def edit(s):
        _append(s, "history.security_profile", "history", "owner",
                dict(s["events"][0]["payload"]))
    _assert_refused(V.verify(_forged(tmp_path, edit)), "AUTHENTICATION",
                    "declares its profile once")


@pytest.mark.parametrize("rel", [V.ATTESTATIONS, V.KEY_REGISTRY,
                                 V.ROLE_REGISTRY])
def test_a_package_without_a_root_is_refused_at_integrity(tmp_path, rel):
    pkg = _copy(tmp_path)
    (pkg / rel).unlink()
    _resum(pkg)
    _assert_refused(V.verify(pkg), "INTEGRITY", f"{rel} is in the package")
