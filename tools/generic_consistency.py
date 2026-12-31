#!/usr/bin/env python3
"""The generic consistency verifier: a governed history, checked by its bytes.

It checks what the harness itself produces -- an event history, the
evidence it cites, and the scientific results decided from them -- by their
bytes, and nothing else. ``tests/test_generic_consistency.py`` holds the
checks.

It answers, for one event log and its evidence store:

* EVENT_HISTORY -- does the hash chain verify?
* EVIDENCE -- does every stored object hash to its name, and does every
  digest an authority record cites resolve?
* RECONSTRUCTION -- does the independent reader
  (``agent_substrate.reconstruct``),
  re-deciding every transition and every scientific admission from the
  evidence, refuse nothing and find nothing anomalous, of the records, the
  tasks and every other ledger the history holds (AUD-317) -- does every live
  ledger the harness opens load it, and does the reader agree with the live
  store's own projection, record by record, and with the task ledger's?
* SCIENTIFIC_ARTIFACTS -- does every scientific result's bundle parse as a
  ResultBundle and its report as a VerificationResult, the report about that
  bundle?
* IDENTITY -- is every bundle's model admitted by the catalog at its version,
  and every report's check? Whether the bundle's implementation digest is
  this tree's code is reported, not judged: a history is not wrong for having
  been produced by older code.

What it does not answer yet, and where that lives today: signatures, SBOM
and release contents (``tools/offline_verify.py``); manifest completeness
(``generate_manifest.py --check``). It establishes consistency of the record,
not correctness of the science: a complete, admitted history over an
inadequate model is still complete and admitted.

Exit status, as the auditor's: 0 nothing found, 1 a finding, 2 the question
could not be asked.

    python tools/generic_consistency.py LOG --evidence DIR [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, NoReturn

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate import result_rules  # noqa: E402
from agent_substrate.audit import one_line  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore, is_digest  # noqa: E402
from agent_substrate.store import StoreError  # noqa: E402

OK, FINDING, CANNOT_ASK = 0, 1, 2
CHECKS = ("EVENT_HISTORY", "EVIDENCE", "RECONSTRUCTION",
          "SCIENTIFIC_ARTIFACTS", "IDENTITY")


class WouldWrite(RuntimeError):
    """The verifier was about to write to the history it verifies."""


class _ReadOnlyLog(EventLog):
    """The history the verifier was given, on a handle that cannot write
    (AUD-122).

    The live store is built by the governed runner, and the runner opens a
    history by completing it: it publishes the governed policy and binds it
    as ``owner``, and registers its parties as ``system``, where the history
    lacks them. Given such a history, the verifier supplied them: it wrote,
    in the owner's name, part of what it was asked to check, and reported
    the history it had changed as consistent. Every append takes the writer
    lock first, so refusing the lock refuses every write before a byte, or
    the lock file, is written.
    """

    def exclusive(self) -> NoReturn:
        raise WouldWrite("it asked for the writer lock, which every write "
                         "takes first")


def _live_runs(log: EventLog, evidence: EvidenceStore):
    """The harness's own ledgers of the log, the store's projection among
    them with governed origin attached as production has it -- built on a
    handle that cannot write, so that verifying a history never changes it
    (AUD-122)."""
    from agent_substrate.governed_model import GovernedModelRuns
    read_only = _ReadOnlyLog(log.path, authenticator=log.authenticator,
                             required_profile=log.required_profile,
                             roles=log.roles)
    return GovernedModelRuns(root=ROOT, log=read_only, evidence=evidence)


def _scientific(recon) -> dict:
    return {rid: r for rid, r in sorted(recon.records.items())
            if r["kind"] == result_rules.KIND}


def read_result(ev: dict, fetch) -> tuple:
    """``(bundle or None, report or None, findings)`` for one scientific
    result's cited evidence. Each document is parsed by the scientific
    package's own schema; a proposed result has no report yet."""
    from scientific.result import ResultBundle
    from scientific.verification import VerificationResult
    docs: dict[str, Any] = {}
    found: list[str] = []
    for key, cls in (("result_bundle", ResultBundle),
                     ("verification_report", VerificationResult)):
        if key not in ev:
            continue
        try:
            docs[key] = cls.from_record(json.loads(fetch(ev[key])))
        except Exception as exc:                # noqa: BLE001 -- reported
            found.append(f"{key} does not parse as a {cls.__name__}: {exc}")
    if "result_bundle" not in ev:
        found.append("cites no result bundle")
    bundle, vr = docs.get("result_bundle"), docs.get("verification_report")
    if bundle is not None and vr is not None \
            and vr.subject_digest != bundle.digest():
        found.append("the report is not about the cited bundle")
    return bundle, vr, found


def identity_findings(bundle, vr, registry, admitted_check) -> list:
    from scientific import catalog
    found = []
    if (bundle.model_id, bundle.model_version) in catalog.EXTERNAL_MODELS:
        # an external model (an FMU): admitted by the catalog's external
        # table, identified by its archive digest, not by code here
        found += catalog.external_model_problems(bundle)
    else:
        try:
            registry.lookup(bundle.model_id, bundle.model_version)
        except Exception:                       # noqa: BLE001 -- reported
            found.append(f"{bundle.model_id}@{bundle.model_version} is not "
                         "an admitted model")
    if vr is not None:
        try:
            admitted_check(vr.check_id)
        except KeyError:
            found.append(f"{vr.check_id} is not an admitted check")
    return found


def verify(log_path: Path, evidence_dir: Path) -> dict:
    """``{check: [finding, ...]}`` for every check, plus ``"notes"``. It
    writes nothing: not to the log, not beside it (AUD-122)."""
    from agent_substrate.governed_model import ModelRunRefused
    from scientific import catalog

    out: dict = {c: [] for c in CHECKS}
    notes: list = []
    log = EventLog(log_path)
    evidence = EvidenceStore(evidence_dir)

    chain = log.verify()
    if not chain.ok:
        out["EVENT_HISTORY"].append(f"the hash chain does not verify: "
                                    f"{chain}")
        return {**out, "notes": notes}

    out["EVIDENCE"] += [f"store: {p}" for p in
                        evidence.verify_store().problems]

    recon = rc.reconstruct(log, evidence=evidence)
    for rid, r in sorted(recon.records.items()):
        for name, value in sorted(r["evidence"].items()):
            if isinstance(value, str) and is_digest(value):
                try:
                    evidence.get(value)
                except Exception as exc:        # noqa: BLE001 -- reported
                    out["EVIDENCE"].append(f"{rid}: {name} {value[:12]} "
                                           f"does not resolve: {exc}")
    # Each of the reader's replays, and not the records' alone: evidence that
    # a stranger had captured for a task was asked about by nothing here
    # (AUD-317).
    tasks = rc.reconstruct_tasks(log)
    subs = rc.reconstruct_subsystems(log, evidence=evidence)
    for what, said in (
            ("refused", [*recon.unauthorized, *tasks.unauthorized]),
            ("anomaly", [*recon.anomalies, *tasks.anomalies,
                         *subs.anomalies]),
            ("undecidable", recon.unverifiable)):
        out["RECONSTRUCTION"] += [f"{what}: {s}" for s in said]
    try:
        runs = _live_runs(log, evidence)
        live, held = runs.authority, runs.gov.projection()
    except WouldWrite as exc:
        # a history the harness produced carries its governed policy, its
        # binding and its parties; this one lacks one, and the runner would
        # have written it
        out["RECONSTRUCTION"].append(f"the live store cannot open the "
                                     f"history without writing to it: "
                                     f"{exc}")
    except (StoreError, ModelRunRefused) as exc:
        # the store refuses to project a history it cannot authorize --
        # e.g. a transition naming no admission policy it can decide under
        # -- and the runner one bound to another policy authority
        out["RECONSTRUCTION"].append(f"the live store refuses the history: "
                                     f"{exc}")
    except Exception as exc:                    # noqa: BLE001 -- reported
        # Any other ledger's refusal is a finding as well. The ledgers' error
        # types have no common parent, and one that was not named here ended
        # the verifier in a traceback, with nothing said of the history.
        out["RECONSTRUCTION"].append(f"a live ledger refuses the history: "
                                     f"{type(exc).__name__}: {exc}")
    else:
        for name, diffs in (
                ("store", rc.compare(live, recon)),
                ("task ledger", rc.compare_tasks(held, tasks))):
            out["RECONSTRUCTION"] += [
                f"the live {name} and the independent reader disagree: {d}"
                for d in diffs]

    registry = catalog.models()
    for rid, r in _scientific(recon).items():
        bundle, vr, found = read_result(r["evidence"], evidence.get)
        out["SCIENTIFIC_ARTIFACTS"] += [f"{rid}: {f}" for f in found]
        if bundle is None:
            continue
        out["IDENTITY"] += [f"{rid}: {f}" for f in identity_findings(
            bundle, vr, registry, catalog.check)]
        try:
            same = registry.lookup(bundle.model_id, bundle.model_version) \
                .implementation_digest() == bundle.implementation_digest
        except Exception:                       # noqa: BLE001 -- above
            same = False
        notes.append(f"{rid}: {bundle.model_id}@{bundle.model_version}, "
                     f"admission {r['admission']}, produced by "
                     f"{'this tree' if same else 'other'} code")
    return {**out, "notes": notes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("log")
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not Path(args.log).is_file() or not Path(args.evidence).is_dir():
        print("no such log or evidence store", file=sys.stderr)
        return CANNOT_ASK
    result = verify(Path(args.log), Path(args.evidence))
    found = [f"{c}: {f}" for c in CHECKS for f in result[c]]
    if args.json:
        print(json.dumps(result, indent=1, sort_keys=True))
    else:
        for c in CHECKS:
            print(f"{c:<22} {'FINDING' if result[c] else 'consistent'}")
        for f in found:             # one line each, whatever names it holds
            print(one_line(f"  {f}"))
        for n in result["notes"]:
            print(one_line(f"  note: {n}"))
    return FINDING if found else OK


if __name__ == "__main__":
    sys.exit(main())
