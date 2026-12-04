"""Per-user installer / uninstaller used by `Deadlock Timers Setup.exe` (no admin rights).

    <bundle>\\runtime\\pythonw.exe -m deadlock_timers.setup_app install   (run from the unpacked bundle)
    <install>\\runtime\\pythonw.exe -m deadlock_timers.setup_app uninstall

Install layout: %LOCALAPPDATA%\\Programs\\Deadlock Timers\\
    runtime\\        bundled Python (stdlib + Tk + Pillow + numpy + pywin32)
    deadlock_timers\\ the app
    launch.py, icon.ico, install.json
User data (settings, logs, caches) lives separately in %LOCALAPPDATA%\\deadlock-timers\\
and survives updates/uninstall.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

NAME = "Deadlock Timers"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DeadlockTimers"


def install_dir():
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / NAME


def _shortcut_paths():
    import win32com.client
    sh = win32com.client.Dispatch("WScript.Shell")
    return [Path(sh.SpecialFolders("Desktop")) / f"{NAME}.lnk", Path(sh.SpecialFolders("Programs")) / f"{NAME}.lnk"]


def _shortcut(lnk, target, args, workdir, icon):
    import win32com.client
    s = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(lnk))
    s.TargetPath, s.Arguments, s.WorkingDirectory, s.IconLocation = str(target), args, str(workdir), f"{icon},0"
    s.Description = "Deadlock timers, builds and game plan overlay"
    s.Save()


def _register_uninstall(root, version):
    import winreg
    pyw = root / "runtime" / "pythonw.exe"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in (("DisplayName", NAME), ("DisplayVersion", version or "1.0"), ("Publisher", NAME),
                          ("DisplayIcon", str(root / "icon.ico")), ("InstallLocation", str(root)),
                          ("UninstallString", f'"{pyw}" -m deadlock_timers.setup_app uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)


def _stop_running():
    """Ask a running instance to quit so its files can be replaced."""
    try:
        from deadlock_timers.launcher import data_dir
        import urllib.request
        d = json.loads((data_dir() / "instance.json").read_text())
        req = urllib.request.Request(f"http://127.0.0.1:{d['port']}/api/quit", data=b"{}", method="POST",
                                     headers={"X-Token": d["token"], "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2)
        time.sleep(2.5)
    except Exception:
        pass


def install(bundle=None, launch=True):
    bundle = Path(bundle) if bundle else Path(__file__).resolve().parent.parent
    root = install_dir()
    _stop_running()
    root.mkdir(parents=True, exist_ok=True)
    for part in ("runtime", "deadlock_timers"):
        dst = root / part
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(bundle / part, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(root / "deadlock_timers" / "launcher.py", root / "launch.py")
    from deadlock_timers.install import make_icon
    make_icon(root / "icon.ico")
    version = (bundle / "VERSION").read_text().strip() if (bundle / "VERSION").exists() else None
    from deadlock_timers.launcher import RELEASE_REPO, write_install
    # GitHub Releases is the update source for friends. RELEASE_REPO None (not live yet) -> the source
    # stays disabled until a launcher that names the repo arrives with a newer Setup.exe.
    write_install(root, {"version": version, "installed_at": time.time(), "kind": "bundle",
                         "source": {"kind": "github_release", "repo": RELEASE_REPO}})
    pyw = root / "runtime" / "pythonw.exe"
    for lnk in _shortcut_paths():
        lnk.parent.mkdir(parents=True, exist_ok=True)
        _shortcut(lnk, pyw, f'"{root / "launch.py"}" --open', root, root / "icon.ico")
    _register_uninstall(root, version)
    if launch:
        subprocess.Popen([str(pyw), str(root / "launch.py"), "--open"], cwd=root,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return root


def uninstall():
    import winreg
    root = install_dir()
    _stop_running()
    for lnk in _shortcut_paths():
        lnk.unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    # we are running from root\runtime: delete everything else now, the runtime itself after exit
    for p in root.iterdir() if root.exists() else []:
        if p.name != "runtime":
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    subprocess.Popen(["cmd", "/c", f'ping -n 3 127.0.0.1 >nul & rmdir /s /q "{root}"'],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"{NAME} was removed.\nYour settings are kept in "
                                         f"%LOCALAPPDATA%\\deadlock-timers (delete it to remove everything).",
                                         NAME, 0x40)
    except Exception:
        pass


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "install"
    if cmd == "install":
        install(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "uninstall":
        uninstall()
