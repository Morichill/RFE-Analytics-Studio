from dataclasses import asdict, dataclass
from datetime import date, datetime
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from .archive_catalog import ArchiveCatalog
from .datasets import atomic_json, file_digest
from .projects import project_path
from .recording import verify_recording
from .resource_lock import resource_lease
from .results import describe_run
from .support import anonymize


BACKUP = "backup.json"
RETENTION = "retention.json"
POINTER = "recording-location.json"


@dataclass(frozen=True)
class BackupPlan:
    directory: Path
    with_recordings: bool = True
    interval_hours: int = 0


def digest_tree(directory, ignore=()):
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"В наборе данных обнаружена ссылка · {path.name}")
        if path.is_file() and path.name not in ignore:
            files[path.relative_to(directory).as_posix()] = {"bytes": path.stat().st_size, "sha256": file_digest(path)}
    return files


def run_members(root, recordings):
    for parent in (root, root / "demo"):
        if not parent.is_dir():
            continue
        for directory in parent.iterdir():
            if not directory.is_dir() or directory.is_symlink():
                continue
            if (directory / "manifest.json").is_file() and (directory / "results.csv").is_file():
                info = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                assets = info.get("assets", {})
                if info.get("status") == "completed" and assets and all(
                        (asset := project_path(directory, name)).is_file() and asset.stat().st_size == meta["size"]
                        and file_digest(asset) == meta["sha256"] for name, meta in assets.items()):
                    yield directory
            elif recordings and (directory / "recording.json").is_file():
                manifest = verify_recording(directory)
                if manifest.get("status") == "completed":
                    yield directory
            elif (directory / "results.csv").is_file() and describe_run(directory).status == "Завершён":
                yield directory


def create_backup(root, plan):
    source, target = Path(root).resolve(), Path(plan.directory).resolve()
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("Разместите копии отдельно от исходного архива")
    target.mkdir(parents=True, exist_ok=True)
    if type(plan.interval_hours) is not int or plan.interval_hours < 0:
        raise ValueError("Интервал должен быть целым числом часов")
    members = list(run_members(source, plan.with_recordings))
    if not members:
        raise ValueError("В архиве отсутствуют завершённые наборы")
    files = sum(path.stat().st_size for member in members for path in member.rglob("*") if path.is_file())
    if shutil.disk_usage(target).free < files + 1024 * 1024:
        raise OSError("Для резервной копии недостаточно места")
    destination = target / f"backup-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    with TemporaryDirectory(prefix=".rfe-backup-", dir=target) as temp:
        staged = Path(temp) / "backup"
        archived = staged / "runs"
        archived.mkdir(parents=True)
        paths = []
        for member in members:
            relative = member.relative_to(source)
            path = archived / relative
            before = digest_tree(member)
            shutil.copytree(member, path, ignore=shutil.ignore_patterns("*.lock", "*-wal", "*-shm"))
            if before != digest_tree(member):
                raise ValueError(f"{member.name} · данные изменились при копировании")
            paths.append({"path": relative.as_posix(), "files": digest_tree(path)})
        atomic_json(staged / BACKUP, {"schema": 1, "created": datetime.now().isoformat(),
                                      "interval_hours": plan.interval_hours, "runs": paths, "bytes": files})
        staged.rename(destination)
    return destination


def restore_backup(folder, root):
    source, target = Path(folder).resolve(), Path(root).resolve()
    data = json.loads((source / BACKUP).read_text(encoding="utf-8"))
    if data["schema"] != 1:
        raise ValueError("Версия резервной копии не поддерживается")
    target.mkdir(parents=True, exist_ok=True)
    results = []
    with resource_lease(str(target), "Восстановление архива"):
        for run in data["runs"]:
            original = project_path(source / "runs", run["path"])
            destination = project_path(target, run["path"])
            if run["files"] != digest_tree(original):
                results.append({"path": run["path"], "status": "damaged"})
                continue
            if destination.exists():
                status = "already_restored" if digest_tree(destination) == run["files"] else "conflict"
                results.append({"path": run["path"], "status": status})
                continue
            destination.parent.mkdir(exist_ok=True, parents=True)
            with TemporaryDirectory(prefix=".rfe-restore-", dir=destination.parent) as temp:
                staged = Path(temp) / "dataset"
                shutil.copytree(original, staged)
                if run["files"] != digest_tree(staged):
                    results.append({"path": run["path"], "status": "copy_mismatch"})
                    continue
                staged.rename(destination)
            results.append({"path": run["path"], "status": "restored"})
    ArchiveCatalog(target).update(rebuild=True)
    return results


@dataclass(frozen=True)
class Retention:
    until: str
    reason: str
    protected: bool = True

    def normalized(self):
        date.fromisoformat(self.until)
        if not self.reason.strip() or type(self.protected) is not bool:
            raise ValueError("Укажите основание удержания")
        return self

    @property
    def state(self):
        if self.protected:
            return "overdue_protected" if date.fromisoformat(self.until) < date.today() else "protected"
        return "released"


def set_retention(directory, policy):
    policy = policy.normalized()
    atomic_json(Path(directory) / RETENTION, {"schema": 1, **asdict(policy), "updated": datetime.now().isoformat()})
    return policy.state


def stored_retention(directory):
    path = Path(directory) / RETENTION
    if path.is_file():
        document = json.loads(path.read_text(encoding="utf-8"))
        return Retention(document["until"], document["reason"], document["protected"]).normalized()
    return None


def move_recording(directory, storage, minimum_days, expires):
    root, medium = Path(directory).resolve(), Path(storage).resolve()
    if root.is_relative_to(medium) or medium.is_relative_to(root):
        raise ValueError("Выберите отдельное хранилище")
    if not medium.is_dir():
        raise ValueError("Носитель недоступен")
    if not 0 <= minimum_days <= 36500 or date.fromisoformat(expires) < date.today():
        raise ValueError("Некорректный возраст или срок хранения")
    with resource_lease(str(root), "Перенос записи"):
        retention = stored_retention(root)
        if retention and retention.protected:
            raise ValueError(f"Действует удержание · {retention.reason} · {retention.state}")
        source = verify_recording(root)
        if source["status"] != "completed":
            raise ValueError("Переносится завершённая запись")
        modified = datetime.fromtimestamp((root / "recording.json").stat().st_mtime).date()
        if (date.today() - modified).days < minimum_days:
            raise ValueError("Возраст записи меньше заданного")
        destination = medium / root.name
        if destination.exists():
            raise ValueError("В хранилище уже существует запись с этим именем")
        with TemporaryDirectory(prefix=".rfe-archive-", dir=medium) as temp:
            staging = Path(temp) / root.name
            shutil.copytree(root, staging)
            verify_recording(staging)
            if digest_tree(staging) != digest_tree(root):
                raise ValueError("Копия записи отличается от оригинала")
            staging.rename(destination)
        with TemporaryDirectory(prefix=".rfe-pointer-", dir=root.parent) as temp:
            folder = Path(temp)
            replacement, original = folder / "pointer", folder / "original"
            replacement.mkdir()
            atomic_json(replacement / POINTER, {"schema": 1, "target": str(destination), "expires": expires,
                                                "manifest_sha256": file_digest(destination / "recording.json")})
            root.rename(original)
            try:
                replacement.rename(root)
            except OSError:
                original.rename(root)
                raise
    return destination


def locate_recording(directory):
    path = Path(directory)
    if not (path / POINTER).is_file():
        return path
    pointer = json.loads((path / POINTER).read_text(encoding="utf-8"))
    target = Path(pointer["target"])
    if not (target / "recording.json").is_file():
        raise ValueError("Хранилище длительной записи недоступно")
    if file_digest(target / "recording.json") != pointer["manifest_sha256"]:
        raise ValueError("Манифест записи изменился в удалённом хранилище")
    return target


def anonymize_report(report):
    hidden = {"author", "manual_notes", "sample", "identity", "address", "details", "detail", "serial",
              "serial_number", "device", "reference", "recipe", "revision", "path", "run_id", "operator_model", "alias"}
    redacted = anonymize(report, hidden)
    redacted["figure_png"] = ""
    redacted["machine"]["sources"] = {}
    for row in redacted["machine"].get("device_rows", []):
        if row.get("identification") == "Ручная идентификация":
            row["model"] = "[скрыто]"
    redacted["redactions"] = sorted(hidden | {"figure_png", "sources"})
    return redacted
