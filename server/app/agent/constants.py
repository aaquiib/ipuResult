"""Limits and names shared by the pure checks and the database-facing modules."""
MAX_ROWS = 50                                        # rows a query may return to the user
VIEWS = ["students", "semester_gpa", "paper_results"]  # the only relations the LLM's SQL may read
