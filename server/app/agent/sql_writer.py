"""Write SQL (LLM 2): the views, the exact filters, and verified examples.

The prompt is short because the hard rules live in the views. Every example
below is run against the database by the test suite
(tests/test_agent_db.py::test_verified_examples_run).
"""
import re

from langchain_core.messages import HumanMessage, SystemMessage

from app.agent.constants import MAX_ROWS
from app.agent.llm import call_llm, get_llm
from app.agent.scope import describe, filters_text

EXAMPLES = [
    ("average CGPA | batch 2023, BPIT, IT",
     "SELECT ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
     "WHERE batch = 2023 AND college_id IN (9) AND branch_id IN (4)"),
    ("average SGPA | batch 2023, semester 2",
     "SELECT ROUND(AVG(g.sgpa), 2) AS avg_sgpa, COUNT(*) AS students FROM semester_gpa g "
     "JOIN students s ON s.student_id = g.student_id WHERE s.batch = 2023 AND g.semester = 2"),
    ("average CGPA per college | batch 2023",
     "SELECT college, ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
     "WHERE batch = 2023 GROUP BY college ORDER BY avg_cgpa DESC"),
    ("compare average CGPA | batch 2023, BPIT, MAIT",
     "SELECT college, ROUND(AVG(cgpa), 2) AS avg_cgpa, COUNT(cgpa) AS students FROM students "
     "WHERE batch = 2023 AND college_id IN (9, 4, 23) GROUP BY college ORDER BY avg_cgpa DESC"),
    ("top students by CGPA | N = 5, batch 2024",
     "SELECT roll_number, name, college, cgpa FROM students WHERE batch = 2024 AND cgpa IS NOT NULL "
     "ORDER BY cgpa DESC, roll_number LIMIT 5"),
    ("top students by SGPA | N = 3, batch 2023, semester 3",
     "SELECT s.roll_number, s.name, g.sgpa FROM semester_gpa g JOIN students s ON s.student_id = g.student_id "
     "WHERE s.batch = 2023 AND g.semester = 3 ORDER BY g.sgpa DESC, s.roll_number LIMIT 3"),
    ("number of students with CGPA above a threshold | threshold 8, batch 2023",
     "SELECT SUM(cgpa > 8) AS students_above, COUNT(cgpa) AS students FROM students WHERE batch = 2023"),
    ("pass percentage, per attempt | batch 2023, semester 3",
     "SELECT ROUND(100 * AVG(r.passed), 2) AS pass_pct, COUNT(*) AS paper_attempts FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 AND r.semester = 3"),
    ("pass percentage, per student (passed every paper) | batch 2023",
     "WITH per_student AS (SELECT r.student_id, MIN(r.passed) AS passed_all FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 GROUP BY r.student_id) "
     "SELECT ROUND(100 * AVG(passed_all), 2) AS pass_pct, COUNT(*) AS students FROM per_student"),
    ("fail percentage, per attempt | batch 2023, semester 3",
     "SELECT ROUND(100 * AVG(1 - r.passed), 2) AS fail_pct, COUNT(*) AS paper_attempts FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 AND r.semester = 3"),
    ("subjects with the lowest pass rate | N = 5, batch 2023",
     "SELECT r.paper, ROUND(100 * AVG(r.passed), 2) AS pass_pct, COUNT(*) AS students FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 GROUP BY r.paper "
     "HAVING COUNT(*) >= 30 ORDER BY pass_pct ASC, r.paper LIMIT 5"),
    ("pass percentage in a subject | batch 2023, APPLIED PHYSICS I",
     "SELECT ROUND(100 * AVG(r.passed), 2) AS pass_pct, COUNT(*) AS students FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023 AND r.paper IN ('APPLIED PHYSICS I')"),
    ("CGPA and SGPAs of a student | roll no. 00396202824",
     "SELECT s.roll_number, s.name, s.cgpa, g.semester, g.sgpa FROM students s "
     "LEFT JOIN semester_gpa g ON g.student_id = s.student_id WHERE s.roll_number IN ('00396202824') "
     "ORDER BY g.semester"),
    ("grade distribution in a subject | batch 2023, APPLIED PHYSICS I",
     "SELECT r.grade, COUNT(*) AS students FROM paper_results r JOIN students s ON s.student_id = r.student_id "
     "WHERE s.batch = 2023 AND r.paper IN ('APPLIED PHYSICS I') GROUP BY r.grade ORDER BY MAX(r.grade_point) DESC"),
    ("number of students with a grade | batch 2024, semester 1, grade O",
     "SELECT COUNT(DISTINCT r.student_id) AS students, COUNT(*) AS papers FROM paper_results r "
     "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2024 AND r.semester = 1 AND r.grade IN ('O')"),
    ("average internal and external marks per subject | batch 2023, semester 1",
     "SELECT r.paper, ROUND(AVG(r.internal_marks), 2) AS avg_internal, ROUND(AVG(r.external_marks), 2) AS avg_external, "
     "COUNT(*) AS students FROM paper_results r JOIN students s ON s.student_id = r.student_id "
     "WHERE s.batch = 2023 AND r.semester = 1 GROUP BY r.paper HAVING COUNT(*) >= 30 ORDER BY avg_external"),
    ("top students by marks in a subject | N = 3, batch 2023, APPLIED PHYSICS I",
     "SELECT s.roll_number, s.name, r.total_marks, r.grade FROM paper_results r JOIN students s "
     "ON s.student_id = r.student_id WHERE s.batch = 2023 AND r.paper IN ('APPLIED PHYSICS I') "
     "ORDER BY r.total_marks DESC, s.roll_number LIMIT 3"),
    ("results per exam session | REAPPEAR exams",
     "SELECT r.exam, COUNT(*) AS results, COUNT(DISTINCT r.student_id) AS students FROM paper_results r "
     "WHERE r.exam_type IN ('REAPPEAR') GROUP BY r.exam ORDER BY results DESC"),
    ("number of students per grade in an exam session | exam DEC 2024, semester 1",
     "SELECT r.grade, COUNT(DISTINCT r.student_id) AS students FROM paper_results r "
     "WHERE r.exam IN ('DEC 2024') AND r.semester = 1 GROUP BY r.grade ORDER BY MAX(r.grade_point) DESC"),
]

SQL_PROMPT = f"""Write ONE MySQL SELECT query that answers the admin's question.
You can read ONLY these three views. They already exist: never redefine them, never use other tables.

students(student_id, roll_number, name, batch, college_id, college, branch_id, branch, cgpa)
  -- one row per student. batch is the year as a number. college and branch are clean names; one
  -- college can have several college_id values, so group by `college`, never by college_id.
  -- cgpa is the overall CGPA (all semesters) and may be NULL.
semester_gpa(student_id, semester, sgpa)
  -- one row per student per semester. semester is a number.
paper_results(student_id, paper_id, paper_code, paper, semester, credits, passed, grade, grade_point,
              internal_marks, external_marks, total_marks, exam, exam_type, attempts)
  -- one row per student per paper, already the BEST attempt. passed is 1 or 0.
  -- paper is the clean subject name (one subject has different codes per college); group by paper.
  -- grade is 'O', 'A+', 'A', 'B+', 'B', 'C', 'P' or 'F' (NULL when the result sheet had none);
  -- grade_point is 10, 9, 8, 7, 6, 5, 4 or 0. internal_marks is NULL for papers without internal
  -- assessment; external_marks is NULL when absent. Marks are those of the counted attempt.
  -- exam is the exam session of that attempt, like 'DEC 2023'; exam_type is 'REGULAR' or 'REAPPEAR'.

Rules:
- Join the views on student_id.
- Use the filters you are given EXACTLY: same columns, same values, with = or IN only. Never filter
  batch, college_id, branch_id, semester, paper, roll_number, grade, exam or exam_type in any other way
  (no LIKE, no ranges), and never add one of them that isn't in your filters.
- Round averages and percentages to 2 decimals and include a count column with each of them.
- Group by name columns (college, branch, paper). Order grouped results by the computed value.
- Rankings: ORDER BY the ranked value, then roll_number. Return at most {MAX_ROWS} rows.
- If the views cannot answer the question (e.g. sections, result dates, gender, attendance, fees), reply
  exactly: NOT_AVAILABLE: <what is missing>. Never present another column (a roll number, an id) as
  the missing data.
- Otherwise reply with the SQL only: no explanation, no markdown.

Verified examples (question | filters, then SQL):
""" + "\n".join(f"-- {d}\n{s}" for d, s in EXAMPLES)


def extract_sql(reply):
    m = re.search(r"```(?:sql)?\s*(.*?)```", reply, re.S | re.I)
    return (m.group(1) if m else reply).strip().rstrip(";")


def sql_request(question, history, frame, scope, feedback="", doubtful=()):
    earlier = [m["content"] for m in history if m["role"] == "user"][-1:]
    lines = [f"Question: {question}"]
    if earlier:
        lines.append(f"Earlier question in this conversation: {earlier[0]}")
    lines += [f"Interpreted as: {describe(frame, scope)}", "", "Filters to use exactly:", filters_text(scope)]
    if frame.measure == "pass_rate" and frame.pass_basis:
        lines.append("Pass basis: " + (
            "PER STUDENT: first MIN(passed) per student_id, then the % of students (like the per-student example)"
            if frame.pass_basis == "per_student" else "PER ATTEMPT: the % of paper_results rows with passed = 1"))
    if doubtful:
        lines.append(f"Check first: can the views' columns express {', '.join(repr(d) for d in doubtful)}? If not, reply "
                     "NOT_AVAILABLE: <what is missing>. Never leave it out and never invent a rule for it.")
    return "\n".join(lines) + feedback


def llm_write_sql(request):
    """LLM 2. Returns the model's raw reply (SQL, or NOT_AVAILABLE: ...)."""
    return call_llm(get_llm(), [SystemMessage(SQL_PROMPT), HumanMessage(request)]).content.strip()
