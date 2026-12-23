#!/usr/bin/env python3
"""The current-active type-check scope: what mypy must pass, and what is
frozen and why.

Two sets partition every tracked Python file:

* ACTIVE -- the agent substrate, the generic scientific layer and its
  integrations, the learned-model substrate, the FMI/FEniCSx runtimes,
  every tool, ``generate_manifest.py`` and ``ro_crate_tools.py``. ``check``
  runs mypy over all of it with the repository's own configuration
  (``typecheck_active.ini``) -- no global ``--ignore-missing-imports``: a
  package without type information is listed by name, each one -- and
  exits with mypy's status. CI runs it.
* TESTS -- typed by their assertions; outside mypy by policy.

A tracked Python file in neither is UNSCOPED, and ``partition`` reports it:
there is no third set where code goes to escape the check. Nor is there a
setting: ``check`` also fails on any option the configuration may not hold,
and on a file that configures mypy for itself (AUD-128).

Inside ACTIVE, three modules are FROZEN: they are the source closure whose
digest identifies ``surface.langmuir_capture``, and the NF-1T development
dataset pins that digest. Adding an annotation to one of them changes the
model's implementation identity and orphans the dataset's provenance, so
their typing-only diagnostics are disabled -- by error code, for those
modules only -- in ``typecheck_active.ini``. ``tests/test_typecheck_scope.py``
holds the override to exactly this list and the list to the real closure.

    python tools/typecheck_scope.py check
    python tools/typecheck_scope.py partition
    python tools/typecheck_scope.py write      # docs/typing_scope.json
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import configparser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "typing_scope.json"
CONFIG = ROOT / "typecheck_active.ini"

ACTIVE = ("agent_substrate", "scientific", "scientific_ai", "integrations",
          "tools", "generate_manifest.py", "ro_crate_tools.py")
TESTS = ("tests", "conftest.py")

#: module -> why it is not edited, not even for an annotation
FROZEN = {
    "scientific.backend_probe":
        "in the source closure of surface.langmuir_capture, whose digest "
        "the NF-1T development dataset pins",
    "scientific.identity":
        "in the source closure of surface.langmuir_capture, whose digest "
        "the NF-1T development dataset pins",
    "scientific.models.surface_adsorption":
        "the surface.langmuir_capture model itself; its closure digest is "
        "pinned by the NF-1T development dataset",
}

_SUMMARY = re.compile(r"^Found (\d+) errors? in (\d+) files?")

#: WHAT THE CONFIGURATION MAY SAY, AND NOTHING ELSE (AUD-128). The global
#: section names the Python version and asks for unused ignores to be
#: reported. A per-module section either names third-party packages that
#: ship no type information, or disables error codes for the FROZEN
#: modules. Anything else -- a code disabled for every module, the bodies
#: of one module's untyped functions skipped, a module ignored -- takes
#: code out of the check, and the override and the ignore tests looked only
#: at the forms they named.
_GLOBAL_OPTIONS = frozenset({"python_version", "warn_unused_ignores"})
#: A file's own configuration, which mypy reads from a comment line.
_INLINE = re.compile(r"^\s*#\s*mypy\s*:")


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--", "*.py"], cwd=ROOT,
                         capture_output=True, check=True).stdout
    return sorted(p for p in out.decode().split("\0") if p)


def _in(path: str, scope: tuple) -> bool:
    return any(path == s or path.startswith(s + "/") for s in scope)


def partition(files: list[str]) -> dict[str, list[str]]:
    """Every file in exactly one of ACTIVE, TESTS or UNSCOPED; a tracked
    tree has nothing in UNSCOPED."""
    out: dict[str, list[str]] = {"active": [], "tests": [], "unscoped": []}
    for f in files:
        key = ("active" if _in(f, ACTIVE) else
               "tests" if _in(f, TESTS) else "unscoped")
        out[key].append(f)
    return out


def config_sections(path: Path = CONFIG) -> dict[str, dict[str, str]]:
    """``{module pattern: options}`` of the configuration's per-module
    sections (``[mypy-a,b]`` gives a and b the same options)."""
    cp = configparser.ConfigParser()
    cp.read_string(path.read_text(encoding="utf-8"))
    out: dict[str, dict[str, str]] = {}
    for sec in cp.sections():
        if sec.startswith("mypy-"):
            for mod in sec[len("mypy-"):].split(","):
                out[mod.strip()] = dict(cp[sec])
    return out


def config_frozen(path: Path = CONFIG) -> set[str]:
    """Modules the configuration disables error codes for, or ignores."""
    return {m for m, opts in config_sections(path).items()
            if "disable_error_code" in opts or "ignore_errors" in opts}


def escapes(config: Path | None = None, files: list[str] | None = None,
            root: Path | None = None) -> list[str]:
    """Every way the configuration, or a file in the active scope, takes
    code out of the check (AUD-128); empty for the shipped tree."""
    config = CONFIG if config is None else config
    root = ROOT if root is None else root
    out = []
    cp = configparser.ConfigParser()
    cp.read_string(config.read_text(encoding="utf-8"))
    for sec in cp.sections():
        opts = dict(cp[sec])
        if sec == "mypy":
            for opt in sorted(set(opts) - _GLOBAL_OPTIONS):
                out.append(f"[mypy] sets {opt}, for every module")
            if "warn_unused_ignores" in opts and not cp.getboolean(
                    sec, "warn_unused_ignores"):
                out.append("[mypy] stops reporting unused ignores")
            continue
        mods = {m.strip() for m in sec[len("mypy-"):].split(",")} \
            if sec.startswith("mypy-") else set()
        if mods and set(opts) == {"ignore_missing_imports"} and \
                cp.getboolean(sec, "ignore_missing_imports"):
            continue
        if set(opts) == {"disable_error_code"} and mods and \
                mods <= set(FROZEN):
            continue
        out.append(f"[{sec}] sets {', '.join(sorted(opts))}: only "
                   "third-party packages without type information, and "
                   "the frozen modules' error codes, are configured")
    for rel in partition(_tracked())["active"] if files is None else files:
        text = (root / rel).read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if _INLINE.match(line):
                out.append(f"{rel}:{i}: configures mypy for itself")
    return out


def _mypy(targets, *extra: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-m", "mypy", "--config-file",
                        str(CONFIG), *extra, *targets],
                       cwd=ROOT, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def summary(output: str) -> tuple[int, int]:
    """(errors, files with errors) from mypy's last line; (0, 0) clean."""
    for line in reversed(output.splitlines()):
        m = _SUMMARY.match(line)
        if m:
            return int(m.group(1)), int(m.group(2))
        if line.startswith("Success:"):
            return 0, 0
    raise RuntimeError("mypy printed no summary:\n" + output[-2000:])


def check() -> int:
    # the bodies of unannotated functions too: mypy skips them by default,
    # and a scope whose untyped half is never read is half a scope
    found = escapes()
    code, out = _mypy(ACTIVE, "--check-untyped-defs")
    errors, files = summary(out)
    print("\n".join(line for line in out.splitlines()
                    if ": error:" in line))
    for f in found:
        print(f"OUT OF THE CHECK: {f}")
    print(f"active type-check scope ({', '.join(ACTIVE)}): "
          f"{errors} error(s) in {files} file(s); frozen and overridden: "
          f"{', '.join(sorted(FROZEN))}; {len(found)} way(s) out of the "
          "check")
    return 1 if errors or code or found else 0


def document() -> dict:
    """``docs/typing_scope.json``: the scope as declared, and its
    partition of the tracked tree."""
    parts = partition(_tracked())
    return {"schema": "typing-scope/2", "active": list(ACTIVE),
            "tests": list(TESTS),
            "frozen": {m: FROZEN[m] for m in sorted(FROZEN)},
            "files": {k: len(v) for k, v in parts.items()},
            "unscoped": parts["unscoped"]}


def write() -> int:
    doc = document()
    DOC.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {DOC.relative_to(ROOT)}: {doc['files']}")
    return 1 if doc["unscoped"] else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("partition")
    sub.add_parser("write")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        return check()
    if args.cmd == "partition":
        parts = partition(_tracked())
        for k, v in parts.items():
            print(f"{k}: {len(v)}")
        for f in parts["unscoped"]:
            print(f"UNSCOPED: {f}")
        return 1 if parts["unscoped"] else 0
    return write()


if __name__ == "__main__":
    sys.exit(main())
