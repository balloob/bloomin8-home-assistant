"""Local timing for ordered frame playlists."""

from __future__ import annotations

from typing import Any

from datetime import time


MAX_FRAME_TIME = 0xFFFFFFFF


def clamp_durations(playlist: dict[str, Any]) -> None:
    for row in playlist.get("list", []):
        if isinstance(row, dict) and type(duration := row.get("duration")) is int and duration > MAX_FRAME_TIME:
            row["duration"] = MAX_FRAME_TIME


def position_at(playlist: dict[str, Any], index: int, deadline: int, now: int) -> tuple[int, int] | None:
    """Return the current item and its next deadline, including after time offline."""
    items = playlist.get("list", [])
    if not 0 <= index < len(items) or not all(isinstance(row, dict) and row.get("name") for row in items):
        return None

    if deadline > now:
        return index, deadline

    if playlist.get("type") == "time":
        try:
            offset = int(playlist.get("time_offset", 0))
            slots = []
            for i, row in enumerate(items):
                at = time.fromisoformat(row["time"])
                slots.append((at.hour * 3600 + at.minute * 60 + at.second, i))
        except (KeyError, TypeError, ValueError):
            return None
        slots.sort()
        day, second = divmod(now + offset, 86400)
        if deadline and now >= deadline:
            index = next((i for at, i in reversed(slots) if at <= second), slots[-1][1])
        next_slot = next((at for at, _ in slots if at > second), 86400 + slots[0][0])
        return index, day * 86400 + next_slot - offset

    durations = [item.get("duration") for item in items]
    if not deadline or not all(type(value) is int and value > 0 for value in durations):
        return None
    cycle = sum(durations)
    deadline += ((now - deadline) // cycle) * cycle
    while now >= deadline:
        index = (index + 1) % len(items)
        deadline += durations[index]
    return index, deadline
