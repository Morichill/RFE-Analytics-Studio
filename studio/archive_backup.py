from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from .archive_catalog import ArchiveCatalog
from .experiment import CSV_HEADER, LEGACY_CSV_HEADER
from .file_io import atomic_json
from .projects import load_project, prepare_project
from .resource_lock import resource_lease
from .results import describe_run


BACKUP = "backup.json"
POINTER = "recording-location.json"
MARGIN = 1024 * 1024


@dataclass(frozen=True)
class BackupPlan:
    directory: Path
    with_recordings: bool = True
    interval_hours: int = 0
    with_runs: bool = True
    project: Path | None = None

    def validate(self):
        if type(self.interval_hours) is not int or not 0 <= self.interval_hours <= 8760:
            raise ValueError("Интервал должен быть от 0 до 8760 часов")
        if not (self.with_recordings or self.with_runs or self.project):
            raise ValueError("Выберите данные для резервного копирования")


def separate(first, second):
    if first.is_relative_to(second) or second.is_relative_to(first):
        raise ValueError("Выберите папку вне дерева исходных данных")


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
        digest = hashlib.sha256()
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


def digest_tree(directory, ignore=()):
    return {name: value for name, value in snapshot(Path(directory)).items()
            if Path(name).name not in ignore}


def require_space(destination, sizes):
    if shutil.disk_usage(destination).free < sum(sizes) + MARGIN:
        raise OSError("Для копирования недостаточно свободного места")


def inspect_member(directory, files, kind):
    if kind == "recording":
        manifest = json.loads((directory / "recording.json").read_text(encoding="utf-8-sig"))
        if manifest.get("version") != 1 or manifest.get("status") != "completed" or manifest.get("active_part"):
            raise ValueError("Длительная запись не завершена")
        previous = 0
        for part in manifest["parts"]:
            name = part["file"]
            if ("/" in name or "\\" in name or part["first"] <= previous or part["last"] < part["first"]
                    or files.get(name) != {"bytes": part["size"], "sha256": part["sha256"]}):
                raise ValueError("Повреждена часть длительной записи")
            previous = part["last"]
        return
    with (directory / "results.csv").open(encoding="utf-8-sig", newline="") as stream:
        if tuple(next(csv.reader(stream, delimiter=";"), ())) not in (CSV_HEADER, LEGACY_CSV_HEADER):
            raise ValueError("Неизвестный формат результатов")
    manifest = directory / "manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        if data.get("status") != "completed" or not data.get("assets"):
            raise ValueError("Прогон не завершён")
        for name, info in data["assets"].items():
            if files.get(name) != {"bytes": info["size"], "sha256": info["sha256"]}:
                raise ValueError(f"Нарушена целостность исходного файла · {name}")
    elif describe_run(directory).status != "Завершён":
        raise ValueError("Прогон не завершён")


def members(root, plan):
    for parent in (root, root / "demo"):
        if not parent.is_dir() or parent.is_symlink() or parent.is_junction():
            continue
        for directory in sorted(parent.iterdir()):
            if directory == root / "demo" or directory.name.startswith(".rfe-"):
                continue
            if plan.with_runs and (directory / "results.csv").is_file():
                yield directory, "run"
            elif plan.with_recordings and any((directory / key).is_file() for key in ("recording.json", POINTER)):
                yield directory, "recording"


def create_backup(root, plan, *, check=lambda: None, progress=lambda *_: None):
    source, target = Path(root).resolve(), Path(plan.directory).resolve()
    separate(source, target)
    plan.validate()
    if not source.is_dir():
        raise ValueError("Исходный архив недоступен")
    project = load_project(plan.project) if plan.project else None
    if project:
        separate(project.root, target)
        if project.archive != source:
            raise ValueError("Выберите архив выбранного проекта")
    target.mkdir(parents=True, exist_ok=True)
    from .lifecycle import locate_recording

    selected, skipped = [], []
    for path, kind in members(source, plan):
        check()
        relative = path.relative_to(source).as_posix()
        try:
            if path.is_symlink() or path.is_junction():
                raise ValueError("В архиве обнаружена ссылка")
            original = locate_recording(path) if kind == "recording" else path
            selected.append((relative, kind, original, file_stamps(original)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            skipped.append({"path": relative, "reason": str(error)})
    require_space(target, (stamp[0] for _, _, _, files in selected for stamp in files.values()))
    destination = target / f"backup-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    with TemporaryDirectory(prefix=".rfe-backup-", dir=target) as temp:
        staged = Path(temp) / "backup"
        (staged / "runs").mkdir(parents=True)
        project_entry = None
        if project:
            config = prepare_project(staged / "project", project.title, project)
            files = snapshot(config.root, check=check)
            project_entry = {"files": files, "bytes": sum(item["bytes"] for item in files.values())}
        entries = []
        for index, (relative, kind, original, stamps) in enumerate(selected, 1):
            check()
            progress(index, len(selected), relative)
            copied = safe_path(staged / "runs", relative)
            try:
                with TemporaryDirectory(prefix=".rfe-entry-", dir=staged) as workspace:
                    payload = Path(workspace) / "data"
                    payload.mkdir()
                    files = snapshot(original, payload, check=check, stamps=stamps)
                    inspect_member(payload, files, kind)
                    if files != snapshot(payload, check=check):
                        raise ValueError("Контрольные суммы копии отличаются")
                    copied.parent.mkdir(exist_ok=True, parents=True)
                    payload.rename(copied)
                entries.append({"path": relative, "kind": kind, "files": files,
                                "bytes": sum(item["bytes"] for item in files.values())})
            except (OSError, ValueError, KeyError, TypeError) as error:
                if getattr(error, "errno", None) == 28 or getattr(error, "winerror", None) in (39, 112):
                    raise OSError("Для копирования недостаточно свободного места") from error
                skipped.append({"path": relative, "reason": str(error)})
        if not entries and not project_entry:
            details = f" · {skipped[0]['reason']}" if skipped else ""
            raise ValueError("В архиве отсутствуют доступные завершённые наборы" + details)
        atomic_json(staged / BACKUP, {"schema": 2, "created": datetime.now().astimezone().isoformat(),
                                     "interval_hours": plan.interval_hours, "runs": entries, "skipped": skipped,
                                     "project": project_entry,
                                     "bytes": sum(item["bytes"] for item in entries) + (
                                         project_entry["bytes"] if project_entry else 0)})
        check()
        staged.rename(destination)
    return destination


def load_backup(folder):
    source = Path(folder).resolve()
    data = json.loads((source / BACKUP).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") not in (1, 2) or not isinstance(data.get("runs"), list):
        raise ValueError("Версия резервной копии не поддерживается")
    seen = set()
    for entry in data["runs"]:
        if not isinstance(entry, dict) or not {"path", "files"} <= entry.keys():
            raise ValueError("Неверный список наборов резервной копии")
        path = entry["path"]
        candidate = safe_path(source / "runs", path)
        parts = candidate.relative_to(source / "runs").parts
        if ((len(parts) != 1 and (len(parts) != 2 or parts[0] != "demo")) or parts == ("demo",)
                or path.casefold() in seen or entry.get("kind", "run") not in {"run", "recording"}):
            raise ValueError("Неверный список наборов резервной копии")
        verify_inventory(candidate, entry["files"])
        seen.add(path.casefold())
    if data.get("project") is not None:
        entry = data["project"]
        if not isinstance(entry, dict) or "files" not in entry:
            raise ValueError("Неверный состав копии проекта")
        verify_inventory(source / "project", entry["files"])
    return source, data


def verify_inventory(root, files):
    if not isinstance(files, dict) or not files or len({name.casefold() for name in files}) != len(files):
        raise ValueError("Неверный состав резервной копии")
    for name, metadata in files.items():
        safe_path(root, name)
        if (not isinstance(metadata, dict) or type(metadata.get("bytes")) is not int or metadata["bytes"] < 0
                or not isinstance(metadata.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", metadata["sha256"])):
            raise ValueError("Неверная контрольная сумма или размер файла")


def restore_backup(folder, root, *, keep_both=False, selection=None, check=lambda: None, progress=lambda *_: None):
    source, data = load_backup(folder)
    target = Path(root).resolve()
    separate(source, target)
    target.mkdir(parents=True, exist_ok=True)
    entries = [item for item in data["runs"] if selection is None or item["path"] in selection]
    results = []
    with resource_lease(str(target), "Восстановление архива", target / ".rfe-locks"):
        for index, run in enumerate(entries, 1):
            check()
            name, expected = run["path"], run["files"]
            progress(index, len(entries), name)
            row = {"path": name}
            results.append(row)
            step = "damaged"
            try:
                original = safe_path(source / "runs", name)
                destination = safe_path(target, name)
                if snapshot(original, check=check) != expected:
                    raise ValueError("Контрольные суммы набора отличаются")
                kind = run.get("kind") or ("recording" if "recording.json" in expected else "run")
                inspect_member(original, expected, kind)
                step = "conflict"
                if destination.exists() and snapshot(destination, check=check) == expected:
                    row["status"] = "already_restored"
                    continue
                if destination.exists():
                    if not keep_both:
                        row["status"] = "conflict"
                        continue
                    digest = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()[:10]
                    destination = safe_path(target, str(Path(name).with_name(Path(name).name + "-restored-" + digest)
                                                        .as_posix()))
                    if destination.exists():
                        row["status"] = ("already_restored" if snapshot(destination, check=check) == expected else "conflict")
                        row["destination"] = destination.relative_to(target).as_posix()
                        continue
                step = "copy_failed"
                require_space(target, (file["bytes"] for file in expected.values()))
                destination.parent.mkdir(exist_ok=True, parents=True)
                with TemporaryDirectory(prefix=".rfe-restore-", dir=destination.parent) as temp:
                    staged = Path(temp) / "dataset"
                    staged.mkdir()
                    actual = snapshot(original, staged, check=check)
                    if actual != expected or snapshot(staged, check=check) != expected:
                        raise ValueError("Контрольные суммы копии отличаются")
                    check()
                    if destination.exists():
                        raise FileExistsError(destination)
                    staged.rename(destination)
                row.update(status="restored", destination=destination.relative_to(target).as_posix())
            except (OSError, ValueError, KeyError, TypeError) as error:
                row.update(status=step, reason=str(error))
        ArchiveCatalog(target).update(rebuild=True)
    return results


def restore_project(folder, target, *, check=lambda: None, progress=lambda *_: None):
    source, data = load_backup(folder)
    target = Path(target).resolve()
    separate(source, target)
    if target.exists() or not data.get("project"):
        raise ValueError("Нужны новая папка и копия с настройками проекта")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".rfe-project-restore-", dir=target.parent) as temp:
        staging = Path(temp) / "project"
        staging.mkdir()
        expected = data["project"]["files"]
        if snapshot(source / "project", staging, check=check) != expected or snapshot(staging, check=check) != expected:
            raise ValueError("Контрольные суммы настроек проекта отличаются")
        project = load_project(staging)
        results = restore_backup(source, project.archive, check=check, progress=progress)
        if any(row["status"] != "restored" for row in results):
            return results
        check()
        staging.rename(target)
    return results
import csv
