# Tech stack
- Python 3.12 only (`requires-python >=3.12,<3.13`, `.python-version`). venv at `.venv`; `uv.lock` exists but pip + requirements files are the documented path.
- Requirements layering: `requirements.txt` (runtime) <- `requirements-import.txt` (+alembic, bs4, lxml, tenacity) <- `requirements-dev.txt` (+pytest, pytest-asyncio). `pyproject.toml` deps mirror runtime only.
- FastAPI + uvicorn, SQLAlchemy 2 (typed mappings), pydantic v2 / pydantic-settings, psycopg 3, pgvector, Alembic.
- MCP: official `mcp` SDK v2 (low-level Server + StreamableHTTPSessionManager, stateless).
- OpenAI SDK for embeddings (`text-embedding-3-small`, dims fixed at 1536 by validation).
- langdetect for language detection; httpx for DTU HTTP calls.
- DB: PostgreSQL 17 with pgvector (`pgvector/pgvector:pg17` in docker compose); prod Supabase. Tests: in-memory SQLite.
- Deploy: Vercel (`vercel.json`, region cdg1, entrypoint `app.main:app`); Docker for local stack.
