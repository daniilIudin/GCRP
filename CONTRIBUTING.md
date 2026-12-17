# Contributing to GCRP

Issues and pull requests are welcome in English or Russian.

## Repository layout

| Path | What lives there |
|---|---|
| `src/gcrp/` | The Python package: archive access, ingest, membership models, Streamlit UI (`ui.py`, `*_ui.py`) |
| `tests/` | pytest suite. `test_live_archive.py` is the only one that touches the real network |
| `desktop/` | Go launcher and installer build (`build.py`) for macOS `.app` and Windows `.exe`. Dependencies are vendored |
| `scripts/` | Maintenance and validation scripts (`check_*.py`, `train_membership_models.py`, `package_project.py`, `check_version.py`) |
| `docs/` | Architecture, methodology, verification protocol, user guide, per-release checks |
| `.github/` | CI, release workflow, issue and PR templates |

Not in the repository (see `.gitignore`): `data/` (catalogue, downloads, research results), `.env`, built installers and the catalogue seed ZIP. Those are produced locally or attached to GitHub Releases.

## Development setup

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt   # Windows: .venv\Scripts\python.exe
.venv/bin/python -m pip install --no-deps -e .
cp .env.example .env                                       # add GAIA_TOKEN only if you need live Gaia access
.venv/bin/python -m pytest -q -m "not integration"
.venv/bin/python -m streamlit run src/gcrp/ui.py
```

Go launcher: `cd desktop && go vet ./... && go test ./...` (macOS or Windows; the platform files are `*_darwin.go` / `*_windows.go`).

Live Gaia checks run only on request: `GCRP_INTEGRATION=1 GAIA_TOKEN=... pytest -m integration`.

## Pull requests

1. Branch from `main`; keep a PR to one topic. `main` is protected and requires green CI.
2. Add or update tests. A skipped test is not a passing check, so say in the PR which checks you ran.
3. If behaviour users see changes, add a line under `## [Unreleased]` in `CHANGELOG.md`.
4. Scientific changes (membership model, thresholds, normalisation) need an update to `docs/methodology.md` or `docs/verification_protocol.md` and evidence for the claim. Probabilities are not externally calibrated, so do not describe them as if they were.
5. Never commit tokens, `.env`, real research data, or absolute local paths. `desktop/build.py` rejects payloads containing local paths, but catch it earlier.

## Dependencies

`requirements.lock.txt` is the source of truth for installers. When you change `pyproject.toml` dependencies, regenerate the lock on macOS/ARM64, run the full suite, and mention the change in the PR. The installer's environment ID is derived from the lock file's SHA-256, so changing it forces users to rebuild their environments.

## Releases

See [docs/RELEASING.md](docs/RELEASING.md).

## License

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE) of this project.
