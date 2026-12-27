"""The Natural Language SQL Academic Assistant: a LangGraph workflow, not an agent loop.

Code decides the order of steps; the LLM fills in exactly two of them:

    guard -> understand (LLM 1) -> check_frame -> resolve -> write_sql (LLM 2) -> validate -> execute
          -> check_result -> respond
    validate / execute failed -> write_sql again with the reason (at most 2 retries) -> give_up
    any step can finish early (refuse, ask, not found, cache hit) -> respond

| Node         | LLM? | Does                                                                     |
|--------------|------|--------------------------------------------------------------------------|
| guard        | no   | empty / too long / control characters                                    |
| understand   | yes  | intent + frame (values with quotes). Write requests, off-topic, help end |
| check_frame  | no   | things the data lacks; evidence check of every value; CGPA/semester trap |
| resolve      | no   | names to ids (or ask / not found); theory or lab; measure; cache lookup  |
| write_sql    | yes  | one query over the three views, or NOT_AVAILABLE                         |
| validate     | no   | parser + agreement + maths checks; asks: missed values, measure, batch,  |
|              |      | pass basis                                                               |
| execute      | no   | views + read-only run + tie probe + "N students" check                   |
| check_result | no   | empty / impossible / cut off / scope warnings / named student missing    |
| give_up      | no   | after 3 failed attempts                                                  |
| respond      | no   | renders the answer; fills the cache                                      |

Design notebook: server/notebooks/sql_agent_v3.ipynb (built from the same code).
"""
import re
import unicodedata
from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent import cache
from app.agent.checks import (averages_results, basis_unclear, batch_unclear, check_sql, strip_display_rounding,
                              validation_errors)
from app.agent.constants import MAX_ROWS
from app.agent.frame import (BASIS_QUESTION, check_frame, confirm_question, frame_summary, llm_understand,
                             meaning_trap, not_in_data, unmatched_mentions)
from app.agent.llm import RateLimitError, SpendCapReached
from app.agent.results import (count_columns, entity_split, fmt_value, impossible_values, is_empty_result,
                               limit_of, render, scope_warnings, semesters_with_data, small_rows_warning,
                               tie_limit)
from app.agent.readers import compares_without_measure
from app.agent.resolver import batches_with_students
from app.agent.runner import run_readonly
from app.agent.scope import adopt_mentions, describe, mention_question, refile_names, resolve_scope
from app.agent.sql_writer import extract_sql, llm_write_sql, sql_request
from app.agent.views import wrap_with_views

MAX_ATTEMPTS = 3            # 1 try + 2 retries
MAX_QUESTION_CHARS = 1000
HELP_TEXT = ("I answer questions about published GGSIPU B.Tech results, for example:\n"
             "- average CGPA or SGPA of a batch, college, branch or semester\n"
             "- top students, students above a CGPA, a student's record by roll number\n"
             "- pass percentages, the hardest subjects, comparisons between colleges or branches\n"
             "- grades and marks in a subject, results of an exam session (e.g. DEC 2023), regular vs reappear\n"
             "I can only read data, never change it.")
RATE_LIMITED = "The model provider's rate limit was reached. Try again later."
SPEND_CAP = "The assistant's model budget for this server is used up. Ask the administrator to raise it."
DATA_HAS = ("It has CGPA, SGPA per semester, and grades, marks and pass/fail per paper, by batch, college, branch and "
            "exam session.")
MEASURE_QUESTION = ("Compare on what? Batches, colleges and branches can be compared by:",
                    ["average CGPA", "average SGPA in semester 1", "pass percentage, per paper attempt"])


class AgentState(TypedDict, total=False):
    question: str
    history: list
    trace: list
    frame: Any
    previous_frame: Any
    pending: Any
    unmatched: dict
    no_cache: bool
    doubtful: list
    scope: dict
    interpreted: str
    cache_key: str
    reply: str
    tree: Any
    final_sql: str
    feedback: str
    error: Optional[str]
    attempts: int
    df: Any
    warnings: list
    result: dict


def step(state, *lines, **updates):
    return {"trace": state.get("trace", []) + list(lines), **updates}


def finish(state, status, answer, *lines, **extra):
    return step(state, *lines, result={"status": status, "answer": answer, **extra})


def guard(state):
    q = unicodedata.normalize("NFKC", state.get("question") or "")
    q = re.sub(r"[\x00-\x1f\x7f]+", " ", q).strip()
    if not q:
        return finish(state, "empty", "Please type a question.", "Guard: empty question")
    if len(q) > MAX_QUESTION_CHARS:
        return finish(state, "too_long", f"Please keep questions under {MAX_QUESTION_CHARS} characters.",
                      "Guard: question too long")
    return {"question": q}


def make_understand(understand_fn):
    def understand(state):
        try:
            frame = understand_fn(state["question"], state.get("history", []))
        except RateLimitError:
            return finish(state, "rate_limited", RATE_LIMITED, "Understand: rate limit")
        except SpendCapReached:
            return finish(state, "rate_limited", SPEND_CAP, "Understand: spend cap reached")
        if frame is None:
            return finish(state, "refused", "I can't help with that request.", "Understand: the model refused")
        line = f"Understand (LLM): {frame_summary(frame)}"
        if frame.intent == "write_request":
            return finish(state, "refused", "I can only read data. I can't change, add or delete anything.",
                          line, "Refused by code: write requests never reach the SQL step")
        if frame.intent == "off_topic":
            return finish(state, "off_topic", "I can only answer questions about the exam results data.", line)
        if frame.intent == "help":
            return finish(state, "help", HELP_TEXT, line)
        return step(state, line, frame=frame)
    return understand


def check_frame_node(state):
    missing, doubtful = not_in_data(state["frame"], state["question"])
    if missing:
        return finish(state, "not_available", f"The data has no information on: {', '.join(missing)}. {DATA_HAS}",
                      f"Frame check: the question depends on something the data doesn't have ({', '.join(missing)}); "
                      "saying so instead of dropping it")
    trace = list(state.get("trace", []))
    if doubtful:
        trace.append(f"Frame check: the LLM doubts the data has {doubtful}; the SQL step has to confirm it")
    frame, confirm, dropped = check_frame(state["frame"], state["question"], state.get("history", []), trace,
                                          previous=state.get("previous_frame"), pending=state.get("pending"))
    if confirm:
        question, options = confirm_question(confirm)
        trace.append("Frame check: asking the user to confirm instead of guessing or dropping")
        return {"trace": trace, "frame": frame, "interpreted": describe(frame),
                "result": {"status": "ask", "answer": question, "options": options, "pending": confirm}}
    trap = meaning_trap(frame)
    if trap:
        trace.append("Meaning trap: the question is unclear, so asking instead of guessing")
        return {"trace": trace, "frame": frame, "interpreted": describe(frame),
                "result": {"status": "ask", "answer": trap[0], "options": trap[1]}}
    unmatched = unmatched_mentions(state["question"], frame)
    if unmatched:
        trace.append("Frame check: typed by the user but not in the frame: "
                     + ", ".join(f"{c} {sorted(v)}" for c, v in unmatched.items()) + " (checked against the SQL)")
    return {"trace": trace, "frame": frame, "unmatched": unmatched, "doubtful": doubtful,
            "no_cache": bool(dropped or doubtful)}


def resolve_node(state):
    trace = list(state.get("trace", []))
    frame = refile_names(state["frame"], trace)
    scope, stopped = resolve_scope(frame, trace)
    if stopped:
        return {"trace": trace, "frame": frame, "interpreted": describe(frame), "result": stopped}
    if not frame.measure_stated and compares_without_measure(state["question"]):
        trace.append("Resolve: a comparison that doesn't say what to compare on; asking")
        return {"trace": trace, "frame": frame, "scope": scope, "interpreted": describe(frame, scope),
                "result": {"status": "ask", "answer": MEASURE_QUESTION[0], "options": MEASURE_QUESTION[1]}}
    key = cache.cache_key(frame, scope)
    interpreted = describe(frame, scope)
    hit = cache.get(key) if not state.get("no_cache") and not state.get("unmatched") else None
    if hit:
        trace.append("CACHE HIT: same meaning + same data version, so the saved answer is returned (no SQL written)")
        return {"trace": trace, "frame": frame, "scope": scope, "interpreted": interpreted, "cache_key": key,
                "result": {**hit, "from_cache": True}}
    return {"trace": trace, "frame": frame, "scope": scope, "interpreted": interpreted, "cache_key": key}


def make_write_sql(write_sql_fn):
    def write_sql(state):
        attempt = state.get("attempts", 0) + 1
        request = sql_request(state["question"], state.get("history", []), state["frame"], state["scope"],
                              state.get("feedback", ""), state.get("doubtful", ()))
        try:
            reply = write_sql_fn(request)
        except RateLimitError:
            return finish(state, "rate_limited", RATE_LIMITED, "Write SQL: rate limit", attempts=attempt)
        except SpendCapReached:
            return finish(state, "rate_limited", SPEND_CAP, "Write SQL: spend cap reached", attempts=attempt)
        if reply.strip().upper().startswith("NOT_AVAILABLE"):
            missing = reply.split(":", 1)[1].strip() if ":" in reply else "the information needed"
            return finish(state, "not_available", f"The data can't answer this. Missing: {missing}",
                          f"Write SQL (LLM), attempt {attempt}: the views can't answer this", attempts=attempt)
        return step(state, f"Write SQL (LLM), attempt {attempt}", attempts=attempt, reply=extract_sql(reply))
    return write_sql


def reject(state, n, errors, lines=(), **updates):
    reason = "; ".join(errors)
    return step(state, *lines, f"Validate, attempt {n}: REJECTED ({reason})", error=reason, tree=None,
                feedback=f"\n\nYour previous query was rejected: {reason}\nPrevious query: {state['reply']}\n"
                         "Write a corrected query.", **updates)


def ask_from(state, lines, question, options, **updates):
    return step(state, *lines, result={"status": "ask", "answer": question, "options": options}, **updates)


def validate(state):
    n = state["attempts"]
    tree, err = check_sql(state["reply"])
    if err:
        return reject(state, n, [err])
    tree, rounded = strip_display_rounding(tree)
    lines = [f"Validate: ROUND removed from {rounded} output/sort expression(s); exact values are sorted and "
             "checked, the answer rounds"] if rounded else []
    frame, scope, updates = state["frame"], state["scope"], {}
    if state.get("unmatched"):
        frame, scope, missing, adopted = adopt_mentions(frame, scope, state["unmatched"], tree)
        lines += adopted
        if missing:
            question, options = mention_question(missing)
            return ask_from(state, lines + ["Validate: the user typed values that neither the frame nor the SQL "
                                            "used; asking instead of guessing"], question, options)
        trap = meaning_trap(frame)
        if trap:
            return ask_from(state, lines + ["Meaning trap: the question is unclear, so asking instead of guessing"],
                            trap[0], trap[1], frame=frame)
        updates = {"frame": frame, "scope": scope, "unmatched": {}, "interpreted": describe(frame, scope),
                   "cache_key": cache.cache_key(frame, scope)}
    if not frame.measure_stated and averages_results(tree):
        return ask_from(state, lines + ["Validate: the SQL picked a measure the user never named; asking"],
                        *MEASURE_QUESTION, **updates)
    if batch_unclear(tree, frame, scope):
        years = batches_with_students({"college_ids": [i for e in scope["colleges"] for i in e["ids"]],
                                       "branch_ids": [i for e in scope["branches"] for i in e["ids"]]})
        return ask_from(state, lines + ["Validate: the SQL ranks students of every batch together and the user "
                                        "named none; asking"],
                        "Which batch? Batches have finished different numbers of semesters, so ranking them "
                        "together can mislead.", [f"{y} batch" for y in years[:7]] + ["all batches"], **updates)
    if basis_unclear(tree, frame, scope):
        return ask_from(state, lines + ["Validate: the SQL computes a pass rate over several papers and the user "
                                        "didn't say which kind; asking"], *BASIS_QUESTION, **updates)
    errors = validation_errors(tree, frame, scope)
    if errors:
        return reject(state, n, errors, lines, **updates)
    return step(state, *lines, f"Validate, attempt {n}: parser check + agreement check passed", error=None,
                tree=tree, **updates)


def execute(state):
    tree, n, order_col = tie_limit(state["tree"])
    try:
        df = run_readonly(wrap_with_views(tree))
    except Exception as e:
        reason = "database error: " + str(e).splitlines()[0][:200]
        return step(state, f"Execute, attempt {state['attempts']}: {reason}", error=reason,
                    feedback=f"\n\nYour previous query failed: {reason}\nPrevious query: {state['reply']}\n"
                             "Write a corrected query.")
    warnings, next_student = [], None
    if n is not None and len(df) > n:
        if order_col in df.columns and df[order_col].iloc[n] == df[order_col].iloc[n - 1]:
            warnings.append(f"More rows are tied at {order_col} = {fmt_value(order_col, df[order_col].iloc[n])} than shown "
                            f"(ties ordered by the query's second sort column).")
        if "roll_number" in df.columns:
            next_student = df["roll_number"].iloc[n]          # the first row the LIMIT cut off
        df = df.iloc[:n]
    split = entity_split(df, state["frame"], limit_of(state["tree"]))
    if (not split and next_student is not None and state["frame"].n and n == state["frame"].n
            and next_student in set(df["roll_number"])):
        split = (f"LIMIT {n} cut off part of student {next_student}'s rows: the question asks for {n} students with "
                 f"their details, and LIMIT counts rows. Pick the {n} students first (a CTE with ORDER BY ... "
                 f"LIMIT {n}), then join their details")
    if split:
        return step(state, f"Execute, attempt {state['attempts']}: REJECTED ({split})", error=split,
                    feedback=f"\n\nYour previous query was rejected: {split}\nPrevious query: {state['reply']}\n"
                             "Write a corrected query.")
    shown_sql = state["tree"].sql(dialect="mysql", pretty=True)
    return step(state, f"Execute: ran read-only on the views ({len(df)} rows)", error=None, df=df,
                warnings=warnings, final_sql=shown_sql)


def check_result_node(state):
    df, frame, scope = state["df"], state["frame"], state["scope"]
    warnings = list(state.get("warnings", []))
    sql = state["final_sql"]
    if is_empty_result(df):
        answer = "No matching data was found."
        if scope["semesters"]:
            sems = semesters_with_data(scope)
            missing = [s for s in scope["semesters"] if s not in sems]
            if missing:
                answer += (f" This group has semester results only for semester(s) {', '.join(map(str, sems))}."
                           if sems else " This group has no semester results at all.")
        return finish(state, "no_data", answer, "Result check: no data", sql=sql)
    bad = impossible_values(df)
    if bad:
        return finish(state, "failed_check", f"The result failed a sanity check ({bad}), so it isn't shown.",
                      f"Result check: FAILED ({bad})", sql=sql)
    if len(df) > MAX_ROWS:
        df = df.iloc[:MAX_ROWS]
        warnings.append(f"Only the first {MAX_ROWS} rows are shown.")
    small = small_rows_warning(df, count_columns(state["tree"]))
    if small:
        warnings.append(small)
    if scope["roll_numbers"] and "roll_number" in df.columns:
        shown = set(df["roll_number"].astype(str))
        missing = [r for r in scope["roll_numbers"] if r not in shown]
        if missing:
            warnings.append(f"Nothing matched for roll number(s) {', '.join(missing)}, so they aren't in the result.")
    if state.get("doubtful"):
        warnings.append(f"Check the SQL: the data may not have {', '.join(repr(d) for d in state['doubtful'])}.")
    if scope.get("mixed_paper"):
        warnings.append(f"{scope['mixed_paper']} is both a theory paper and a 1-credit lab in the data, under the same "
                        "name. Both are included here.")
    warnings += scope_warnings(frame, scope, state["tree"])
    return finish(state, "ok", None, "Result check: ok" + (f", {len(warnings)} warning(s)" if warnings else ""),
                  df=df, warnings=warnings, sql=sql, counts=count_columns(state["tree"]))


def give_up(state):
    return finish(state, "failed", "I couldn't build a correct, safe query for that. Try rephrasing it.",
                  f"Gave up after {state['attempts']} attempts (last problem: {state.get('error')})")


def respond(state):
    res = dict(state["result"])
    if res["status"] == "ok" and res.get("answer") is None:
        res["answer"] = render(res["df"], res.get("counts", ()))
    res["interpreted"] = state.get("interpreted")
    if res["status"] == "ok" and state.get("cache_key") and not res.get("from_cache") and not state.get("no_cache"):
        cache.put(state["cache_key"], {k: v for k, v in res.items() if k != "trace"})
    res["trace"] = state.get("trace", [])
    res["frame"] = state.get("frame")                 # the checked frame: next turn's frame memory
    return {"result": res}


def done_or(next_node):
    return lambda s: "respond" if s.get("result") else next_node


def retry_or(next_node):
    return lambda s: next_node if not s.get("error") else ("write_sql" if s["attempts"] < MAX_ATTEMPTS else "give_up")


def validated(s):
    return "respond" if s.get("result") else retry_or("execute")(s)


def build_agent(understand_fn=None, write_sql_fn=None):
    """The two LLM steps are passed in, so the same graph runs with the real model or a scripted one."""
    g = StateGraph(AgentState)
    g.add_node("guard", guard)
    g.add_node("understand", make_understand(understand_fn or llm_understand))
    g.add_node("check_frame", check_frame_node)
    g.add_node("resolve", resolve_node)
    g.add_node("write_sql", make_write_sql(write_sql_fn or llm_write_sql))
    g.add_node("validate", validate)
    g.add_node("execute", execute)
    g.add_node("check_result", check_result_node)
    g.add_node("give_up", give_up)
    g.add_node("respond", respond)
    g.add_edge(START, "guard")
    g.add_conditional_edges("guard", done_or("understand"), ["understand", "respond"])
    g.add_conditional_edges("understand", done_or("check_frame"), ["check_frame", "respond"])
    g.add_conditional_edges("check_frame", done_or("resolve"), ["resolve", "respond"])
    g.add_conditional_edges("resolve", done_or("write_sql"), ["write_sql", "respond"])
    g.add_conditional_edges("write_sql", done_or("validate"), ["validate", "respond"])
    g.add_conditional_edges("validate", validated, ["execute", "write_sql", "give_up", "respond"])
    g.add_conditional_edges("execute", retry_or("check_result"), ["check_result", "write_sql", "give_up"])
    g.add_edge("check_result", "respond")
    g.add_edge("give_up", "respond")
    g.add_edge("respond", END)
    return g.compile()


_agent = None


def get_agent():
    """Compiled once, on first use."""
    global _agent
    if _agent is None:
        _agent = build_agent()
    return _agent


def run(agent, question, history=(), previous_frame=None, pending=None):
    out = agent.invoke({"question": question, "history": list(history), "previous_frame": previous_frame,
                        "pending": pending, "trace": [], "attempts": 0})
    return out["result"]
