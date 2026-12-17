## What and why

<!-- One or two sentences. Link the issue: Fixes #123 -->

## Checks I ran

- [ ] `python -m pytest -q -m "not integration"` (platform: )
- [ ] `go vet ./... && go test ./...` in `desktop/` (if Go or installer code changed)
- [ ] Manually exercised the UI or CLI path I touched

## Checklist

- [ ] `CHANGELOG.md` updated under `## [Unreleased]` (user-visible changes)
- [ ] Docs updated (`docs/`, `desktop/INSTALL.md`) if behaviour or methodology changed
- [ ] No tokens, `.env`, research data, or absolute local paths in the diff
- [ ] Scientific claims are backed by evidence (or this PR has no scientific change)
