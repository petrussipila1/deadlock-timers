"""Install Deadlock Timers as a Windows app:  py.exe -m deadlock_timers.install

* copies the package to %LOCALAPPDATA%\\deadlock-timers\\app (runs without WSL / the dev tree)
* installs the self-updating launcher (launch.py): every start pulls the newest commit from
  this repo (validated before it's swapped in), so this command is only needed once
* renders the app icon
* creates Desktop + Start Menu shortcuts (pythonw: no console window)
Re-run after updating the code. `--uninstall` removes the copy and shortcuts (keeps config/logs).
"""
import argparse
import os
import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent
NAME = "Deadlock Timers"


def app_root():
    return Path(os.environ["LOCALAPPDATA"]) / "deadlock-timers" / "app"


def make_icon(path):
    """Rasterise the app logo (same geometry as ui/logo.svg) into a multi-size .ico."""
    from PIL import Image, ImageDraw
    S = 1024
    k = S / 64
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cream, green, ink = (255, 239, 215, 255), (105, 231, 153, 255), (16, 19, 13, 255)
    d.rounded_rectangle([2 * k, 2 * k, 62 * k, 62 * k], radius=15 * k, fill=ink,
                        outline=(255, 239, 215, 36), width=round(1.5 * k))
    def diamond(r, w, col):
        c = 32 * k
        pts = [(c, c - r * k), (c + r * k, c), (c, c + r * k), (c - r * k, c), (c, c - r * k)]
        d.line(pts, fill=col, width=round(w * k), joint="curve")
    diamond(23.5, 2.6, cream)
    diamond(15.5, 1.6, green)
    for a, b in (((32, 4.5), (32, 8.5)), ((59.5, 32), (55.5, 32)), ((32, 59.5), (32, 55.5)), ((4.5, 32), (8.5, 32))):
        d.line([(a[0] * k, a[1] * k), (b[0] * k, b[1] * k)], fill=cream, width=round(2.2 * k))
    d.line([(32 * k, 33 * k), (32 * k, 22.5 * k)], fill=cream, width=round(3 * k))
    d.line([(32 * k, 33 * k), (38.5 * k, 37 * k)], fill=cream, width=round(3 * k))
    d.ellipse([29.4 * k, 30.4 * k, 34.6 * k, 35.6 * k], fill=green)
    im = im.resize((256, 256), Image.LANCZOS)
    im.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    im.save(Path(path).with_suffix(".png"))


def pythonw():
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


def shortcut(lnk, target, args, workdir, icon):
    import win32com.client
    sh = win32com.client.Dispatch("WScript.Shell")
    s = sh.CreateShortcut(str(lnk))
    s.TargetPath, s.Arguments, s.WorkingDirectory, s.IconLocation = target, args, str(workdir), f"{icon},0"
    s.Description = "Deadlock timers, box routes and matchup intel overlay"
    s.Save()


def shortcut_paths():
    import win32com.client
    sh = win32com.client.Dispatch("WScript.Shell")
    return [Path(sh.SpecialFolders("Desktop")) / f"{NAME}.lnk",
            Path(sh.SpecialFolders("Programs")) / f"{NAME}.lnk"]


def install():
    root = app_root()
    dst = root / "deadlock_timers"
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.tmp"))
    icon = root / "icon.ico"
    make_icon(icon)
    shutil.copy2(SRC / "launcher.py", root / "launch.py")
    from .launcher import RELEASE_REPO, git_head, write_install
    repo = SRC.parent
    try:
        version = git_head(repo)
    except Exception:
        version = None
    # dev install: the WSL tree first (authoritative whenever reachable), GitHub Releases as fallback
    sources = [{"kind": "local_git", "path": str(repo)}, {"kind": "github_release", "repo": RELEASE_REPO}]
    write_install(root, {"source": sources, "version": version,
                         "installed_at": __import__("time").time()})
    for lnk in shortcut_paths():
        lnk.parent.mkdir(parents=True, exist_ok=True)
        shortcut(lnk, pythonw(), f'"{root / "launch.py"}" --open', root, icon)
    print(f"Installed to {root}\nShortcuts: " + ", ".join(str(p) for p in shortcut_paths()))


def uninstall():
    for lnk in shortcut_paths():
        lnk.unlink(missing_ok=True)
    shutil.rmtree(app_root(), ignore_errors=True)
    print("Removed app copy and shortcuts (config, logs and saved sessions kept).")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--uninstall", action="store_true")
    (uninstall if ap.parse_args().uninstall else install)()
