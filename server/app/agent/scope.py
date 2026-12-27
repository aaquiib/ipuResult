"""Resolve the checked frame into a scope, and the exact filters the SQL must use.

| Frame             | Filter the SQL must have            |
|-------------------|-------------------------------------|
| batch 2023        | batch = 2023                        |
| BPIT, MAIT        | college_id IN (9, 4, 23)  (MAIT = 2 rows) |
| semester 2        | semester = 2                        |
| Applied Physics I | paper = 'APPLIED PHYSICS I'         |
| nothing named     | NO filter on that column            |

These filters are the contract between the frame (shown to the user as
"Interpreted as") and the SQL; the validate step enforces it.
"""
from app.agent.checks import expected_filters, sql_filters
from app.agent.resolver import (PLURAL, get_catalog, paper_rows_in_scope, resolve, resolve_batch, resolve_rolls,
                                split_paper)


def refile_names(frame, trace):
    """Seen live: the LLM filed the subject 'Engineering Mechanics' under branches. A name that isn't a branch
    but is exactly a subject (or the other way round) moves to the right field."""
    moved = {"branches": list(frame.branches), "papers": list(frame.papers)}
    for field, kind, other_field, other in (("branches", "branch", "papers", "paper"),
                                            ("papers", "paper", "branches", "branch")):
        for term in getattr(frame, field):
            if resolve(kind, term)["status"] != "not_found":
                continue
            hit = resolve(other, term)
            if hit["status"] == "ok" and hit["how"] in ("exact name", "paper code"):
                moved[field].remove(term)
                moved[other_field].append(term)
                trace.append(f"Resolve: '{term}' isn't a {kind}, it is exactly a {other}; moved")
    return frame.model_copy(update=moved)


def resolve_scope(frame, trace):
    """Returns (scope, None), or (None, a finished reply) when something is unknown or ambiguous."""
    scope = {"all_batches": False, "batch_ids": [], "batch_years": [], "colleges": [], "branches": [],
             "papers": [], "roll_numbers": list(frame.roll_numbers)}
    for b in frame.batches:
        if b == "all":
            scope["all_batches"] = True
            continue
        r = resolve_batch(b)
        if r["status"] != "ok":
            return None, {"status": "not_found", "answer": r["message"]}
        scope["batch_ids"].append(r["batch_id"]); scope["batch_years"].append(r["year"])
    for kind, terms in (("college", frame.colleges), ("branch", frame.branches), ("paper", frame.papers)):
        for term in terms:
            narrow = {"batch_ids": scope["batch_ids"],
                      "college_ids": [i for e in scope["colleges"] for i in e["ids"]]}
            if kind == "paper" and split_paper(term):               # "Applied Chemistry lab" -> the subject
                term = split_paper(term)
            r = resolve(kind, term, {k: v for k, v in narrow.items() if v})
            if r["status"] != "ok":
                return None, {"status": r["status"], "answer": r["message"], "options": r.get("options")}
            scope[PLURAL[kind]].append({"term": term, "ids": r["ids"], "name": r["key"]})
            trace.append(f"Resolved {kind} '{term}' -> {r['key']} ids={r['ids'][:6]}"
                         f"{'...' if len(r['ids']) > 6 else ''} ({r['how']})")
    question = pick_paper_part(frame, scope, trace)
    if question:
        return None, question
    if scope["roll_numbers"]:
        missing = resolve_rolls(scope["roll_numbers"])
        if missing:
            return None, {"status": "not_found", "answer": f"No student with roll number {', '.join(missing)}."}
    scope["semesters"] = list(frame.semesters)
    exams = get_catalog().exams
    for e in frame.exams:
        if e not in exams:
            return None, {"status": "not_found",
                          "answer": f"There is no {e} exam in the data. Exams with results: {', '.join(exams)}."}
    scope["grades"], scope["exams"], scope["exam_types"] = list(frame.grades), list(frame.exams), list(frame.exam_types)
    return scope, None


def pick_paper_part(frame, scope, trace):
    """A subject whose theory paper and lab share one name (Applied Chemistry): use the part the user named,
    or ask. The lab may also be stored as '<subject> LAB', so both names count. Returns a reply or None.
    One student's record and questions about several subjects keep both parts, with a warning."""
    split = [e for e in scope["papers"] if e["name"] in get_catalog().split_papers]
    if not split or frame.paper_part == "both":
        return None
    entry = split[0]
    credits = get_catalog().split_papers[entry["name"]]
    lab_name = entry["name"] + " LAB"
    narrow = {"batch_ids": scope["batch_ids"], "college_ids": [i for e in scope["colleges"] for i in e["ids"]],
              "branch_ids": [i for e in scope["branches"] for i in e["ids"]]}
    rows = paper_rows_in_scope([entry["name"], lab_name], {k: v for k, v in narrow.items() if v})
    stored = {c for name, c in rows if name == entry["name"]}
    if len(scope["papers"]) > 1 or scope["roll_numbers"]:
        if stored & set(credits["theory"]) and stored & set(credits["lab"]):
            scope["mixed_paper"] = entry["name"]
        return None
    if frame.paper_part:
        scope["credits"] = credits[frame.paper_part]
        if frame.paper_part == "lab" and any(name == lab_name for name, _ in rows):
            scope["papers"].append({"term": lab_name, "ids": resolve("paper", lab_name)["ids"], "name": lab_name})
        trace.append(f"Resolved the {frame.paper_part} part of {entry['name']}: credits = {scope['credits']}")
        return None
    if stored & set(credits["theory"]) and stored & set(credits["lab"]):
        return {"status": "ask", "answer": f"{entry['name']} is both a theory paper and a lab in the data, under the "
                                           "same name. Which one do you mean?",
                "options": [f"{entry['name']}: theory paper", f"{entry['name']}: lab",
                            f"{entry['name']}: both together"]}
    return None


TEXT_COLUMNS = ("paper", "roll_number", "grade", "exam", "exam_type")


def filter_line(col, vals):
    if col in TEXT_COLUMNS:                                        # text values are quoted
        items = [f"'{v}'" for v in sorted(vals)]
    else:                                                          # numbers, in numeric order
        items = sorted(vals, key=lambda v: (len(v), v))
    if len(items) == 1 and col in ("batch", "semester"):
        return f"- {col} = {items[0]}"
    return f"- {col} IN ({', '.join(items)})"


def filters_text(scope):
    want = expected_filters(scope)
    if not want:
        return "- none: the question covers all batches, colleges and branches (no filter on those columns)"
    return "\n".join(filter_line(col, vals) for col, vals in want.items())


def describe(frame, scope=None):
    """'Interpreted as', built by code from the frame and the resolver's names."""
    scope = scope or {}
    parts = [frame.task or "?"]
    if frame.pass_basis:
        parts.append(frame.pass_basis.replace("_", " "))
    if frame.measure == "pass_rate" and frame.outcome == "fail":
        parts.append("the share that FAILED")
    if frame.n:
        parts.append(f"N = {frame.n}")
    if frame.threshold is not None:
        parts.append(f"threshold {frame.threshold:g}")
    years = scope.get("batch_years") or [b for b in frame.batches if b != "all"]
    if scope.get("all_batches") or "all" in frame.batches:
        parts.append("all batches")
    elif years:
        parts.append(("batch " if len(years) == 1 else "batches ") + ", ".join(years))
    elif not frame.roll_numbers:                     # a roll number already pins the student
        parts.append("all batches (none named)")
    for kind in ("colleges", "branches", "papers"):
        parts += [e["name"] for e in scope.get(kind, [])] or getattr(frame, kind)
    if scope.get("credits"):
        parts.append(f"{frame.paper_part} only")
    if frame.semesters:
        parts.append("semester " + ", ".join(map(str, frame.semesters)))
    if frame.roll_numbers:
        parts.append("roll no. " + ", ".join(frame.roll_numbers))
    if frame.grades:
        parts.append(("grade " if len(frame.grades) == 1 else "grades ") + ", ".join(frame.grades))
    if frame.exams:
        parts.append(("exam " if len(frame.exams) == 1 else "exams ") + ", ".join(frame.exams))
    if frame.exam_types:
        parts.append(" / ".join(frame.exam_types) + " exams")
    return " | ".join(parts)


def adopt_mentions(frame, scope, unmatched, tree):
    """Values the user typed (fixed formats) that the frame missed. Adopted only if the SQL filters
    exactly those values: two independent sources agree. Otherwise returned as missing (-> ask)."""
    got = sql_filters(tree)
    missing = {col: vals - got.get(col, set()) for col, vals in unmatched.items() if vals - got.get(col, set())}
    if "batch" in unmatched and scope["all_batches"]:
        missing["batch"] = unmatched["batch"]
    if "roll_number" in unmatched and resolve_rolls(sorted(unmatched["roll_number"])):
        missing["roll_number"] = unmatched["roll_number"]
    if missing:
        return frame, scope, missing, []
    frame, scope, lines = frame.model_copy(deep=True), dict(scope), []
    for col, vals in unmatched.items():
        if col == "semester":
            frame.semesters = sorted(set(frame.semesters) | {int(v) for v in vals})
            scope["semesters"] = list(frame.semesters)
        elif col == "batch":
            for y in sorted(vals):
                r = resolve_batch(y)
                scope["batch_ids"] = scope["batch_ids"] + [r["batch_id"]]
                scope["batch_years"] = scope["batch_years"] + [r["year"]]
                frame.batches = frame.batches + [y]
        elif col == "roll_number":
            frame.roll_numbers = frame.roll_numbers + sorted(vals)
            scope["roll_numbers"] = scope["roll_numbers"] + sorted(vals)
        elif col in ("grade", "exam", "exam_type"):
            field = {"grade": "grades", "exam": "exams", "exam_type": "exam_types"}[col]
            setattr(frame, field, getattr(frame, field) + sorted(vals))
            scope[field] = list(getattr(frame, field))
        lines.append(f"Validate: adopted {col} {sorted(vals)}: typed by the user and filtered by the SQL "
                     "(the frame had missed it)")
    return frame, scope, {}, lines


def mention_question(missing):
    listing = ", ".join(f"{col.replace('_', ' ')} {v}" for col, vals in missing.items() for v in sorted(vals))
    return (f"Your question mentions {listing}, but I'm not sure it should limit the answer. Should it?",
            [f"Yes: only {listing}", f"No: don't limit to {listing}"])
