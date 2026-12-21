#!/usr/bin/env python3
"""Source and PyInstaller entry point for DeskRelay."""

import sys
import os
from pathlib import Path

if __name__ == "__main__":
    if not getattr(sys, "frozen", False):
        # Local Linux shortcuts use system Python. Prefer the adjacent packaged app
        # when no Qt binding is installed in that interpreter.
        from importlib.util import find_spec

        binary = Path(__file__).resolve().parent / "dist/DeskRelay/DeskRelay"
        if sys.platform == "linux" and find_spec("PySide6") is None and binary.is_file():
            os.execv(binary, [str(binary), *sys.argv[1:]])
        sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from deskrelay.main import main

    raise SystemExit(main())
