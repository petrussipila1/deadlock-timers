"""Self-updating launcher. Installed as <app root>/launch.py; the shortcuts run it.

STANDALONE: stdlib only, imports nothing from the app, so a broken update can never
break launching. Flow:
  1. If the app is already running -> just open its control center (no update).
  2. Ask each update SOURCE (adapter registry) for its latest version. Budgeted:
     reaching \\\\wsl.localhost can wake WSL; if that takes too long we launch the
     current version and update next time.
  3. Newer version -> copy into staging, VALIDATE (import it in a separate python),
     then swap atomically. Validation failure -> keep the working version.
  4. Launch `pythonw -m deadlock_timers` from the app root and exit.
Sources are tried in install.json order ("source": one spec or a list); the FIRST source that
answers is authoritative (dev install: local_git first, github_release when WSL is unreachable).
github_release downloads + sha256-verifies + unpacks the payload in the background (the overlay's
update watch calls check() every 15 min); the swap itself only ever happens here, at (re)start,
so an update is never applied mid-match.
Every outcome is a line in %LOCALAPPDATA%\\deadlock-timers\\update.log (failure-as-data).
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

LAUNCH_POLICY = {"version": "2026-11-29a", "check_budget_s": 10.0, "validate_timeout_s": 90,
                 "keep_log_lines": 400}
PKG = "deadlock_timers"
LAUNCHER_API = 2                 # manifest.min_launcher above this -> "reinstall with the new Setup.exe"
# THE one place the public update repo is named ("owner/name"). None = github_release disabled cleanly.
# Set at go-live (docs/RELEASING.md); release.yml refuses to publish if it differs from the real repo.
RELEASE_REPO = "petrussipila1/deadlock-timers"
GITHUB_POLICY = {
    "version": "2026-11-28a",
    "api": "https://api.github.com/repos/{repo}/releases/latest",
    "poll_min_s": 600,           # unauthenticated limit is 60 req/h per IP: one poll / 10 min = 6/h (304s free)
    "backoff_s": [1800, 3600, 4 * 3600, 12 * 3600],   # consecutive failures without a reset header
    "rejected_retry_s": 6 * 3600,                    # a release that failed sha/manifest checks
    "http_timeout_s": 15,
    "download_timeout_s": 120,
    "max_payload_bytes": 80 * 1024 * 1024,
    "manifest_asset": "manifest.json",
    "manifest_schema": 1,
    "user_agent": "deadlock-timers-updater",
}


def data_dir():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    d = base / "deadlock-timers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(msg):
    try:
        p = data_dir() / "update.log"
        lines = p.read_text(encoding="utf-8").splitlines()[-LAUNCH_POLICY["keep_log_lines"]:] if p.exists() else []
        lines.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


# ------------------------------------------------------------ update sources
def git_head(repo):
    """Commit sha of HEAD by reading .git directly (no git binary needed)."""
    g = Path(repo) / ".git"
    head = (g / "HEAD").read_text().strip()
    if not head.startswith("ref:"):
        return head
    ref = head.split(" ", 1)[1].strip()
    f = g / ref
    if f.exists():
        return f.read_text().strip()
    packed = g / "packed-refs"
    if packed.exists():
        for line in packed.read_text().splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    raise FileNotFoundError(f"ref {ref} not found")


def source_local_git(spec):
    """-> (version, path to the package dir to copy). The dev tree in WSL (or any repo)."""
    repo = Path(spec["path"])
    return git_head(repo), repo / PKG


def same_version(a, b):
    """Commit shas: a short sha (bundle VERSION) equals the full one it prefixes."""
    a, b = str(a or ""), str(b or "")
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 7 and (a.startswith(b) or b.startswith(a)))


def http_get(url, headers=None, timeout=15):
    """-> (status, {lower-case header: value}, body bytes). HTTP errors are returned, not raised."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": GITHUB_POLICY["user_agent"], **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b""


def validate_manifest(m, pol=GITHUB_POLICY):
    """-> list of problems ([] = valid). Shared with tools/build_dist.py, which self-checks what it writes."""
    if not isinstance(m, dict):
        return ["manifest is not an object"]
    bad = []
    if m.get("schema") != pol["manifest_schema"]:
        bad.append(f"schema {m.get('schema')!r} != {pol['manifest_schema']}")
    if not isinstance(m.get("version"), str) or len(m["version"]) < 7:
        bad.append("version missing")
    if not isinstance(m.get("min_launcher"), int):
        bad.append("min_launcher missing")
    if not isinstance(m.get("created"), str):
        bad.append("created missing")
    assets = m.get("assets")
    if not isinstance(assets, dict) or not assets:
        return bad + ["assets missing"]
    for name, a in assets.items():
        h = (a or {}).get("sha256") if isinstance(a, dict) else None
        if not (isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h)):
            bad.append(f"{name}: bad sha256")
        if not (isinstance(a, dict) and isinstance(a.get("size"), int) and a["size"] > 0):
            bad.append(f"{name}: bad size")
    if m.get("payload") not in assets:
        bad.append(f"payload {m.get('payload')!r} not among assets")
    return bad


def _gh_state_path():
    return data_dir() / "github_release.json"


def _gh_state():
    try:
        return json.loads(_gh_state_path().read_text())
    except (OSError, ValueError):
        return {}


def _gh_save(st):
    p = _gh_state_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(p)


def _gh_backoff(st, headers, now, pol):
    """Rate limited / failing: wait for the reset GitHub names, else exponential."""
    st["failures"] = st.get("failures", 0) + 1
    wait = None
    try:
        if headers.get("retry-after"):
            wait = float(headers["retry-after"])
        elif headers.get("x-ratelimit-remaining") == "0" and headers.get("x-ratelimit-reset"):
            wait = float(headers["x-ratelimit-reset"]) - now
    except ValueError:
        wait = None
    if wait is None or wait <= 0:
        b = pol["backoff_s"]
        wait = b[min(st["failures"], len(b)) - 1]
    st["backoff_until"] = now + max(wait, pol["poll_min_s"] / 4)


def _gh_poll(repo, st, now, http, pol):
    """One conditional request for releases/latest. Updates st in place."""
    hdr = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if st.get("etag") and st.get("release"):
        hdr["If-None-Match"] = st["etag"]
    st["last_poll"] = now
    status, headers, body = http(pol["api"].format(repo=repo), hdr, pol["http_timeout_s"])
    if status == 304:                                  # unchanged; does not count against the limit
        st["failures"] = 0
        return
    if status == 200:
        rel = json.loads(body.decode("utf-8"))
        st["etag"] = headers.get("etag")
        st["release"] = {"tag": rel.get("tag_name"), "published": rel.get("published_at"),
                         "assets": {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}}
        st["failures"] = 0
        st.pop("backoff_until", None)
        return
    if status == 404:                                  # repo exists but no release yet (or not public)
        st["release"] = None
        _gh_backoff(st, {}, now, pol)
        log(f"github_release: {repo} has no published release (404)")
        return
    _gh_backoff(st, headers, now, pol)
    log(f"github_release: poll HTTP {status} - backing off until "
        f"{time.strftime('%H:%M', time.localtime(st['backoff_until']))}")


def _safe_extract(zf, dest):
    """Only files under deadlock_timers/, no absolute paths, no '..' (zip-slip)."""
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        parts = [p for p in name.split("/") if p]
        if not parts or name.startswith("/") or ":" in parts[0] or ".." in parts or parts[0] != PKG:
            raise ValueError(f"unexpected payload entry {info.filename!r}")
    zf.extractall(dest)


def _gh_stage(st, manifest, payload, dest_root, pol):
    """Verified bytes -> data_dir/updates/<version>/deadlock_timers. Returns the package dir."""
    ver = manifest["version"]
    dest = dest_root / ver[:12]
    part = dest_root / (ver[:12] + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    import zipfile
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        _safe_extract(zf, part)
    if not (part / PKG / "__init__.py").exists():
        shutil.rmtree(part, ignore_errors=True)
        raise ValueError("payload has no deadlock_timers/__init__.py")
    for old in dest_root.iterdir():                    # keep only the version being staged
        if old != part:
            shutil.rmtree(old, ignore_errors=True)
    part.rename(dest)
    st["staged"] = {"version": ver, "path": str(dest / PKG), "tag": (st.get("release") or {}).get("tag")}
    return dest / PKG


def _gh_reject(st, key, reason, now):
    st.setdefault("rejected", {})[key] = {"at": now, "reason": reason[:200]}
    log(f"github_release: release {key} REJECTED: {reason[:300]}")


def source_github_release(spec, http=None, now=None, pol=GITHUB_POLICY):
    """-> (version, staged package dir) of the latest GitHub Release, (None, None) when disabled / unknown.

    Polls https://api.github.com/repos/<repo>/releases/latest unauthenticated, at most every
    poll_min_s, with If-None-Match (304s are free) and backoff on 403/429. A new release:
    manifest.json -> validate -> payload zip (size-capped) -> sha256 must match the manifest ->
    safe unpack into data_dir/updates/. The existing validate/swap/rollback runs after that."""
    http = http or http_get
    now = time.time() if now is None else now
    repo = spec.get("repo") or RELEASE_REPO
    if not repo:
        return None, None                              # not live yet: disabled, nothing to log
    st = _gh_state()
    if st.get("repo") != repo:
        st = {"repo": repo}
    try:
        last = st.get("last_poll")
        due = (last is None or now - last >= pol["poll_min_s"]) and now >= st.get("backoff_until", 0)
        if due:
            _gh_poll(repo, st, now, http, pol)
        rel = st.get("release")
        if not rel or not rel.get("tag"):
            return None, None
        key = rel["tag"]
        staged = st.get("staged") or {}
        if staged.get("tag") == key and Path(staged.get("path", "")).is_dir():
            return staged["version"], staged["path"]
        rej = (st.get("rejected") or {}).get(key)
        if rej and now - rej["at"] < pol["rejected_retry_s"]:
            return None, None
        murl = rel["assets"].get(pol["manifest_asset"])
        if not murl:
            _gh_reject(st, key, "no manifest.json asset", now)
            return None, None
        if (st.get("manifest") or {}).get("tag") == key:
            manifest = st["manifest"]["data"]
        else:
            status, _, body = http(murl, {}, pol["http_timeout_s"])
            if status != 200:
                log(f"github_release: manifest HTTP {status}")
                return None, None
            manifest = json.loads(body.decode("utf-8"))
            problems = validate_manifest(manifest, pol)
            if problems:
                _gh_reject(st, key, "invalid manifest: " + "; ".join(problems), now)
                return None, None
            st["manifest"] = {"tag": key, "data": manifest}
        if manifest["min_launcher"] > LAUNCHER_API:
            _gh_reject(st, key, f"needs launcher api {manifest['min_launcher']} > {LAUNCHER_API}: "
                                "reinstall with the new Setup.exe", now)
            return None, None
        if same_version(manifest["version"], spec.get("installed")):
            return manifest["version"], None           # current: never download what we already run
        name = manifest["payload"]
        want = manifest["assets"][name]
        if want["size"] > pol["max_payload_bytes"] or name not in rel["assets"]:
            _gh_reject(st, key, f"payload {name} missing or too large ({want['size']} B)", now)
            return None, None
        status, _, body = http(rel["assets"][name], {}, pol["download_timeout_s"])
        if status != 200:
            log(f"github_release: payload HTTP {status}")
            return None, None
        got = hashlib.sha256(body).hexdigest()
        if got != want["sha256"] or len(body) != want["size"]:
            _gh_reject(st, key, f"sha256 mismatch for {name}: got {got[:12]} want {want['sha256'][:12]}", now)
            return None, None
        try:
            pkg = _gh_stage(st, manifest, body, data_dir() / "updates", pol)
        except (ValueError, OSError, __import__("zipfile").BadZipFile) as e:
            shutil.rmtree(data_dir() / "updates" / (manifest["version"][:12] + ".part"), ignore_errors=True)
            _gh_reject(st, key, f"payload unpack failed: {e}", now)
            return None, None
        log(f"github_release: staged {manifest['version'][:8]} ({key}), verified sha256")
        return manifest["version"], str(pkg)
    finally:
        try:
            _gh_save(st)
        except OSError:
            pass


SOURCES = {"local_git": source_local_git, "github_release": source_github_release}


# ------------------------------------------------------------------ install
def read_install(root):
    p = Path(root) / "install.json"
    return json.loads(p.read_text()) if p.exists() else {}


def write_install(root, info):
    p = Path(root) / "install.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(info, indent=1))
    tmp.replace(p)


def validate(staged_root, python):
    """Import the staged package in a fresh interpreter. True = safe to swap in."""
    cmd = [python, "-c", f"import {PKG}.overlay, {PKG}.app, {PKG}.engine, {PKG}.rules; print('ok')"]
    r = subprocess.run(cmd, cwd=staged_root, capture_output=True, text=True, timeout=LAUNCH_POLICY["validate_timeout_s"],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0 and "ok" in r.stdout, (r.stderr or r.stdout)[-400:]


def heal(root):
    """A swap cut off between its two renames (launcher killed: power loss, the launch budget expiring
    while the daemon thread swapped) leaves only deadlock_timers.old: put it back, never delete it.
    -> True when it repaired the install."""
    live, old = Path(root) / PKG, Path(root) / (PKG + ".old")
    if live.exists() or not old.is_dir():
        return False
    try:
        old.rename(live)
    except OSError as e:
        log(f"heal: could not restore {old.name}: {e!r}")
        return False
    log(f"heal: restored {PKG} from {old.name} (an interrupted update swap)")
    return True


def apply_update(root, src_pkg, version, python, validator=validate, abort=None):
    """Copy -> validate -> swap. Returns 'updated' | 'invalid' | 'aborted' | 'failed'."""
    root = Path(root)
    heal(root)                                         # the .old copy may be the only good one
    stage = root / "staging"
    shutil.rmtree(stage, ignore_errors=True)
    shutil.copytree(src_pkg, stage / PKG, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.tmp"))
    ok, detail = validator(stage, python)
    if not ok:
        shutil.rmtree(stage, ignore_errors=True)
        log(f"update {version[:8]} REJECTED (failed validation): {detail.strip()[:300]}")
        return "invalid"
    if abort is not None and abort.is_set():           # the launch went ahead without us
        shutil.rmtree(stage, ignore_errors=True)
        return "aborted"
    live, old = root / PKG, root / (PKG + ".old")
    shutil.rmtree(old, ignore_errors=True)
    try:
        if live.exists():
            live.rename(old)
        (stage / PKG).rename(live)
    except OSError as e:                               # e.g. files in use: roll back
        if not live.exists() and old.exists():
            old.rename(live)
        log(f"update {version[:8]} swap failed, kept current: {e!r}")
        return "failed"
    shutil.rmtree(old, ignore_errors=True)
    shutil.rmtree(stage, ignore_errors=True)
    launcher = live / "launcher.py"                    # refresh ourselves (takes effect next launch)
    if launcher.exists():
        try:
            shutil.copy2(launcher, root / "launch.py")
        except OSError:
            pass
    try:                                               # refresh the app icon (logo may have changed)
        subprocess.run([python, "-c", f"from {PKG}.install import make_icon; make_icon(r'{root / 'icon.ico'}')"],
                       cwd=root, timeout=60, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
    info = read_install(root)
    info.update(version=version, updated_at=time.time())
    write_install(root, info)
    log(f"updated to {version[:8]}")
    return "updated"


def source_specs(info):
    """install.json "source": one spec, a list of specs (tried in order), or None."""
    s = info.get("source")
    specs = s if isinstance(s, list) else [s]
    return [x for x in specs if isinstance(x, dict) and x.get("kind") in SOURCES]


def check(root):
    """-> (newer_version, src_pkg) or (None, None). The first source that answers decides."""
    info = read_install(root)
    for spec in source_specs(info):
        try:
            version, src_pkg = SOURCES[spec["kind"]]({**spec, "installed": info.get("version")})
        except Exception as e:                         # unreachable (WSL asleep, offline): next source
            log(f"source {spec['kind']} failed: {e!r}"[:400])
            continue
        if not version:
            continue                                   # disabled / nothing published: next source
        if not same_version(version, info.get("version")) and src_pkg and Path(src_pkg).is_dir():
            return version, src_pkg
        return None, None
    return None, None


def update_with_budget(root, python, budget_s=None):
    budget_s = LAUNCH_POLICY["check_budget_s"] if budget_s is None else budget_s
    result, abort = {}, threading.Event()

    def work():
        try:
            v, src = check(root)
            result["r"] = apply_update(root, src, v, python, abort=abort) if v else "current"
        except Exception as e:
            result["r"] = "failed"
            log(f"update check failed: {e!r}"[:400])
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(budget_s)
    if t.is_alive():
        abort.set()
        log(f"update check exceeded {budget_s:.0f}s (WSL asleep?) - launching current version")
        return "timeout"
    return result.get("r", "failed")


def app_running():
    try:
        d = json.loads((data_dir() / "instance.json").read_text())
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{d['port']}/api/state", headers={"X-Token": d["token"]})
        with urllib.request.urlopen(req, timeout=1.5):
            return True
    except Exception:
        return False


def pythonw():
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


def wait_for_exit(pid, timeout=20):
    if not pid:
        return
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/fo", "csv", "/nh"], capture_output=True,
                               text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if str(pid) not in r.stdout:
                return
        except Exception:
            return
        time.sleep(0.3)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parent
    after = None
    if "--after-pid" in argv:                          # restart-to-update from inside the app
        i = argv.index("--after-pid")
        after = int(argv[i + 1])
        del argv[i:i + 2]
        wait_for_exit(after)
    heal(root)
    if not app_running():
        update_with_budget(root, sys.executable)
    subprocess.Popen([pythonw(), "-m", PKG] + argv, cwd=root,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


if __name__ == "__main__":
    main()
