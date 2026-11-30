"""Query-name ordering shared by several steps."""
import re


def natural_key(name: str) -> list:
    # Split digits from text so q2 sorts before q10.
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def query_label(name: str) -> str:
    # q3-2_8.pb -> Q3.2
    match = re.match(r"q(\d+)-(\d+)", name)
    return f"Q{match[1]}.{match[2]}" if match else name
