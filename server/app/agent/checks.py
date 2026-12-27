"""Validate (code): a real SQL parser, then the frame-SQL agreement check.

Pure functions over the sqlglot parse tree: no database, no LLM.

Parser check: exactly one SELECT; reads only the three views (plus its own
CTEs, which may not reuse a view's name); no dangerous functions (SLEEP,
BENCHMARK, LOAD_FILE...), no INTO; a LIMIT is added if missing.

Agreement check: every `=` / `IN` filter on a scope column, anywhere in the
query, must match the expected filters exactly: a missing filter, wrong values
or an extra filter is rejected and the reason goes back to the LLM.

Closing the ways around it: LIKE / ranges / comparisons on scope columns,
filters on college or branch NAME text, and "missing data in disguise" (a
column named after data the views don't have) are rejected.

Two maths checks, both from wrong answers seen in live runs: join fan-out
(AVG(cgpa) over a join with paper_results counts each student once per paper)
and LEAD/LAG over semester (jumps over missing semesters).
"""
import re

import sqlglot
from sqlglot import exp

from app.agent.constants import MAX_ROWS, VIEWS

BLOCKED_FUNCTIONS = {"SLEEP", "BENCHMARK", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK", "SYS_EXEC", "SYS_EVAL"}
SCOPE_COLUMNS = ("batch", "college_id", "branch_id", "semester", "paper", "roll_number", "grade", "exam",
                 "exam_type")
# `credits` is checked only when the scope sets it (theory or lab of one subject); otherwise the SQL may use it.
FILTER_COLUMNS = SCOPE_COLUMNS + ("credits",)


def check_sql(sql):
    """Returns (tree, None) or (None, reason)."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="mysql") if s is not None]
    except sqlglot.errors.ParseError as e:
        return None, f"could not parse the SQL ({str(e).splitlines()[0][:80]})"
    if len(statements) != 1:
        return None, ("only one statement is allowed. If the question asks for two lists, return both in ONE "
                      "result: UNION ALL of the two SELECTs with the same columns, plus a column that says which "
                      "list each row is from")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        return None, f"only SELECT is allowed (this is a {type(tree).__name__.upper()})"
    own = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    if own & set(VIEWS):
        return None, f"don't redefine the views ({', '.join(sorted(own & set(VIEWS)))})"
    bad = sorted({t.name for t in tree.find_all(exp.Table) if t.name.lower() not in set(VIEWS) | own})
    if bad:
        return None, f"only the views {', '.join(VIEWS)} can be read, not: {', '.join(bad)}"
    for f in tree.find_all(exp.Func):
        name = (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).upper()
        if name in BLOCKED_FUNCTIONS:
            return None, f"function not allowed: {name}"
    if tree.find(exp.Into):
        return None, "SELECT ... INTO is not allowed"
    if isinstance(tree, exp.Select) and tree.args.get("limit") is None:
        tree = tree.limit(MAX_ROWS)
    return tree, None


def literal_value(node):
    if isinstance(node, exp.Literal):
        return str(node.this)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        return "-" + str(node.this.this)
    return None


def sql_filters(tree):
    """{column: {values}} for every `col = literal` / `col IN (literals)` on a scope column."""
    found = {}
    for node in tree.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.EQ):
            pairs = [(node.left, node.right), (node.right, node.left)]
            for col, val in pairs:
                if isinstance(col, exp.Column) and col.name.lower() in FILTER_COLUMNS and literal_value(val) is not None:
                    found.setdefault(col.name.lower(), set()).add(literal_value(val))
        elif isinstance(node.this, exp.Column) and node.this.name.lower() in FILTER_COLUMNS:
            vals = [literal_value(v) for v in node.expressions]
            if vals and all(v is not None for v in vals):
                found.setdefault(node.this.name.lower(), set()).update(vals)
    return found


def expected_filters(scope):
    """The exact filter values the SQL must use, per view column (as strings)."""
    want = {}
    if scope["batch_years"] and not scope["all_batches"]:
        want["batch"] = set(scope["batch_years"])
    for col, kind in (("college_id", "colleges"), ("branch_id", "branches")):
        ids = {str(i) for e in scope[kind] for i in e["ids"]}
        if ids:
            want[col] = ids
    if scope["papers"]:
        want["paper"] = {e["name"] for e in scope["papers"]}
    if scope["semesters"]:
        want["semester"] = {str(s) for s in scope["semesters"]}
    if scope["roll_numbers"]:
        want["roll_number"] = set(scope["roll_numbers"])
    for col, key in (("grade", "grades"), ("exam", "exams"), ("exam_type", "exam_types")):
        if scope.get(key):
            want[col] = set(scope[key])
    if scope.get("credits"):
        want["credits"] = {str(c) for c in scope["credits"]}
    return want


def agreement_errors(tree, scope):
    want, got = expected_filters(scope), sql_filters(tree)
    errors = []
    for col in FILTER_COLUMNS:
        w, g = want.get(col), got.get(col)
        if w and not g:
            errors.append(f"the question is about {col} {sorted(w)}, but the SQL doesn't filter {col}")
        elif w and g != w:
            errors.append(f"the SQL filters {col} {sorted(g)}, but the question means {col} {sorted(w)}")
        elif g and not w and col in SCOPE_COLUMNS:
            errors.append(f"the SQL filters {col} {sorted(g)}, but the question doesn't limit {col}")
    return errors


def basis_errors(tree, frame):
    """A per-student pass % must take each student's result first (GROUP BY student_id); a per-attempt
    one must not. Catches the SQL computing the other meaning of 'pass percentage'."""
    if frame.measure != "pass_rate" or not frame.pass_basis:
        return []
    per_student = any(c.name.lower() == "student_id" for g in tree.find_all(exp.Group) for c in g.find_all(exp.Column))
    if frame.pass_basis == "per_student" and not per_student:
        return ["a per-student pass % must first take MIN(passed) per student_id (GROUP BY student_id), "
                "then the % of students"]
    if frame.pass_basis == "per_attempt" and per_student:
        return ["a per-attempt pass % averages passed over paper_results rows; don't group by student_id first"]
    return []


def loose_filter_errors(tree):
    """A scope column filtered by LIKE, a range or a comparison with a literal ('batch >= 2022',
    "exam LIKE '%2023%'") would slip past the agreement check, which reads = and IN."""
    bad = set()
    for node in tree.find_all(exp.Like, exp.ILike, exp.RegexpLike, exp.Between):
        if isinstance(node.this, exp.Column) and node.this.name.lower() in SCOPE_COLUMNS:
            bad.add(node.this.name.lower())
    for node in tree.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE):
        for col, val in ((node.left, node.right), (node.right, node.left)):
            if isinstance(col, exp.Column) and col.name.lower() in SCOPE_COLUMNS and literal_value(val) is not None:
                bad.add(col.name.lower())
    return [f"filter {c} only with = or IN and the exact values given (no LIKE, ranges or comparisons)"
            for c in sorted(bad)]


# Data the views don't have. A result column or grouping NAMED like one of these is another column in
# disguise (seen live: "s.roll_number AS section"), so the query is rejected and the model is told to say
# NOT_AVAILABLE. Like every word list here, it can only reject; a name it misses changes nothing.
MISSING_DATA = {"section": "sections", "sections": "sections", "gender": "gender", "sex": "gender",
                "female": "gender", "male": "gender", "girls": "gender", "boys": "gender",
                "attendance": "attendance", "fee": "fees", "fees": "fees", "date": "dates", "dates": "dates",
                "declared": "result dates", "declaration": "result dates", "age": "age", "dob": "age",
                "category": "category", "caste": "category", "address": "contact details",
                "phone": "contact details", "email": "contact details"}
NAME_COLUMNS = ("college", "branch")                 # filter these by college_id / branch_id instead


def missing_data_errors(tree):
    names = {c.lower() for s in tree.find_all(exp.Select) for c in s.named_selects}
    names |= {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
    errors = []
    for name in sorted(names):
        what = next((MISSING_DATA[t] for t in re.split(r"[^a-z0-9]+", name) if t in MISSING_DATA), None)
        if what:
            errors.append(f"the views have no {what}, so '{name}' would be another column under a false name. "
                          f"If the question needs {what}, reply exactly NOT_AVAILABLE: {what}")
    return errors


def name_filter_errors(tree):
    """A filter on the college / branch NAME text isn't covered by the agreement check (which reads the
    ids), so it could narrow or move the group unseen."""
    cols = set()
    for node in tree.find_all(exp.EQ, exp.NEQ, exp.Like, exp.ILike):      # name compared with typed text
        for col, val in ((node.this, node.args.get("expression")), (node.args.get("expression"), node.this)):
            if isinstance(col, exp.Column) and col.name.lower() in NAME_COLUMNS and literal_value(val) is not None:
                cols.add(col.name.lower())
    for node in tree.find_all(exp.In):
        if (isinstance(node.this, exp.Column) and node.this.name.lower() in NAME_COLUMNS
                and any(literal_value(v) is not None for v in node.expressions)):
            cols.add(node.this.name.lower())
    return [f"don't filter by {c} name; the {c}_id filter you were given already selects it" for c in sorted(cols)]


def columns_in(node):
    return {c.name.lower() for c in node.find_all(exp.Column)}


# Row counts per student: students 1, semester_gpa 1 per semester, paper_results 1 per paper.
MANY_ROWS = {"semester_gpa": {"semester"}, "paper_results": {"paper", "paper_id", "paper_code"}}
ONE_PER = {"cgpa": "students", "sgpa": "semester_gpa"}          # where an unqualified column lives


def direct_views(select):
    """{alias: view} for the views in this SELECT's own FROM / JOINs (not in its subqueries or CTEs)."""
    nodes = [select.args.get("from_") or select.args.get("from")] + list(select.args.get("joins") or [])
    tables = [n.this for n in nodes if n is not None and isinstance(n.this, exp.Table)]
    return {t.alias_or_name.lower(): t.name.lower() for t in tables if t.name.lower() in VIEWS}


def fanout_errors(tree):
    """Seen live: AVG(s.cgpa) over students JOIN paper_results counts each student once per PAPER
    (7.72 instead of 7.66). An aggregate of a per-student value (or a per-semester value) in a SELECT
    that also joins a view with several rows per student, unless the SELECT groups or filters back to
    one row per student (GROUP BY student, or one semester / one paper)."""
    errors = []
    for select in tree.find_all(exp.Select):
        views = direct_views(select)
        group = columns_in(select.args["group"]) if select.args.get("group") else set()
        if group & {"student_id", "roll_number"}:
            continue
        where = sql_filters(select.args["where"]) if select.args.get("where") else {}
        many = {v for v in views.values() if v in MANY_ROWS
                and not (group & MANY_ROWS[v]) and not any(len(where.get(c, ())) == 1 for c in MANY_ROWS[v])}
        if not many:
            continue
        for agg in select.find_all(exp.Avg, exp.Sum, exp.Count):
            if agg.find_ancestor(exp.Select) is not select or isinstance(agg.this, (exp.Distinct, exp.Star)):
                continue
            for col in agg.find_all(exp.Column):
                view = views.get(col.table.lower()) if col.table else ONE_PER.get(col.name.lower())
                if view == "students":
                    finer = many - {view}
                elif view == "semester_gpa":
                    finer = many & {"paper_results"}
                else:
                    finer = set()
                if view and finer:
                    errors.append(f"{agg.sql(dialect='mysql')} counts each {'student' if view == 'students' else 'semester'} "
                                  f"once per row of {sorted(finer)[0]} (several rows per student). Compute it in its "
                                  f"own CTE over {view} alone, or use COUNT(DISTINCT ...)")
                    break
    return list(dict.fromkeys(errors))


def gap_errors(tree):
    """Seen live: LEAD(sgpa) OVER (ORDER BY semester) jumps over a missing semester, so 'improved in
    every semester' compared semester 1 with semester 3 (946 instead of 531)."""
    for w in tree.find_all(exp.Window):
        if type(w.this).__name__ in ("Lead", "Lag") and w.args.get("order") is not None \
                and "semester" in columns_in(w.args["order"]):
            return ["LEAD/LAG over semester jumps over missing semesters (some students have gaps), so it "
                    "compares semesters that aren't adjacent. Put each semester in its own column "
                    "(MAX(CASE WHEN semester = 1 THEN sgpa END) AS sem1, ...) per student and require the ones needed"]
    return []


def strip_display_rounding(tree):
    """ROUND is for display. Removed from outputs and ORDER BY, so sorting, the tie probe and the checks
    use exact values. ROUND inside WHERE / HAVING changes which rows count, so it stays."""
    removed = 0
    for select in list(tree.find_all(exp.Select)):
        for proj in list(select.expressions):
            target = proj.this if isinstance(proj, exp.Alias) else proj
            if isinstance(target, exp.Round):
                target.replace(target.this)
                removed += 1
    for ordered in list(tree.find_all(exp.Ordered)):
        if isinstance(ordered.this, exp.Round):
            ordered.this.replace(ordered.this.this)
            removed += 1
    return tree, removed


GRADE_COLUMNS = {"cgpa", "sgpa", "total_marks", "internal_marks", "external_marks", "grade_point", "credits"}
PAPER_COLUMNS = {"paper", "paper_code", "paper_id"}


def computes_pass_rate(tree):
    """A pass RATE: an aggregate over `passed`, plus an average or a division that isn't over grades.
    (Listing students with a backlog aggregates `passed` but computes no rate.)"""
    if not any("passed" in columns_in(a) for a in tree.find_all(exp.Avg, exp.Sum, exp.Min, exp.Max)):
        return False
    return any(not columns_in(node) & GRADE_COLUMNS for node in tree.find_all(exp.Avg, exp.Div))


def grouped_by(tree, columns):
    return any(columns_in(g) & columns for g in tree.find_all(exp.Group))


def basis_unclear(tree, frame, scope):
    """Per-attempt and per-student pass rates differ only when a rate spans several papers."""
    return (not frame.pass_basis and not scope["papers"] and computes_pass_rate(tree)
            and not grouped_by(tree, PAPER_COLUMNS))


def averages_results(tree):
    """The query averages grades or marks, or computes a pass rate."""
    return computes_pass_rate(tree) or any(columns_in(a) & GRADE_COLUMNS for a in tree.find_all(exp.Avg))


def ranks_students(tree):
    """A list of students ordered by a grade or marks column, or picked by MAX / MIN of one."""
    if not isinstance(tree, exp.Select) or not {c.lower() for c in tree.named_selects} & {"roll_number", "student_id", "name"}:
        return False
    if any(columns_in(m) & GRADE_COLUMNS for m in tree.find_all(exp.Max, exp.Min)):
        return True
    order = tree.args.get("order")
    if order is None:
        return False
    used = columns_in(order.expressions[0])
    for proj in tree.expressions:
        if isinstance(proj, exp.Alias) and proj.alias.lower() in used:
            used = used | columns_in(proj)
    return bool(used & GRADE_COLUMNS)


def batch_unclear(tree, frame, scope):
    """'Who are the toppers?': batches are at different stages (one semester done or eight), so a ranking of
    students over all of them has to be the user's choice, not a default."""
    if scope["batch_years"] or scope["all_batches"] or scope["roll_numbers"] or scope.get("exams"):
        return False
    if frame.threshold is not None or not ranks_students(tree):
        return False
    per_batch = any("batch" in columns_in(g) for g in tree.find_all(exp.Group)) or any(
        "batch" in columns_in(p) for w in tree.find_all(exp.Window) for p in w.args.get("partition_by") or [])
    return not per_batch


def outcome_errors(tree, frame):
    """Seen live: 'what percent were fails' answered with AVG(passed), the pass rate (97.19 for 2.81)."""
    if frame.outcome != "fail" or not computes_pass_rate(tree):
        return []
    inverted = any("passed" in columns_in(n) for n in tree.find_all(exp.Sub, exp.Not, exp.NEQ, exp.LT)) or any(
        "passed" in columns_in(n) and "0" in (literal_value(n.left), literal_value(n.right))
        for n in tree.find_all(exp.EQ))
    return [] if inverted else ["the user asks for the share that FAILED, but AVG(passed) is the share that passed: "
                                "use 100 * AVG(1 - r.passed) AS fail_pct"]


FAIL_NAME = re.compile(r"fail|backlog|not_passed", re.I)


def fail_count_errors(tree):
    """Seen live: COUNT(*) AS failures with no passed = 0 anywhere, which counts every result (11,975 for 996)."""
    errors = []
    for select in tree.find_all(exp.Select):
        where = select.args.get("where")
        if where is not None and columns_in(where) & {"passed", "grade", "grade_point"}:
            continue
        for proj in select.expressions:
            if (isinstance(proj, exp.Alias) and FAIL_NAME.search(proj.alias)
                    and any(isinstance(c.this, exp.Star) for c in proj.find_all(exp.Count))
                    and direct_views(select).keys() and not columns_in(proj) & {"passed", "grade", "grade_point"}):
                errors.append(f"COUNT(*) AS {proj.alias} counts every result, not the failed ones: use SUM(1 - r.passed), "
                              "or filter r.passed = 0")
    return errors


def output_errors(tree, scope):
    names = {c.lower() for c in getattr(tree, "named_selects", [])}
    if len(scope["roll_numbers"]) > 1 and "roll_number" not in names:
        return ["the question names several students: include roll_number in the output so each row says whose it is"]
    return []


def validation_errors(tree, frame, scope):
    """Every check that rejects a parsed query, in one list (empty = accepted)."""
    return (missing_data_errors(tree) + loose_filter_errors(tree) + name_filter_errors(tree)
            + agreement_errors(tree, scope) + basis_errors(tree, frame) + outcome_errors(tree, frame) + fail_count_errors(tree)
            + output_errors(tree, scope)
            + fanout_errors(tree) + gap_errors(tree))
