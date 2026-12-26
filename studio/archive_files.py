"""File inventory and SHA-256 snapshots shared with the archive installers."""

from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re


POINTER = "recording-location.json"
RECORDING_MANIFEST = "recording.json"


def safe_path(root, name):
    if not isinstance(name, str) or root.is_symlink() or root.is_junction():
        raise ValueError("Некорректный путь архива")
    reserved = getattr(ntpath, "isreserved", None)
    parts = name.split("/")
    if any(not part or part in {".", ".."} or part.rstrip(" .") != part
           or (reserved(part) if reserved else PureWindowsPath(part).is_reserved())
           or re.search(r'[\\<>:"|?*\x00-\x1f]', part) for part in parts):
        raise ValueError("Некорректный относительный путь архива")
    result = root
    for part in parts:
        result = result / part
        if result.is_symlink() or result.is_junction():
            raise ValueError(f"В наборе данных обнаружена ссылка · {result.name}")
    return result


def file_stamps(directory):
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        raise ValueError(f"Нет доступной папки данных · {directory.name}")
    result = {}
    def failed(error):
        raise error
    for parent, directories, files in os.walk(directory, onerror=failed):
        base = Path(parent)
        for name in sorted((*directories, *files)):
            path = base / name
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"В наборе данных обнаружена ссылка · {path.name}")
            if name == ".rfe-table.sqlite3" or name.endswith((".lock", "-wal", "-shm", "-journal")):
                continue
            if name in files:
                if not path.is_file():
                    raise ValueError(f"Неподдерживаемый тип файла · {path.name}")
                stat = path.stat()
                result[path.relative_to(directory).as_posix()] = (
                    stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
    return result


def snapshot(directory, destination=None, *, check=lambda: None, stamps=None):
    before = stamps if stamps is not None else file_stamps(directory)
    result = {}
    for name, metadata in before.items():
        check()
        source = safe_path(directory, name)
        digest = sha256()
        size = 0
        target = None
        try:
            if destination is not None:
                path = safe_path(destination, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                target = path.open("xb")
            with source.open("rb") as stream:
                while data := stream.read(1024 * 1024):
                    check()
                    digest.update(data)
                    size += len(data)
                    if target is not None:
                        target.write(data)
        finally:
            if target is not None:
                target.close()
        if destination is not None:
            os.utime(path, ns=(metadata[1], metadata[1]))
        if size != metadata[0]:
            raise ValueError("Данные изменились во время копирования")
        result[name] = {"bytes": size, "sha256": digest.hexdigest()}
    if before != file_stamps(directory):
        raise ValueError("Данные изменились во время копирования")
    return result


def tree_digest(files):
    return sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
