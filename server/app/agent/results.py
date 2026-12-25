"""Execute helpers and the result check (code), and how the answer is rendered.

- Rankings (ORDER BY ... LIMIT n) quietly fetch n + 1 rows: a tie at row n is said.
- Empty result: "no data", plus which semesters do exist.
- Impossible values (CGPA/SGPA outside 0-10, a percentage outside 0-100): not shown.
- Scope warnings from the resolved scope (whatever SQL the LLM wrote): fewer
  than 30 students; 10%+ with a semester of SGPA 0; 5%+ with no CGPA stored.
- "Top N students" answered with fewer students (LIMIT counted rows): rejected.
- Display: 2 decimals, or 4 when 2 would make neighbouring values look equal.
  No LLM writes the numbers the user reads.
"""
import re

import pandas as pd
from sqlglot import exp

from app.agent.checks import columns_in
from app.agent.constants import MAX_ROWS
from app.agent.resolver import student_filter
from app.agent.runner import run_readonly

MIN_STUDENTS = 30


def tie_limit(tree):
    """For ORDER BY ... LIMIT n (n < MAX_ROWS): returns (tree with LIMIT n+1, n, order column)."""
    limit, order = tree.args.get("limit"), tree.args.get("order")
    if not isinstance(tree, exp.Select) or limit is None or order is None:
        return tree, None, None
    try:
        n = int(limit.expression.this)
    except (AttributeError, TypeError, ValueError):
        return tree, None, None
    if n >= MAX_ROWS:
        return tree, None, None
    return tree.limit(n + 1), n, order.expressions[0].this.alias_or_name


def is_empty_result(df):
    if df.empty:
        return True
    if len(df) == 1:
        vals = [v for v in df.iloc[0].tolist() if not isinstance(v, str)]
        return bool(vals) and any(pd.isna(v) for v in vals) and all(pd.isna(v) or v == 0 for v in vals)
    return False


def impossible_values(df):
    for col in df.columns:
        vals = pd.to_numeric(df[col], errors="coerce").dropna()
        if vals.empty:
            continue
        low = col.lower()
        if ("cgpa" in low or "sgpa" in low) and ((vals < 0) | (vals > 10)).any():
            return f"{col} has values outside 0-10"
        if any(k in low for k in ("pct", "percent", "rate")) and ((vals < 0) | (vals > 100)).any():
            return f"{col} has values outside 0-100"
    return None


def averaged_grade(tree):
    """'sgpa' or 'cgpa' if the query averages that column (from the parse tree), else None."""
    cols = set().union(*[columns_in(a) for a in tree.find_all(exp.Avg)]) if tree.find(exp.Avg) else set()
    return "sgpa" if "sgpa" in cols else "cgpa" if "cgpa" in cols else None


def _narrow(scope):
    narrow = {"batch_ids": scope["batch_ids"],
              "college_ids": [i for e in scope["colleges"] for i in e["ids"]],
              "branch_ids": [i for e in scope["branches"] for i in e["ids"]]}
    return student_filter({k: v for k, v in narrow.items() if v})


def scope_warnings(frame, scope, tree):
    """Data-quality notes for averages, from the resolved scope, independent of the LLM's SQL."""
    measure = averaged_grade(tree)
    if measure is None or scope["roll_numbers"] or scope["papers"]:
        return []
    where, params = _narrow(scope)
    out = []
    if measure == "sgpa" and scope["semesters"]:
        params["sems"] = scope["semesters"]
        row = run_readonly(f"SELECT COUNT(*) AS n, SUM(g.sgpa = 0) AS zeros FROM `StudentSgpa` g "
                           f"JOIN `Student` s ON s.id = g.student_id WHERE {where} "
                           f"AND CAST(g.semester AS UNSIGNED) IN :sems", params).iloc[0]
        n, zeros = int(row.n or 0), int(row.zeros or 0)
        if n and zeros / n >= 0.10:
            out.append(f"{zeros} of {n} students have SGPA 0 in this semester (failed, withheld or missing "
                       f"results). They are counted, which pulls the average down.")
    else:
        row = run_readonly(f"SELECT COUNT(*) AS total, COUNT(s.cgpa) AS n, SUM(s.cgpa IS NOT NULL AND EXISTS "
                           f"(SELECT 1 FROM `StudentSgpa` z WHERE z.student_id = s.id AND z.sgpa = 0)) AS zeros "
                           f"FROM `Student` s WHERE {where}", params).iloc[0]
        total, n, zeros = int(row.total or 0), int(row.n or 0), int(row.zeros or 0)
        if n and zeros / n >= 0.10:
            out.append(f"{zeros} of {n} students have at least one semester with SGPA 0 (failed, withheld or "
                       f"missing results). Those zeros are inside their CGPA, which pulls the average down.")
        if total and (total - n) / total >= 0.05:
            out.append(f"{total - n} of {total} students in this group have no CGPA stored and are left out.")
    if n and n < MIN_STUDENTS and not (scope["colleges"] and len(scope["colleges"]) > 1):
        out.insert(0, f"Only {n} students in this group, too few for a reliable number.")
    return out


def semesters_with_data(scope):
    where, params = _narrow(scope)
    df = run_readonly(f"SELECT DISTINCT CAST(g.semester AS UNSIGNED) AS sem FROM `StudentSgpa` g "
                      f"JOIN `Student` s ON s.id = g.student_id WHERE {where} ORDER BY sem", params)
    return [int(x) for x in df["sem"]]


COUNT_COLUMN = re.compile(r"students|attempts|count|number|total|rows|_above|_below|^n$|^n_", re.I)


def fmt_value(col, v, places=2):
    """Display only: counts as whole numbers, other numbers with 2 decimals (8.0 -> 8.00)."""
    if isinstance(v, float):
        if pd.isna(v):
            return "-"
        if (places == 0 or COUNT_COLUMN.search(col)) and v.is_integer():
            return str(int(v))
        return f"{v:.{max(places, 2)}f}"
    if v is None:
        return "-"
    return str(v)


def places_for(series):
    """2 decimals, or 4 when 2 would make neighbouring rows look equal (8.2434 and 8.2401 -> 8.24)."""
    vals = pd.to_numeric(series, errors="coerce")
    if vals.isna().all():
        return 2
    r = vals.round(2)
    return 4 if any(r.iloc[i] == r.iloc[i + 1] and vals.iloc[i] != vals.iloc[i + 1] for i in range(len(vals) - 1)) else 2


def _places(df, counts):
    return {c: 0 if c in counts else places_for(df[c]) for c in df.columns}


def is_compact(df):
    """One row with a few columns reads best as one line of text instead of a table."""
    return len(df) == 1 and len(df.columns) <= 4


def render(df, counts=()):
    """The answer text, rendered by code from the result. counts = COUNT(...) columns
    (from the parse tree): shown as whole numbers."""
    places = _places(df, counts)
    if is_compact(df):
        return " | ".join(f"{c}: {fmt_value(c, v, places[c])}" for c, v in df.iloc[0].items())
    return df.to_string(index=False, formatters={c: (lambda v, c=c: fmt_value(c, v, places[c])) for c in df.columns})


def table(df, counts=()):
    """The same values as render(), as {columns, rows} of display strings for the web page."""
    places = _places(df, counts)
    return {"columns": [str(c) for c in df.columns],
            "rows": [[fmt_value(c, v, places[c]) for c, v in row.items()] for _, row in df.iterrows()]}


def count_columns(tree):
    """Output columns computed with COUNT(...), read from the parse tree (not guessed from names)."""
    select = tree if isinstance(tree, exp.Select) else None
    return [p.alias_or_name for p in select.expressions if p.find(exp.Count)] if select is not None else []


def limit_of(tree):
    try:
        return int(tree.args["limit"].expression.this) if isinstance(tree, exp.Select) else None
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def entity_split(df, frame, limit):
    """'Top N students' answered with N rows but fewer than N students: LIMIT counted rows."""
    if not frame.n or limit != frame.n or len(df) < limit:
        return None
    col = next((c for c in ("roll_number", "student_id") if c in df.columns), None)
    if col is None or df[col].nunique() >= limit:
        return None
    return (f"the question asks for {limit} students, but LIMIT {limit} counted rows: the {limit} rows cover only "
            f"{df[col].nunique()} student(s). Pick the {limit} students first (a CTE with ORDER BY ... LIMIT {limit}, "
            f"or ROW_NUMBER() OVER (PARTITION BY student_id ...)), then add their details")


def small_rows_warning(df, counts):
    """In a breakdown or ranking, rows built on very few students are easy to over-read."""
    counts = [c for c in counts if c in df.columns]
    if len(df) < 2 or not counts:
        return None
    vals = pd.to_numeric(df[counts[0]], errors="coerce")
    small = df[vals < MIN_STUDENTS]
    if small.empty:
        return None
    label_col = next((c for c in df.columns if df[c].dtype == object), None)
    example = f" (e.g. {small.iloc[0][label_col]}: {fmt_value(counts[0], vals[small.index[0]])})" if label_col else ""
    return (f"{len(small)} of {len(df)} rows are based on fewer than {MIN_STUDENTS} {counts[0]}{example}, "
            "so treat them with care.")
