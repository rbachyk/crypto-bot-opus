# Security hygiene — secrets, rotation, and safe packaging

This project must never commit or **package** secrets (CLAUDE.md §2; AGENTS Task 1; CODE_REVIEW
C0-1). This page is the operator checklist.

## If secrets were ever shared in an archive — rotate now

A prior review archive of this repository included local `.env`, `.env.opus`, and `.env.bak` files
with real-looking demo API credentials, a dashboard bcrypt hash, and database passwords. **Treat
every value that appeared in those files as compromised** and rotate it:

1. Revoke / regenerate the **Bybit demo** API key + secret. (Demo only — no mainnet key exists, and
   keys must never have withdrawal permission.)
2. Change the **PostgreSQL** password used in `DATABASE_URL` / `POSTGRES_PASSWORD`.
3. Regenerate the **dashboard auth** password and its bcrypt hash (`DASHBOARD_AUTH_PASSWORD_HASH`).
4. Confirm the new values live **only** in untracked local `.env*` files or the deployment secret
   store — never in git, never in an archive.

## What is git-ignored (never committed)

`.gitignore` already excludes `.env`, `.env.*` (except the `*.example` placeholders), `.venv/`,
caches (`.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `__pycache__`), `/data/`, `logs/`,
`backups/`, and `*.db`/`*.sqlite`. Only `.env.example` and `.env.opus.example` (empty placeholders)
are tracked.

## Before packaging a review / release archive

Run the preflight scanner:

```bash
make secret-scan                 # warns on local .env*; fails on real secrets in tracked files
STRICT=1 uv run python scripts/preflight_secret_scan.py   # also FAILS if any local .env* is present
```

- The default run is a CI-friendly gate: it fails only if a **git-tracked** file contains a value
  that looks like a real credential (long high-entropy token or a bcrypt hash), ignoring obvious
  placeholders (`...`, `USER`, `PASSWORD`, `your-...`, `changeme`, `demo`/`test` stubs).
- Use `--strict` (or `STRICT=1`) in the export step so a stray local `.env*` fails the build.

When exporting, build the archive from `git archive` (tracked files only) or exclude
`.env*`, `.venv`, `.git`, caches, `data/`, `logs/`, and `backups/` explicitly. A clean archive
contains only `.env.example` and `.env.opus.example`.
