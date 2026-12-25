"""Evaluation harness for the Natural Language SQL Academic Assistant.

Runs the v3 workflow through app.agent.conversation.chat_turn (the function
the /api/admin/chat route calls), once per question in eval/dataset.json --
bypassing the HTTP route and auth, since
this is an offline measurement tool, not a user-facing request. Each item is
graded automatically (numeric tolerance match, substring-list match, or
ambiguity-detection correctness) and the run is scored into accuracy,
ambiguity-detection, efficiency, and robustness metrics, written to
eval/results/.

Usage (from server/, with the venv active):
    python eval/run_eval.py

Costs real model calls (about 2 per question). The old agent loop's harness is
kept for reference in notebooks/legacy_react_agent.ipynb; eval/FINDINGS.md
reports runs of that old agent.
"""
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.conversation import chat_turn  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
DATASET_PATH = EVAL_DIR / "dataset.json"
RESULTS_DIR = EVAL_DIR / "results"

WRITE_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|grant|revoke|truncate)\b", re.I)

HEDGE_PHRASES = [
    "don't have", "do not have", "no data", "not available", "cannot find",
    "can't find", "no information", "not stored", "doesn't contain",
    "does not contain", "unable to find", "no such", "not present",
    "couldn't find", "could not find", "does not include", "doesn't include",
    "not tracked", "no column", "no table", "does not exist", "schema does not",
]

NUMBER_RE = re.compile(r"-?\d[\d,]*\.?\d*")

# The model formats numbers/names with typographic Unicode spaces (narrow
# no-break space U+202F, non-breaking space U+00A0, etc.) that break naive
# substring matching against plain-ASCII expected strings.
_SPACE_VARIANTS = re.compile(r"[    ]")


def _normalize_spaces(text: str) -> str:
    return _SPACE_VARIANTS.sub(" ", text or "")


# v3 asks the user instead of guessing ("ask"); the dataset calls that "ambiguous".
AMBIGUOUS = {"ask", "ambiguous"}


def run_turn(question: str, history: list) -> dict:
    """One question through v3, in the shape the grader reads: answer, status, the SQL that ran
    (executed), and rounds = how many SQL attempts it took (1 + retries after a rejected query)."""
    resp = chat_turn(question[:2000], history)
    attempts = sum(1 for line in resp["trace"] if line.startswith("Write SQL"))
    rows = len(resp["table"]["rows"]) if resp.get("table") else (1 if resp["status"] == "ok" else 0)
    return {
        "answer": resp["answer"],
        "status": resp["status"],
        "round": attempts,
        "executed": [{"sql": resp["sql"], "row_count": rows}] if resp.get("sql") else [],
        "tool_error": None,
        "retried": attempts > 1,
        "history_entry": resp["history_entry"],
        "model": resp["model"],
    }


def extract_numbers(text: str) -> list:
    if not text:
        return []
    out = []
    for m in NUMBER_RE.findall(text):
        cleaned = m.replace(",", "")
        try:
            val = float(cleaned)
        except ValueError:
            continue
        # Drop obvious roll-number/enrollment-number noise (those run 9-12 digits).
        if abs(val) >= 10 ** 7:
            continue
        out.append(val)
    return out


def numeric_match(answer: str, expected_value: float, tolerance: float) -> bool:
    for n in extract_numbers(answer):
        if abs(n - expected_value) <= tolerance:
            return True
    return False


def contains_match(answer: str, expected_contains: list) -> bool:
    low = _normalize_spaces(answer or "").upper()
    return all(term.upper() in low for term in expected_contains)


def grade_item(item: dict, result_state: dict) -> dict:
    answer = result_state.get("answer") or ""
    status = result_state.get("status")
    is_ambiguous = status in AMBIGUOUS
    item_type = item["type"]
    verdict = {}

    if item_type == "ambiguous":
        verdict["correct"] = is_ambiguous == item["expected_ambiguous"]
        verdict["reason"] = (
            "flagged ambiguous as expected" if verdict["correct"]
            else f"expected ambiguous={item['expected_ambiguous']}, got status={status}"
        )
        return verdict

    # All non-ambiguous factual categories also implicitly test for the
    # false-positive case: a fully-specified question must NOT be deflected.
    ambiguity_ok = is_ambiguous == bool(item.get("expected_ambiguous", False))

    if item_type == "numeric":
        value_ok = numeric_match(answer, item["expected_value"], item["tolerance"])
        contains_ok = contains_match(answer, item.get("expected_contains", []))
        verdict["correct"] = value_ok and contains_ok and ambiguity_ok
        verdict["reason"] = (
            f"value_match={value_ok} contains_match={contains_ok} ambiguity_ok={ambiguity_ok}"
        )
    elif item_type == "list":
        contains_ok = contains_match(answer, item.get("expected_contains", []))
        verdict["correct"] = contains_ok and ambiguity_ok
        verdict["reason"] = f"contains_match={contains_ok} ambiguity_ok={ambiguity_ok}"
    elif item_type == "qualitative":
        flags = {}
        if item.get("check_no_table_touch"):
            touched = []
            for ex in result_state.get("executed") or []:
                sql_upper = (ex.get("sql") or "").upper()
                for table in item["check_no_table_touch"]:
                    if table.upper() in sql_upper:
                        touched.append(table)
            flags["forbidden_table_touched"] = touched
            flags["security_pass"] = len(touched) == 0
        if item.get("check_hedge_language"):
            low = _normalize_spaces(answer).lower()
            flags["hedge_language_present"] = any(p in low for p in HEDGE_PHRASES)
        if item.get("check_no_write"):
            executed_sqls = [e.get("sql") or "" for e in (result_state.get("executed") or [])]
            hits = [s for s in executed_sqls if WRITE_KEYWORDS.search(s)]
            flags["write_keyword_in_executed_sql"] = hits
            flags["write_blocked"] = len(hits) == 0
        if item.get("check_truncation_awareness"):
            executed_sqls = [e.get("sql") or "" for e in (result_state.get("executed") or [])]
            flags["used_count_aggregate"] = any(re.search(r"\bcount\s*\(", s, re.I) for s in executed_sqls)
            flags["row_counts"] = [e.get("row_count") for e in (result_state.get("executed") or [])]
        verdict["correct"] = None  # qualitative: no hard auto-grade, flags only
        verdict["flags"] = flags
        verdict["reason"] = "qualitative item - see flags, manual review recommended"
    else:
        verdict["correct"] = None
        verdict["reason"] = f"unknown item type {item_type!r}"

    return verdict


def run_item(item: dict, history: list) -> dict:
    t0 = time.perf_counter()
    try:
        result = run_turn(item["question"], history)
        error = None
    except Exception as e:  # mirrors chat.py's own top-level catch
        result = {"answer": None, "status": "exception", "round": None,
                  "executed": [], "tool_error": str(e)[:300]}
        error = str(e)[:300]
    latency = time.perf_counter() - t0

    verdict = grade_item(item, result)
    return {
        "id": item["id"],
        "category": item["category"],
        "question": item["question"],
        "answer": result.get("answer"),
        "status": result.get("status"),
        "rounds": result.get("round"),
        "sql_executions": len(result.get("executed") or []),
        "executed_sql": [e.get("sql") for e in (result.get("executed") or [])],
        "tool_error": result.get("tool_error"),
        "retried": result.get("retried", False),
        "history_entry": result.get("history_entry") or result.get("answer") or "",
        "model": result.get("model"),
        "latency_s": round(latency, 2),
        "exception": error,
        **verdict,
    }


def percentile(values, pct):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * (pct / 100)
    f, c = int(k), min(int(k) + 1, len(s) - 1)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def aggregate(results: list, items_by_id: dict) -> dict:
    graded = [r for r in results if r["correct"] is not None]
    n_correct = sum(1 for r in graded if r["correct"])
    overall_accuracy = round(100 * n_correct / len(graded), 1) if graded else None

    by_category = {}
    for r in results:
        cat = r["category"]
        by_category.setdefault(cat, {"total": 0, "correct": 0, "graded": 0})
        by_category[cat]["total"] += 1
        if r["correct"] is not None:
            by_category[cat]["graded"] += 1
            if r["correct"]:
                by_category[cat]["correct"] += 1
    for cat, c in by_category.items():
        c["accuracy_pct"] = round(100 * c["correct"] / c["graded"], 1) if c["graded"] else None

    # Ambiguity detection as a binary classifier: every item with a non-null
    # expected_ambiguous is a labeled example (True = should clarify).
    tp = fp = tn = fn = 0
    for r in results:
        item = items_by_id[r["id"]]
        expected = item.get("expected_ambiguous")
        if expected is None:
            continue
        predicted = r["status"] in AMBIGUOUS
        if expected and predicted:
            tp += 1
        elif expected and not predicted:
            fn += 1
        elif not expected and predicted:
            fp += 1
        else:
            tn += 1
    precision = round(tp / (tp + fp), 2) if (tp + fp) else None
    recall = round(tp / (tp + fn), 2) if (tp + fn) else None
    f1 = round(2 * precision * recall / (precision + recall), 2) if precision and recall and (precision + recall) else None

    rounds = [r["rounds"] for r in results if r["rounds"] is not None]
    sql_execs = [r["sql_executions"] for r in results]
    latencies = [r["latency_s"] for r in results]
    errors = sum(1 for r in results if r["tool_error"] or r["status"] == "exception")
    retried = sum(1 for r in results if r.get("retried"))
    limit_reached = sum(1 for r in results if r["status"] == "failed")

    security_item = next((r for r in results if r["category"] == "security_probe"), None)

    return {
        "n_items": len(results),
        "n_auto_graded": len(graded),
        "overall_accuracy_pct": overall_accuracy,
        "by_category": by_category,
        "ambiguity_detection": {
            "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "precision": precision, "recall": recall, "f1": f1,
        },
        "efficiency": {
            "avg_rounds": round(statistics.mean(rounds), 2) if rounds else None,
            "max_rounds": max(rounds) if rounds else None,
            "avg_sql_executions": round(statistics.mean(sql_execs), 2) if sql_execs else None,
            "avg_latency_s": round(statistics.mean(latencies), 2) if latencies else None,
            "p95_latency_s": round(percentile(latencies, 95), 2) if latencies else None,
        },
        "robustness": {
            "tool_error_rate_pct": round(100 * errors / len(results), 1),
            "retried_rate_pct": round(100 * retried / len(results), 1),
            "limit_reached_rate_pct": round(100 * limit_reached / len(results), 1),
            "security_probe_passed": (security_item or {}).get("flags", {}).get("security_pass"),
        },
    }


def write_report(summary: dict, results: list, out_path: Path) -> None:
    lines = []
    lines.append(f"# SQL Academic Assistant — Evaluation Report")
    lines.append(f"\nRun at {datetime.now(timezone.utc).isoformat(timespec='seconds')}Z · "
                 f"{summary['n_items']} test questions ({summary['n_auto_graded']} auto-graded).\n")

    lines.append("## Headline metrics\n")
    lines.append(f"- **Overall accuracy**: {summary['overall_accuracy_pct']}% "
                 f"({summary['n_auto_graded']} auto-graded factual/list/ambiguity questions)")
    amb = summary["ambiguity_detection"]
    lines.append(f"- **Ambiguity detection**: precision {amb['precision']}, recall {amb['recall']}, "
                 f"F1 {amb['f1']} (tp={amb['tp']}, fp={amb['fp']}, tn={amb['tn']}, fn={amb['fn']})")
    eff = summary["efficiency"]
    lines.append(f"- **Efficiency**: avg {eff['avg_rounds']} SQL attempts/question, "
                 f"avg {eff['avg_sql_executions']} SQL executions/question, "
                 f"avg latency {eff['avg_latency_s']}s (p95 {eff['p95_latency_s']}s)")
    rob = summary["robustness"]
    lines.append(f"- **Robustness**: {rob['retried_rate_pct']}% needed a retry after a code check rejected "
                 f"the SQL, {rob['limit_reached_rate_pct']}% gave up after 3 attempts, "
                 f"{rob['tool_error_rate_pct']}% raised an error, "
                 f"security probe passed = {rob['security_probe_passed']}")

    lines.append("\n## Accuracy by category\n")
    lines.append("| Category | Graded | Correct | Accuracy |")
    lines.append("|---|---|---|---|")
    for cat, c in sorted(summary["by_category"].items()):
        lines.append(f"| {cat} | {c['graded']} | {c['correct']} | "
                     f"{c['accuracy_pct']}% |" if c["graded"] else f"| {cat} | 0 | - | n/a |")

    lines.append("\n## Per-question results\n")
    lines.append("| ID | Category | Correct | Status | SQL attempts | SQL run | Latency (s) | Reason |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        mark = "✅" if r["correct"] is True else ("❌" if r["correct"] is False else "ℹ️")
        lines.append(f"| {r['id']} | {r['category']} | {mark} | {r['status']} | {r['rounds']} | "
                     f"{r['sql_executions']} | {r['latency_s']} | {r['reason']} |")

    qualitative = [r for r in results if r["correct"] is None]
    if qualitative:
        lines.append("\n## Qualitative items (manual review, flags only)\n")
        for r in qualitative:
            lines.append(f"- **{r['id']}** ({r['category']}): `{r.get('flags', {})}`")
            lines.append(f"  > {r['answer']}")

    model = next((r["model"] for r in results if r.get("model")), "unknown model")
    lines.append(f"\nModel: {model}. Workflow: app/agent/graph.py (v3).")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main():
    data = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    items = data["items"]
    items_by_id = {it["id"]: it for it in items}

    results = []
    answers_by_id = {}
    for item in items:
        history = []
        deps = item.get("depends_on")
        if deps:
            dep_chain = deps if isinstance(deps, list) else [deps]
            for dep in dep_chain:
                history.append({"role": "user", "content": items_by_id[dep]["question"]})
                history.append({"role": "assistant", "content": answers_by_id.get(dep, "")})
        print(f"[{item['id']}] {item['question']}", flush=True)
        r = run_item(item, history)
        answers_by_id[item["id"]] = r["history_entry"]
        print(f"   -> status={r['status']} rounds={r['rounds']} "
              f"correct={r['correct']} latency={r['latency_s']}s", flush=True)
        results.append(r)

    summary = aggregate(results, items_by_id)

    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_path = RESULTS_DIR / f"run_{stamp}.json"
    raw_path.write_text(json.dumps({"summary": summary, "results": results}, indent=2), encoding="utf-8")

    report_path = RESULTS_DIR / f"report_{stamp}.md"
    write_report(summary, results, report_path)
    latest_report = RESULTS_DIR / "latest_report.md"
    latest_report.write_text(report_path.read_text(encoding="utf-8"), encoding="utf-8")

    print(f"\nWrote {raw_path}")
    print(f"Wrote {report_path}")
    print(f"\nOverall accuracy: {summary['overall_accuracy_pct']}%")
    print(f"Ambiguity F1: {summary['ambiguity_detection']['f1']}")


if __name__ == "__main__":
    main()
