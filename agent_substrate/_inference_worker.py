"""The provider side of the inference gateway's process boundary.

A STANDALONE SCRIPT, run by path under ``python -I`` with an empty
environment. It imports nothing of the package, so the gateway's process and
this one share no code, and nothing the gateway holds is reachable from here.
It is the only process that reads the provider credential: from a file under a
root the operator names, outside the repository, never from the environment.

PROTOCOL. One JSON object on stdin, ``{"request", "attempt", "prompt_b64"}``,
and one on stdout, ``{"status", "body_b64", "usage", "claimed", "error"}``.

BOUND. The wall clock and the output cap are the gateway's, and it kills this
process past either. A gateway that ended first keeps neither, and left a
worker holding the credential with nothing to end it (AUD-220). So the worker
is told which process started it: the kernel kills it when that one ends, and
a worker whose parent is already another reads nothing.

WHAT IS PASSED ON. Nothing that has the credential in it. A provider may
repeat what it was sent, in an error above all, and nobody after this process
can know it for the credential: the gateway knows one by its shape, and most
have none (AUD-249). So the reply is asked for the value here, and one that
has it is answered with an error and nothing of it.

MODES.

``live``
    Refuses. No provider has been chosen (owner decision OD-1), and this
    worker will not choose one. When one is chosen, its client goes here,
    behind this same protocol, and nowhere else.
``fixture``
    Replays a reply file. It requires the credential to be readable, so a
    test that passes through this mode proves the worker, and not the gateway,
    read it. A reply may ask to echo the credential, which is how the refusal
    of a provider that repeats it is tested.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import signal
import stat
import sys
import time
import urllib.parse

MAX_SECRET_BYTES = 64 * 1024
#: A shorter one occurs in ordinary text, and no reply could be told from one
#: that has it. The secret store refuses the same.
MIN_SECRET_LEN = 8
EXIT_BLOCKED = 3
EXIT_PARENT_GONE = 4
PR_SET_PDEATHSIG = 1


def _end_with(parent: int) -> bool:
    """Have the kernel kill this process when the one that started it ends.
    False when that one had already ended, or the kernel would not."""
    prctl = getattr(ctypes.CDLL(None), "prctl", None)
    if prctl is not None and prctl(
            PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
        return False
    return os.getppid() == parent


def _read_secret(root: str, secret_id: str) -> str:
    if not secret_id or "/" in secret_id or secret_id in (".", ".."):
        raise ValueError("the secret id is not a file name")
    fd = os.open(os.path.join(root, secret_id),
                 os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SECRET_BYTES:
            raise ValueError("the secret is not a bounded regular file")
        raw = os.read(fd, MAX_SECRET_BYTES + 1)
    finally:
        os.close(fd)
    key = raw.decode("utf-8").strip()
    if len(key) < MIN_SECRET_LEN:
        raise ValueError("the secret is too short to be told from text")
    return key


def _carries(said: str, key: str) -> bool:
    """Whether ``said`` has ``key`` in it: as itself, escaped as a JSON text
    or a URL escapes it, in hex, or in base64 in either alphabet, alone or
    after other bytes; and on however many lines."""
    raw, cores = key.encode("utf-8"), []
    for lead in range(3):
        text = base64.b64encode(b"\0" * lead + raw).decode("ascii")
        # only the characters its own bits decide
        cores.append(text[(lead * 8 + 5) // 6:(lead + len(raw)) * 8 // 6])
    told = []
    for token in re.findall(r'"(?:[^"\\]|\\.)*"', said):
        try:
            told.append(json.loads(token, strict=False))
        except ValueError:
            continue                     # no JSON string: asked as it stands
    for text in (said, "".join(told)):
        for one in (text, urllib.parse.unquote(text)):
            one = "".join(one.split())
            if "".join(key.split()) in one or raw.hex() in one.lower() or \
                    any(core in one.replace("-", "+").replace("_", "/")
                        for core in cores):
                return True
    return False


def _reply(status: str, body: bytes = b"", usage=None, claimed=None,
           error: str = "", key: str = "") -> None:
    if key and _carries(json.dumps([status, usage, claimed, error]) + " "
                        + body.decode("utf-8", "replace"), key):
        status, body, usage, claimed = "ERROR", b"", None, None
        error = ("the provider's reply has the credential in it; nothing of "
                 "it is passed on")
    sys.stdout.write(json.dumps({
        "status": status, "body_b64": base64.b64encode(body).decode("ascii"),
        "usage": usage, "claimed": claimed, "error": error}))
    sys.stdout.flush()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=("live", "fixture"))
    ap.add_argument("--parent", required=True, type=int)
    ap.add_argument("--secret-root")
    ap.add_argument("--secret-id")
    ap.add_argument("--fixture")
    args = ap.parse_args(argv)
    if not _end_with(args.parent):
        return EXIT_PARENT_GONE
    msg = json.loads(sys.stdin.read())
    if args.mode == "live":
        _reply("ERROR", error="EXTERNALLY_BLOCKED: no provider has been "
               "chosen (owner decision OD-1); this worker makes no live call")
        return EXIT_BLOCKED
    if not (args.secret_root and args.secret_id and args.fixture):
        _reply("ERROR", error="fixture mode needs a secret root, a secret "
               "id and a fixture")
        return 2
    try:
        key = _read_secret(args.secret_root, args.secret_id)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        _reply("ERROR", error=f"the credential is not readable: "
               f"{type(exc).__name__}")
        return 2
    with open(args.fixture, encoding="utf-8") as fh:
        replies = json.load(fh)["replies"]
    rep = replies[(int(msg["attempt"]) - 1) % len(replies)]
    if rep.get("sleep_s"):
        time.sleep(float(rep["sleep_s"]))
    body = rep.get("body", "")
    if not isinstance(body, str):
        body = json.dumps(body, sort_keys=True, separators=(",", ":"))
    if rep.get("echo_credential"):
        body = body.replace("@@KEY@@", key)
    _reply(rep.get("status", "OK"), body.encode("utf-8"), rep.get("usage"),
           rep.get("claimed"), key=key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
