"""Shared helpers for offline tests. All temporary data stays inside the workspace."""
import shutil
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / '.test-work'


def temp_root(prefix='test-'):
    # Do not use tempfile.mkdtemp here: its private Windows DACL prevents cleanup.
    WORK.mkdir(exist_ok=True)
    path = WORK / (prefix + uuid4().hex)
    path.mkdir(parents=True)
    return path


def remove_root(root):
    path = Path(root).resolve()
    if path.parent != WORK.resolve():
        raise AssertionError('refusing to remove a directory outside .test-work')
    shutil.rmtree(path)
