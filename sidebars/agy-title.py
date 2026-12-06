#!/usr/bin/env python3
"""Minimal terminal window title command for Antigravity CLI (agy).

Reads agy's session-state JSON from stdin and prints the active
conversation_title (so cmux's tab bar and custom sidebars display the real
session title instead of generic "agy" / "Antigravity").
"""

import json
import re
import sys


def main() -> None:
    raw = sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            payload = {}
    except json.JSONDecodeError:
        payload = {}

    title = re.sub(r"\s+", " ", str(payload.get("conversation_title") or "")).strip()
    print(title if title else "agy")


if __name__ == "__main__":
    main()
