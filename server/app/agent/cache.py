"""Answer cache: same meaning, same answer.

The key is the frame + the resolved filters + the data version (newest
result/student ids). Task words are normalised (mean/avg -> average), so a
different wording of the same question hits the same entry and skips the
SQL-writing call.

Uploads change the data version. Admin edits update rows in place (no
updatedAt), so the edit and publish routes call `invalidate_cache()`, which
also reloads the resolver's lookup tables; a 10-minute expiry is the backstop.
A turn where the frame check dropped a value isn't cached.
"""
import json
import re
import threading
import time

from app.agent import resolver
from app.agent.checks import expected_filters
from app.agent.runner import run_readonly

CACHE_TTL_S = 600
_cache = {}
_lock = threading.Lock()

TASK_SYNONYMS = {"mean": "average", "avg": "average", "highest": "top", "best": "top", "lowest": "bottom",
                 "worst": "bottom", "percent": "percentage", "%": "percentage", "subjects": "papers",
                 "subject": "papers", "paper": "papers"}


def invalidate_cache():
    """For the admin edit / upload routes: their changes may not move the data version."""
    with _lock:
        _cache.clear()
    resolver.mark_stale()


def data_version():
    row = run_readonly("SELECT (SELECT MAX(id) FROM `StudentResult`) AS r, (SELECT MAX(id) FROM `Student`) AS s").iloc[0]
    return f"results:{row.r}/students:{row.s}"


def cache_key(frame, scope):
    words = [TASK_SYNONYMS.get(w, w) for w in re.findall(r"[a-z%]+", (frame.task or "").lower())]
    meaning = {"task": " ".join(w for w in words if w not in ("the", "of", "a", "an", "by", "in", "for")),
               "measure": frame.measure, "pass_basis": frame.pass_basis, "n": frame.n,
               "threshold": frame.threshold, "outcome": frame.outcome, "measure_stated": frame.measure_stated,
               "all_batches": scope["all_batches"], "filters": {k: sorted(v) for k, v in expected_filters(scope).items()},
               "data": data_version()}
    return json.dumps(meaning, sort_keys=True, default=str)


def get(key):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit["saved_at"] < CACHE_TTL_S:
            return hit
        _cache.pop(key, None)
        return None


def put(key, result):
    with _lock:
        _cache[key] = {**result, "saved_at": time.time()}
