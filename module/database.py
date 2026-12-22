"""MySQL/SQLAlchemy database setup and helpers."""

import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from loguru import logger
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session, sessionmaker

from module.models import Base


class DatabaseError(RuntimeError):
    """Base error for database configuration/connection/migration failures."""


class DatabaseConfigError(DatabaseError):
    """Raised when database configuration is missing or invalid."""


class DatabaseUnavailableError(DatabaseError):
    """Raised when the database cannot be reached."""


class DatabaseMigrationError(DatabaseError):
    """Raised when Alembic migration fails."""


@dataclass
class MysqlConfig:
    """MySQL connection settings parsed from config.yaml + environment overrides."""

    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "root"
    password: str = ""
    database: str = "telegram_media_downloader"
    url: str = ""
    auto_migrate: bool = True
    pool_size: int = 5
    max_overflow: int = 10
    pool_recycle: int = 1800
    configured: bool = True

    @classmethod
    def from_config(cls, config: Optional[Dict[str, Any]]) -> "MysqlConfig":
        """Build config from ``config.yaml``'s ``mysql`` section with env overrides."""
        section = (config or {}).get("mysql") or {}
        if not isinstance(section, dict):
            raise DatabaseConfigError("config.yaml 的 mysql 配置必须是映射（mapping）")

        env = os.environ
        url = env.get("TDL_MYSQL_URL", section.get("url", "") or "")
        host = env.get("TDL_MYSQL_HOST", section.get("host", "127.0.0.1"))
        port_raw = env.get("TDL_MYSQL_PORT", section.get("port", 3306))
        user = env.get("TDL_MYSQL_USER", section.get("user", "root"))
        password = env.get("TDL_MYSQL_PASSWORD", section.get("password", ""))
        database = env.get(
            "TDL_MYSQL_DATABASE", section.get("database", "telegram_media_downloader")
        )
        auto_migrate_raw = env.get(
            "TDL_MYSQL_AUTO_MIGRATE", section.get("auto_migrate", True)
        )

        configured = (
            bool(section)
            or bool(env.get("TDL_MYSQL_URL"))
            or bool(env.get("TDL_MYSQL_HOST"))
        )
        if not configured:
            raise DatabaseConfigError(
                "缺少 mysql 配置：请在 config.yaml 添加 mysql 段"
                "（host/port/user/password/database），或设置 TDL_MYSQL_* 环境变量"
            )

        try:
            port = int(str(port_raw))
        except (TypeError, ValueError) as exc:
            raise DatabaseConfigError(f"mysql 端口无效: {port_raw!r}") from exc

        if isinstance(auto_migrate_raw, str):
            auto_migrate = auto_migrate_raw.strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
            )
        else:
            auto_migrate = bool(auto_migrate_raw)

        return cls(
            host=str(host),
            port=port,
            user=str(user),
            password=str(password),
            database=str(database),
            url=str(url),
            auto_migrate=auto_migrate,
            pool_size=int(section.get("pool_size", 5)),
            max_overflow=int(section.get("max_overflow", 10)),
            pool_recycle=int(section.get("pool_recycle", 1800)),
            configured=configured,
        )

    def resolved_url(self) -> str:
        """Return SQLAlchemy URL string (explicit ``url`` wins)."""
        if self.url:
            return self.url
        return URL.create(
            "mysql+pymysql",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database,
            query={"charset": "utf8mb4"},
        ).render_as_string(hide_password=False)

    def safe_url(self) -> str:
        """Return URL string with password masked for logging."""
        return (
            URL.create(
                "mysql+pymysql",
                username=self.user,
                password="***" if self.password else "",
                host=self.host,
                port=self.port,
                database=self.database,
            ).render_as_string(hide_password=False)
            if not self.url
            else self.url
        )


class Database:
    """Owns the SQLAlchemy engine/session factory."""

    def __init__(self, config: MysqlConfig):
        self.config = config
        url = config.resolved_url()
        engine_kwargs: Dict[str, Any] = {
            "pool_pre_ping": True,
            "future": True,
        }
        if not url.startswith("sqlite"):
            engine_kwargs.update(
                pool_size=config.pool_size,
                max_overflow=config.max_overflow,
                pool_recycle=config.pool_recycle,
            )
        self.engine: Engine = create_engine(url, **engine_kwargs)
        self.SessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, expire_on_commit=False, class_=Session
        )

    def check_connection(self) -> None:
        """Fail fast when the database is unreachable."""
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - depends on external service
            raise DatabaseUnavailableError(
                f"无法连接 MySQL（{self.config.safe_url()}）：{exc}"
            ) from exc

    def upgrade(self) -> None:
        """Run Alembic migrations to head."""
        if not self.config.auto_migrate:
            return
        try:
            from alembic import command
            from alembic.config import Config as AlembicConfig

            root = Path(__file__).resolve().parent.parent
            alembic_cfg = AlembicConfig(str(root / "alembic.ini"))
            alembic_cfg.set_main_option("script_location", str(root / "migrations"))
            alembic_cfg.set_main_option(
                "sqlalchemy.url", self.config.resolved_url().replace("%", "%%")
            )
            command.upgrade(alembic_cfg, "head")
        except Exception as exc:
            raise DatabaseMigrationError(f"Alembic 迁移失败：{exc}") from exc

    @contextmanager
    def session(self):
        """Yield a session and commit/rollback automatically."""
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def create_all(self) -> None:
        """Create tables directly (used by tests; production uses Alembic)."""
        Base.metadata.create_all(self.engine)

    def dispose(self) -> None:
        """Dispose engine connections."""
        self.engine.dispose()


_database: Optional[Database] = None


def init_database(config: MysqlConfig) -> Database:
    """Initialize global database, checking connectivity and running migrations."""
    global _database  # pylint: disable=global-statement
    if _database is not None:
        _database.dispose()
    database = Database(config)
    try:
        database.check_connection()
        if config.auto_migrate:
            logger.info(f"正在连接数据库并执行迁移：{config.safe_url()}")
            database.upgrade()
        else:
            logger.info(f"已连接数据库：{config.safe_url()}")
    except Exception:
        database.dispose()
        raise
    _database = database
    return database


def get_database() -> Database:
    """Return initialized database; fail fast if called before init."""
    if _database is None:
        raise DatabaseError("数据库尚未初始化，请先调用 init_database()")
    return _database


def reset_database() -> None:
    """Dispose and clear the global database (mainly for tests)."""
    global _database  # pylint: disable=global-statement
    if _database is not None:
        _database.dispose()
    _database = None
