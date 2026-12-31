"""Run the independent reconstruction in another PROCESS, and believe it.

WHAT THIS ADDS OVER THE SECOND READER

:mod:`agent_substrate.reconstruct` is already a second implementation of every
authority rule. What it is not is a second *process*: it runs in this
interpreter, shares this module cache, and keeps its independence by
discipline. Discipline is a real defence and it is the kind that decays
silently -- one future edit importing the primary reducer "to remove the
duplication" turns the comparison circular while it goes on reporting
agreement.

So the same reader is also run somewhere that shortcut is unavailable:
``tools/independent_verify.py``, in a subprocess, reading the log from disk,
under an import guard that raises on every primary reducer. This module is
the caller.

THE RULES THIS MODULE KEEPS

* **A crashed verifier is not a pass.** Every non-zero exit, every timeout,
  every unparseable answer is a refusal. The status is reported so an
  operator can tell "the log has findings" from "the verifier died", and
  neither is success.
* **The verdict comes from the child, not from here.** This module does not
  re-derive anything; if it did, the separation would be decorative.
* **Bounded.** A verifier that hangs is a verifier that never says no, so it
  runs under a wall clock and a timeout is a failure like any other.
* **It read what it was asked about (AUD-279).** The child works in the
  repository's directory, and was handed the log's path as the caller wrote
  it: a relative one was looked for there, was not there, and a history with
  no records has no anomalies. Every path is whole, a log that is not there is
  refused, and a child that read fewer records than the log held when it was
  asked has confirmed nothing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .events import last_position

#: Wall-clock bound for one verification. Generous, because a long log is
#: legitimately slow, and finite, because a hang must not read as success.
DEFAULT_TIMEOUT_S = 300.0

#: Exit statuses the child defines. Anything else is a crash.
EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_UNREADABLE = 2
EXIT_IMPORT_GUARD = 3


class SeparateVerificationFailed(Exception):
    """The independent process did not confirm the log."""


@dataclass(frozen=True)
class SeparateVerification:
    """What another process concluded, and how it exited saying so."""

    ok: bool
    exit_status: int | None
    reason: str
    #: Anomalies the child reported. Empty on a clean log AND on a crash --
    #: which is why ``ok`` is the field to branch on, never this one.
    findings: tuple = ()
    head_seq: int = -1
    events_replayed: int = 0
    counts: dict = field(default_factory=dict)
    stderr_excerpt: str = ""

    def to_record(self) -> dict:
        return {"ok": self.ok, "exit_status": self.exit_status,
                "reason": self.reason, "findings": list(self.findings),
                "head_seq": self.head_seq,
                "events_replayed": self.events_replayed,
                "counts": dict(sorted(self.counts.items()))}

    def raise_if_bad(self) -> "SeparateVerification":
        if not self.ok:
            raise SeparateVerificationFailed(self.reason)
        return self


def verify_in_separate_process(
        log_path, *, root: Path | None = None,
        python: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        proof: dict | None = None,
        evidence_root=None, authenticator=None,
        roles=None) -> SeparateVerification:
    """Reconstruct ``log_path`` in a child process. Never raises on a bad log.

    Returns a verdict rather than raising, because "the log has findings" is
    an ANSWER and turning it into an exception would discard the findings
    that were the reason for asking. :meth:`SeparateVerification.raise_if_bad`
    is there for callers that want the other shape.

    ``python`` selects the interpreter, so a caller can point this at a
    DIFFERENT one -- which is what makes "separate dependency set" testable
    rather than aspirational.

    With ``proof`` (Assurance D), the child verifies that decision proof
    instead: it re-derives the decision's justification from the log on
    disk and the evidence under ``evidence_root``, and reports every way the
    proof departs from it and every condition the decision fails.

    With ``evidence_root`` and no proof, the child decides each scientific
    admission by the evidence it cites, and asks whether each observation
    says what its bundle does. Without one it asks neither, and its answer is
    of the records alone (AUD-372).

    ``authenticator`` and ``roles`` are the history's roots (S2-2): the
    child is handed their PUBLIC part -- the attestation file's path, the
    key-registry and role-registry documents -- and reads the history
    under them with its own restated authentication. A GOVERNED history
    the child is not handed them for reads as nothing, and is refused.
    """
    root = (Path(root) if root is not None
            else Path(__file__).resolve().parent.parent)
    # Whole paths, from where the caller stands: the child stands elsewhere.
    log_path = Path(log_path).absolute()
    script = root.absolute() / "tools" / "independent_verify.py"
    if not log_path.is_file():
        return SeparateVerification(
            ok=False, exit_status=None,
            reason=f"there is no log at {log_path}; a history nobody found "
                   "has not been verified")
    if not script.is_file():
        return SeparateVerification(
            ok=False, exit_status=None,
            reason=f"the independent verifier is not at {script}; a verifier "
                   "that is missing has not agreed with anything")
    if python is not None and os.sep in python:
        python = str(Path(python).absolute())
    asked = last_position(log_path)
    argv = [python or sys.executable, str(script), str(log_path),
            "--root", str(root.absolute())]
    import tempfile
    roots_dir = tempfile.TemporaryDirectory(prefix="separate-roots-")
    try:
        argv += _root_args(authenticator, roles, Path(roots_dir.name))
    except ValueError as exc:
        roots_dir.cleanup()
        return SeparateVerification(ok=False, exit_status=None,
                                    reason=str(exc))
    held = None
    if proof is not None:
        import tempfile
        held = tempfile.NamedTemporaryFile(
            "w", suffix=".json", prefix="decision-proof-", delete=False)
        with held:
            json.dump(proof, held, sort_keys=True)
        argv += ["--proof", held.name]
    if evidence_root is not None:
        argv += ["--evidence", str(Path(evidence_root).absolute())]
    try:
        return _run(argv, root=root, timeout_s=timeout_s, asked=asked,
                    replays=proof is None)
    finally:
        if held is not None:
            Path(held.name).unlink(missing_ok=True)
        roots_dir.cleanup()


def _root_args(authenticator, roles, into: Path) -> list:
    """The child's arguments for the history's roots: the attestation
    file's path, and each registry's document written into ``into``. An
    authenticator that names no registry document or no attestation file
    cannot be handed over, and is refused rather than dropped: dropped, the
    child would read an authenticated history with no authenticator."""
    argv: list = []
    if authenticator is not None:
        document = getattr(getattr(authenticator, "registry", None),
                           "to_document", None)
        att = (getattr(getattr(authenticator, "attestations", None), "path",
                       None)
               or getattr(authenticator, "attestations_path", None))
        if not callable(document) or att is None:
            raise ValueError(
                "the authenticator given names no key-registry document or "
                "no attestation file, so the independent process cannot be "
                "handed the history's roots; it is not run without them")
        doc = document()
        keys = into / "key-registry.json"
        keys.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
        argv += ["--attestations", str(Path(att).absolute()),
                 "--key-registry", str(keys)]
        if any(str(k.get("key_id", "")).startswith("test:")
               for k in doc.get("keys") or () if isinstance(k, dict)):
            # a document holding a TEST key was built where test keys are
            # admitted; the child admits them for this document only
            argv.append("--allow-test-keys")
        scope = getattr(authenticator, "require", None)
        if scope is not None:
            # As a list, not joined: a principal's name may hold any
            # character that would separate two (AUD-352).
            asked = into / "asked.json"
            asked.write_text(json.dumps(sorted(scope)), encoding="utf-8")
            argv += ["--require-file", str(asked)]
    if roles is not None:
        held = into / "role-registry.json"
        held.write_text(json.dumps(roles.to_document(), sort_keys=True),
                        encoding="utf-8")
        argv += ["--role-registry", str(held)]
    return argv


def _position(value) -> int | None:
    """A log position, or None: a number of another kind is none."""
    return value if isinstance(value, int) and not isinstance(value, bool) \
        else None


def _run(argv: list, *, root: Path, timeout_s: float,
         asked: int | None = None, replays: bool = True
         ) -> SeparateVerification:
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s,
            # No stdin: the child reads the log from disk and nothing else.
            stdin=subprocess.DEVNULL, cwd=str(root))
    except subprocess.TimeoutExpired:
        return SeparateVerification(
            ok=False, exit_status=None,
            reason=f"the independent verifier did not finish within "
                   f"{timeout_s}s. A verifier that hangs is one that never "
                   "says no, which is not the same as saying yes")
    except OSError as exc:
        return SeparateVerification(
            ok=False, exit_status=None,
            reason=f"the independent verifier could not be started: {exc}")

    err = (proc.stderr or "")[-2000:]
    try:
        doc = json.loads(proc.stdout or "")
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        return SeparateVerification(
            ok=False, exit_status=proc.returncode,
            reason=(f"the independent verifier exited {proc.returncode} and "
                    "produced no readable answer; an unparseable verdict is "
                    "not a verdict"),
            stderr_excerpt=err)

    said = doc.get("findings")
    findings = tuple(said) if isinstance(said, list) else ()
    through = _position(doc.get("head_seq"))
    head = -1 if through is None else through
    replayed = _position(doc.get("events_replayed")) or 0
    counts = {k: v for k, v in doc.items()
              if k in ("jobs", "capabilities", "services", "agents",
                       "memory", "records", "tasks")}

    short = asked is not None and head < asked
    # AUD-387. Where it stands is not what it did: an answer that the log is
    # clean through its head, by one that replayed none of it, was taken.
    idle = replays and replayed <= head
    if proc.returncode == EXIT_CLEAN and doc.get("ok") is True \
            and not short and not idle:
        return SeparateVerification(
            ok=True, exit_status=0,
            reason=str(doc.get("reason", "no anomalies")),
            head_seq=head, events_replayed=replayed,
            counts=counts, stderr_excerpt=err)

    # EVERY other shape is a refusal. Spelled out one by one so the message
    # says which, because "the log is bad" and "the verifier is bad" send an
    # operator to different places.
    if proc.returncode == EXIT_FINDINGS:
        why = (f"the independent process found {len(findings)} anomaly(ies) "
               f"in the log: {list(findings[:3])}")
    elif proc.returncode == EXIT_UNREADABLE:
        why = f"the independent process could not read the log: " \
              f"{doc.get('reason')}"
    elif proc.returncode == EXIT_IMPORT_GUARD:
        why = (f"the independent verifier's import guard fired: "
               f"{doc.get('reason')}. It reached for the implementation it "
               "exists to check, so its agreement would have meant nothing")
    elif proc.returncode == EXIT_CLEAN and doc.get("ok") is not True:
        why = ("the independent process exited 0 while reporting "
               f"ok={doc.get('ok')!r}; a status and a verdict that disagree "
               "are not evidence")
    elif proc.returncode == EXIT_CLEAN and not short:
        why = (f"the independent process answers for the log through seq "
               f"{head}, and says that it replayed {replayed} of its "
               f"{head + 1} events; it has confirmed nothing of the others")
    elif proc.returncode == EXIT_CLEAN:
        why = (f"the independent process read the log through seq {head}, and "
               f"was asked about it through seq {asked}; it has confirmed "
               "nothing of what it did not read")
    else:
        why = (f"the independent verifier exited {proc.returncode}. A "
               "crashed verifier is not a pass")
    return SeparateVerification(
        ok=False, exit_status=proc.returncode, reason=why, findings=findings,
        head_seq=head, events_replayed=replayed,
        counts=counts, stderr_excerpt=err)
