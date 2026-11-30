# Task completion
- Run `pytest -q` (offline, must pass; also run by the data-refresh workflow).
- Add focused regression tests for every behavior change (success + validation/auth/missing-data/db/import-failure paths as relevant).
- Schema change => new Alembic revision; verify models still work on SQLite.
- New env var => `.env.example` (+ docker-compose); MCP tool contract change => README tool table / docs.
- If runtime code was touched, ensure `app/` doesn't import Vercel-excluded packages (`importer`, `scripts`, `migrations`).
- No linter/formatter/type checker configured.
