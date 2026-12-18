# Contributing to Unison

Thank you for contributing to **Unison**!

## Development Setup

1. Fork and clone the repository.
2. Create a Python virtual environment inside `backend/.venv`:
   ```bash
   python -m venv backend/.venv
   # Windows:
   .\backend\.venv\Scripts\pip install -r backend\requirements.txt
   # macOS / Linux:
   source backend/.venv/bin/activate
   pip install -r backend/requirements.txt
   ```
   *(If `asyncpg`/`arq` lack wheels on your Python version, install the core dependencies listed in `backend/pyproject.toml` plus `pytest` and `pytest-asyncio`.)*
3. Start the server:
   ```bash
   uvicorn app.main:app --app-dir backend --reload --port 8001
   ```

## Before Opening a Pull Request

- Run the full test suite:
  ```bash
  pytest backend/tests -v
  ```
- If you changed database models (`backend/app/db/models.py`), generate and test an Alembic migration:
  ```bash
  cd backend
  alembic revision --autogenerate -m "describe_change"
  alembic upgrade head
  ```
- Never commit `.env` files, API tokens, local `.db` files, or uploaded `media_store/` contents.
- Follow the **Channel Adapter Pattern**: provider-specific webhook parsing and outbound API logic belongs under `backend/app/adapters/`, translating into `CanonicalInboundEvent` / `CanonicalStatusEvent`.
