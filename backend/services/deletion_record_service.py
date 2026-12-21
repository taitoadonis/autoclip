"""Serialized deletion records shared by clip and collection deletion."""

import fcntl
import json
import os
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path


def _replace_record(record: Path, contents: str) -> None:
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=record.parent,
                                     prefix=f'.{record.name}.', delete=False) as target:
        temporary = Path(target.name)
        try:
            target.write(contents)
            target.flush()
            os.fsync(target.fileno())
            os.replace(temporary, record)
        finally:
            temporary.unlink(missing_ok=True)


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def deletion_record_transaction(db, project_dir: Path, kind: str, ids: list[str]):
    # A stable per-project flock serializes threads/processes sharing the project directory.
    # Hold it from before reading the record through DB commit or rollback and record restoration.
    # Never unlink the lock file: concurrent writers must keep locking the same inode.
    with ExitStack() as stack:
        record = project_dir / f'deleted_{kind}s.json'
        previous = None
        published = False
        try:
            lock = stack.enter_context((project_dir / '.deletion_records.lock').open('a'))
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            previous = record.read_text(encoding='utf-8') if record.exists() else None
            key = f'deleted_{kind}_ids'
            data = json.loads(previous) if previous is not None else {}
            data[key] = list(dict.fromkeys([str(cid) for cid in data.get(key, [])] + ids))
            data['last_updated'] = datetime.now().isoformat()
            yield
            # Atomic publication keeps sync readers from seeing a truncated JSON record.
            _replace_record(record, json.dumps(data, ensure_ascii=False, indent=2))
            published = True
            _sync_directory(project_dir)
            db.commit()
        except BaseException:
            db.rollback()
            if published:
                if previous is None:
                    record.unlink()
                else:
                    _replace_record(record, previous)
                _sync_directory(project_dir)
            raise
