"""The whole SQL assistant workflow against the REAL database, with a scripted LLM (no model calls,
no cost). Every path through the graph: retries with the reason, give up, ask, not found, refuse,
ties, no data, warnings, adopted values, and the maths checks seen failing in live runs.

Only read-only SELECTs reach the database. Numbers are those of the data loaded on 2026-12-25
(re-check them if results are uploaded or edited).

Run from server/:   pytest tests/test_agent_db.py      or   python tests/test_agent_db.py
"""
from agent_fakes import Q, run_tests

from app.agent import cache
from app.agent.conversation import chat_turn
from app.agent.graph import build_agent, run
from app.agent.sql_writer import EXAMPLES
from app.agent.views import run_on_views


def scripted(frames, sqls):
    frames, sqls = list(frames), list(sqls)
    return build_agent(lambda q, h: frames.pop(0), lambda request: sqls.pop(0))


AVG_Q = "average CGPA of IT students at BPIT in the 2023 batch"
avg_frame = Q(task="average CGPA", measure="cgpa", batches=["2023"], colleges=["BPIT"], branches=["IT"])
good_sql = ("SELECT ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
            "WHERE batch = 2023 AND college_id IN (9) AND branch_id IN (4)")
TOP_SQL = ("SELECT s.roll_number, s.name, g.sgpa FROM semester_gpa g JOIN students s ON s.student_id = g.student_id "
           "WHERE s.batch = {year} AND g.semester = 3 ORDER BY g.sgpa DESC, s.roll_number LIMIT 3")
PER_ATTEMPT_2023 = ("SELECT ROUND(100 * AVG(r.passed), 2) AS pass_pct, COUNT(*) AS paper_attempts FROM paper_results r "
                    "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023")
SGPA_2023 = ("SELECT ROUND(AVG(g.sgpa), 2) AS avg_sgpa, COUNT(*) AS students FROM semester_gpa g "
             "JOIN students s ON s.student_id = g.student_id WHERE s.batch = 2023{sem}")
BEST_COLLEGES = ("SELECT college, ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
                 "WHERE batch = 2024 GROUP BY college HAVING COUNT(cgpa) >= 100 ORDER BY avg_cgpa DESC LIMIT 2")
TOP5_ROWS = ("SELECT s.roll_number, s.name, s.cgpa, r.paper, r.total_marks FROM students s "
             "JOIN paper_results r ON r.student_id = s.student_id WHERE s.batch = 2023 AND s.cgpa IS NOT NULL "
             "ORDER BY s.cgpa DESC, s.roll_number, r.total_marks LIMIT 5")
TOP5_STUDENTS = ("WITH top_students AS (SELECT student_id, roll_number, name, cgpa FROM students "
                 "WHERE batch = 2023 AND cgpa IS NOT NULL ORDER BY cgpa DESC, roll_number LIMIT 5), "
                 "ranked AS (SELECT t.roll_number, t.name, t.cgpa, r.paper, r.total_marks, ROW_NUMBER() OVER "
                 "(PARTITION BY t.student_id ORDER BY r.total_marks, r.paper) AS rn FROM top_students t "
                 "JOIN paper_results r ON r.student_id = t.student_id) "
                 "SELECT roll_number, name, cgpa, paper, total_marks FROM ranked WHERE rn = 1 ORDER BY cgpa DESC, roll_number")
HMR_ROLLS = ["00496502723", "00513313523", "20113302723"]
ROLLS_SQL = ("SELECT s.roll_number, s.name, g.sgpa FROM students s JOIN semester_gpa g ON g.student_id = s.student_id "
             f"WHERE s.roll_number IN ({', '.join(repr(r) for r in HMR_ROLLS)}) AND g.semester = 1 ORDER BY s.roll_number")
L5_FANOUT = ("SELECT COUNT(DISTINCT s.student_id) AS students, ROUND(AVG(s.cgpa), 2) AS avg_cgpa, "
             "ROUND(100 * AVG(r.passed), 2) AS pass_pct FROM students s LEFT JOIN paper_results r "
             "ON s.student_id = r.student_id WHERE s.batch = 2023")
L5_GOOD = ("WITH st AS (SELECT COUNT(*) AS students, ROUND(AVG(cgpa), 2) AS avg_cgpa FROM students WHERE batch = 2023), "
           "pr AS (SELECT ROUND(100 * AVG(r.passed), 2) AS pass_pct, COUNT(*) AS paper_attempts FROM paper_results r "
           "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023) SELECT * FROM st CROSS JOIN pr")
L6_LEAD = ("WITH o AS (SELECT g.student_id, g.semester, g.sgpa, LEAD(g.sgpa) OVER (PARTITION BY g.student_id "
           "ORDER BY g.semester) AS next_sgpa FROM semester_gpa g JOIN students s ON s.student_id = g.student_id "
           "WHERE s.batch = 2023 AND g.semester IN (1, 2, 3, 4)) SELECT COUNT(*) AS students_improved FROM "
           "(SELECT student_id FROM o WHERE semester IN (1, 2, 3) GROUP BY student_id "
           "HAVING MIN(CASE WHEN next_sgpa > sgpa THEN 1 ELSE 0 END) = 1) t")
L6_PIVOT = ("WITH p AS (SELECT g.student_id, MAX(CASE WHEN g.semester = 1 THEN g.sgpa END) AS s1, "
            "MAX(CASE WHEN g.semester = 2 THEN g.sgpa END) AS s2, MAX(CASE WHEN g.semester = 3 THEN g.sgpa END) AS s3, "
            "MAX(CASE WHEN g.semester = 4 THEN g.sgpa END) AS s4 FROM semester_gpa g JOIN students s "
            "ON s.student_id = g.student_id WHERE s.batch = 2023 AND g.semester IN (1, 2, 3, 4) GROUP BY g.student_id) "
            "SELECT COUNT(*) AS students_improved FROM p WHERE s2 > s1 AND s3 > s2 AND s4 > s3")
O_GRADE_Q = "how many 2024 students got an O grade in semester 1"
O_GRADE_SQL = EXAMPLES[13][1]
REAPPEAR_SQL = ("SELECT COUNT(DISTINCT r.student_id) AS students, COUNT(*) AS papers FROM paper_results r "
                "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 AND r.exam_type IN ('REAPPEAR')")

# (case, question, scripted frame, scripted SQL replies, expected status, expected SQL attempts, text in answer)
CASES = [
    ("happy path", AVG_Q, avg_frame, [good_sql], "ok", 1, None),
    ("wrong batch, then fixed", AVG_Q, avg_frame, [good_sql.replace("2023", "2022"), good_sql], "ok", 2, None),
    ("raw table, then fixed", AVG_Q, avg_frame, ["SELECT AVG(cgpa) FROM Student", good_sql], "ok", 2, None),
    ("DB error, then fixed", AVG_Q, avg_frame, [good_sql.replace("AVG(cgpa)", "AVG(cgpaa)"), good_sql], "ok", 2, None),
    ("three bad queries: give up", AVG_Q, avg_frame, ["SELECT 1 FROM Student"] * 3, "failed", 3, None),
    ("tie at the cut-off", "top 3 students by SGPA in semester 3 of the 2023 batch",
     Q(task="top students by SGPA", measure="sgpa", batches=["2023"], semesters=[3], n=3),
     [TOP_SQL.format(year=2023)], "ok", 1, None),
    ("no data (2024 has no sem 3)", "top 3 students by SGPA in semester 3 of the 2024 batch",
     Q(task="top students by SGPA", measure="sgpa", batches=["2024"], semesters=[3], n=3),
     [TOP_SQL.format(year=2024)], "no_data", 1, None),
    ("low average explained", "average CGPA of IT students at BPIT in the 2022 batch",
     Q(task="average CGPA", measure="cgpa", batches=["2022"], colleges=["BPIT"], branches=["IT"]),
     [good_sql.replace("2023", "2022")], "ok", 1, None),
    ("not available", "average CGPA of female students in the 2023 batch",
     Q(task="average CGPA of female students", measure="cgpa", batches=["2023"]), ["NOT_AVAILABLE: gender"],
     "not_available", 1, None),
    ("write request", "delete all results", Q(intent="write_request"), [], "refused", 0, None),
    ("CGPA + semester: ask", "average CGPA of the 2023 batch in semester 2",
     Q(task="average CGPA", measure="cgpa", batches=["2023"], semesters=[2]), [], "ask", 0, None),
    ("ambiguous branch: ask", "average CGPA of IT at MAIT in the 2024 batch",
     Q(task="average CGPA", measure="cgpa", batches=["2024"], colleges=["MAIT"], branches=["IT"]), [], "ask", 0, None),
    ("unknown batch", "average CGPA of the 2025 batch", Q(task="average CGPA", measure="cgpa", batches=["2025"]), [],
     "not_found", 0, None),
    ("'23 batch: read from the quote", "average CGPA of IT students at BPIT, '23 batch",
     Q(task="average CGPA", measure="cgpa", batches=[("2023", "'23 batch")], colleges=["BPIT"], branches=["IT"]),
     [good_sql], "ok", 1, None),
    ("invented semester: asked, not dropped", AVG_Q,
     Q(task="average CGPA", measure="cgpa", batches=["2023"], colleges=["BPIT"], branches=["IT"], semesters=[4]),
     [], "ask", 0, "semester 4"),
    ("invented pass basis: removed, then ask", "What is the pass percentage of the 2023 batch?",
     Q(task="pass percentage", measure="pass_rate", pass_basis="per_student", pass_basis_quote="pass percentage",
       batches=["2023"]), [PER_ATTEMPT_2023], "ask", 1, "Which pass percentage"),
    ("per-student asked, per-attempt SQL: fixed", "pass percentage per student of the 2023 batch",
     Q(task="pass percentage", measure="pass_rate", pass_basis="per_student",
       pass_basis_quote="pass percentage per student", batches=["2023"]),
     [PER_ATTEMPT_2023, EXAMPLES[8][1]], "ok", 2, None),
    ("frame missed semesters, SQL used them: adopted", "average SGPA of the 2023 batch in semesters 1 and 2",
     Q(task="average SGPA", measure="sgpa", batches=["2023"]), [SGPA_2023.format(sem=" AND g.semester IN (1, 2)")],
     "ok", 1, None),
    ("frame and SQL both missed them: ask", "average SGPA of the 2023 batch in semesters 1 and 2",
     Q(task="average SGPA", measure="sgpa", batches=["2023"]), [SGPA_2023.format(sem="")], "ask", 1, None),
    ("rounded ranking: exact values sorted", "Top 2 colleges by average CGPA in the 2024 batch, at least 100 students",
     Q(task="top colleges by average CGPA", measure="cgpa", batches=["2024"], n=("2", "Top 2")), [BEST_COLLEGES],
     "ok", 1, None),
    ("LIMIT counted rows: rejected, retried",
     "For the top 5 students by CGPA in the 2023 batch, show each one's weakest subject",
     Q(task="weakest subject of each top student", measure="marks", batches=["2023"], n=("5", "top 5")),
     [TOP5_ROWS, TOP5_STUDENTS], "ok", 2, None),
    ("named student missing: said", "semester 1 SGPAs of " + ", ".join(HMR_ROLLS),
     Q(task="semester SGPAs of students", measure="sgpa", roll_numbers=HMR_ROLLS, semesters=[1]), [ROLLS_SQL],
     "ok", 1, None),
    ("grade: read from the quote", O_GRADE_Q,
     Q(task="number of students with a grade", measure="other", batches=["2024"], semesters=[1],
       grades=[("O", "O grade")]), [O_GRADE_SQL], "ok", 1, None),
    ("grade filter the user never asked for: rejected", "how many 2024 students have semester 1 results",
     Q(task="number of students", measure="other", batches=["2024"], semesters=[1]),
     [O_GRADE_SQL, O_GRADE_SQL.replace(" AND r.grade IN ('O')", "")], "ok", 2, None),
    ("frame missed the grade, SQL used it: adopted", O_GRADE_Q,
     Q(task="number of students with a grade", measure="other", batches=["2024"], semesters=[1]), [O_GRADE_SQL],
     "ok", 1, None),
    ("reappear results", "how many students of the 2023 batch have reappear results",
     Q(task="number of students with results of an exam type", measure="other", batches=["2023"],
       exam_types=[("REAPPEAR", "reappear")]), [REAPPEAR_SQL], "ok", 1, "907"),
    ("exam not in the data", "pass rate in the December 2022 exams",
     Q(task="pass percentage", measure="pass_rate", exams=[("DEC 2022", "December 2022")]), [], "not_found", 0, None),
    ("batch as a range: rejected", AVG_Q, avg_frame, [good_sql.replace("batch = 2023", "batch >= 2023"), good_sql],
     "ok", 2, None),
    ("join fan-out: rejected, retried",
     "For the 2023 batch: how many students, their average CGPA, and the per-attempt pass rate?",
     Q(task="number of students, average CGPA and pass percentage", measure="cgpa", pass_basis="per_attempt",
       pass_basis_quote="per-attempt pass rate", batches=["2023"]), [L5_FANOUT, L5_GOOD], "ok", 2, "7.66"),
    ("LEAD over semesters: rejected, retried",
     "How many 2023 students improved their SGPA in every semester from 1 to 4?",
     Q(task="number of students whose SGPA improved every semester", measure="sgpa", batches=["2023"],
       semesters=[(s, "every semester from 1 to 4") for s in ("1", "2", "3", "4")]),
     [L6_LEAD, L6_PIVOT], "ok", 2, "531"),
    ("missing data in disguise: rejected", "Section-wise average CGPA of IT students at BPIT in the 2023 batch",
     Q(task="average CGPA per section", measure="cgpa", batches=["2023"], colleges=["BPIT"], branches=["IT"]),
     ["SELECT roll_number AS section, AVG(cgpa) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
      "WHERE batch = 2023 AND college_id IN (9) AND branch_id IN (4) GROUP BY roll_number", "NOT_AVAILABLE: sections"],
     "not_available", 2, None),
]


def test_scripted_paths():
    failures = []
    for name, question, frame, sqls, status, attempts, text in CASES:
        cache.invalidate_cache()                        # each case starts cold, so retries really run
        res = run(scripted([frame], sqls), question)
        sql_steps = sum(1 for line in res["trace"] if line.startswith("Write SQL"))
        if res["status"] != status or sql_steps != attempts or (text and text not in (res["answer"] or "")):
            failures.append(f"{name}: status={res['status']} sql_attempts={sql_steps} answer={res['answer']!r:.120}")
    cache.invalidate_cache()
    assert not failures, "\n".join(failures)


def test_warnings_are_raised():
    cache.invalidate_cache()
    tie = run(scripted([CASES[5][2]], CASES[5][3]), CASES[5][1])
    low = run(scripted([CASES[7][2]], CASES[7][3]), CASES[7][1])
    missing = run(scripted([CASES[21][2]], CASES[21][3]), CASES[21][1])
    cache.invalidate_cache()
    assert any("tied" in w for w in tie["warnings"])
    assert any("SGPA 0" in w for w in low["warnings"])
    assert any("Nothing matched for roll number" in w for w in missing["warnings"])


def test_verified_examples_run():
    for desc, sql in EXAMPLES:
        df, _ = run_on_views(sql)
        assert not df.empty, f"verified example returned nothing: {desc}"


def test_conversation_through_the_api_layer():
    """Six turns through chat_turn (the function the route calls): the signed state token carries the
    checked frame, so '2023' said in turn 1 still counts in turn 5; turn 6 uses roll numbers that only
    the assistant's answer showed."""
    where = "batch = 2023 AND college_id IN (9) AND branch_id IN (4)"
    top3, _ = run_on_views(f"SELECT roll_number FROM students WHERE {where} AND cgpa IS NOT NULL "
                           "ORDER BY cgpa DESC, roll_number LIMIT 3")
    top3 = top3["roll_number"].tolist()
    turns = [
        ("Average CGPA of the 2023 batch", Q(task="average CGPA", measure="cgpa", batches=["2023"]),
         "SELECT ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students WHERE batch = 2023"),
        ("only BPIT", Q(task="average CGPA", measure="cgpa", batches=["2023"], colleges=["BPIT"]),
         "SELECT ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
         "WHERE batch = 2023 AND college_id IN (9)"),
        ("only the IT branch", Q(task="average CGPA", measure="cgpa", batches=["2023"], colleges=["BPIT"],
                                 branches=["IT"]),
         f"SELECT ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students WHERE {where}"),
        ("how many have a CGPA above 8?", Q(task="number of students with CGPA above a threshold", measure="cgpa",
                                            batches=["2023"], colleges=["BPIT"], branches=["IT"], threshold=8),
         f"SELECT SUM(cgpa > 8) AS students_above, COUNT(cgpa) AS students FROM students WHERE {where}"),
        ("and the top 3 students?", Q(task="top students by CGPA", measure="cgpa", batches=["2023"],
                                      colleges=["BPIT"], branches=["IT"], n=3),
         f"SELECT roll_number, name, cgpa FROM students WHERE {where} AND cgpa IS NOT NULL "
         "ORDER BY cgpa DESC, roll_number LIMIT 3"),
        ("show the semester SGPAs of those students", Q(task="semester SGPAs of students", measure="sgpa",
                                                        roll_numbers=top3),
         "SELECT s.roll_number, s.name, g.semester, g.sgpa FROM students s JOIN semester_gpa g "
         f"ON g.student_id = s.student_id WHERE s.roll_number IN ({', '.join(repr(r) for r in top3)}) "
         "ORDER BY s.roll_number, g.semester"),
    ]
    agent = scripted([f for _, f, _ in turns], [s for _, _, s in turns])
    cache.invalidate_cache()
    history, state = [], None
    for question, _, _ in turns:
        resp = chat_turn(question, history, state, agent=agent)
        assert resp["status"] == "ok", (question, resp["answer"], resp["trace"])
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": resp["history_entry"]}]
        state = resp["state"]
    assert resp["table"] and resp["table"]["columns"] == ["roll_number", "name", "semester", "sgpa"]
    cache.invalidate_cache()


if __name__ == "__main__":
    run_tests(globals())
