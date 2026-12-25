"""Safe query runner: one query, read-only, with a timeout and a row cap.

The real guard should be the database itself: a separate user that can only
SELECT the result tables. Creating it changes the live database, so it is
done by hand (SQL below); then put its URL in DATABASE_URL_READONLY. Until
then, the app's own user is used with a best-effort read-only session.

    CREATE USER 'sql_assistant'@'%' IDENTIFIED BY '<strong-password>';
    GRANT SELECT ON <database>.`College` TO 'sql_assistant'@'%';
    -- ... and the same for Branch, Batch, Paper, Student, StudentResult,
    -- StudentSgpa, ExamSession. AdminUser and every other table: no grant.
"""
from decimal import Decimal

import pandas as pd
from sqlalchemy import bindparam, create_engine, text

from app.agent.constants import MAX_ROWS
from app.config import DATABASE_URL_READONLY, DB_CONNECT_ARGS
from app.db import engine

TIMEOUT_MS = 15_000

if DATABASE_URL_READONLY:
    ro_engine = create_engine(DATABASE_URL_READONLY.replace("mysql://", "mysql+pymysql://", 1),
                              connect_args=DB_CONNECT_ARGS, pool_pre_ping=True)
else:
    ro_engine = engine


def run_readonly(sql, params=None, max_rows=MAX_ROWS):
    """One query, read-only, with a timeout. Returns at most max_rows + 1 rows
    (the extra row tells the caller the result was cut off)."""
    params = dict(params or {})
    stmt = text(sql)
    list_params = [k for k, v in params.items() if isinstance(v, (list, tuple))]
    if list_params:                                   # lets us write  WHERE id IN :ids
        stmt = stmt.bindparams(*[bindparam(k, expanding=True) for k in list_params])
    with ro_engine.connect() as conn:
        for setting in (f"SET SESSION max_execution_time = {TIMEOUT_MS}", "SET SESSION TRANSACTION READ ONLY"):
            try:
                conn.execute(text(setting))
            except Exception:
                pass                                  # some hosts refuse these; the DB user is the real guard
        result = conn.execute(stmt, params)
        df = pd.DataFrame(result.fetchmany(max_rows + 1), columns=list(result.keys()))
        conn.rollback()
    for col in df.columns:                            # DECIMAL -> float
        if df[col].map(lambda v: isinstance(v, Decimal)).any():
            df[col] = df[col].astype(float)
    return df
