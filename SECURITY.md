# Security Policy

## Supported versions

Only the latest stable release (see [CHANGELOG.md](CHANGELOG.md)) receives fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private reporting:
**Security → Report a vulnerability** on this repository.

Particularly relevant areas:

- the local-network (LAN) HTTPS gateway and login code in `desktop/lan*.go`;
- the session and shutdown endpoints of the desktop controller (`desktop/lifecycle.go`);
- handling of the Gaia@AIP token (`GAIA_TOKEN`, system keyring) and anything that could write it to logs, reports or exports;
- the data-package and research-sharing import code (`src/gcrp/sharing.py`, `transfer.py`).

## If you pasted a token by accident

Revoke it in your Gaia@AIP profile first, then remove it from the issue or PR. Editing a comment does not erase it from history or notification emails.
