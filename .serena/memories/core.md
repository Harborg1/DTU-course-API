# dtu-course-api — core

Read-only MCP server (FastAPI host) over official DTU course/study data in PostgreSQL (Supabase in prod, Vercel deploy). Consumer: Microsoft Copilot Studio.
Flow: DTU sources -> `importer/` -> Postgres -> `app.main:app` `/mcp` -> Copilot Studio.

## Source map
- `app/main.py`: FastAPI app; routes only `/` and `/health` (`app/api/routes/`); `/mcp` mounted via `_MCPAppProxy` ONLY when `MCP_TOKEN` set; transport recreated per lifespan.
- `app/mcp_server/server.py`: the whole MCP server — tool schemas, `ALL_TOOLS`, `_handle_*` handlers, bearer middleware (hmac compare), `transport_security_for_url`. Stateless Streamable HTTP, low-level `mcp.server.Server` (mcp>=2). `main.py` there is a re-export shim only; `tools/` is empty.
- Six tools: search_courses, get_course, get_courses (<=50), get_new_courses, get_study_plan, get_specializations. All require `academic_year` (canonical `YYYY-YYYY`; common spellings normalized server-side).
- Copilot Studio bills per tool call (~5 credits each): design goal is one call per question. List tools accept optional `include` (extra course fields; plan/specialization tools return them in `course_details`); keep new params optional and responses backward compatible. Setup/measurement notes: `docs/copilot_studio.md`.
- `app/services/`: search (hybrid: Postgres full-text + pgvector semantic + live DTU keyword search, reciprocal rank fusion), course_change (catalog year diff), department (name->code aliases), language (da/en response language), embedding (OpenAI).
- `app/models/`: Course (unique course_number+academic_year) + CourseTranslation (per language_code `da-DK`/`en-GB`, holds tsvector + 1536-dim embedding), StudyPlan, Specialization, ImportRun, ImportFailure.
- `app/config.py`: pydantic-settings `Settings`, `get_settings()` is lru_cached (tests call `cache_clear()`).
- `app/database.py`: URL normalization to `postgresql+psycopg://`; Supabase transaction pooler (`:6543`) => NullPool + `prepare_threshold=None`; module-level `engine`/`SessionLocal`.
- `importer/`: parsers/importers/CLIs for course XML, embeddings, study plans, specializations. Upsert keyed by content hash; changing translation text invalidates its embedding.
- `app/data/`: committed raw snapshots (`course_information/<number>.txt` XML, study_information, URL lists); `course_numbers.txt` at root.
- `migrations/versions/`: Alembic, filenames `YYYYMMDD_NNNN_<slug>.py`; env uses `MIGRATION_DATABASE_URL` falling back to `DATABASE_URL`.
- `scripts/`: snapshot downloaders, `compare_databases.py`; `scripts/update_supabase.md` = full prod refresh procedure.
- `github_actions/course_data_refresh.py` + `.github/workflows/check-course-data.yml`: weekly snapshot refresh -> PR on branch `automation/refresh-dtu-course-data`. No DB credentials; DB import/embeddings are manual.

## Invariants
- Vercel bundle excludes `importer/`, `migrations/`, `scripts/`, `app/data/`, `tests/` etc. (`vercel.json`): runtime code in `app/` must never import from those.
- Models must work on both Postgres and SQLite (tests): use `.with_variant(...)` types (TSVECTOR->Text, Vector->JSON).
- README and much of the docs are in Danish.
- Untracked scratch files (`*.txt` notes, `.env.local`, `.env.compare`) exist at root; ignore them.

See `mem:tech_stack`, `mem:conventions`, `mem:suggested_commands`, `mem:task_completion`.
