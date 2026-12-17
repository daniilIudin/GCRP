<div align="center">

<img src="docs/assets/banner.svg" alt="GCRP — Gaia DR4 Globular Cluster Research Platform" width="100%">

<br>

[![Release](https://img.shields.io/github/v/release/daniilIudin/GCRP?style=flat-square&color=6DD9CD)](https://github.com/daniilIudin/GCRP/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/daniilIudin/GCRP/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/daniilIudin/GCRP/actions/workflows/ci.yml)
[![Downloads](https://img.shields.io/github/downloads/daniilIudin/GCRP/total?style=flat-square&color=6DD9CD)](https://github.com/daniilIudin/GCRP/releases)
[![License](https://img.shields.io/badge/license-MIT-6DD9CD?style=flat-square)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11-3776AB?style=flat-square)
![Platforms](https://img.shields.io/badge/macOS%20(Apple%20Silicon)%20%C2%B7%20Windows%20x64-132139?style=flat-square)

**English** · [Русский](README.ru.md)

**A local, reproducible research platform for globular clusters in Gaia DR4.**
Pick a cluster, fetch Gaia observations, estimate stellar membership, and get charts, sky maps and reports. Everything runs on your computer: no server, no GPU.

[Download](#download) · [Features](#features) · [Quick start](#quick-start) · [Documentation](#documentation)

</div>

---

## Download

| | File | Requirements |
|---|---|---|
| <img src="https://cdn.simpleicons.org/apple/EDF4FF" height="18"> **macOS** | [**GCRP-mac-arm64.zip**](https://github.com/daniilIudin/GCRP/releases/latest/download/GCRP-mac-arm64.zip) | macOS 14+, Apple Silicon |
| <img src="https://cdn.simpleicons.org/windows11/6DD9CD" height="18"> **Windows** | [**GCRP-windows-x64.exe**](https://github.com/daniilIudin/GCRP/releases/latest/download/GCRP-windows-x64.exe) | Windows 11 x64, no admin rights needed |

These links always serve the **latest stable release** ([checksums](https://github.com/daniilIudin/GCRP/releases/latest/download/SHA256SUMS) · [all versions](https://github.com/daniilIudin/GCRP/releases)).

Before the first launch:

1. Install [CPython 3.11](https://www.python.org/downloads/release/python-3119/). On first start GCRP downloads its scientific libraries from PyPI (internet needed once).
2. **macOS:** unzip, move `GCRP.app` to Applications, open it. The app is not notarized by Apple; if macOS blocks it, go to System Settings → Privacy & Security → *Open Anyway*.
3. **Windows:** run the `.exe`. It is not code-signed, so SmartScreen may warn: *More info → Run anyway*. The Windows build has been tested by the project team on Windows 11 x64; please [report problems](https://github.com/daniilIudin/GCRP/issues/new/choose).
4. Fetching new data needs a [Gaia@AIP](https://gaia.aip.de/) token. Browsing existing results works offline.

> Source version on this branch: **1.1.1**

## Features

- **Cluster catalogue:** 40,000+ objects (SIMBAD, Harris); search by name, alias or number.
- **Resilient Gaia DR4 downloads:** full cone queries, saved jobs, resume from a verified fragment, visible auto-retry state.
- **Membership probabilities:** error- and covariance-aware mixture model; compare XD, CatBoost, random forest, GMM and HDBSCAN; per-star score breakdown.
- **Charts and Lab:** colour–magnitude, proper motions, profiles; select stars with a box or lasso, save groups, export their data.
- **Sky map** with DSS2 imagery and motion vectors; **custom chart builder** (filters, trends, correlations, up to 4 overlaid runs).
- **Export:** CSV, FITS, Parquet, PDF, DOCX, standalone HTML report.
- **Reproducible:** every run stores its config, library versions, checksums and a code snapshot.
- **Phone access** over your local network (HTTPS + QR code, opt-in).

> **Scientific caveat.** Membership probabilities are not externally calibrated and the model has known limits in dense cluster cores. Verify results against the literature. See [methodology](docs/methodology.md) and [verification protocol](docs/verification_protocol.md) (Russian).

## Quick start

1. Install and open the app. In **Каталог** (Catalogue) find a cluster, e.g. `NGC 5272` (M 3), click **Начать исследование** (Start study), choose models and click **Запустить исследование** (Run).
2. Watch progress on the study card; interrupted downloads resume automatically.
3. When the study appears under **Исследования → Готовые** (Studies → Ready), open its charts, Lab, sky map and export.

From source:

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt      # Windows: .venv\Scripts\python.exe
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -m streamlit run src/gcrp/ui.py              # open http://127.0.0.1:8501
gcrp catalogue --search "NGC 5139"                            # CLI examples
gcrp new-run "NGC 5272" --plan-only
```

> The app interface and most documentation are in **Russian**.

## Documentation

[User guide](docs/user_guide.md) (RU) · [Install & update](desktop/INSTALL.md) (RU) · [Methodology](docs/methodology.md) (RU) · [Architecture](docs/architecture.md) (RU) · [Technical reference](docs/reference.ru.md) (RU) · [Changelog](CHANGELOG.md) (RU) · [Building installers](desktop/BUILD.md) (RU) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Bugs and ideas: [Issues](https://github.com/daniilIudin/GCRP/issues/new/choose). Never post your Gaia@AIP token.

## License

[MIT](LICENSE). Bundled fonts and vendored libraries keep their own licenses, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Acknowledgements

Built on Gaia DR4 ([ESA/Gaia/DPAC](https://gea.esac.esa.int/archive/documentation/GDR4/)), [Gaia@AIP](https://gaia.aip.de/cms/services/scripted-access/), [SIMBAD](https://simbad.cds.unistra.fr/), the [Harris catalogue](https://physics.mcmaster.ca/Fac_Harris/mwgc.dat), [Vasiliev & Baumgardt v2](https://doi.org/10.5281/zenodo.4891252) and [HUGS](https://doi.org/10.17909/T9810F). Keep the ESA/Gaia/DPAC/AIP acknowledgement in publications. Third-party components: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
