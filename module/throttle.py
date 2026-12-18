"""Global throttle state: FLOOD_WAIT cooldown and silent speed-limit detection."""

import time
from typing import Optional

LOW_SPEED_THRESHOLD = 200 * 1024  # 200 KB/s
LOW_SPEED_DURATION = 120  # seconds


class Throttle:
    """Process-wide cooldown and low-speed detection state."""

    def __init__(self):
        self.cooldown_until: float = 0.0
        self.low_speed_started: Optional[float] = None
        self.speed_limited: bool = False

    def reset(self) -> None:
        """Reset all state (tests/restart)."""
        self.cooldown_until = 0.0
        self.low_speed_started = None
        self.speed_limited = False

    def set_cooldown(self, seconds: float) -> None:
        """Set global cooldown for FLOOD_WAIT seconds (non-blocking)."""
        if seconds <= 0:
            return
        self.cooldown_until = max(self.cooldown_until, time.time() + seconds)

    def remaining_cooldown(self) -> float:
        """Remaining cooldown seconds."""
        return max(0.0, self.cooldown_until - time.time())

    def is_cooling_down(self) -> bool:
        """Whether global cooldown is active."""
        return self.remaining_cooldown() > 0

    def record_speed(
        self, speed_bps: float, now: Optional[float] = None
    ) -> Optional[str]:
        """Record download speed; return event name on state transitions."""
        now = now if now is not None else time.time()
        if speed_bps < LOW_SPEED_THRESHOLD:
            if self.low_speed_started is None:
                self.low_speed_started = now
            if (
                not self.speed_limited
                and now - self.low_speed_started >= LOW_SPEED_DURATION
            ):
                self.speed_limited = True
                return "speed_limited"
        else:
            if self.speed_limited:
                self.speed_limited = False
                self.low_speed_started = None
                return "speed_recovered"
            self.low_speed_started = None
        return None

    def snapshot(self) -> dict:
        """Return state for Web/API."""
        return {
            "cooling_down": self.is_cooling_down(),
            "cooldown_remaining": round(self.remaining_cooldown(), 2),
            "speed_limited": self.speed_limited,
        }


throttle = Throttle()
