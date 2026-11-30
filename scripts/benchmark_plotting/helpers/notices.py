"""Notices: statistical or data gaps that do not stop plotting."""
import sys

NOTICES: list[str] = []


def warn(message: str) -> None:
    # Print and record in one place so the manifest always matches stderr.
    print(f"Notice: {message}", file=sys.stderr)
    NOTICES.append(message)


def take_notices() -> list[str]:
    # Hand the recorded notices to the caller and start a fresh list.
    taken = list(NOTICES)
    NOTICES.clear()
    return taken
