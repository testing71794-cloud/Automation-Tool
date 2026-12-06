from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import ensure_directories, settings


ensure_directories()

_sqlite = settings.database_url.startswith("sqlite")
engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if _sqlite else {},
    future=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:  # noqa: ANN001
    if not _sqlite:
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from app import models  # noqa: F401
    from app.auth.bootstrap import maybe_bootstrap_local_admin
    from app.migrations import (
        ensure_auth_schema,
        ensure_deployment_gates_schema,
        ensure_figma_pipeline_schema,
        ensure_knowledge_schema,
        ensure_orchestration_schema,
        ensure_workers_schema,
        migrate_legacy_tables,
    )
    from app.services.protected_engine import ensure_baseline_file
    from app.services.knowledge import seed_global_knowledge
    from app.services.projects import legacy_owner_project, relocate_legacy_scripts

    Base.metadata.create_all(bind=engine)
    # Additive columns/tables before any ORM query that selects Project.* (incl. figma_*).
    ensure_figma_pipeline_schema(engine)
    ensure_knowledge_schema(engine)
    ensure_orchestration_schema(engine)
    ensure_workers_schema(engine)
    ensure_deployment_gates_schema(engine)
    ensure_auth_schema(engine)
    ensure_baseline_file()
    with SessionLocal() as db:
        seed_global_knowledge(db)
        maybe_bootstrap_local_admin(db)
    with SessionLocal() as db:
        project_id = legacy_owner_project(db).id
    migrate_legacy_tables(engine, project_id)
    with SessionLocal() as db:
        relocate_legacy_scripts(db, legacy_owner_project(db))
