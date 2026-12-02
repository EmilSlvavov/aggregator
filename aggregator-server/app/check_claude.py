"""Smoke test: runs one triage + one extraction on a sample message, no database needed.

    docker compose run --rm worker python -m app.check_claude
"""

import json
import os
from datetime import datetime, timezone

from . import analysis

SOURCE = {"kind": "messenger", "name": "University Group", "interest_profile": ""}
ITEM = {
    "author": "Maria (class rep)",
    "published_at": datetime(2026, 12, 2, 10, 30, tzinfo=timezone.utc),
    "url": None,
    "body": (
        "Hi all! Prof. Ivanov just said the Databases midterm moves from Dec 10 to Dec 17, "
        "same room 204. Practice questions are here: https://github.com/example/db-midterm-prep"
    ),
}


def main() -> None:
    triage_model = os.environ.get("TRIAGE_MODEL", "haiku")
    extract_model = os.environ.get("EXTRACT_MODEL", "sonnet")
    verdict = analysis.triage(SOURCE, ITEM, triage_model)
    print(f"triage ({triage_model}):", json.dumps(verdict, indent=2, ensure_ascii=False))
    facts = analysis.extract(SOURCE, ITEM, extract_model)
    print(f"extract ({extract_model}):", json.dumps(facts, indent=2, ensure_ascii=False))
    print("\nClaude subscription access works.")


if __name__ == "__main__":
    main()
