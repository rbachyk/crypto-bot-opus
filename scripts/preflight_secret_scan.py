#!/usr/bin/env python3
"""Preflight secret scanner (CLAUDE.md §2, CODE_REVIEW C0-1 / AGENTS Task 1).

Run before packaging any review/release archive. Exits non-zero if:

1. a real secret file (``.env``, ``.env.opus``, ``.env.bak``, ...) other than a ``*.example``
   placeholder is present in the tree - only under ``--strict`` (use it in the export step); by
   default a local ``.env*`` is a warning, since dev machines legitimately keep one;
2. any git-tracked, packageable file contains a value that *looks like a real credential* for a
   sensitive key (Bybit key/secret, Postgres password, dashboard bcrypt hash, or DB-URL password).

It never prints secret values - only the file, line number, and which rule matched. The heuristic
is high-precision on purpose: a value is only flagged when it looks like an actual token (a long
high-entropy string or a bcrypt hash) and is not an obvious placeholder (``...``, ``USER``,
``PASSWORD``, ``your-...``, ``changeme``, ``demo``/``test`` stubs, ``<...>``, ``${...}``).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# key=value patterns whose VALUE must be checked for a real credential.
KEY_PATTERNS = [
    re.compile(r"BYBIT_[A-Z_]*KEY\s*=\s*(?P<v>\S+)"),
    re.compile(r"BYBIT_[A-Z_]*SECRET\s*=\s*(?P<v>\S+)"),
    re.compile(r"POSTGRES_PASSWORD\s*=\s*(?P<v>\S+)"),
    re.compile(r"DASHBOARD_AUTH_PASSWORD_HASH\s*=\s*(?P<v>\S+)"),
]
# DB URL with embedded credentials: capture the password segment between ':' and '@'.
DB_URL_PATTERN = re.compile(r"DATABASE_URL\s*=\s*\S+://[^:\s]+:(?P<v>[^@\s]+)@")

PLACEHOLDER_TOKENS = (
    "your", "changeme", "change-me", "example", "placeholder", "demo", "test", "stub",
    "user", "pass", "password", "secret", "redacted", "dummy", "xxxx", "...",
)
BCRYPT = re.compile(r"\$2[aby]\$\d{2}\$")
HIGH_ENTROPY = re.compile(r"[A-Za-z0-9+/=_-]{16,}")


def _strip(value: str) -> str:
    return value.strip().strip("\"'`,").replace("\\n", "")


def looks_like_real_secret(raw: str) -> bool:
    value = _strip(raw)
    if not value:
        return False
    low = value.lower()
    if any(tok in low for tok in PLACEHOLDER_TOKENS):
        return False
    if value.startswith("${") or value.startswith("<") or value.startswith("$("):
        return False
    if BCRYPT.search(value):
        return True
    # A long, high-entropy run with no placeholder words -> treat as a real token.
    return bool(HIGH_ENTROPY.fullmatch(value))


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    files = []
    for rel in out:
        if rel.endswith(".example"):
            continue
        p = ROOT / rel
        if p.is_file():
            files.append(p)
    return files


def scan_file(path: Path) -> list[str]:
    findings: list[str] = []
    try:
        lines = path.read_text(errors="ignore").splitlines()
    except OSError:
        return findings
    for n, line in enumerate(lines, 1):
        rel = path.relative_to(ROOT)
        for pat in KEY_PATTERNS:
            m = pat.search(line)
            if m and looks_like_real_secret(m.group("v")):
                key = pat.pattern.split("=")[0].strip()
                findings.append(f"{rel}:{n}: {key}")
        m = DB_URL_PATTERN.search(line)
        if m and looks_like_real_secret(m.group("v")):
            findings.append(f"{path.relative_to(ROOT)}:{n}: DATABASE_URL password")
    return findings


def loose_env_files() -> list[Path]:
    out = []
    for p in ROOT.glob(".env*"):
        if p.is_file() and not p.name.endswith(".example"):
            out.append(p)
    return out


def main(argv: list[str]) -> int:
    strict = "--strict" in argv
    fail = False

    for p in loose_env_files():
        msg = f"local secret file present (must NOT be packaged): {p.name}"
        if strict:
            print(f"FAIL: {msg}")
            fail = True
        else:
            print(f"WARN: {msg}")

    for path in tracked_files():
        for finding in scan_file(path):
            print(f"FAIL: possible real secret in tracked file: {finding}")
            fail = True

    if fail:
        print(
            "\nSecret scan FAILED. Rotate any leaked demo API key / DB password / dashboard hash,\n"
            "remove the offending files from the archive, and re-run. See docs/security_hygiene.md."
        )
        return 1
    print("Secret scan passed: no real secrets in packageable files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
