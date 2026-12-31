"""The release candidate: built from the commit, verified fail-closed, every
tampered copy refused.

The keyless signature itself can only be made by a hosted workflow holding a
GitHub OIDC token (supply-chain.yml); what these tests hold offline is
everything around it -- the deterministic archive, the SBOM against the
locks, the provenance's subjects, the index, the policy's exactness -- and
that verification REFUSES a missing signature rather than skipping it.
"""
from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import supply_chain as SC  # noqa: E402

POLICY = ROOT / "docs" / "supply_chain_ci_policy.json"


@pytest.fixture(scope="module")
def rc(tmp_path_factory):
    out = tmp_path_factory.mktemp("rc")
    SC.build(out, allow_dirty=True)
    return out


def test_the_candidate_verifies_by_digest_against_the_commit(rc):
    """A digest-only run establishes integrity and provenance structure,
    and SAYS that it checked no signature. It used to report
    ``accepted: True`` -- the one flag a consumer reads (D-2026-143)."""
    rep = SC.verify(rc, SC.load_policy(POLICY), mode="digests")
    assert "accepted" not in rep
    lv = rep["levels"]
    assert lv["ARTIFACT_INTEGRITY"]["status"] == "ESTABLISHED"
    assert lv["PROVENANCE_STRUCTURE"]["status"] == "ESTABLISHED"
    assert lv["SIGNATURE_VERIFIED"]["status"] == "NOT_CHECKED"
    assert lv["SIGNER_TRUSTED"]["status"] == "NOT_CHECKED"
    assert lv["RELEASE_AUTHORIZED"]["status"] == "NOT_ESTABLISHED"
    assert rep["release_authorized"] is False
    assert rep["highest_established"] == "PROVENANCE_STRUCTURE"
    assert rep["source_tree"].startswith("MATCHES ")
    idx = json.loads((rc / "index.json").read_text())
    assert idx["slsa_level_claimed"] is None
    assert "scientific validity of any result" in \
        idx["signature"]["does_not_attest"]


def test_the_archive_is_deterministic(rc, tmp_path):
    again = tmp_path / "again"
    SC.build(again, allow_dirty=True)
    for n in ("source.zip", "sbom.cdx.json", "SHA256SUMS"):
        assert (again / n).read_bytes() == (rc / n).read_bytes(), n


def test_the_sbom_names_every_locked_environment(rc):
    doc = json.loads((rc / "sbom.cdx.json").read_text())
    envs = {p["value"] for c in doc["components"]
            for p in c.get("properties", ())}
    assert {"project (uv.lock)", "fenicsx-conda", "fmi-runtime",
            "sigstore-runtime"} <= envs
    assert SC.sbom_problems(doc) == []


@pytest.mark.parametrize("mode", ["online", "offline"])
def test_a_missing_signature_is_refused_not_skipped(rc, mode):
    with pytest.raises(SC.Refused, match="no signature bundle"):
        SC.verify(rc, SC.load_policy(POLICY), mode=mode)


def test_no_sigstore_runtime_is_refused(rc, tmp_path, monkeypatch):
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    (c / SC.BUNDLE).write_text("{}")
    monkeypatch.delenv("HARNESS_SIGSTORE_PYTHON", raising=False)
    with pytest.raises(SC.Refused, match="sigstore runtime"):
        SC.verify(c, SC.load_policy(POLICY), mode="online")


def test_every_content_tamper_is_refused(rc):
    res = SC.tamper(rc, SC.load_policy(POLICY), mode="digests")
    for case in ("payload_byte_flipped", "manifest_digest_changed",
                 "sbom_component_changed", "provenance_subject_changed"):
        assert res[case]["refused"], (case, res[case])


def test_a_consistently_re_summed_forgery_is_caught_beneath_the_sums(
        rc, tmp_path):
    """An attacker who edits the SBOM AND rewrites SHA256SUMS to match
    breaks the signature in a signed run; in digests mode the layers under
    the sums must still catch it."""
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    doc = json.loads((c / "sbom.cdx.json").read_text())
    doc["components"].append({"type": "library", "name": "evil",
                              "version": "1", "properties": [
                                  {"name": "harness:environment",
                                   "value": "project (uv.lock)"}]})
    (c / "sbom.cdx.json").write_text(json.dumps(doc))
    prov = json.loads((c / "provenance.intoto.json").read_text())
    for s in prov["subject"]:
        if s["name"] == "sbom.cdx.json":
            s["digest"]["sha256"] = SC._sha((c / "sbom.cdx.json").read_bytes())
    (c / "provenance.intoto.json").write_text(json.dumps(prov))
    idx = json.loads((c / "index.json").read_text())
    for n in ("sbom.cdx.json", "provenance.intoto.json"):
        idx["artifacts"][n] = SC._sha((c / n).read_bytes())
    (c / "index.json").write_text(json.dumps(idx))
    (c / SC.SIGNED).write_text("".join(
        f"{SC._sha((c / n).read_bytes())}  {n}\n" for n in SC.ARTIFACTS))
    # which package it is, and not that two documents differ (AUD-339)
    with pytest.raises(SC.Refused, match=r"SBOM: \['components the locks do "
                                         r"not name: .*evil"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


def _repack(rc, tmp_path, edit, *, manifest_follows=True,
            hash_follows=True, index_count=None):
    """A copy of ``rc`` whose source.zip is rebuilt from ``edit(members)``
    -- a dict of name -> bytes -- with every digest above it recomputed, so
    the forgery is consistent everywhere except where it is meant not to be.

    ``manifest_follows`` rewrites the archived final_manifest.json to
    describe the edited members (the forgery a builder that lost a file
    and re-described what it had would make); ``hash_follows`` rewrites
    manifest_hash.txt beside it.
    """
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    src = c / "source.zip"
    with zipfile.ZipFile(src) as zf:
        members = {i.filename: zf.read(i) for i in zf.infolist()}
    members = edit(dict(members))
    if manifest_follows:
        doc = json.loads(members["final_manifest.json"])
        doc["files"] = [{"filename": n, "size_bytes": len(b),
                         "sha256": SC._sha(b)}
                        for n, b in sorted(members.items())
                        if n not in SC.MANIFEST_DETACHED]
        members["final_manifest.json"] = json.dumps(doc).encode()
    if hash_follows:
        members["manifest_hash.txt"] = (
            f"sha256: {SC._sha(members['final_manifest.json'])}\n".encode())
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, b in sorted(members.items()):
            zf.writestr(zipfile.ZipInfo(n, date_time=SC.ZIP_TIME), b)
    prov = json.loads((c / "provenance.intoto.json").read_text())
    for s in prov["subject"]:
        if s["name"] == "source.zip":
            s["digest"]["sha256"] = SC._sha(src.read_bytes())
    (c / "provenance.intoto.json").write_text(json.dumps(prov))
    idx = json.loads((c / "index.json").read_text())
    idx["files_in_source_zip"] = (len(members) if index_count is None
                                  else index_count)
    idx["final_manifest_sha256"] = SC._sha(members["final_manifest.json"])
    for n in ("source.zip", "provenance.intoto.json"):
        idx["artifacts"][n] = SC._sha((c / n).read_bytes())
    (c / "index.json").write_text(json.dumps(idx))
    (c / SC.SIGNED).write_text("".join(
        f"{SC._sha((c / n).read_bytes())}  {n}\n" for n in SC.ARTIFACTS))
    return c


def _with(name, data):
    def edit(m):
        m[name] = data
        return m
    return edit


def _without(name):
    def edit(m):
        del m[name]
        return m
    return edit


def test_a_source_member_not_in_the_commit_is_refused(rc, tmp_path):
    c = _repack(rc, tmp_path, _with("planted.py", b"print('x')\n"))
    with pytest.raises(SC.Refused, match="planted.py"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


def test_a_file_the_commits_own_manifest_omits_is_missed(rc, monkeypatch):
    """A commit may track a file its manifest does not list. An archive
    without it agrees with that manifest, and every member it has is the
    commit's: only the two sets, compared, say that it is not the tree."""
    tracked = SC.commit_files
    monkeypatch.setattr(SC, "commit_files", lambda commit, cwd:
                        tracked(commit, cwd=cwd) | {"late.py"})
    with pytest.raises(SC.Refused, match=r"missing \['late\.py'\]"):
        SC.verify(rc, SC.load_policy(POLICY), mode="digests")


def test_an_archive_that_lost_a_tracked_file_is_refused(rc, tmp_path):
    """D-2026-127. Each member was compared with the commit, and nothing
    compared the commit with the members: an archive missing
    agent_substrate/authority.py, whose manifest had been rewritten to match,
    verified as "MATCHES <commit>"."""
    c = _repack(rc, tmp_path, _without("agent_substrate/authority.py"))
    with pytest.raises(SC.Refused, match="missing.*agent_substrate/authority.py"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


def test_a_member_whose_bytes_are_not_the_commits_is_refused(rc, tmp_path):
    """The member set is the commit's and the archived manifest describes the
    archive, so neither of those layers can refuse: only the comparison of
    each member with the commit's blob sees that authority.py was replaced.
    Without this case, removing that comparison killed nothing once the
    set comparison caught every planted file first."""
    c = _repack(rc, tmp_path, _with("agent_substrate/authority.py",
                                    b"# replaced\n"))
    with pytest.raises(SC.Refused, match="is not the commit's"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


# ---- the archive against the manifest it carries (D-2026-127) -----------
#
# repo=None: no checkout, so the commit cannot refuse anything and only the
# manifest layer can. The signature binds the archive; these say that the
# archive is what its own manifest says the release is.

@pytest.mark.parametrize("name, edit, kw, why", [
    ("lost", _without("agent_substrate/authority.py"),
     {"manifest_follows": False}, "which source.zip does not contain"),
    ("changed", _with("agent_substrate/authority.py", b"# replaced\n"),
     {"manifest_follows": False}, "not the ones its manifest lists"),
    ("unlisted", _with("planted.py", b"print('x')\n"),
     {"manifest_follows": False}, "which its manifest does not list"),
    ("hash", lambda m: m, {"hash_follows": False},
     "manifest_hash.txt in source.zip"),
    ("count", lambda m: m, {"index_count": 1}, "the index says 1"),
    # an archive of nothing but the two detached files, whose manifest lists
    # nothing: every per-file comparison passes by examining zero files
    ("empty", lambda m: {n: m[n] for n in SC.MANIFEST_DETACHED},
     {}, "lists no files"),
    # the description that the index gives a digest of: another one, or none.
    # The check of the index whole reads it, and would end in a traceback
    # where it is not there (AUD-339).
    ("crate changed", _with("ro-crate/ro-crate-metadata.json", b"{}"),
     {}, "index ro_crate_sha256 is not the digest of ro-crate/"),
    ("crate lost", _without("ro-crate/ro-crate-metadata.json"),
     {}, "index ro_crate_sha256 is not the digest of ro-crate/"),
])
def test_the_archive_is_what_its_own_manifest_says(rc, tmp_path, name, edit,
                                                   kw, why):
    c = _repack(rc, tmp_path, edit, **kw)
    with pytest.raises(SC.Refused, match=why):
        SC.verify(c, SC.load_policy(POLICY), mode="digests", repo=None)


def test_the_unforged_archive_describes_itself_without_a_checkout(rc):
    rep = SC.verify(rc, SC.load_policy(POLICY), mode="digests", repo=None)
    assert rep["source_tree"] == "NOT_CHECKED (no checkout)"
    assert rep["manifest"].startswith("DESCRIBES THE ARCHIVE")


def test_a_member_named_twice_is_refused(rc, tmp_path):
    """Both copies can match the commit's blob; which one is the release is
    then decided by the extractor, not by the bytes that were signed. The
    index counts the names, as a reader that keeps one of each would."""
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    src = c / "source.zip"
    with zipfile.ZipFile(src) as zf:
        data = zf.read("README.md")
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")      # zipfile warns: Duplicate name
        with zipfile.ZipFile(src, "a") as zf:
            zf.writestr(zipfile.ZipInfo("README.md", date_time=SC.ZIP_TIME),
                        data)
    prov = json.loads((c / "provenance.intoto.json").read_text())
    for s in prov["subject"]:
        if s["name"] == "source.zip":
            s["digest"]["sha256"] = SC._sha(src.read_bytes())
    (c / "provenance.intoto.json").write_text(json.dumps(prov))
    idx = json.loads((c / "index.json").read_text())
    for n in ("source.zip", "provenance.intoto.json"):
        idx["artifacts"][n] = SC._sha((c / n).read_bytes())
    (c / "index.json").write_text(json.dumps(idx))
    (c / SC.SIGNED).write_text("".join(
        f"{SC._sha((c / n).read_bytes())}  {n}\n" for n in SC.ARTIFACTS))
    with pytest.raises(SC.Refused, match="more than once"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests", repo=None)


@pytest.mark.parametrize("field, value", [
    ("source_repository", "https://github.com/*/*"),
    ("workflow_path", "PENDING")])
def test_a_pattern_every_field_agrees_on_is_still_refused(tmp_path, field,
                                                          value):
    """The signer identity is derived from the other three fields, pattern
    and all, so it agrees with them: only the rule about values refuses."""
    p = json.loads(POLICY.read_text())
    p[field] = value
    p["signer_identity"] = (f"{p['source_repository']}/{p['workflow_path']}"
                            f"@{p['ref']}")
    f = tmp_path / "p.json"
    f.write_text(json.dumps(p))
    with pytest.raises(SC.Refused, match="is not an exact value"):
        SC.load_policy(f)


@pytest.mark.parametrize("field, value, why", [
    ("signer_identity", "https://github.com/*/*", "exact"),
    ("signer_identity", "PENDING: later", "exact"),
    ("oidc_issuer", "https://accounts.google.com", "issuer"),
    ("ref", "refs/heads/main", "derived"),
])
def test_a_policy_that_is_not_exact_is_refused(tmp_path, field, value, why):
    p = json.loads(POLICY.read_text())
    p[field] = value
    f = tmp_path / "p.json"
    f.write_text(json.dumps(p))
    with pytest.raises(SC.Refused, match=why):
        SC.load_policy(f)


def test_the_ci_policy_is_labelled_and_is_not_a_release_root():
    p = json.loads(POLICY.read_text())
    assert p["label"] == "CI_VALIDATION_ONLY"
    assert "Not a release trust root" in p["what_this_is_not"]
    assert p["workflow_path"] == ".github/workflows/supply-chain.yml"


# ---- each layer beneath the sums, broken alone ---------------------------
#
# A forgery that is consistent everywhere except one layer: every other
# digest is recomputed, so only the layer under test can refuse it. Without
# these, a layer whose check was deleted is masked by the one above it and
# nothing notices.

def _forge(rc, tmp_path, edit, *, reindex: bool = True):
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    edit(c)
    if reindex:
        idx = json.loads((c / "index.json").read_text())
        for n in list(idx["artifacts"]):
            idx["artifacts"][n] = SC._sha((c / n).read_bytes())
        (c / "index.json").write_text(json.dumps(idx))
    (c / SC.SIGNED).write_text("".join(
        f"{SC._sha((c / n).read_bytes())}  {n}\n" for n in SC.ARTIFACTS))
    return c


def _json_edit(name, fn):
    def edit(c):
        doc = json.loads((c / name).read_text())
        fn(doc)
        (c / name).write_text(json.dumps(doc))
    return edit


def _subject(doc):
    for s in doc["subject"]:
        if s["name"] == "source.zip":
            s["digest"]["sha256"] = "0" * 64


def _commit(doc):
    deps = doc["predicate"]["buildDefinition"]["resolvedDependencies"]
    deps[0]["digest"]["gitCommit"] = "f" * 40


@pytest.mark.parametrize("name, edit, reindex, why", [
    ("subject", _json_edit("provenance.intoto.json", _subject), True,
     "provenance subject source.zip"),
    ("commit", _json_edit("provenance.intoto.json", _commit), True,
     "source commit"),
    ("index", _json_edit("index.json", lambda d: d["artifacts"].update(
        {"sbom.cdx.json": "0" * 64})), False, "index digest of"),
    ("manifest", _json_edit("index.json", lambda d: d.update(
        {"final_manifest_sha256": "0" * 64})), True,
     "index final_manifest_sha256 is not the digest of final_manifest.json"),
])
def test_each_layer_refuses_a_forgery_consistent_everywhere_else(
        rc, tmp_path, name, edit, reindex, why):
    c = _forge(rc, tmp_path, edit, reindex=reindex)
    with pytest.raises(SC.Refused, match=why):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


# ---- each document whole (AUD-316) ----------------------------------------

def _forged(rc, tmp_path, name, fn):
    """``rc`` with one document edited, and every digest of it above."""
    def edit(c):
        _json_edit(name, fn)(c)
        if name == "sbom.cdx.json":
            _json_edit("provenance.intoto.json", lambda d: [
                s["digest"].update(sha256=SC._sha((c / name).read_bytes()))
                for s in d["subject"] if s["name"] == name])(c)
    # an index is left as it was edited, its digests among the rest
    return _forge(rc, tmp_path, edit, reindex=name != "index.json")


def _at(doc, path):
    for step in path[:-1]:
        doc = doc[step]
    return doc, path[-1]


def _set(*path, to):
    def fn(doc):
        holder, last = _at(doc, path)
        holder[last] = to
    return fn


def _conda(doc) -> dict:
    return next(c for c in doc["components"] if "hashes" in c)


@pytest.mark.parametrize("name, fn, why", [
    ("sbom.cdx.json", lambda d: _conda(d)["hashes"][0].update(
        content="0" * 64), r"SBOM: .*hashes\[0\]\.content is '0000"),
    ("sbom.cdx.json", lambda d: d["components"][0].update(
        purl="pkg:pypi/other@1"), r"SBOM: .*components\[0\]\.purl"),
    ("sbom.cdx.json", lambda d: d.update(vulnerabilities=[]),
     "SBOM: .*has a 'vulnerabilities' that it should not"),
    ("sbom.cdx.json", lambda d: d["metadata"]["component"].update(
        name="another"), r"SBOM: .*metadata\.component\.name"),
    ("sbom.cdx.json", _set("version", to=True),
     "SBOM: .*version is 'True', and not '1'"),
    ("sbom.cdx.json", lambda d: d["components"].append(
        dict(d["components"][0])), "SBOM: .*entries, and not"),
    ("provenance.intoto.json", _set(
        "predicate", "runDetails", "builder", "id",
        to="github-actions://cakeisalie89/Quantum-Thermal-/.github/"
           "workflows/claude.yml@refs/heads/x"),
     r"provenance: .*runDetails\.builder\.id"),
    ("provenance.intoto.json", _set(
        "predicate", "buildDefinition", "buildType", to="https://e.org/v1"),
     r"provenance: .*buildType"),
    ("provenance.intoto.json", _set(
        "predicate", "buildDefinition", "resolvedDependencies", 0, "uri",
        to="git+https://e.org/x@refs/heads/x"), r"provenance: .*uri"),
    ("provenance.intoto.json", lambda d: d["predicate"][
        "buildDefinition"].update(internalParameters={"skipped": "tests"}),
     "provenance: .*has a 'internalParameters' that it should not"),
    ("provenance.intoto.json", _set(
        "predicate", "runDetails", "metadata", "invocationId",
        to="approved by the owner"), "names no run that built"),
    ("provenance.intoto.json", lambda d: d["predicate"].pop("runDetails"),
     "names no run that built"),
    ("index.json", _set("signature", "attests", 0,
                        to="the results are correct"),
     r"index: .*signature\.attests\[0\]"),
    ("index.json", lambda d: d["signature"]["does_not_attest"].pop(),
     r"index: .*does_not_attest has 2 entries, and not 3"),
    ("index.json", lambda d: d.update(reviewed_by="nobody"),
     "index: .*has a 'reviewed_by' that it should not"),
    ("index.json", lambda d: d.pop("schema"), "index: .*has no 'schema'"),
    ("index.json", lambda d: d.update(working_tree_dirty=0),
     "does not say whether the tree"),
], ids=lambda v: v if isinstance(v, str) and v.endswith(".json") else "")
def test_what_a_document_says_besides_is_refused(rc, tmp_path, name, fn, why):
    """A package under another hash, or a builder that is another workflow,
    was established: names were compared, and not the documents."""
    c = _forged(rc, tmp_path, name, fn)
    with pytest.raises(SC.Refused, match=why):
        SC.verify(c, SC.load_policy(POLICY), mode="digests", repo=None)


def _leaves(doc, at=()):
    if isinstance(doc, dict) and doc:
        for k, v in doc.items():
            yield from _leaves(v, (*at, k))
    elif isinstance(doc, list) and doc:
        for i, v in enumerate(doc):
            yield from _leaves(v, (*at, i))
    else:
        yield at, doc


def test_every_value_of_every_document_is_held_or_is_the_builders_word(
        rc, tmp_path, monkeypatch):
    """Each value of the three documents changed, one at a time (of the
    SBOM's components, the first of each environment). Two pass: which run
    built it, and that its tree had been edited. The report says that they
    are the builder's word."""
    read, held = SC.OV.read_archive, {}
    monkeypatch.setattr(SC.OV, "read_archive",
                        lambda raw: held.setdefault("members", read(raw)))
    policy, passed = SC.load_policy(POLICY), []
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    first = {}
    comps = json.loads((c / "sbom.cdx.json").read_text())["components"]
    for i, comp in enumerate(comps):
        first.setdefault(comp["properties"][0]["value"], i)
    assert len(first) == 4
    asked = 0
    for name in ("sbom.cdx.json", "provenance.intoto.json", "index.json"):
        for at, value in _leaves(json.loads((rc / name).read_text())):
            if at[0] == "components" and at[1] not in first.values():
                continue
            other = (not value if isinstance(value, bool) else
                     value + 1 if isinstance(value, int) else
                     "1" if value is None else
                     "7/7" if at[-1] == "invocationId" else value + "x")
            work = tmp_path / "one"
            forged = _forged(c, work, name, _set(*at, to=other))
            asked += 1
            try:
                SC.verify(forged, policy, mode="digests", repo=None)
            except SC.Refused:
                pass
            else:
                passed.append((name, at[-1]))
            shutil.rmtree(work)
    assert asked > 60
    assert passed == [("provenance.intoto.json", "invocationId"),
                      ("index.json", "working_tree_dirty")]
    rep = SC.verify(rc, policy, mode="digests", repo=None)
    assert rep["builders_word"] == {
        "invocation": json.loads((rc / "provenance.intoto.json").read_text())[
            "predicate"]["runDetails"]["metadata"]["invocationId"],
        "working_tree_dirty": json.loads((rc / "index.json").read_text())[
            "working_tree_dirty"]}
    assert "the builder's word" in rep["does_not_attest"][-1]


def test_sums_that_list_another_set_of_files_are_refused(rc, tmp_path):
    c = tmp_path / "rc"
    shutil.copytree(rc, c)
    (c / "extra.txt").write_text("x")
    with (c / SC.SIGNED).open("a") as fh:
        fh.write(f"{SC._sha(b'x')}  extra.txt\n")
    with pytest.raises(SC.Refused, match="SHA256SUMS lists"):
        SC.verify(c, SC.load_policy(POLICY), mode="digests")


@pytest.mark.parametrize("text", ["[]", '"x"', "7", "null"])
def test_a_policy_that_is_not_an_object_is_refused(tmp_path, text):
    """Found by fuzzing: a JSON array crashed load_policy with an
    AttributeError instead of a refusal."""
    f = tmp_path / "p.json"
    f.write_text(text)
    with pytest.raises(SC.Refused, match="JSON object"):
        SC.load_policy(f)
