"""Import the backend's modules (models, outbox, analytics_events, erasure) from the data platform.

The backend reads DATABASE_URL when src.db.session is first imported, so callers set it first.
This refuses to run against the app's own database file unless explicitly allowed, and never loads
backend/.env (MEDSIGHT_SKIP_DOTENV)."""
import os
import sys
from pathlib import Path

from medlake.config import APP_DB, BACKEND_DIR


class UnsafeDatabase(RuntimeError):
    pass


def use_backend(database_url: str | None = None, *, allow_app_db: bool = False) -> None:
    os.environ["MEDSIGHT_SKIP_DOTENV"] = "1"
    if database_url:
        os.environ["DATABASE_URL"] = database_url
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise UnsafeDatabase("Set DATABASE_URL (or pass --database-url): the data platform never guesses "
                             "which database to read.")
    if url.startswith("sqlite") and not allow_app_db:
        path = url.split("sqlite:///", 1)[-1]
        if path and Path(path).resolve() == APP_DB:
            raise UnsafeDatabase("Refusing to use backend/medsight.db; pass allow_app_db=True if you mean it.")
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))


def pseudonym(kind: str, raw_id: str) -> str:
    """The backend's keyed pseudonym (single implementation, see src/jobs/analytics_events.py)."""
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from src.jobs.analytics_events import pseudonym as _p
    return _p(kind, raw_id)
