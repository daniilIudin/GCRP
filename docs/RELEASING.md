# Releasing GCRP

Branching: trunk-based. `main` is always releasable; work happens in short-lived branches and PRs. Tags `vX.Y.Z` mark releases.

## 1. Prepare (PR into `main`)

1. Bump the version in **all six** places: `pyproject.toml`, `src/gcrp/__init__.py`, the top `## [X.Y.Z]` entry of `CHANGELOG.md` (rename `Unreleased`), the version line in **both** `README.md` and `README.ru.md`, and `version:` in `CITATION.cff`.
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

Review the draft, make sure **both** versioned installers are attached, and publish it (not as a pre-release).

The `Release assets` workflow then adds `GCRP-mac-arm64.zip`, `GCRP-windows-x64.exe` and `SHA256SUMS` to the same release. These fixed names are what the README download buttons use through `https://github.com/daniilIudin/GCRP/releases/latest/download/<name>`, so the links always serve the newest stable version. Pre-releases are skipped and are never "latest".

If the workflow fails (for example, an installer was missing), attach the files and re-run it from the Actions tab.

## 5. After publishing

- Open the two README download links in a private window and check that they download.
- Compare the SHA-256 of a downloaded file against `SHA256SUMS`.
