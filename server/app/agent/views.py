"""Semantic views: the domain rules live in code, not in the prompt.

The LLM never sees the raw tables. It can read three views, and their
definitions are put in front of its query as CTEs before it runs, so nothing
is created in the database.

  students       one row per student: batch as a number, clean college/branch
                 names (duplicate College rows like MAIT's two share one name)
  semester_gpa   one row per student x semester: semester as a number
                 ('01' and '1' are the same)
  paper_results  one row per student x paper: the attempt that counts (passed
                 first, then highest marks, then the latest exam), `passed` =
                 1/0 with the official pass rule, clean subject name, that
                 attempt's grade, grade point, marks and exam session

Left out on purpose, because the data can't support a correct answer:
sections (the Section table is empty), result dates (ExamSession.result_date
is the load time), credits earned (credits_secured reaches 27 for one paper).

Row-level security: ``view_sql(..., college_ids=[...])`` restricts every view
to some colleges, whatever SQL the LLM writes. Unused while the assistant is
super-admin only.
"""
import time

import sqlglot
from sqlglot import exp

from app.agent.constants import VIEWS
from app.agent.runner import run_readonly

PASSING = "('O','A+','A','B+','B','C','P')"
KNOWN_GRADES = "('O','A+','A','B+','B','C','P','F')"
PASS_ROW = (f"CASE WHEN sr.grade IN {PASSING} "
            f"OR (sr.grade NOT IN {KNOWN_GRADES} AND sr.total_marks >= 40) THEN 1 ELSE 0 END")
GRADE_POINT_SQL = ("CASE TRIM(sr.grade) WHEN 'O' THEN 10 WHEN 'A+' THEN 9 WHEN 'A' THEN 8 WHEN 'B+' THEN 7 "
                   "WHEN 'B' THEN 6 WHEN 'C' THEN 5 WHEN 'P' THEN 4 WHEN 'F' THEN 0 END")
# 'DEC, 2023 REGULAR' and 'December, 2024 REGULAR' -> 'DEC 2023', 'DEC 2024'
EXAM_SQL = "CONCAT(UPPER(LEFT(TRIM(es.exam_name), 3)), ' ', REGEXP_SUBSTR(es.exam_name, '[0-9]{4}'))"
CLEAN_SQL = "TRIM(REGEXP_REPLACE(UPPER(REPLACE({col}, '&', ' AND ')), '[^A-Z0-9]+', ' '))"
SEMESTER_SQL = "CAST(REGEXP_REPLACE({col}, '[^0-9]', '') AS UNSIGNED)"


def view_sql(name, college_ids=None):
    rls = f"WHERE s.`collegeId` IN ({', '.join(str(int(i)) for i in college_ids)})" if college_ids else ""
    if name == "students":
        return (f"SELECT s.id AS student_id, s.roll_number, s.name, CAST(b.year AS UNSIGNED) AS batch, "
                f"s.`collegeId` AS college_id, {CLEAN_SQL.format(col='c.name')} AS college, "
                f"s.`branchId` AS branch_id, {CLEAN_SQL.format(col='br.name')} AS branch, s.cgpa "
                f"FROM `Student` s JOIN `Batch` b ON b.id = s.`batchId` JOIN `College` c ON c.id = s.`collegeId` "
                f"LEFT JOIN `Branch` br ON br.id = s.`branchId` {rls}").strip()
    if name == "semester_gpa":
        join = f"JOIN `Student` s ON s.id = g.student_id {rls}" if college_ids else ""
        return (f"SELECT g.student_id, {SEMESTER_SQL.format(col='g.semester')} AS semester, g.sgpa "
                f"FROM `StudentSgpa` g {join}").strip()
    if name == "paper_results":
        join = f"JOIN `Student` s ON s.id = sr.`studentId` {rls}" if college_ids else ""
        # One row per student x paper: the attempt that counts (passed first, then highest marks, then the
        # latest exam), with that attempt's grade, marks and exam session. attempts = how many there were.
        return (f"SELECT student_id, paper_id, paper_code, paper, semester, credits, passed, grade, grade_point, "
                f"internal_marks, external_marks, total_marks, exam, exam_type, attempts FROM ("
                f"SELECT sr.`studentId` AS student_id, sr.`paperId` AS paper_id, p.code AS paper_code, "
                f"{CLEAN_SQL.format(col='p.name')} AS paper, {SEMESTER_SQL.format(col='p.semester')} AS semester, "
                f"p.credits, {PASS_ROW} AS passed, NULLIF(TRIM(sr.grade), '') AS grade, "
                f"{GRADE_POINT_SQL} AS grade_point, sr.internal_marks, sr.external_marks, sr.total_marks, "
                f"{EXAM_SQL} AS exam, es.examination_type AS exam_type, "
                f"ROW_NUMBER() OVER (PARTITION BY sr.`studentId`, sr.`paperId` ORDER BY {PASS_ROW} DESC, "
                f"sr.total_marks DESC, sr.`examSessionId` DESC) AS pick, "
                f"COUNT(*) OVER (PARTITION BY sr.`studentId`, sr.`paperId`) AS attempts "
                f"FROM `StudentResult` sr JOIN `Paper` p ON p.id = sr.`paperId` "
                f"LEFT JOIN `ExamSession` es ON es.id = sr.`examSessionId` {join}) a WHERE pick = 1")
    raise ValueError(name)


def wrap_with_views(tree, college_ids=None):
    """Put the definitions of the views the query uses in front of it, before the query's own CTEs."""
    tree = tree.copy()
    own = tree.args.get("with_")
    own_sql = [c.sql(dialect="mysql") for c in own.expressions] if own else []
    used = {t.name.lower() for t in tree.find_all(exp.Table)}
    tree.set("with_", None)
    views = [f"{v} AS ({view_sql(v, college_ids)})" for v in VIEWS if v in used]
    ctes = views + own_sql
    return (f"WITH {', '.join(ctes)} " if ctes else "") + tree.sql(dialect="mysql")


def run_on_views(sql, college_ids=None):
    tree = sqlglot.parse_one(sql, read="mysql")
    t0 = time.time()
    df = run_readonly(wrap_with_views(tree, college_ids))
    return df, round(time.time() - t0, 2)
