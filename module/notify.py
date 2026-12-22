"""Lightweight notification hub (log + optional callbacks)."""

from typing import Callable, List

from loguru import logger

_callback_list: List[Callable[[str, str], None]] = []


def register_callback(callback: Callable[[str, str], None]) -> None:
    """Register a notification callback(event, message)."""
    if callback not in _callback_list:
        _callback_list.append(callback)


def clear_callbacks() -> None:
    """Clear registered callbacks (tests)."""
    _callback_list.clear()


def notify(event: str, message: str) -> None:
    """Emit a notification to log and all registered callbacks."""
    logger.info(f"[notify:{event}] {message}")
    for callback in list(_callback_list):
        try:
            callback(event, message)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"通知回调失败: {exc}")
