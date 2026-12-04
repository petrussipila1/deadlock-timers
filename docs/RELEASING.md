# Releasing and the automatic update pipeline

Everything below is already built and tested locally. Going live means creating the repo, setting
one constant and pushing.

## How it fits together

```
 every 3 h  .github/workflows/patch.yml  (ubuntu, GITHUB_TOKEN only)
   tools/pipeline.py check      -> what is stale and why (new game build via assets/client-versions)
   tools/pipeline.py run        -> rebuild stale artifacts in dependency order, validate, ALL-OR-NOTHING
   python -m unittest discover  -> the full suite must pass on the new data
   commit the artifacts as github-actions[bot] -> call release.yml

 on push to main / tag v* / called by patch.yml  .github/workflows/release.yml
   test (ubuntu): RELEASE_REPO matches this repo, unit tests, skip if the release already exists
   build (windows-latest): tools/build_dist.py --release -> DeadlockTimersSetup.exe (IExpress; zip-only
                           if iexpress.exe is missing), DeadlockTimers-<v7>.zip, DeadlockTimers-update.zip,
                           manifest.json; smoke-imports the app with the bundled runtime
   publish (ubuntu): manifest re-verified against the files, `gh release create b-<sha12> --latest`

 every installed copy  deadlock_timers/launcher.py, source "github_release"
   polls api.github.com/repos/<RELEASE_REPO>/releases/latest at most every 30 min (ETag, backoff on
   403/429) -> manifest.json -> payload zip -> sha256 must match -> unpacked to
   %LOCALAPPDATA%\deadlock-timers\updates\ -> control center shows "Update ready".
   The swap (validate in a fresh interpreter, atomic rename, rollback) happens only when the app
   (re)starts, so never mid-match.
```

Every outcome is data: `update.log` + `github_release.json` in `%LOCALAPPDATA%\deadlock-timers\` on
each PC; `dist/pipeline-report.json` (uploaded as a workflow artifact on every run) and the
pipeline state history (`PIPELINE_STATE`, kept in the actions cache) on CI.

## Go-live steps

1. Install and log in to the GitHub CLI (`gh` is already in `~/bootstrap/apt.txt`):

       bash ~/bootstrap/sync.sh
       gh auth login                  # GitHub.com, HTTPS, login with a web browser

2. Name the repo in the ONE place it lives, `deadlock_timers/launcher.py`:

       RELEASE_REPO = "<your-github-login>/deadlock-timers"

   `release.yml` refuses to publish while this does not match the repo, because installs made from
   that release could never update.

3. Rewrite the commit identity first if you want to (your noreply address), then check what will
   become public: `git ls-files` (ignored: `data/raw/`, `dist/`, `failures.sqlite*`, caches).

4. Commit, rename the branch to `main` (the workflows watch `main`), create the public repo and push:

       cd ~/deadlock-timers
       git commit -am "Go live: release repo"
       git branch -M main
       gh repo create deadlock-timers --public --source . --remote origin --push

5. The push starts `release` (first release). Watch it and check the assets:

       gh run watch
       gh release view --json tagName,assets --jq '.tagName, .assets[].name'

   Expect `DeadlockTimersSetup.exe`, `DeadlockTimers-<v7>.zip`, `DeadlockTimers-update.zip` and
   `manifest.json`. No Setup.exe means the runner had no IExpress (a warning in the build log): the
   bundle zip is still there, and you can build the exe locally with `py.exe tools/build_dist.py`.

6. Start the data pipeline once by hand to fill the cache, after that it runs every 3 h:

       gh workflow run patch.yml
       gh run watch

7. Re-run the dev install on Windows so your own copy has both sources (WSL tree first, GitHub
   Releases when WSL is unreachable):

       py.exe -m deadlock_timers.install

8. Friends install from `https://github.com/<login>/deadlock-timers/releases/latest/download/DeadlockTimersSetup.exe`.
   Copies installed BEFORE step 2 have no repo name, so they reinstall once from that link.

Settings to know about: the workflows declare their own `permissions` (contents: write only where
they push or publish), so the default read-only token setting is fine. If you protect `main`, allow
github-actions to push or the data commit fails. GitHub disables schedules in repos with no activity
for 60 days; the bot's data commits normally keep it active.

## Manual runs

    python3 tools/pipeline.py check                       # table: fresh / stale / attention / disabled
    python3 tools/pipeline.py run                         # rebuild what is stale, all-or-nothing
    python3 tools/pipeline.py run --only gamedata --force
    gh workflow run patch.yml -f only=situational_models -f force=true
    gh workflow run release.yml                           # re-release the current main (skipped if it exists)

`attention` rows never fail a run. They list what a human must look at after a patch:
`builds_facts` (the research was done on an older build), `crosshair_keys` / `shop_layout` (re-check,
then bump `PIPELINE_POLICY["guards_reviewed_build"]`) and expert-table curation problems. A
`situational_models` row that says `blocked: no patch boundary` needs the new build's start time in
`teamintel.TEAM_POLICY["patch_boundaries"]`. The row suggests the hour from steam-info.

## Adding a derived artifact

One entry in `REGISTRY` in `tools/pipeline.py` (plus its thresholds in `PIPELINE_POLICY`):

```python
Artifact("my_table", "rebuild", ["deadlock_timers/data/my_table.json"],   # outputs: snapshotted + committed
         deps=["gamedata"],                    # rebuilt after these, validated whenever they are rebuilt
         inputs=["game build", "stats age"],   # documentation for `check`
         stale=my_stale,                       # ctx -> [reasons], [] = fresh (ctx.latest_build(), ctx.now, ctx.state)
         rebuild=my_rebuild,                   # ctx -> None; raise on failure (prefer ctx.run([...]) for heavy work)
         validate=my_validate,                 # ctx -> [problems]; use run_tests(ctx, ["tests.test_x"])
         enabled=None,                         # optional ctx -> "why disabled" (e.g. tool missing / blocked)
         commit=True)                          # False for gitignored caches (e.g. data/raw)
```

Kinds: `rebuild` (the pipeline rebuilds it), `manual` (made by a human; flagged when its inputs move
on), `guard` (hand-made constants that depend on the game build; validators only). Anything that
calls api.deadlock-api.com must stay within the budget: cap it in the policy dict and throttle it in
`stale` (see `situational_models`: `min_interval_days`, `budget_mb`, the attempt timestamp in
`ctx.state`). Add a test to `tests/test_pipeline.py`.

## Changing the update protocol

`manifest.json` is validated by `launcher.validate_manifest` (also used by `build_dist.py` and the
publish job). If a release needs a newer launcher than the installed one can provide, bump
`launcher.LAUNCHER_API` and `build_dist.MIN_LAUNCHER` together. Older launchers then reject it
(logged: "reinstall with the new Setup.exe") instead of half-applying it.
