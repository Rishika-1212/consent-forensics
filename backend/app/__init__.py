"""Consent-Forensics (DarkPattern-Court) forensic API."""

from __future__ import annotations

import sys
from pathlib import Path

__version__ = "1.0.0"

# The API imports sibling top-level packages (`shared`, `ai_pipeline`). In the
# monorepo they live beside `backend/`; in the Docker image they are copied
# beside `app/`. Put whichever parent holds them on sys.path exactly once.
_here = Path(__file__).resolve()
for _candidate in (_here.parents[1], _here.parents[2]):
    if (_candidate / "shared").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))
        break
