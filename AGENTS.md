# Repository Guidelines

## Project Structure & Module Organization

Backend code is split by responsibility. `core/agents/` contains the LangGraph content pipeline, `core/models/` holds Pydantic schemas and SQLAlchemy entities, `core/publishers/` provides platform adapters, and `core/scheduler/` handles cron orchestration. Entry points live in `apps/api/` (FastAPI) and `apps/worker/` (scheduler). The React 19/Vite admin console is under `apps/web/src/`, with pages, reusable components, hooks, and API utilities in separate folders. Accounts are operator-managed database rows created through the console (`configs/accounts.yaml` is only a field example and test fixture). Keep architecture notes in `docs/`, static frontend assets in `apps/web/public/assets/`, and Python tests in `tests/`.

## Build, Test, and Development Commands

- `python -m pip install -e '.[dev]'` installs the Python package and test dependencies.
- `uvicorn apps.api.main:app --reload` starts the API locally on port 8000.
- `python -m apps.worker.main` starts configured account schedules.
- `pytest` runs the backend suite; use `pytest tests/test_api.py -q` for a focused run.
- `cd apps/web && npm install && npm run dev` starts the console on port 3000.
- From `apps/web`, `npm run lint` checks TypeScript/React rules and `npm run build` type-checks and produces `dist/`.

## Coding Style & Naming Conventions

Use four-space indentation, type hints, and PEP 8 naming in Python: `snake_case` functions/modules and `PascalCase` classes. Keep domain DTOs in `core/models/schemas.py` and database records in `entities.py`. In TypeScript, follow the existing ESLint configuration, use `PascalCase.tsx` for components/pages, `use-*` or `useX` for hooks, and the `@/` import alias. Preserve the local file's quote and semicolon style; run lint before submitting.

## Testing Guidelines

Pytest and `pytest-asyncio` drive backend tests. Name files `test_<area>.py` and tests `test_<behavior>`. Reuse `tests/conftest.py`, which isolates tests in temporary SQLite storage and forces mock integrations. Add regression coverage for API status transitions, schemas, schedulers, and pipeline changes. No frontend test runner is configured; at minimum run lint and build for UI changes.

## Commit & Pull Request Guidelines

Follow the repository's Conventional Commit pattern, such as `feat(web): add review filters`, `fix(api): reject invalid state`, or `docs: clarify setup`. Keep commits focused. Pull requests should explain intent and validation performed, link relevant issues, note configuration or migration effects, and include screenshots for visible UI changes. Never commit secrets or platform credentials; copy `.env.example` locally and use environment variables.
