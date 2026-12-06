#!/usr/bin/env python3
"""Entrypoint shim for the skill library CLI (book_to_skill.library.cli)."""

import sys
from pathlib import Path

# Keep a deployed skill directory free of __pycache__: must be set before the
# package import, and only when run directly (see book_to_skill/cli.py).
if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from book_to_skill.library.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
