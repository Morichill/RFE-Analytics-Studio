from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5


ROOT = Path(__file__).resolve().parents[1]


class ResourceBusy(RuntimeError):
    pass


def lock_byte(file, *, acquire):
    file.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)


def owner_message(path, address):
    try:
        raw = path.read_text(encoding="utf-8").strip()
        owner = json.loads(raw)
        return f"{address} · ресурс занят · PID {owner['pid']} · {owner['operation']}"
    except (OSError, ValueError, KeyError, TypeError):
        return f"{address} · ресурс занят другим процессом студии"


@contextmanager
def resource_lease(address, operation, directory=None):
    if directory is None:
        managed_data = os.environ.get("STUDIO_DATA")
        root = Path(managed_data).resolve() if managed_data else ROOT
        directory = root / ".studio-state" / "locks"
    else:
        directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    key = uuid5(NAMESPACE_URL, address.upper())
    mutex_path = directory / f"{key}.lock"
    owner_path = directory / f"{key}.json"
    with closing(open(mutex_path, "a+b")) as mutex:
        try:
            lock_byte(mutex, acquire=True)
        except OSError as error:
            raise ResourceBusy(owner_message(owner_path, address)) from error
        try:
            owner_path.write_text(json.dumps({"pid": os.getpid(), "operation": operation},
                                            ensure_ascii=False), encoding="utf-8")
            yield
        finally:
            try:
                owner_path.unlink(missing_ok=True)
            finally:
                lock_byte(mutex, acquire=False)
