from dataclasses import asdict, dataclass
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from .archive_backup import (BACKUP, POINTER, BackupPlan, create_backup, digest_tree, file_stamps, inspect_member,
                             require_space, restore_backup, restore_project, separate, snapshot)
from .file_io import atomic_json, file_digest
from .archive_links import absolute_path, resolve_archive_link
from .report_redaction import anonymize_report
from .resource_lock import resource_lease


RETENTION = "retention.json"


@dataclass(frozen=True)
class Retention:
    until: str
    reason: str
    protected: bool = True

    def normalized(self):
        date.fromisoformat(self.until)
        if not isinstance(self.reason, str) or not self.reason.strip() or type(self.protected) is not bool:
            raise ValueError("Укажите основание удержания")
        return self

    @property
    def state(self):
        if self.protected:
            return "overdue_protected" if date.fromisoformat(self.until) < date.today() else "protected"
        return "released"


def locked(directory, operation):
    return resource_lease(str(directory), operation, directory.parent / ".rfe-locks")


def read_retention(root):
    path = root / RETENTION
    if path.is_file():
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        if document.get("schema") != 1:
            raise ValueError("Неизвестный формат удержания")
        return Retention(document["until"], document["reason"], document["protected"]).normalized()
    return None


def set_retention(directory, policy):
    policy = policy.normalized()
    root = Path(directory).resolve()
    with locked(root, "Изменение срока хранения"):
        target = locate_recording(root) if (root / POINTER).is_file() else root
        data = {"schema": 1, **asdict(policy), "updated": datetime.now().astimezone().isoformat()}
        atomic_json(target / RETENTION, data)
        if target != root:
            atomic_json(root / RETENTION, data)
    return policy.state


def stored_retention(directory):
    root = Path(directory)
    if (root / POINTER).is_file():
        try:
            target = locate_recording(root)
        except (OSError, ValueError):
            return read_retention(root)
        return read_retention(target) or read_retention(root)
    return read_retention(root)


def report_retention(source):
    for directory in Path(source).resolve().parents:
        policy = read_retention(directory)
        if policy:
            return policy
        if any((directory / key).is_file() for key in ("results.csv", "recording.json", POINTER)):
            break
    return None


@dataclass(frozen=True)
class MovePlan:
    storage: Path
    minimum_days: int
    expires: str
    minimum_bytes: int = 0

    def validate(self):
        if (type(self.minimum_days) is not int or not 0 <= self.minimum_days <= 36500
                or type(self.minimum_bytes) is not int or self.minimum_bytes < 0
                or date.fromisoformat(self.expires) < date.today()):
            raise ValueError("Некорректный возраст, размер или срок хранения")


def move_workspace(root):
    token = sha256(root.name.encode("utf-8")).hexdigest()[:16]
    return root.parent / f".rfe-move-{token}"


def read_pointer(root):
    data = json.loads((root / POINTER).read_text(encoding="utf-8-sig"))
    target = data.get("target", "")
    if data.get("schema") not in (1, 2) or not isinstance(target, str) or absolute_path(target) is None:
        raise ValueError("Некорректный указатель длительной записи")
    data["local_original"] = (move_workspace(root) / "original" / "recording.json").is_file()
    return data


def tree_digest(files):
    return sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()


def verified_local_original(original, pointer):
    if not (original / "recording.json").is_file():
        return False
    try:
        files = snapshot(original)
        return tree_digest(files) == pointer.get("tree_sha256")
    except (OSError, ValueError):
        return False


def locate_recording(directory):
    root = Path(directory).resolve()
    if (root / "recording.json").is_file():
        return root
    original = move_workspace(root) / "original"
    if not (root / POINTER).is_file():
        return original if (original / "recording.json").is_file() else root
    pointer = read_pointer(root)
    target = Path(resolve_archive_link(root, pointer["target"]))
    manifest = target / "recording.json"
    if not manifest.is_file():
        if verified_local_original(original, pointer):
            return original
        raise ValueError(f"Хранилище длительной записи недоступно · {target}")
    if file_digest(manifest) != pointer["manifest_sha256"]:
        if verified_local_original(original, pointer):
            return original
        raise ValueError("Манифест записи изменился в удалённом хранилище")
    return target


def check_retention(folder):
    policy = read_retention(folder)
    if policy and policy.protected:
        raise ValueError(f"Действует удержание · {policy.reason} · {policy.state}")
    return policy


def clear_move(original, workspace):
    if original.is_dir():
        if (original.is_symlink() or original.is_junction()
                or not original.resolve().is_relative_to(workspace.resolve())):
            raise ValueError("Папка локального оригинала является ссылкой")
        shutil.rmtree(original)
    (workspace / "move.json").unlink(missing_ok=True)
    workspace.rmdir()


def move_recording(directory, storage, minimum_days, expires, *, minimum_bytes=0, check=lambda: None):
    source = Path(directory)
    if source.is_symlink() or source.is_junction():
        raise ValueError("Исходная запись является ссылкой")
    root = source.resolve()
    plan = MovePlan(Path(storage).resolve(), minimum_days, expires, minimum_bytes)
    plan.validate()
    medium = plan.storage
    separate(root, medium)
    if not medium.is_dir():
        raise ValueError(f"Носитель недоступен · {medium}")
    with locked(root, "Перенос записи"):
        workspace = move_workspace(root)
        original = workspace / "original"
        destination = medium / root.name
        if workspace.is_symlink() or workspace.is_junction() or destination.is_symlink() or destination.is_junction():
            raise ValueError("Папка переноса является ссылкой")
        if (root / POINTER).is_file():
            pointer = read_pointer(root)
            if Path(pointer["target"]) != destination or locate_recording(root) != destination:
                raise ValueError("Запись уже перенесена или носитель недоступен")
            if original.exists():
                check_retention(root)
                check_retention(original)
                files = snapshot(destination, check=check)
                inspect_member(destination, files, "recording")
                if tree_digest(files) != pointer.get("tree_sha256"):
                    raise ValueError("Хранилище отличается от сохранённого локального оригинала")
                clear_move(original, workspace)
            return destination
        working = original if original.is_dir() else root
        policy = check_retention(working)
        modified = datetime.fromtimestamp((working / "recording.json").stat().st_mtime).date()
        if (date.today() - modified).days < plan.minimum_days:
            raise ValueError("Возраст записи меньше заданного")
        stamps = file_stamps(working)
        size = sum(stamp[0] for stamp in stamps.values())
        if size < plan.minimum_bytes:
            raise ValueError("Размер записи меньше заданного")
        journal = workspace / "move.json"
        if workspace.exists() and any(workspace.iterdir()):
            if not journal.is_file() or json.loads(journal.read_text(encoding="utf-8")) != {
                    "source": str(root), "target": str(destination), "expires": expires}:
                raise ValueError("Обнаружен незавершённый перенос с другими параметрами")
        if destination.exists():
            files = snapshot(destination, check=check)
            if files != snapshot(working, check=check, stamps=stamps):
                raise ValueError("В хранилище уже существует другая запись с этим именем")
            inspect_member(destination, files, "recording")
        else:
            require_space(medium, (size,))
            with TemporaryDirectory(prefix=".rfe-archive-", dir=medium) as temp:
                staging = Path(temp) / "data"
                staging.mkdir()
                files = snapshot(working, staging, check=check, stamps=stamps)
                inspect_member(staging, files, "recording")
                if files != snapshot(staging, check=check):
                    raise ValueError("Копия записи отличается от оригинала")
                check()
                if destination.exists():
                    raise FileExistsError(destination)
                staging.rename(destination)
        pointer = {"schema": 2, "target": str(destination), "expires": expires, "bytes": size,
                   "moved": datetime.now().astimezone().isoformat(),
                   "manifest_sha256": files["recording.json"]["sha256"], "tree_sha256": tree_digest(files)}
        with TemporaryDirectory(prefix=".rfe-pointer-", dir=root.parent) as temp:
            replacement = Path(temp) / "pointer"
            replacement.mkdir()
            atomic_json(replacement / POINTER, pointer)
            if policy:
                atomic_json(replacement / RETENTION, {"schema": 1, **asdict(policy)})
            check()
            if not journal.is_file():
                workspace.mkdir(exist_ok=True)
                atomic_json(journal, {"source": str(root), "target": str(destination), "expires": expires})
            if working == root:
                root.rename(original)
            try:
                replacement.rename(root)
            except OSError:
                if not root.exists():
                    original.rename(root)
                raise
        # The local original remains outside temporary cleanup until the pointer is published.
        try:
            if tree_digest(snapshot(destination)) == pointer["tree_sha256"]:
                clear_move(original, workspace)
        except (OSError, ValueError):
            pass
    return destination
