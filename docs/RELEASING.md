# Releasing GCRP

Branching: trunk-based. `main` is always releasable; work happens in short-lived branches and PRs. Tags `vX.Y.Z` mark releases.

## 1. Prepare (PR into `main`)

1. Bump the version in **all four** places: `pyproject.toml`, `src/gcrp/__init__.py`, the top `## [X.Y.Z]` entry of `CHANGELOG.md` (rename `Unreleased`), and the "Текущая версия" line in `README.md`.
2. Add `docs/release-X.Y.Z.md` with the checks you actually ran (see `release-1.1.0.md` for the format).
3. `python scripts/check_version.py` must pass. CI runs it too.

## 2. Tag

```sh
git checkout main && git pull
git tag -a vX.Y.Z -m "GCRP X.Y.Z"
git push origin vX.Y.Z
```

The `Release` workflow verifies the tag against the files above, runs the tests, and creates a **draft** GitHub release with notes taken from `CHANGELOG.md`.

## 3. Build and attach installers (manual)

Installers cannot be built from a clean checkout: they need the catalogue seed (generated from local `data/`) and Apple signing.

```sh
.venv/bin/python scripts/package_project.py --output dist
.venv/bin/python desktop/build.py --seed dist/GCRP_source_and_catalogue_*.zip --output dist
```

Verify each build by downloading it in full and checking its SHA-256 (required by `desktop/BUILD.md`), then attach `GCRP-X.Y.Z-mac-arm64.zip`, `GCRP-X.Y.Z-windows-x64.exe` and a `SHA256SUMS` file. Run the Windows installer on real Windows (first launch, Start menu, reopen) before publishing; this is still an open check. See `desktop/BUILD.md`.

## 4. Publish

Review the draft, then publish it.
