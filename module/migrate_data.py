"""One-time migration of legacy data.yaml dynamic state into MySQL."""

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger
from ruamel import yaml
from sqlalchemy.orm import Session

from module.database import (
    DatabaseError,
    MysqlConfig,
    init_database,
    reset_database,
)
from module.models import ChatProgress

_yaml = yaml.YAML()


@dataclass
class MigrationStats:
    """Result counters for one migration run."""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    chats: List[int] = field(default_factory=list)


def _load_yaml_file(path: Optional[Path]) -> Dict[str, Any]:
    """Load yaml file into a plain dict (empty when missing)."""
    if path is None or not path.exists():
        return {}
    with path.open(encoding="utf-8") as file_obj:
        loaded = _yaml.load(file_obj.read())
    return dict(loaded) if loaded else {}


def collect_legacy_state(
    config_data: Dict[str, Any], data_data: Dict[str, Any]
) -> Dict[int, Dict[str, Any]]:
    """Extract per-chat progress/retry state from config.yaml + data.yaml."""
    state: Dict[int, Dict[str, Any]] = {}

    def _entry(chat_id: int) -> Dict[str, Any]:
        if chat_id not in state:
            state[chat_id] = {"last_read_message_id": 0, "ids_to_retry": set()}
        return state[chat_id]

    for chat in config_data.get("chat") or []:
        if not isinstance(chat, dict) or "chat_id" not in chat:
            continue
        entry = _entry(chat["chat_id"])
        entry["last_read_message_id"] = max(
            entry["last_read_message_id"],
            int(chat.get("last_read_message_id") or 0),
        )
        for item in chat.get("ids_to_retry") or []:
            entry["ids_to_retry"].add(int(item))

    # Legacy single-chat config format.
    if config_data.get("chat_id") is not None:
        entry = _entry(config_data["chat_id"])
        entry["last_read_message_id"] = max(
            entry["last_read_message_id"],
            int(config_data.get("last_read_message_id") or 0),
        )
        for item in config_data.get("ids_to_retry") or []:
            entry["ids_to_retry"].add(int(item))

    for chat in data_data.get("chat") or []:
        if not isinstance(chat, dict) or "chat_id" not in chat:
            continue
        entry = _entry(chat["chat_id"])
        for item in chat.get("ids_to_retry") or []:
            entry["ids_to_retry"].add(int(item))

    if data_data.get("chat_id") is not None:
        entry = _entry(data_data["chat_id"])
        for item in data_data.get("ids_to_retry") or []:
            entry["ids_to_retry"].add(int(item))

    return state


def migrate_yaml_state(
    session: Session,
    config_data: Dict[str, Any],
    data_data: Dict[str, Any],
) -> MigrationStats:
    """Idempotently upsert legacy progress/retry state into chat_progress."""
    stats = MigrationStats()
    legacy = collect_legacy_state(config_data, data_data)

    for chat_id, entry in legacy.items():
        retry_ids = sorted(entry["ids_to_retry"])
        row = session.get(ChatProgress, chat_id)
        if row is None:
            row = ChatProgress(
                chat_id=chat_id,
                last_read_message_id=entry["last_read_message_id"],
                ids_to_retry=retry_ids,
            )
            session.add(row)
            stats.created += 1
        else:
            new_last_read = max(
                row.last_read_message_id or 0, entry["last_read_message_id"]
            )
            new_retry = sorted(
                set(row.ids_to_retry or []) | set(retry_ids)
            )
            if (
                new_last_read == row.last_read_message_id
                and new_retry == (row.ids_to_retry or [])
            ):
                stats.unchanged += 1
                continue
            row.last_read_message_id = new_last_read
            row.ids_to_retry = new_retry
            stats.updated += 1
        stats.chats.append(chat_id)

    return stats


def migrate_files(
    session: Session,
    config_path: Optional[Path] = None,
    data_path: Optional[Path] = None,
) -> MigrationStats:
    """Load yaml files and migrate their dynamic state."""
    return migrate_yaml_state(
        session, _load_yaml_file(config_path), _load_yaml_file(data_path)
    )


def main() -> int:
    """CLI entry: python -m module.migrate_data --config config.yaml --data data.yaml."""
    parser = argparse.ArgumentParser(description="迁移 data.yaml 动态状态到 MySQL")
    parser.add_argument("--config", default="config.yaml", help="config.yaml 路径")
    parser.add_argument("--data", default="data.yaml", help="data.yaml 路径")
    args = parser.parse_args()

    config_path = Path(args.config)
    data_path = Path(args.data)
    config_data = _load_yaml_file(config_path)
    try:
        mysql_config = MysqlConfig.from_config(config_data)
        database = init_database(mysql_config)
    except DatabaseError as exc:
        logger.error(f"数据库初始化失败：{exc}")
        return 1
    try:
        with database.session() as session:
            stats = migrate_files(session, config_path, data_path)
    finally:
        reset_database()
    logger.info(
        f"迁移完成：新增 {stats.created}，更新 {stats.updated}，"
        f"无变化 {stats.unchanged}，涉及 chat_id={stats.chats}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
