"""ONE answer to "is data/raw here?" for every test that reads the raw assets.

data/raw is gitignored (the pipeline fetches it; CI keeps it in the actions cache). A runner without it
(the release job, a fresh clone) skips those tests instead of failing - the pipeline's own validators
run them wherever the data is.
"""
from deadlock_timers import datarefresh as _dr

RAW = _dr.RAW
RAW_OK = all((RAW / f).exists() for f in _dr.ENDPOINTS)
WHY = "data/raw missing (run tools/pipeline.py run --only raw_assets)"
