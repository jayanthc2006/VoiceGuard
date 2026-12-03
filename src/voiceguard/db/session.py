"""Database engine, session lifecycle, and connectivity probes."""

from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from voiceguard.config import Settings, get_settings


def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    """Enable foreign keys and generous busy timeout for SQLite test runs."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


def build_engine(settings: Settings | None = None) -> Engine:
    """Create a SQLAlchemy engine configured for PostgreSQL or SQLite test URLs."""
    cfg = settings or get_settings()
    url = cfg.database_url

    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 30.0}
        if ":memory:" in url:
            engine = create_engine(
                url,
                connect_args=connect_args,
                poolclass=StaticPool,
                echo=cfg.db_echo,
            )
        else:
            engine = create_engine(url, connect_args=connect_args, echo=cfg.db_echo)
        event.listen(engine, "connect", _configure_sqlite_connection)
        return engine

    return create_engine(
        url,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_timeout=cfg.db_pool_timeout,
        pool_pre_ping=True,
        echo=cfg.db_echo,
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a SQLAlchemy sessionmaker bound to the provided engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def check_database_ready(session: Session) -> bool:
    """Verify database connectivity using a lightweight query."""
    try:
        session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def get_db_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a scoped database session and ensure closure."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
