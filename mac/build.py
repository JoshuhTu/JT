#!/usr/bin/env python3
"""Put Stage Session.app together, on a Mac or on Linux.

    python3 mac/build.py arm64          for Macs with an Apple chip
    python3 mac/build.py x64            for Macs with an Intel processor

It takes Electron (the window) and Python (the builder runs on it) as their makers publish them, adds the files
of this project, signs the app and zips it into mac/out. The same files always make the same zip, so a zip made
here can be checked against one made somewhere else. Downloads are kept in mac/out/downloads.
"""
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT, OUT = HERE.parent, HERE / "out"
NAME, ID = "Stage Session", "app.stagesession.mac"
ELECTRON, PYTHON, SIGNER = "45.8.2", ("3.12.16", "20261215"), "0.29.0"
FILES = {     # what to get, and what it has to be
    "electron-arm64.zip": (f"https://github.com/electron/electron/releases/download/v{ELECTRON}/electron-v{ELECTRON}-darwin-arm64.zip",
                           "4b70082b29acbb746d1a0d4f20290ca7f988f2c07a29a2082b2b3b88bac79b1e"),
    "electron-x64.zip": (f"https://github.com/electron/electron/releases/download/v{ELECTRON}/electron-v{ELECTRON}-darwin-x64.zip",
                         "5f24b6b10fdc4c40ca1ff4927cc4f7f29a3743f63230a4970d10c282f5b8ab2f"),
    "python-arm64.tar.gz": ("https://github.com/astral-sh/python-build-standalone/releases/download/{1}/cpython-{0}+{1}-aarch64-apple-darwin-install_only_stripped.tar.gz".format(*PYTHON),
                            "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255"),
    "python-x64.tar.gz": ("https://github.com/astral-sh/python-build-standalone/releases/download/{1}/cpython-{0}+{1}-x86_64-apple-darwin-install_only_stripped.tar.gz".format(*PYTHON),
                          "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995"),
    "signer-Darwin-arm64.tar.gz": (f"https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F{SIGNER}/apple-codesign-{SIGNER}-aarch64-apple-darwin.tar.gz",
                                   "d1a532150adaf90048260d76359261aa716abafc45c53c5dc18845029184334a"),
    "signer-Darwin-x86_64.tar.gz": (f"https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F{SIGNER}/apple-codesign-{SIGNER}-x86_64-apple-darwin.tar.gz",
                                    "14ef11bedd51a8d95eafd767939ae96d5900e5a61511bef75bb21db6e7c74140"),
    "signer-Linux-x86_64.tar.gz": (f"https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F{SIGNER}/apple-codesign-{SIGNER}-x86_64-unknown-linux-musl.tar.gz",
                                   "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002"),
}
PROGRAM = ["session_app.py", "session_builder.py", "session_sync.py", "session_scenes.py", "session_import.py", "session_template.py",
           "session_timecode.py", "session_cues.py", "session_loops.py", "session_practice.py",
           "session_planning.py", "session_mixes.py", "session_rings.py", "session_busses.py", "session_folders.py"]
SHELL = ["main.js", "preload.js", "welcome.html", "panel.html", "menubarTemplate.png", "menubarTemplate@2x.png"]
WHY = {      # what macOS shows when it asks you
    "NSFileProviderDomainUsageDescription": "Your songs and sets are in this folder.",
    "NSDocumentsFolderUsageDescription": "Your songs and sets are in this folder.",
    "NSDesktopFolderUsageDescription": "Your songs and sets are in this folder.",
    "NSDownloadsFolderUsageDescription": "Your songs and sets are in this folder.",
    "NSNetworkVolumesUsageDescription": "Your songs and sets are on this drive.",
    "NSRemovableVolumesUsageDescription": "Your songs and sets are on this drive.",
}
SPARE = re.compile(r"""python/(include|share|lib/(tcl|tk|itcl|thread|pkgconfig|libtcl|libtk|libpython)[^/]*|bin/(?!python3?$|python3\.12$)[^/]*)(/|$)
    |python/lib/python3\.12/(site-packages|idlelib|lib2to3|tkinter|turtledemo|ensurepip|pydoc_data|venv|config-3\.12-darwin|turtle\.py|sqlite3|lib-dynload/(_tkinter|_sqlite3|_test|_ctypes_test|_xxtest)[^/]*)(/|$)
    |(^|/)__pycache__(/|$)""", re.X)      # the parts of Python that nothing here uses


def get(name):
    url, sha = FILES[name]
    path = OUT / "downloads" / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        print("Getting", name, flush=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        for again in (3, 2, 1, 0):
            try:
                with urllib.request.urlopen(url, timeout=120) as r:
                    data = r.read()
                break
            except OSError:
                if not again:
                    raise
                time.sleep(5)
        if hashlib.sha256(data).hexdigest() != sha:
            raise SystemExit(f"{url} isn't the file it should be, so I stopped.")
        path.write_bytes(data)
    return path


def unzip(path, to):
    """Like unzip, with the links and the permissions a Mac app needs."""
    with zipfile.ZipFile(path) as z:
        for x in z.infolist():
            mode, out = x.external_attr >> 16, to / x.filename
            if x.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                out.symlink_to(z.read(x).decode())
            else:
                out.write_bytes(z.read(x))
                out.chmod(0o755 if mode & 0o100 else 0o644)


def zip_up(app, path):
    """The same app always makes the same zip."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted([app, *app.rglob("*")]):
            name, link = f.relative_to(app.parent).as_posix(), f.is_symlink()
            x = zipfile.ZipInfo(name + "/" * (f.is_dir() and not link), (2026, 1, 1, 0, 0, 0))
            x.create_system, x.compress_type = 3, zipfile.ZIP_DEFLATED
            mode = stat.S_IFLNK | 0o755 if link else stat.S_IFDIR | 0o755 if f.is_dir() else stat.S_IFREG | (0o755 if os.access(f, os.X_OK) else 0o644)
            x.external_attr = mode << 16
            z.writestr(x, os.readlink(f) if link else b"" if f.is_dir() else f.read_bytes())


def rename(app, old, new, ident, more=()):
    """Give an app inside the app its new name."""
    out = app.with_name(app.name.replace(old, new))
    app.rename(out)
    plist = out / "Contents/Info.plist"
    about = plistlib.loads(plist.read_bytes())
    was = about.get("CFBundleExecutable", app.stem)
    (out / "Contents/MacOS" / was).rename(out / "Contents/MacOS" / was.replace(old, new))
    about.update(CFBundleExecutable=was.replace(old, new), CFBundleName=out.stem, CFBundleDisplayName=out.stem, CFBundleIdentifier=ident, **dict(more))
    plist.write_bytes(plistlib.dumps(about))
    return out


def build(chip):
    about = json.loads((HERE / "package.json").read_text())
    version, work = about["version"], OUT / chip
    shutil.rmtree(work, ignore_errors=True)
    unzip(get(f"electron-{chip}.zip"), work)
    app = work / "Electron.app"
    for f in (app / "Contents/Frameworks").glob("Electron Helper*.app"):
        kind = re.sub(r"\W", "", f.stem[len("Electron Helper"):]).lower()
        rename(f, "Electron", NAME, f"{ID}.helper" + f".{kind}" * bool(kind), {"CFBundleVersion": version, "CFBundleShortVersionString": version}.items())
    plist = app / "Contents/Info.plist"
    info = {k: v for k, v in plistlib.loads(plist.read_bytes()).items()
            if not re.fullmatch(r"NS\w+UsageDescription|DT\w+|ElectronAsarIntegrity|NSAppTransportSecurity", k)}
    info.update(WHY, CFBundleIconFile="icon.icns", LSApplicationCategoryType="public.app-category.music", CFBundleShortVersionString=version, CFBundleVersion=version,
                NSAppTransportSecurity={"NSAllowsLocalNetworking": True},
                NSHumanReadableCopyright="Not made by Ableton. Ableton and Live are trademarks of Ableton AG.")
    plist.write_bytes(plistlib.dumps(info))
    app = rename(app, "Electron", NAME, ID)
    res = app / "Contents/Resources"
    (res / "default_app.asar").unlink()
    (res / "electron.icns").unlink()
    shutil.copyfile(ROOT / "app/icon.icns", res / "icon.icns")
    for f in [*res.glob("*.lproj"), *app.glob("Contents/Frameworks/Electron Framework.framework/Versions/A/Resources/*.lproj")]:
        if f.name != "en.lproj":                     # the app only speaks English
            shutil.rmtree(f)

    # Python, without the parts nothing here uses
    with tarfile.open(get(f"python-{chip}.tar.gz")) as t:
        for x in t:
            if not SPARE.search(x.name):
                t.extract(x, res, filter="tar") if sys.version_info >= (3, 12) else t.extract(x, res)

    # this project
    for name in PROGRAM:
        copy(ROOT / name, res / "program" / name)
    for f in sorted((ROOT / "app").rglob("*")):
        if f.is_file():
            copy(f, res / "program" / f.relative_to(ROOT))
    for name in SHELL:
        copy(HERE / name, res / "app" / name)
    parts = hashlib.sha256()
    for f in sorted([*(res / "program").rglob("*"), *(res / "app").rglob("*")]):
        if f.is_file():
            parts.update(f.relative_to(res).as_posix().encode() + b"\0" + f.read_bytes())
    (res / "app/package.json").write_text(json.dumps({**about, "build": parts.hexdigest()[:12]}, indent=2) + "\n")
    for name in ("LICENSE", "LICENSES.chromium.html"):
        copy(work / name, res / "licenses" / ("Electron " + name))

    # Signed without a name for now. macOS runs nothing on an Apple chip that isn't signed at all.
    signer = OUT / "downloads" / "signer"
    if not signer.is_file():
        with tarfile.open(get(f"signer-{platform.system()}-{platform.machine()}.tar.gz")) as t:
            x = next(m for m in t if m.name.endswith("/rcodesign"))
            signer.write_bytes(t.extractfile(x).read())
        signer.chmod(0o755)
    done = subprocess.run([str(signer), "sign", str(app)], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(done.stderr[-3000:])
    out = OUT / f"{NAME} {version} {'Apple chip' if chip == 'arm64' else 'Intel'}.zip"
    zip_up(app, out)
    print(f"{hashlib.sha256(out.read_bytes()).hexdigest()}  {out.name}  {out.stat().st_size / 1e6:.0f} MB")
    return app


def copy(f, to):
    to.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(f, to)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("arm64", "x64"):
        raise SystemExit(__doc__)
    build(sys.argv[1])
