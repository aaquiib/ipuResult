"""Resolver: names to ids, in code.

Rules: clean the name, expand short forms, exact match, then "contains", then
similar spelling; keep only candidates with students in scope; 1 match = use
it, 2+ = ask, 0 = not found with a "did you mean".

- Papers: by code (028105) or by subject name. The same subject is stored as
  many `Paper` rows (one per college/scheme, spelled `APPLIED PHYSICS - I` or
  `APPLIED PHYSICS-I`), so a subject resolves to its clean name, which is also
  the `paper` column of the paper_results view.
- Roll numbers: checked to exist.

The lookup tables (colleges, branches, papers, batches, exam sessions) are
loaded from the database on first use and reloaded after `mark_stale()` (an
upload or edit) or after CATALOG_TTL_S.
"""
import difflib
import re
import threading
import time
from dataclasses import dataclass

import pandas as pd

from app.agent.readers import clean
from app.agent.runner import run_readonly
from app.agent.views import EXAM_SQL

CATALOG_TTL_S = 600
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()

COLLEGE_ALIASES = {
    "BPIT": "BHAGWAN PARSHURAM INSTITUTE OF TECHNOLOGY",
    "MAIT": "MAHARAJA AGRASEN INSTITUTE OF TECHNOLOGY",
    "MSIT": "MAHARAJA SURAJMAL INSTITUTE OF TECHNOLOGY",
    "GTBIT": "GURU TEGH BAHADUR INSTITUTE OF TECHNOLOGY",
    "BVCOE": "BHARATI VIDYAPEETH COLLEGE OF ENGINEERING",
    "BVP": "BHARATI VIDYAPEETH COLLEGE OF ENGINEERING",
    "ADGITM": "DR AKHILESH DAS GUPTA INSTITUTE OF TECHNOLOGY AND MANAGEMENT FORMERLY NIEC",
    "NIEC": "DR AKHILESH DAS GUPTA INSTITUTE OF TECHNOLOGY AND MANAGEMENT FORMERLY NIEC",
    "VIPS": "VIVEKANANDA INSTITUTE OF PROFESSIONAL STUDIES TECHNICAL CAMPUS",
    "HMRITM": "HMR INSTITUTE OF TECHNOLOGY AND MANAGEMENT",
}
BRANCH_ALIASES = {
    "IT": "INFORMATION TECHNOLOGY", "CSE": "COMPUTER SCIENCE AND ENGINEERING",
    "ECE": "ELECTRONICS AND COMMUNICATIONS ENGINEERING", "EEE": "ELECTRICAL AND ELECTRONICS ENGINEERING",
    "ME": "MECHANICAL", "CIVIL": "CIVIL ENGINEERING", "AI": "ARTIFICIAL INTELLIGENCE",
    "AIML": "ARTIFICIAL INTELLIGENCE AND MACHINE LEARNING", "AIDS": "ARTIFICIAL INTELLIGENCE AND DATA SCIENCE",
}
PLURAL = {"college": "colleges", "branch": "branches", "paper": "papers"}


def load_groups(table):
    """One row per distinct clean name, with every database id that has that name."""
    df = run_readonly(f"SELECT id, name FROM `{table}` ORDER BY id", max_rows=20_000)   # table is a constant
    df["key"] = df["name"].map(clean)
    return (df.groupby("key", sort=False)
              .agg(ids=("id", lambda s: [int(i) for i in s]), name=("name", "first"))
              .reset_index())


@dataclass
class Catalog:
    colleges: pd.DataFrame
    branches: pd.DataFrame
    papers: pd.DataFrame
    paper_codes: pd.DataFrame
    batches: pd.DataFrame
    exams: list
    batch_years: set
    loaded_at: float

    @property
    def sources(self):
        return {
            "college": {"groups": self.colleges, "aliases": COLLEGE_ALIASES, "alias_is_exact": True,
                        "column": "collegeId"},
            "branch": {"groups": self.branches, "aliases": BRANCH_ALIASES, "alias_is_exact": False,
                       "column": "branchId"},
            "paper": {"groups": self.papers, "aliases": {}, "alias_is_exact": True, "column": None},
        }


def _load_catalog():
    paper_codes = run_readonly("SELECT code, name FROM `Paper`", max_rows=20_000)
    paper_codes["key"] = paper_codes["name"].map(clean)
    batches = run_readonly("SELECT id, year FROM `Batch` ORDER BY year", max_rows=1000)
    batches["year"] = batches["year"].astype(str)
    exams = sorted(run_readonly(f"SELECT DISTINCT {EXAM_SQL} AS exam FROM `ExamSession` es", max_rows=1000)["exam"]
                   .dropna(), key=lambda e: (e.split()[1], MONTHS.index(e.split()[0])))
    return Catalog(colleges=load_groups("College"), branches=load_groups("Branch"), papers=load_groups("Paper"),
                   paper_codes=paper_codes, batches=batches, exams=exams,
                   batch_years=set(batches["year"]), loaded_at=time.time())


_catalog = None
_catalog_lock = threading.Lock()


def get_catalog():
    global _catalog
    with _catalog_lock:
        if _catalog is None or time.time() - _catalog.loaded_at > CATALOG_TTL_S:
            _catalog = _load_catalog()
        return _catalog


def mark_stale():
    """Reload the lookup tables on next use (new colleges, branches, papers, batches or exams)."""
    global _catalog
    with _catalog_lock:
        _catalog = None


def student_filter(scope):
    """WHERE clause + params for 'students in these batches / colleges / branches'."""
    parts, params = [], {}
    if scope.get("batch_ids"):
        parts.append("s.`batchId` IN :batch_ids"); params["batch_ids"] = list(scope["batch_ids"])
    if scope.get("college_ids"):
        parts.append("s.`collegeId` IN :college_ids"); params["college_ids"] = list(scope["college_ids"])
    if scope.get("branch_ids"):
        parts.append("s.`branchId` IN :branch_ids"); params["branch_ids"] = list(scope["branch_ids"])
    return (" AND ".join(parts) or "1=1"), params


def has_students(column, ids, scope):
    where, params = student_filter(scope)
    params["cand"] = list(ids)
    return not run_readonly(f"SELECT 1 AS hit FROM `Student` s WHERE s.`{column}` IN :cand AND {where} LIMIT 1",
                            params).empty


def find_candidates(term, kind):
    src = get_catalog().sources[kind]
    groups = src["groups"]
    key, exact_allowed = clean(term), True
    key = re.sub(r"\b(BRANCH|STUDENTS?|DEPARTMENT|DEPT|PAPER|SUBJECT)\b", " ", key)
    key = re.sub(r"\s+", " ", key).strip()
    if key in src["aliases"]:
        key, exact_allowed = src["aliases"][key], src["alias_is_exact"]
    if exact_allowed:
        hit = groups[groups["key"] == key]
        if not hit.empty:
            return hit, "exact name"
    hit = groups[groups["key"].str.contains(rf"\b{re.escape(key)}\b", regex=True)]
    if not hit.empty:
        return hit, "name contains the words"
    close = difflib.get_close_matches(key, groups["key"].tolist(), n=3, cutoff=0.85)
    return groups[groups["key"].isin(close)], "similar spelling"


def resolve(kind, term, scope=None):
    scope = scope or {}
    cat = get_catalog()
    if kind == "paper":                                            # a paper code -> its subject
        codes = cat.paper_codes[cat.paper_codes["code"].str.upper() == clean(term).replace(" ", "")]
        if not codes.empty:
            keys = codes["key"].unique().tolist()
            if len(keys) == 1:
                row = cat.papers[cat.papers["key"] == keys[0]].iloc[0]
                return {"status": "ok", "ids": row["ids"], "name": row["name"], "key": row["key"], "how": "paper code"}
    cands, how = find_candidates(term, kind)
    src = cat.sources[kind]
    if cands.empty:
        pool = list(src["aliases"]) + src["groups"]["key"].tolist()
        near = difflib.get_close_matches(clean(term), pool, n=3, cutoff=0.6)
        hint = f" Did you mean: {', '.join(near)}?" if near else ""
        return {"status": "not_found", "message": f"I couldn't find a {kind} called '{term}'.{hint}"}
    if len(cands) > 1 and scope and src["column"]:                 # keep only ones with students in scope
        with_data = cands[[has_students(src["column"], ids, scope) for ids in cands["ids"]]]
        if not with_data.empty:
            cands, how = with_data, how + ", then kept the ones with students in scope"
    if len(cands) == 1:
        row = cands.iloc[0]
        return {"status": "ok", "ids": row["ids"], "name": row["name"], "key": row["key"], "how": how}
    return {"status": "ask", "message": f"'{term}' matches {len(cands)} {PLURAL[kind]}. Which one did you mean?",
            "options": cands["key"].tolist()[:8]}


def resolve_batch(term):
    batches = get_catalog().batches
    years = batches["year"].tolist()
    m = re.search(r"\b(19|20)\d{2}\b", str(term))
    if m and m.group(0) in years:
        return {"status": "ok", "batch_id": int(batches.loc[batches["year"] == m.group(0), "id"].iloc[0]),
                "year": m.group(0)}
    return {"status": "not_found",
            "message": f"There is no batch '{term}' in the data. Available batches: {', '.join(years)}."}


def resolve_rolls(rolls):
    """The roll numbers that don't exist."""
    found = run_readonly("SELECT roll_number FROM `Student` WHERE roll_number IN :r", {"r": list(rolls)})
    return sorted(set(rolls) - set(found["roll_number"]))
