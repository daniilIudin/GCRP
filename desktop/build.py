"""Build the installable desktop release from the public catalogue seed."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import random
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
import zipfile


DESKTOP = Path(__file__).resolve().parent
PROJECT = DESKTOP.parent
SEED_ROOT = "/gcrp-portable-seed/data"
SOCKS_WHEEL = "PySocks-1.7.1-py3-none-any.whl"
SOCKS_SHA256 = "2725bd0a9925919b9b51739eea5f9e2bae91e83288108a9ad338b2e3a4435ee5"


def sanitize_seeds(database, old_root):
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA secure_delete=ON")
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            quoted_table = '"' + table.replace('"', '""') + '"'
            columns = db.execute(f"PRAGMA table_info({quoted_table})").fetchall()
            for column in [name for _, name, kind, *_ in columns if kind.upper() == "TEXT"]:
                quoted_col = '"' + column.replace('"', '""') + '"'
                db.execute(
                    f"UPDATE {quoted_table} SET {quoted_col}=replace({quoted_col},?,?) "
                    f"WHERE instr({quoted_col},?)>0", (old_root, SEED_ROOT, old_root)
                )
        original_paths = db.execute("SELECT path,sha256 FROM datasets").fetchall()
        db.execute("UPDATE clusters SET gaia_status='not_assessed' WHERE gaia_status!='not_assessed'")
        objects = db.execute("SELECT COUNT(*) FROM clusters WHERE status <> 'merged'").fetchone()[0]
        assert objects > 40000, "Seed failed the catalogue coverage check"
        assert db.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.commit()
        db.execute("VACUUM")
        db.execute("PRAGMA journal_mode=DELETE")
    return original_paths, objects


def write_payload(seed_archive, directory):
    prefix = "GCRP/data/"
    data = directory / "data"
    data.mkdir()
    with zipfile.ZipFile(seed_archive) as seed:
        old_root = json.loads(seed.read(prefix + "location.json"))["data_root"]
        for entry in seed.infolist():
            if not entry.filename.startswith(prefix) or entry.is_dir():
                continue
            name = entry.filename.removeprefix(prefix)
            relative = Path(name)
            assert not relative.is_absolute() and ".." not in relative.parts
            if not (
                name == "gcrp.sqlite" or name.startswith("raw/catalogues/")
                or (name.startswith("audit/") and (name.endswith(".xml") or name == "audit/latest.json"))
            ):
                continue
            target = data / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with seed.open(entry) as original, target.open("wb") as output:
                shutil.copyfileobj(original, output)
    original_paths, objects = sanitize_seeds(data / "gcrp.sqlite", old_root)
    immutable = set()
    for path, checksum in original_paths:
        relative = path.removeprefix(SEED_ROOT + "/")
        assert relative.startswith("raw/catalogues/"), relative
        original = data / relative
        assert hashlib.file_digest(original.open("rb"), "sha256").hexdigest() == checksum, original.name
        immutable.add(original)
    for file in data.rglob("*.json"):
        if file not in immutable:
            content = file.read_text(encoding="utf-8")
            file.write_text(content.replace(old_root, SEED_ROOT), encoding="utf-8")
    audit = data / "audit" / "latest.json"
    metadata = json.loads(audit.read_text(encoding="utf-8"))
    metadata.pop("credential_source", None)
    metadata["authentication"] = "not checked in this installation"
    metadata["status"] = "bundled_metadata_snapshot"
    metadata["checks"] = [check for check in metadata.get("checks", []) if check.get("name") != "real_dr4_query"]
    for table in metadata.get("tables", []):
        table["access_tested"] = False
    audit.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    (data / "location.json").write_text(json.dumps({"data_root": SEED_ROOT, "path_schema_version": 1}), encoding="utf-8")
    payload = directory / "payload.zip"
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for file in sorted((PROJECT / "src" / "gcrp").glob("*.py")):
            add_clean(package, file, "app/src/gcrp/" + file.name, old_root)
        package.write(PROJECT/"src"/"gcrp"/"membership_trees.npz", "app/src/gcrp/membership_trees.npz")
        for file in sorted((PROJECT / "src" / "gcrp" / "fonts").glob("*")):
            if file.is_file() and file.suffix in {".ttf", ".txt"}:
                add_clean(package, file, "app/src/gcrp/fonts/" + file.name, old_root)
        for name in ("requirements.lock.txt", ".streamlit/config.toml"):
            add_clean(package, PROJECT / name, "app/" + name, old_root)
        wheel = DESKTOP / "vendor" / SOCKS_WHEEL
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != SOCKS_SHA256:
            raise ValueError("Unexpected hash for the vendored PySocks wheel")
        add_clean(package, wheel, "app/vendor/" + wheel.name, old_root)
        add_clean(package, DESKTOP / "vendor/github.com/skip2/go-qrcode/LICENSE",
                  "app/vendor/go-qrcode-LICENSE.txt", old_root)
        add_clean(package, DESKTOP / "INSTALL.md", "app/INSTALL.md", old_root)
        for file in sorted(data.rglob("*")):
            if file.is_file():
                add_clean(package, file, "seed/" + file.relative_to(data).as_posix(), old_root)
    print(f"Verified public seed: {objects:,} non-merged objects, {len(immutable)} exact source files", flush=True)
    return payload


def add_clean(archive, file, name, old_root):
    content = file.read_bytes()
    for pattern in (old_root.encode(), str(Path.home()).encode(), b".state/publisher-key"):
        if pattern in content:
            raise ValueError(f"Local path or credential reference in payload entry {name}")
    archive.write(file, name)


def compile_launcher(source, binary, *, system, architecture, version):
    subprocess.run(
        ["go", "build", "-trimpath", "-buildvcs=false", "-ldflags", f"-s -w -X main.version={version}", "-o", binary, "."],
        cwd=source, check=True,
        env={**os.environ, "CGO_ENABLED": "0", "GOOS": system, "GOARCH": architecture},
    )


def paint_icon(path):
    from PIL import Image, ImageDraw

    size = 512
    randomizer = random.Random(342)
    image = Image.new("RGBA", (size, size))
    painter = ImageDraw.Draw(image)
    painter.rounded_rectangle((16, 16, 496, 496), radius=92, fill="#111d35", outline="#355477", width=5)
    for radius in (90, 138, 186):
        painter.ellipse((256-radius, 256-radius, 256+radius, 256+radius), outline="#254663", width=2)
    for _ in range(190):
        radius = 195 * randomizer.random() ** 2
        angle = randomizer.random() * math.tau
        x, y = 256 + radius * math.cos(angle), 256 + radius * math.sin(angle)
        star = randomizer.choice((1, 1, 2, 2, 3, 4))
        color = randomizer.choice(("#67d9d2", "#b8d6f6", "#e8edff", "#9bacdd"))
        painter.ellipse((x-star, y-star, x+star, y+star), fill=color)
    for x, y, radius in ((153, 132, 16), (325, 288, 23), (275, 178, 14), (207, 309, 13)):
        painter.polygon(((x-radius,y), (x-3,y-3), (x,y-radius), (x+3,y-3),
                         (x+radius,y), (x+3,y+3), (x,y+radius), (x-3,y+3)), fill="#f1fafa")
    image.save(path)
    return image


def bundle_mac(source, work, output, version):
    app = work / "GCRP.app"
    contents = app / "Contents"
    executable = contents / "MacOS" / "GCRP"
    executable.parent.mkdir(parents=True)
    controller = contents / "Helpers" / "GCRPController"
    controller.parent.mkdir()
    resources = contents / "Resources"
    resources.mkdir()
    shutil.copyfile(DESKTOP / "INSTALL.md", resources / "INSTALL.md")
    icon = paint_icon(resources / "GCRP.png")
    icon.save(resources / "GCRP.icns", format="ICNS")
    with (contents / "Info.plist").open("wb") as info:
        plistlib.dump({
            "CFBundleIdentifier": "org.gcrp.desktop", "CFBundleName": "GCRP", "CFBundleDisplayName": "GCRP",
            "CFBundleExecutable": "GCRP", "CFBundleShortVersionString": version, "CFBundleVersion": version,
            "CFBundlePackageType": "APPL", "LSMinimumSystemVersion": "14.0",
            "CFBundleIconFile": "GCRP.icns",
            "LSArchitecturePriority": ["arm64"], "LSUIElement": True,
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription": "GCRP открывает научную панель на ваших устройствах в локальной сети по коду доступа.",
        }, info)
    compile_launcher(source, controller, system="darwin", architecture="arm64", version=version)
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none",
                    "--identifier", "org.gcrp.controller", controller], check=True)
    subprocess.run(["xcrun", "clang", "-arch", "arm64", "-mmacosx-version-min=14.0", "-fobjc-arc", "-framework", "Cocoa",
                    DESKTOP / "launcher_darwin.m", "-o", executable], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    archive = output / f"GCRP-{version}-mac-arm64.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", app, archive], check=True)
    return archive


def build(seed, output):
    version = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gcrp-desktop-") as temporary:
        work = Path(temporary)
        source = work / "source"
        source.mkdir()
        for file in (DESKTOP / "go.mod", DESKTOP / "go.sum", DESKTOP / "startup.html", DESKTOP / "proxy_preflight.py", *DESKTOP.glob("*.go")):
            shutil.copy2(file, source)
        shutil.copytree(DESKTOP / "vendor", source / "vendor", ignore=shutil.ignore_patterns("*.whl"))
        shutil.move(write_payload(seed, work), source / "payload.zip")
        windows = work / f"GCRP-{version}-windows-x64.exe"
        compile_launcher(source, windows, system="windows", architecture="amd64", version=version)
        mac = bundle_mac(source, work, work, version)
        for artifact in (mac, windows):
            assert artifact.stat().st_size < 100_000_000, "Installer is larger than the expected 100 MB"
        for artifact in (mac, windows):
            with artifact.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            staged = output / (artifact.name + ".part")
            shutil.copy2(artifact, staged)
            published = staged.replace(output / artifact.name)
            print(f"{published} {published.stat().st_size} bytes SHA-256 {digest}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    namespace = parser.parse_args()
    build(namespace.seed.resolve(), namespace.output.resolve())
