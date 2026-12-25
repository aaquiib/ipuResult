"""Environment configuration for the API server.

Loads server/.env. Required keys:

  DATABASE_URL_MYSQL MySQL connection string (same one Prisma uses)
  DATABASE_ENGINE  "mysql" (TiDB/MySQL runtime)
  ADMIN_USERNAME   credential for the /admin console
  ADMIN_PASSWORD   credential for the /admin console
  AUTH_SECRET      HMAC key for session cookies — must match the client's
                   AUTH_SECRET so Next.js middleware can verify the cookie
"""
import os
from pathlib import Path

from sqlalchemy.engine import make_url

from dotenv import load_dotenv

SERVER_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(SERVER_ROOT / ".env")


def _database_url() -> str:
    engine = os.environ.get("DATABASE_ENGINE", "mysql").strip().lower()
    if engine not in {"postgres", "mysql"}:
        raise RuntimeError("DATABASE_ENGINE must be either 'postgres' or 'mysql'")
    url_key = "DATABASE_URL_MYSQL" if engine == "mysql" else "DATABASE_URL"
    url = os.environ.get(url_key, "")
    if not url:
        raise RuntimeError(f"{url_key} is not set — put it in server/.env")
    # PostgreSQL URLs remain readable for a rollback-only transition path.
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("mysql://"):
        url = url.replace("mysql://", "mysql+pymysql://", 1)
    return url


DATABASE_URL = _database_url()
DB_CONNECT_ARGS = {}

# Aiven's MySQL URL uses the mysql-client option ``ssl-mode=REQUIRED``.
# PyMySQL expects an ``ssl`` mapping instead, so translate it before the
# SQLAlchemy engine is constructed while retaining encrypted transport.
if DATABASE_URL.startswith("mysql+"):
    parsed_url = make_url(DATABASE_URL)
    query = dict(parsed_url.query)
    # Prisma uses ``sslaccept=strict`` for TiDB. It is not a PyMySQL
    # connection option, so TLS is configured below and this URL-only option
    # must not be passed through to the Python driver.
    query.pop("sslaccept", None)
    if (parsed_url.host or "").endswith(".tidbcloud.com"):
        # TiDB Cloud requires a verified TLS connection. Its public endpoint
        # certificate chains to a standard CA bundle.
        import certifi
        DB_CONNECT_ARGS["ssl"] = {"ca": certifi.where(), "check_hostname": True}
    elif query.pop("ssl-mode", "").upper() in {"REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY"}:
        # PyMySQL treats an empty mapping as false and silently opens a plain
        # TCP connection. A non-empty mapping enables TLS, matching Aiven's
        # ssl-mode=REQUIRED semantics (encryption without CA verification).
        DB_CONNECT_ARGS["ssl"] = {"check_hostname": False}
    # ``str(URL)`` deliberately masks the password as ``***``.  Render the
    # connection URL explicitly for the driver, while keeping it out of logs.
    DATABASE_URL = parsed_url.set(query=query).render_as_string(hide_password=False)

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
AUTH_SECRET = os.environ.get("AUTH_SECRET", "")

# Natural Language SQL Academic Assistant (app/agent/)
#
#   OPENAI_API_KEY      OpenAI key (sk-...). Model: OPENAI_MODEL, default gpt-4.1-mini.
#   GROQ_API_KEY        Groq key (gsk_...), used when no OpenAI key is set. Model: GROQ_MODEL.
#                       An OpenAI key (sk-...) placed in GROQ_API_KEY is also accepted.
#   LLM_SPEND_CAP_USD   OpenAI only: calls stop once the estimated spend reaches this (default 2.00).
#   LLM_USAGE_FILE      where token usage is recorded across restarts (default server/data/llm_usage.json).
#   DATABASE_URL_READONLY  optional: a database user that can only SELECT the result tables.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
if OPENAI_API_KEY or GROQ_API_KEY.startswith("sk-"):
    LLM_PROVIDER = "openai"
    LLM_API_KEY = OPENAI_API_KEY or GROQ_API_KEY
    LLM_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4.1-mini")
else:
    LLM_PROVIDER = "groq"
    LLM_API_KEY = GROQ_API_KEY
    LLM_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
# USD per 1M tokens (gpt-4.1-mini list price); only used for the OpenAI spend cap.
LLM_PRICE_PER_M = {"input": 0.40, "cached": 0.10, "output": 1.60}
LLM_SPEND_CAP_USD = float(os.environ.get("LLM_SPEND_CAP_USD", "2.00"))
LLM_USAGE_FILE = os.environ.get("LLM_USAGE_FILE", str(SERVER_ROOT / "data" / "llm_usage.json"))
DATABASE_URL_READONLY = os.environ.get("DATABASE_URL_READONLY", "")

# Session cookie: name + lifetime. The Next.js middleware reads the same name.
SESSION_COOKIE = "ipu_admin_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600

# Set to "1" in production so the cookie is HTTPS-only.
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"

# Origin allowed to call this API directly (CORS). Through the Next.js rewrite
# proxy requests are same-origin and CORS never applies; this only matters for
# direct browser calls to :8000 during development.
FRONTEND_ORIGIN = os.environ.get("FRONTEND_ORIGIN", "http://localhost:3000")
