"""Build `Deadlock Timers Setup.exe` (run with Windows Python: py.exe tools/build_dist.py).

1. Stages a self-contained bundle: runtime\\ (this machine's CPython 3.12 stripped to stdlib
   + Tk + Pillow + numpy + pywin32, made relocatable/isolated with a ._pth file) and the app.
2. Zips it, then wraps zip + a tiny bootstrap into a single setup EXE with Windows' own
   IExpress (no downloaded tools). The EXE unpacks to %TEMP%, runs the per-user installer
   (deadlock_timers.setup_app) with the bundled Python, and cleans up.
Output: dist\\Deadlock Timers Setup.exe and dist\\DeadlockTimers-<version>.zip

Release mode (CI, .github/workflows/release.yml):  py tools/build_dist.py --release dist/release --version <sha>
  also writes, under stable asset names (GitHub turns spaces into dots, so none are used):
    DeadlockTimersSetup.exe      the installer (skipped when IExpress is missing -> zip-only release)
    DeadlockTimers-<v7>.zip      the full bundle (runtime + app)
    DeadlockTimers-update.zip    the UPDATE PAYLOAD: deadlock_timers/ only, no runtime (what launchers download)
    manifest.json                {schema, version, commit, created, min_launcher, payload, assets{name: sha256, size}}
  `--payload-only` builds just the payload + manifest (any OS; used by tests and for a quick local check).
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = Path(sys.base_prefix)
KEEP_SITE = ["PIL", "pillow-*.dist-info", "numpy", "numpy.libs", "numpy-*.dist-info", "win32", "win32com",
             "win32comext", "pythonwin", "pywin32_system32", "pythoncom.py", "pywin32.pth", "pywin32.version.txt",
             "pywin32-*.dist-info"]
DROP_LIB = {"site-packages", "test", "idlelib", "ensurepip", "lib2to3", "turtledemo", "pydoc_data", "__pycache__",
            "venv", "unittest"}
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test")
IEXPRESS = Path(r"C:\Windows\System32\iexpress.exe")
PAYLOAD_NAME = "DeadlockTimers-update.zip"
SETUP_NAME = "DeadlockTimersSetup.exe"
MANIFEST_NAME = "manifest.json"
MIN_LAUNCHER = 2           # launcher.LAUNCHER_API needed to apply this payload (bump on launcher protocol changes)


def version(override=None):
    if override:
        return override
    try:
        sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True).stdout.strip()
    except OSError:
        sha = ""
    if not sha:      # git may not exist on Windows: read .git directly
        sys.path.insert(0, str(ROOT))
        from deadlock_timers.launcher import git_head
        sha = git_head(ROOT)[:7]
    return sha


def stage(dst, ver=None):
    rt = dst / "runtime"
    rt.mkdir(parents=True)
    for f in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll",
              "LICENSE.txt"):
        if (PY / f).exists():
            shutil.copy2(PY / f, rt / f)
    shutil.copytree(PY / "DLLs", rt / "DLLs", ignore=IGNORE)
    shutil.copytree(PY / "tcl", rt / "tcl", ignore=shutil.ignore_patterns("*demos*", "*.chm"))
    lib = rt / "Lib"
    lib.mkdir()
    for p in (PY / "Lib").iterdir():
        if p.name in DROP_LIB:
            continue
        (shutil.copytree(p, lib / p.name, ignore=IGNORE) if p.is_dir() else shutil.copy2(p, lib / p.name))
    sp = lib / "site-packages"
    sp.mkdir()
    import glob
    for pat in KEEP_SITE:
        for src in glob.glob(str(PY / "Lib" / "site-packages" / pat)):
            src = Path(src)
            (shutil.copytree(src, sp / src.name, ignore=IGNORE) if src.is_dir() else shutil.copy2(src, sp / src.name))
    # unittest is needed by nothing at runtime, but numpy imports it lazily in tests only - fine.
    # Isolated, relocatable path config: no PYTHONPATH/user-site leakage from the friend's PC.
    (rt / "python312._pth").write_text("Lib\nDLLs\nLib\\site-packages\n..\nimport site\n")
    shutil.copytree(ROOT / "deadlock_timers", dst / "deadlock_timers", ignore=IGNORE)
    (dst / "VERSION").write_text(version(ver))


BOOT = r"""@echo off
setlocal
set "T=%TEMP%\DeadlockTimersSetup"
if exist "%T%" rmdir /s /q "%T%"
mkdir "%T%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%~dp0payload.zip' -DestinationPath '%T%' -Force"
"%T%\runtime\pythonw.exe" -m deadlock_timers.setup_app install "%T%"
"""


def _skip(path):
    return any(part in ("__pycache__", "tests", "test") for part in path.parts) or path.suffix in (".pyc", ".tmp")


def build_payload(out_zip, pkg_dir=ROOT / "deadlock_timers"):
    """App code + shipped data only (no runtime). Deterministic: sorted entries, fixed timestamps."""
    import zipfile
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in Path(pkg_dir).rglob("*") if p.is_file() and not _skip(p.relative_to(pkg_dir)))
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in files:
            zi = zipfile.ZipInfo("deadlock_timers/" + p.relative_to(pkg_dir).as_posix(), (2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, p.read_bytes())
    return out_zip


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(release_dir, ver, assets, payload=PAYLOAD_NAME, created=None):
    """manifest.json for the launcher's github_release source; validated with the launcher's own check."""
    sys.path.insert(0, str(ROOT))
    from deadlock_timers.launcher import validate_manifest
    release_dir = Path(release_dir)
    m = {"schema": 1, "app": "deadlock-timers", "version": ver, "commit": ver, "min_launcher": MIN_LAUNCHER,
         "created": created or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
         "payload": payload,
         "assets": {Path(a).name: {"sha256": sha256(a), "size": Path(a).stat().st_size} for a in assets}}
    problems = validate_manifest(m)
    if problems:
        raise SystemExit("manifest invalid: " + "; ".join(problems))
    (release_dir / MANIFEST_NAME).write_text(json.dumps(m, indent=1))
    return m


def build_exe(zip_path, exe):
    """Wrap the bundle zip into a setup EXE with IExpress. -> True, or False when IExpress is missing."""
    if not IEXPRESS.exists():
        print(f"IExpress not found at {IEXPRESS}: zip-only build")
        return False
    work = Path(tempfile.mkdtemp(prefix="dt_iexp_"))
    pkg = work / "pkg"
    pkg.mkdir()
    shutil.copy2(zip_path, pkg / "payload.zip")
    (pkg / "setup.cmd").write_text(BOOT)
    sed = work / "setup.sed"
    sed.write_text("\n".join([
        "[Version]", "Class=IEXPRESS", "SEDVersion=3", "[Options]", "PackagePurpose=InstallApp",
        "ShowInstallProgramWindow=0", "HideExtractAnimation=1", "UseLongFileName=1", "InsideCompressed=0",
        "CAB_FixedSize=0", "CAB_ResvCodeSigning=0", "RebootMode=N", "InstallPrompt=%InstallPrompt%",
        "DisplayLicense=%DisplayLicense%", "FinishMessage=%FinishMessage%", "TargetName=%TargetName%",
        "FriendlyName=%FriendlyName%", "AppLaunched=%AppLaunched%", "PostInstallCmd=%PostInstallCmd%",
        "AdminQuietInstCmd=%AdminQuietInstCmd%", "UserQuietInstCmd=%UserQuietInstCmd%",
        "SourceFiles=SourceFiles", "[Strings]", "InstallPrompt=", "DisplayLicense=", "FinishMessage=",
        f"TargetName={exe}", "FriendlyName=Deadlock Timers Setup", "AppLaunched=cmd /c setup.cmd",
        "PostInstallCmd=<None>", "AdminQuietInstCmd=", "UserQuietInstCmd=",
        "FILE0=\"payload.zip\"", "FILE1=\"setup.cmd\"", "[SourceFiles]", f"SourceFiles0={pkg}\\",
        "[SourceFiles0]", "%FILE0%=", "%FILE1%=", ""]))
    r = subprocess.run([str(IEXPRESS), "/N", "/Q", str(sed)], capture_output=True, text=True)
    shutil.rmtree(work, ignore_errors=True)
    if r.returncode != 0 or not Path(exe).exists():
        raise SystemExit(f"IExpress failed ({r.returncode}): {r.stdout} {r.stderr}")
    return True


def build(ver=None, release=None, zip_only=False):
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="dt_dist_"))
    bundle = work / "bundle"
    stage(bundle, ver)
    ver = (bundle / "VERSION").read_text().strip()
    zip_path = out / f"DeadlockTimers-{ver[:7]}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in bundle.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(bundle))
    shutil.rmtree(work, ignore_errors=True)
    exe = out / "Deadlock Timers Setup.exe"
    made_exe = False if zip_only else build_exe(zip_path, exe)
    print(f"built {zip_path.name} ({zip_path.stat().st_size / 1e6:.1f} MB)"
          + (f" and {exe.name} ({exe.stat().st_size / 1e6:.1f} MB)" if made_exe else " (no setup exe)"))
    if release:
        rel = Path(release)
        shutil.rmtree(rel, ignore_errors=True)
        rel.mkdir(parents=True)
        assets = [shutil.copy2(zip_path, rel / zip_path.name), build_payload(rel / PAYLOAD_NAME)]
        if made_exe:
            assets.append(shutil.copy2(exe, rel / SETUP_NAME))
        m = write_manifest(rel, ver, assets)
        print(f"release assets in {rel}: " + ", ".join(sorted(m["assets"])) + f", {MANIFEST_NAME}")


def payload_only(release, ver):
    rel = Path(release)
    rel.mkdir(parents=True, exist_ok=True)
    m = write_manifest(rel, version(ver), [build_payload(rel / PAYLOAD_NAME)])
    print(f"payload {m['payload']} {m['assets'][m['payload']]['size'] / 1e6:.1f} MB, version {m['version'][:8]}")
    return m


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default=None, help="version string (default: git short sha)")
    ap.add_argument("--release", default=None, help="also write release assets + manifest.json here")
    ap.add_argument("--zip-only", action="store_true", help="skip the IExpress setup exe")
    ap.add_argument("--payload-only", action="store_true", help="only the update payload + manifest (any OS)")
    a = ap.parse_args()
    if a.payload_only:
        payload_only(a.release or ROOT / "dist" / "release", a.version)
    else:
        build(a.version, a.release, a.zip_only)
