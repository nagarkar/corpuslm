"""Shared freshness classification for artifacts with recorded inputs."""


def state_and_reason(state: str, recorded: dict, current: dict) -> tuple[str, str]:
    """Return freshness and its explanation from artifact state and input differences."""
    changed = sorted(key for key in current if recorded.get(key) != current[key])
    if state == "built" and not changed:
        return "current", ""
    reason = ", ".join(f"{key} changed" for key in changed) or f"state {state}"
    return "stale", reason
