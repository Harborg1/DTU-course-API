# Conventions
- PEP 8, 4 spaces, explicit type hints, modern 3.12 syntax (`X | None`, `from datetime import UTC`). No enforced formatter/linter; imports grouped stdlib / third-party / local.
- SQLAlchemy 2 style: `Mapped[...]` + `mapped_column`; cross-dialect column types via `.with_variant` so SQLite tests work.
- Route/MCP handlers thin; shared query logic in `app/services/`. MCP handlers are sync `_handle_<tool>(arguments) -> dict`, return via `_json_result`; adding a tool = schema dict + `Tool(...)` + add to `ALL_TOOLS` + handler dispatch in `server.py`.
- Config via `Settings` fields (env var = upper-case field name); new vars must be added to `.env.example` (and docker-compose if relevant).
- Tests: `tests/test_<feature>.py`, `test_<behavior>`; reuse `tests/conftest.py` fixtures (`db_session`, `sample_courses`, `client`). conftest sets env (`DATABASE_URL=sqlite://`, `MCP_TOKEN=test-mcp-token`, semantic + DTU keyword search disabled) before importing app. Parser tests use reduced saved fixtures in `tests/fixtures/` — never live DTU requests.
- Commits: short imperative, Conventional Commit prefixes (`feat(search):`, `fix(mcp):`, `chore(data):`). Data-refresh commits come from the bot.
- Update migrations / `.env.example` / README / MCP docs when their contracts change. Never commit `.env*` files with secrets.
