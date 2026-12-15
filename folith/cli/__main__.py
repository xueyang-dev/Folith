"""``python -m folith.cli`` — run the CLI entry directly."""
from __future__ import annotations

import sys

from .entry import main

if __name__ == "__main__":
    sys.exit(main())
