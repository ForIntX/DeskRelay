"""Read partial download metadata without opening files or browser profiles."""

import os
import time
from pathlib import Path


def partial_downloads(directory=None):
    if directory is None:
        from PySide6.QtCore import QStandardPaths

        directory = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    if not directory:
        return
    now = time.time()
    try:
        with os.scandir(directory) as files:
            for file in files:
                suffix = Path(file.name).suffix.lower()
                if suffix not in {".crdownload", ".part", ".download"}:
                    continue
                try:
                    folder = suffix == ".download" and file.is_dir(follow_symlinks=False)
                    if not folder and not file.is_file(follow_symlinks=False):
                        continue
                    info = file.stat(follow_symlinks=False)
                    if now - info.st_mtime > 86400:
                        continue
                    size = "Paket" if folder else f"{info.st_size / 1048576:.1f} MiB"
                    yield file.name, size
                except OSError:
                    continue
    except OSError:
        return
