# Commands
- Setup: `python3.12 -m venv .venv && source .venv/bin/activate && python -m pip install -r requirements-dev.txt`; `cp .env.example .env`.
- Full stack: `docker compose up --build` (Postgres + migrations + API on :8000).
- Dev server: `uvicorn app.main:app --reload` (set `MCP_TOKEN` or `/mcp` is not mounted).
- Migrations: `alembic upgrade head`; new revision file follows `migrations/versions/YYYYMMDD_NNNN_<slug>.py`.
- Tests: `pytest -q` (fully offline).
- Import smoke: `python -m importer.course_xml_cli --academic-year 2026-2027 --limit 20`.
- Other CLIs: `python -m importer.course_embedding_cli`, `python -m importer.study_plan_cli`, `python -m importer.specialization_cli`; snapshot download: `python scripts/get_all_course_numbers.py`, `scripts/get_all_course_information.py`, `scripts/get_all_study_information.py`. Exact flags/order: `scripts/update_supabase.md`.
- Env: WSL2 Linux; standard GNU tools.
