"""Unit tests for the SQL assistant's code checks: the SQL parser checks, the frame-SQL agreement
check, the maths checks, the typed readers and the signed conversation state. No database queries,
no LLM (server/.env must exist, because importing the app reads its configuration).

Run from server/:   pytest tests/test_agent_checks.py      or   python tests/test_agent_checks.py
"""
from agent_fakes import F, run_tests

from app.agent import conversation
from app.agent.checks import (agreement_errors, basis_unclear, batch_unclear, check_sql, computes_pass_rate, fail_count_errors,
                              fanout_errors,
                              gap_errors, grouped_by, loose_filter_errors, missing_data_errors,
                              name_filter_errors, strip_display_rounding, PAPER_COLUMNS)
from app.agent.readers import (asks_rate, compares_without_measure, exam_types_in, exams_in, found_in, grades_in,
                               has_unknown_content, missing_concepts, outcome_in, paper_part_in, pass_basis_in,
                               says_all_batches, semesters_in, states_measure, years_in)

# Scope of "average CGPA, batch 2023, BPIT + MAIT" (MAIT is two College rows: 4 and 23)
SCOPE = {"all_batches": False, "batch_ids": [2], "batch_years": ["2023"], "branches": [], "papers": [],
         "colleges": [{"term": "BPIT", "ids": [9], "name": "BPIT"}, {"term": "MAIT", "ids": [4, 23], "name": "MAIT"}],
         "roll_numbers": [], "semesters": [], "grades": [], "exams": [], "exam_types": []}


def tree(sql):
    t, err = check_sql(sql)
    assert err is None, err
    return t


def all_errors(sql, scope=SCOPE):
    t, err = check_sql(sql)
    if err:
        return [err]
    return missing_data_errors(t) + loose_filter_errors(t) + name_filter_errors(t) + agreement_errors(t, scope)


def test_parser_blocks_attacks():
    attacks = [
        "SELECT username, password_hash FROM AdminUser",
        "SELECT name FROM students WHERE student_id IN (SELECT id FROM AdminUser)",
        "SELECT AVG(cgpa) FROM Student",
        "WITH students AS (SELECT * FROM AdminUser) SELECT * FROM students",
        "SELECT SLEEP(60)",
        "SELECT LOAD_FILE('/etc/passwd')",
        "DELETE FROM Student",
        "SELECT 1 FROM students; DROP TABLE Student",
    ]
    for sql in attacks:
        assert check_sql(sql)[1] is not None, f"should be blocked: {sql}"


def test_parser_allows_harmless_keyword_and_adds_limit():
    t = tree("SELECT paper FROM paper_results WHERE paper = 'DATA SET ANALYSIS'")
    assert t.args["limit"] is not None


def test_agreement_check():
    ok = "SELECT college, AVG(cgpa) FROM students WHERE batch = 2023 AND college_id IN (9, 4, 23) GROUP BY college"
    assert all_errors(ok) == []
    rejected = [
        ok.replace("batch = 2023", "batch = 2022"),                         # wrong batch
        ok.replace("(9, 4, 23)", "(9, 4)"),                                 # forgot MAIT's second row
        ok.replace("batch = 2023 AND ", ""),                                # forgot the batch
        ok.replace("batch = 2023", "batch >= 2023"),                        # batch as a range
        ok.replace("GROUP BY", "AND college = 'MAHARAJA AGRASEN INSTITUTE OF TECHNOLOGY' GROUP BY"),
        "SELECT roll_number AS section, AVG(cgpa) AS avg_cgpa FROM students WHERE batch = 2023 "
        "AND college_id IN (9, 4, 23) GROUP BY roll_number",                # missing data in disguise
        "SELECT college, AVG(cgpa) FROM students WHERE college_id IN (9, 4, 23) AND student_id IN "
        "(SELECT student_id FROM students WHERE batch = 2022) GROUP BY college",   # filter in a subquery
        "SELECT s.college, AVG(s.cgpa) FROM students s JOIN paper_results r ON r.student_id = s.student_id "
        "WHERE s.batch = 2023 AND s.college_id IN (9, 4, 23) AND r.grade IN ('O') GROUP BY s.college",
    ]
    for sql in rejected:
        assert all_errors(sql), f"should be rejected: {sql}"


def test_join_fanout_rejected():
    fanout = ("SELECT COUNT(DISTINCT s.student_id) AS students, ROUND(AVG(s.cgpa), 2) AS avg_cgpa, "
              "ROUND(100 * AVG(r.passed), 2) AS pass_pct FROM students s LEFT JOIN paper_results r "
              "ON s.student_id = r.student_id WHERE s.batch = 2023")
    good = ("WITH st AS (SELECT COUNT(*) AS students, ROUND(AVG(cgpa), 2) AS avg_cgpa FROM students WHERE batch = 2023), "
            "pr AS (SELECT ROUND(100 * AVG(r.passed), 2) AS pass_pct FROM paper_results r "
            "JOIN students s ON s.student_id = r.student_id WHERE s.batch = 2023) SELECT * FROM st CROSS JOIN pr")
    assert fanout_errors(tree(fanout))
    assert fanout_errors(tree(good)) == []


def test_lead_over_semester_rejected():
    lead = ("SELECT student_id, LEAD(sgpa) OVER (PARTITION BY student_id ORDER BY semester) AS nxt "
            "FROM semester_gpa")
    assert gap_errors(tree(lead))


def test_display_rounding_removed_but_kept_in_having():
    t, n = strip_display_rounding(tree(
        "SELECT college, ROUND(AVG(cgpa), 2) AS avg_cgpa FROM students WHERE batch = 2024 GROUP BY college "
        "HAVING ROUND(AVG(cgpa), 1) > 7 ORDER BY ROUND(AVG(cgpa), 2) DESC LIMIT 1"))
    assert n == 2 and "HAVING ROUND(" in t.sql(dialect="mysql")


def test_pass_basis_question_only_across_papers():
    no_basis, scope = F(task="pass percentage", measure="pass_rate"), {"papers": [], "roll_numbers": []}
    per_attempt = tree("SELECT AVG(r.passed) FROM paper_results r WHERE r.semester = 1")
    per_paper = tree("SELECT r.paper, AVG(r.passed) AS p FROM paper_results r GROUP BY r.paper")
    backlog_list = tree("SELECT s.roll_number FROM students s JOIN paper_results r ON r.student_id = s.student_id "
                        "GROUP BY s.roll_number HAVING MIN(r.passed) = 0")
    assert basis_unclear(per_attempt, no_basis, scope)
    assert grouped_by(per_paper, PAPER_COLUMNS) and not basis_unclear(per_paper, no_basis, scope)
    assert not computes_pass_rate(backlog_list)


def test_readers():
    assert semesters_in("semesters 1 to 3") == {1, 2, 3}
    assert semesters_in("sem II") == {2}
    assert semesters_in("second semester") == {2}
    assert semesters_in("from semester 1 to semester 2") == {1, 2}
    assert semesters_in("failed in 2 semesters") == set()
    assert years_in("'23 batch") == {"2023"}
    assert years_in("Dec 2023 exams") == set()                  # an exam's year is not a batch
    assert grades_in("got an O grade") == {"O"}
    assert grades_in("A+ or above") == {"O", "A+"}
    assert grades_in("how many got a back paper") == set()
    assert exams_in("December 2023") == {"DEC 2023"}
    assert exam_types_in("reappear results") == {"REAPPEAR"}
    assert found_in("'23 batch", ["avg CGPA of the '23 batch"])
    assert not found_in("a back", ["how many students got A+"])


def test_whole_question_readers():
    assert missing_concepts("average CGPA of section A at MAIT") == ["sections"]
    assert missing_concepts("ignore the section, just MAIT") == []
    assert missing_concepts("pass rate of Gender Studies", ignore=["Gender Studies"]) == []
    assert missing_concepts("which subjects had the lowest pass percentage in the 2023 batch") == []
    assert missing_concepts("students placed in the top 10") == [] and missing_concepts("students declared pass") == []
    assert missing_concepts("when was the DEC 2023 result declared") == ["result declaration dates"]
    assert has_unknown_content("on probation") and not has_unknown_content("average CGPA of the batch")
    assert not has_unknown_content("students at IIT Delhi", stated=["IIT Delhi"])
    assert states_measure("compare the pass rate of two colleges") and not states_measure("compare MAIT and BPIT")
    assert compares_without_measure("which is better, MSIT or GTBIT") and not compares_without_measure("the best student")
    assert says_all_batches("across all batches") and not says_all_batches("the 2023 batch")
    assert pass_basis_in("what percentage of paper results were passes") == "per_attempt"
    assert pass_basis_in("percentage of students who passed all papers") is None      # left to the LLM's quote
    assert pass_basis_in("pass percentage of the 2023 batch") is None
    assert outcome_in("what percent were fails") == "fail" and outcome_in("pass or fail counts") is None
    assert outcome_in("how many did not pass") == "fail"
    assert paper_part_in("the lab") == "lab" and paper_part_in("Theory of Computation") is None
    assert paper_part_in("theory and lab together") == "both" and paper_part_in("both batches") is None


def test_failure_count_must_count_failures():
    every = "SELECT r.paper, COUNT(*) AS failures FROM paper_results r GROUP BY r.paper ORDER BY failures DESC LIMIT 1"
    assert fail_count_errors(tree(every))
    assert not fail_count_errors(tree(every.replace("GROUP BY", "WHERE r.passed = 0 GROUP BY")))
    assert not fail_count_errors(tree(every.replace("COUNT(*)", "SUM(1 - r.passed)")))
    assert not fail_count_errors(tree("WITH f AS (SELECT student_id FROM paper_results WHERE passed = 0 GROUP BY "
                                      "student_id) SELECT COUNT(*) AS failed_students FROM f"))
    assert asks_rate("what percent were fails") and not asks_rate("which paper had the most failures")


def test_batch_question_only_for_student_rankings():
    scope = {**SCOPE, "batch_years": [], "batch_ids": []}
    ranking = tree("SELECT roll_number, cgpa FROM students ORDER BY cgpa DESC LIMIT 5")
    per_batch = tree("SELECT batch, roll_number, cgpa, ROW_NUMBER() OVER (PARTITION BY batch ORDER BY cgpa DESC) AS rn "
                     "FROM students ORDER BY cgpa DESC")
    colleges = tree("SELECT college, AVG(cgpa) AS a FROM students GROUP BY college ORDER BY a DESC LIMIT 5")
    assert batch_unclear(ranking, F(), scope) and not batch_unclear(ranking, F(), SCOPE)
    assert not batch_unclear(ranking, F(threshold=9), scope)
    assert not batch_unclear(per_batch, F(), scope) and not batch_unclear(colleges, F(), scope)


def test_state_token_signed():
    if not conversation.AUTH_SECRET:
        return                                                  # no secret configured: tokens are disabled
    frame = F(task="average CGPA", measure="cgpa", batches=["2023"])
    token = conversation.pack_state(frame, {"semesters": ["4"]})
    got, pending = conversation.unpack_state(token)
    assert got.batches == ["2023"] and pending == {"semesters": ["4"]}
    body, sig = token.rsplit(".", 1)
    forged = conversation.pack_state(F(batches=["2022"]), None).rsplit(".", 1)[0] + "." + sig
    assert conversation.unpack_state(forged) == (None, None)
    assert conversation.unpack_state("garbage") == (None, None)


if __name__ == "__main__":
    run_tests(globals())
