"""In-process control for currently running message download jobs."""

_active_jobs: dict = {}
_paused_job_keys: set = set()


def register_active_job(task_key: str, node, message_id: int) -> None:
    """Track an active worker job so Web pause/resume can reach its TaskNode."""
    _active_jobs[task_key] = (node, int(message_id))
    if task_key in _paused_job_keys:
        node.paused_ids.add(int(message_id))


def unregister_active_job(task_key: str) -> None:
    """Remove an active worker job from the registry."""
    _active_jobs.pop(task_key, None)


def pause_active_job(task_key: str) -> bool:
    """Pause an active job if present; remember the key for late registration."""
    _paused_job_keys.add(task_key)
    pair = _active_jobs.get(task_key)
    if not pair:
        return False
    node, message_id = pair
    node.paused_ids.add(message_id)
    return True


def resume_active_job(task_key: str) -> bool:
    """Resume an active job if present."""
    _paused_job_keys.discard(task_key)
    pair = _active_jobs.get(task_key)
    if not pair:
        return False
    node, message_id = pair
    node.paused_ids.discard(message_id)
    return True


def pause_active_jobs(task_keys) -> int:
    """Pause multiple active jobs and return how many were active."""
    return sum(1 for key in task_keys if pause_active_job(key))


def resume_active_jobs(task_keys) -> set:
    """Resume multiple jobs and return the set of task keys active in memory."""
    active = set()
    for key in task_keys:
        if resume_active_job(key):
            active.add(key)
    return active


def is_job_paused(task_key: str) -> bool:
    """Whether a job key is currently marked paused."""
    return task_key in _paused_job_keys


def reset_task_control() -> None:
    """Clear in-process job registry (tests/shutdown)."""
    _active_jobs.clear()
    _paused_job_keys.clear()
