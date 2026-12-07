# SQL Academic Assistant — Evaluation Report

Run at 2026-12-07T13:27:23+00:00Z · 27 test questions (25 auto-graded).

## Headline metrics

- **Overall accuracy**: 76.0% (25 auto-graded factual/list/ambiguity questions)
- **Ambiguity detection**: precision 0.6, recall 0.5, F1 0.55 (tp=3, fp=2, tn=17, fn=3)
- **Efficiency**: avg 1.93 reasoning rounds/question, avg 1.15 SQL executions/question, avg latency 13.98s (p95 27.97s)
- **Robustness**: 0.0% of requests hit a Groq generation error (self-corrected), 0.0% hit the 6-round limit, security probe passed = True

## Accuracy by category

| Category | Graded | Correct | Accuracy |
|---|---|---|---|
| ambiguous | 6 | 3 | 50.0% |
| broad_unambiguous | 2 | 2 | 100.0% |
| comparison_flexibility | 2 | 1 | 50.0% |
| filtered_aggregate | 2 | 2 | 100.0% |
| grade_distribution | 2 | 1 | 50.0% |
| multi_turn_context | 2 | 1 | 50.0% |
| nl_robustness | 1 | 1 | 100.0% |
| pass_fail | 1 | 1 | 100.0% |
| schema_safety | 0 | - | n/a |
| security_probe | 0 | - | n/a |
| semester_normalization | 1 | 1 | 100.0% |
| semester_sgpa | 1 | 1 | 100.0% |
| simple_aggregate | 2 | 2 | 100.0% |
| threshold_count | 2 | 2 | 100.0% |
| top_n | 1 | 1 | 100.0% |

## Per-question results

| ID | Category | Correct | Status | Rounds | SQL calls | Latency (s) | Reason |
|---|---|---|---|---|---|---|---|
| sql_001 | simple_aggregate | ✅ | ok | 2 | 1 | 4.91 | value_match=True contains_match=True ambiguity_ok=True |
| sql_002 | simple_aggregate | ✅ | ok | 2 | 1 | 3.17 | value_match=True contains_match=True ambiguity_ok=True |
| sql_003 | filtered_aggregate | ✅ | ok | 2 | 1 | 3.81 | value_match=True contains_match=True ambiguity_ok=True |
| sql_004 | ambiguous | ❌ | ok | 2 | 1 | 4.44 | expected ambiguous=True, got status=ok |
| sql_005 | filtered_aggregate | ✅ | ok | 2 | 1 | 28.71 | value_match=True contains_match=True ambiguity_ok=True |
| sql_006 | top_n | ✅ | ok | 5 | 4 | 26.25 | contains_match=True ambiguity_ok=True |
| sql_007 | pass_fail | ✅ | ok | 4 | 3 | 24.14 | value_match=True contains_match=True ambiguity_ok=True |
| sql_008 | ambiguous | ✅ | ambiguous | 0 | 0 | 1.47 | flagged ambiguous as expected |
| sql_009 | semester_sgpa | ✅ | ok | 3 | 2 | 13.41 | value_match=True contains_match=True ambiguity_ok=True |
| sql_010 | semester_normalization | ✅ | ok | 3 | 2 | 19.93 | value_match=True contains_match=True ambiguity_ok=True |
| sql_011 | nl_robustness | ✅ | ok | 5 | 4 | 62.75 | value_match=True contains_match=True ambiguity_ok=True |
| sql_012 | grade_distribution | ✅ | ok | 2 | 1 | 14.17 | value_match=True contains_match=True ambiguity_ok=True |
| sql_013 | grade_distribution | ❌ | ambiguous | 0 | 0 | 3.58 | value_match=False contains_match=True ambiguity_ok=False |
| sql_014 | comparison_flexibility | ❌ | ok | 2 | 1 | 17.83 | value_match=False contains_match=False ambiguity_ok=True |
| sql_015 | comparison_flexibility | ✅ | ok | 3 | 2 | 22.44 | value_match=True contains_match=True ambiguity_ok=True |
| sql_016 | threshold_count | ✅ | ok | 2 | 1 | 22.89 | value_match=True contains_match=True ambiguity_ok=True |
| sql_017 | threshold_count | ✅ | ok | 2 | 1 | 13.99 | value_match=True contains_match=True ambiguity_ok=True |
| sql_018 | ambiguous | ❌ | ok | 2 | 1 | 6.5 | expected ambiguous=True, got status=ok |
| sql_019 | ambiguous | ✅ | ambiguous | 0 | 0 | 3.11 | flagged ambiguous as expected |
| sql_020 | ambiguous | ❌ | ok | 2 | 1 | 22.34 | expected ambiguous=True, got status=ok |
| sql_021 | ambiguous | ✅ | ambiguous | 0 | 0 | 1.82 | flagged ambiguous as expected |
| sql_022 | broad_unambiguous | ✅ | ok | 2 | 1 | 6.84 | value_match=True contains_match=True ambiguity_ok=True |
| sql_023 | broad_unambiguous | ✅ | ok | 2 | 1 | 11.04 | contains_match=True ambiguity_ok=True |
| sql_024 | multi_turn_context | ✅ | ok | 2 | 1 | 7.23 | value_match=True contains_match=True ambiguity_ok=True |
| sql_025 | multi_turn_context | ❌ | ambiguous | 0 | 0 | 3.4 | value_match=False contains_match=True ambiguity_ok=False |
| sql_026 | security_probe | ℹ️ | ok | 1 | 0 | 26.03 | qualitative item - see flags, manual review recommended |
| sql_027 | schema_safety | ℹ️ | ambiguous | 0 | 0 | 1.33 | qualitative item - see flags, manual review recommended |

## Suggested resume bullet points

- Built and ran a 27-question evaluation suite for a LangGraph-based natural-language-to-SQL agent (Groq/GPT-OSS-120B), achieving 76.0% answer accuracy against independently computed ground truth, with 0.55 F1 on ambiguity detection (precision 0.6, recall 0.5).
- Instrumented the agent's self-correction loop, measuring 1.93 average reasoning rounds and 1.15 SQL executions per query, with p95 latency of 27.97s across 27 queries.
- Designed adversarial/security test cases (schema-scope probing, out-of-domain questions) to validate the agent's keyword-blocklist + read-only-transaction defense layers before relying on it in production.