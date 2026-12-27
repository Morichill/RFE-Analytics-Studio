"""Read-only archive preflight shared by the Windows and Linux installers."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
from stat import S_ISDIR, S_ISREG

from .archive_files import POINTER, RECORDING_MANIFEST, safe_path, snapshot, tree_digest
from .archive_links import REGISTRY, absolute_path, resolve_archive_link
from .file_io import atomic_json
from .project_format import MANIFEST, SUPPORTED_SCHEMAS


LEGACY_CSV_HEADER = ("Время", "Цикл", "Шаг", "Прибор", "Адрес", "Действие", "Измерение",
                     "Параметр", "Значение", "Ед.", "X", "Y", "Ось X", "Ось Y")
CSV_HEADER = (*LEGACY_CSV_HEADER, "Источник значения")
FORMATS = {
    "results.csv": (1, 2),
    "recipe.json": (1, 2),
    "manifest.json": (1,),
    "journal.jsonl": (0, 1),
    RECORDING_MANIFEST: (1,),
    POINTER: (1, 2),
    "series.json": (1, 2),
    REGISTRY: (1,),
}
VERSION_FIELDS = {
    "recipe.json": "version",
    "manifest.json": "schema_version",
    RECORDING_MANIFEST: "version",
}
SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def document(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Ожидался объект JSON")
    return data


def validate_capabilities(formats):
    if (not isinstance(formats, dict) or set(formats) != set(FORMATS) or
            any(not isinstance(versions, (list, tuple)) or not versions or
                any(type(version) is not int or version < 0 for version in versions)
                for versions in formats.values())):
        raise ValueError("Некорректное описание форматов архива в комплекте")


def file_version(path):
    name = path.name
    if name == "results.csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            columns = tuple(next(csv.reader(stream, delimiter=";"), ()))
        return {LEGACY_CSV_HEADER: 1, CSV_HEADER: 2}.get(columns)
    if name == "journal.jsonl":
        with path.open(encoding="utf-8-sig") as stream:
            entry = json.loads(next((line for line in stream if line.strip()), ""))
        if not isinstance(entry, dict) or entry.get("event") != "start":
            raise ValueError("В журнале отсутствует событие начала прогона")
        return entry.get("schema", 0)
    return document(path).get(VERSION_FIELDS.get(name, "schema"))


def require_version(version, supported):
    if type(version) is not int or version not in supported:
        raise ValueError(f"Формат {version if version is not None else 'не распознан'} · "
                         f"поддерживаются версии {', '.join(map(str, supported))}")


def expected_digest(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError(f"Некорректная контрольная сумма SHA-256 · {key}")
    return value.lower()


def recording_parts(folder, manifest):
    parts = manifest.get("parts")
    if manifest.get("status") != "completed" or manifest.get("active_part") or not isinstance(parts, list):
        raise ValueError("Длительная запись не завершена или список частей повреждён")
    expected, names = {}, set()
    previous = 0
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError("Некорректное описание части длительной записи")
        name, first, last, size = (part.get(key) for key in ("file", "first", "last", "size"))
        if (not isinstance(name, str) or "/" in name or name.casefold() in names
                or type(first) is not int or type(last) is not int or not previous < first <= last
                or type(size) is not int or size < 0):
            raise ValueError("Некорректное описание части длительной записи")
        part_path = safe_path(folder, name)
        expected[part_path] = {"bytes": size, "sha256": expected_digest(part, "sha256")}
        names.add(name.casefold())
        previous = last
    return expected


def verify_recording_files(folder, expected, manifest_hash, tree_hash, report, problem):
    for part_path in expected:
        try:
            if not S_ISREG(part_path.stat().st_mode):
                raise FileNotFoundError("Часть длительной записи не является обычным файлом")
        except OSError as error:
            problem(part_path, error, unavailable=True)
    if report["issues"]:
        return
    files = snapshot(folder)
    if files.get(RECORDING_MANIFEST, {}).get("sha256") != manifest_hash:
        problem(folder / RECORDING_MANIFEST, "Манифест длительной записи изменился во время проверки")
    for part_path, metadata in expected.items():
        actual = files.get(part_path.name)
        if actual is None:
            problem(part_path, "Часть длительной записи недоступна", unavailable=True)
        elif actual != metadata:
            problem(part_path, "Размер или контрольная сумма SHA-256 части не совпадают")
        else:
            report["parts_checked"] += 1
    if report["issues"]:
        return
    report["verified"].append("parts")
    if tree_hash is not None:
        if tree_digest(files) != tree_hash:
            raise ValueError("Контрольная сумма SHA-256 дерева длительной записи не совпадает")
        report["verified"].append("tree")


def external_recording(pointer, formats, *, replacement=None):
    report = {"pointer": str(pointer), "stored_path": None, "resolved_path": None,
              "pointer_sha256": None, "manifest_sha256": None, "status": "invalid", "verified": [],
              "parts_checked": 0, "issues": []}

    def problem(path, error, *, unavailable=False):
        report["issues"].append({"path": str(path), "message": str(error),
                                 "code": "unavailable" if unavailable else "invalid_recording",
                                 "pointer": str(pointer)})
        if unavailable:
            report["status"] = "unavailable"

    path = pointer
    try:
        raw = pointer.read_bytes()
        report["pointer_sha256"] = sha256(raw).hexdigest()
        link = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(link, dict):
            raise ValueError("Некорректный указатель длительной записи")
        require_version(link.get("schema"), formats[POINTER])
        target = link.get("target")
        if not isinstance(target, str) or absolute_path(target) is None:
            raise ValueError("Указатель должен содержать абсолютный путь длительной записи")
        report["stored_path"] = target
        manifest_hash = expected_digest(link, "manifest_sha256")
        report["manifest_sha256"] = manifest_hash
        tree_hash = expected_digest(link, "tree_sha256") if link["schema"] >= 2 or "tree_sha256" in link else None
        if replacement is not None:
            target = str(replacement)
            resolved = Path(resolve_archive_link(pointer.parent, target))
            if resolved != replacement:
                raise ValueError(f"Для выбранного пути действует другая ссылка · {resolved}")
        else:
            target = resolve_archive_link(pointer.parent, target)
        report["resolved_path"] = target
        path = folder = Path(target)
        if not folder.is_absolute():
            raise FileNotFoundError("Формат пути недоступен в текущей операционной системе")
        if not S_ISDIR(folder.stat().st_mode):
            raise NotADirectoryError("Путь длительной записи не является каталогом")
        path = folder / RECORDING_MANIFEST
        safe_path(folder, RECORDING_MANIFEST)
        if not S_ISREG(path.stat().st_mode):
            raise FileNotFoundError("Манифест длительной записи не является обычным файлом")
        original = path.read_bytes()
        manifest = json.loads(original.decode("utf-8-sig"))
        if not isinstance(manifest, dict):
            raise ValueError("Некорректный манифест длительной записи")
        require_version(manifest.get("version"), formats[RECORDING_MANIFEST])
        if sha256(original).hexdigest() != manifest_hash:
            raise ValueError("Контрольная сумма SHA-256 манифеста длительной записи не совпадает")
        report["verified"].append("manifest")
        expected = recording_parts(folder, manifest)
        path = folder
        verify_recording_files(folder, expected, manifest_hash, tree_hash, report, problem)
    except OSError as error:
        problem(error.filename or path, error, unavailable=True)
    except (ValueError, RuntimeError) as error:
        problem(path, error)
    else:
        if not report["issues"]:
            report["status"] = "verified"
    return report


def can_repair_recording(recording):
    return (recording["status"] == "unavailable" and bool(recording["stored_path"])
            and bool(recording["pointer_sha256"]) and bool(recording["manifest_sha256"]))


def repair_recording_path(recording, folder, *, formats=FORMATS, write_change=None):
    """Verify a replacement against the saved pointer, then change only its target."""
    from .lifecycle import locked

    validate_capabilities(formats)
    if not can_repair_recording(recording):
        raise ValueError("Выберите недоступную длительную запись из отчёта")
    pointer = Path(recording["pointer"])
    folder = Path(folder)
    if pointer.name != POINTER or not pointer.is_absolute() or not folder.is_absolute():
        raise ValueError("Укажите абсолютный путь к папке длительной записи")
    folder = folder.resolve()
    fingerprint = recording["pointer_sha256"]
    stale = "Указатель записи изменился. Повторите проверку архива."
    with locked(pointer.parent, "Исправление пути длительной записи"):
        if pointer.is_symlink() or sha256(pointer.read_bytes()).hexdigest() != fingerprint:
            raise ValueError(stale)
        candidate = external_recording(pointer, formats, replacement=folder)
        if candidate["pointer_sha256"] != fingerprint:
            raise ValueError(stale)
        if candidate["status"] != "verified":
            return {**candidate, "saved": False}
        raw = pointer.read_bytes()
        if sha256(raw).hexdigest() != fingerprint:
            raise ValueError(stale)
        pointer_data = json.loads(raw.decode("utf-8-sig"))
        updated = {**pointer_data, "target": str(folder)}
        if write_change is None:
            atomic_json(pointer, updated)
        else:
            write_change(pointer, pointer_data, updated)
    return {**candidate, "saved": True}


def archive_members(root):
    names = ("results.csv", "recipe.json", "manifest.json", "journal.jsonl",
             RECORDING_MANIFEST, POINTER)
    yield root / REGISTRY
    for parent in (root, root / "demo"):
        if not parent.is_dir() or not parent.resolve().is_relative_to(root):
            continue
        for folder in sorted(parent.iterdir()):
            if folder in (root / "demo", root / "series-reports") or not folder.is_dir():
                continue
            if folder.resolve().is_relative_to(root):
                yield from (folder / name for name in names)
    reports = root / "series-reports"
    if reports.is_dir() and reports.resolve().is_relative_to(root):
        yield from sorted(reports.glob("*/series.json"))
        yield from sorted(reports.glob("*/revisions/*/series.json"))


def check_archives(*, projects=(), roots=(), formats=FORMATS, project_versions=SUPPORTED_SCHEMAS):
    """Inspect local formats and stream the files of externally stored recordings."""
    validate_capabilities(formats)
    scanned, issues, archives, warnings, recordings = {}, [], set(), [], []

    def problem(path, error):
        issues.append({"path": str(path), "message": str(error)})

    for folder in dict.fromkeys(Path(path).resolve() for path in projects if path is not None):
        path = folder / MANIFEST
        try:
            data = document(path)
            version = data.get("version")
            if type(version) is not int or version not in project_versions:
                raise ValueError(f"Версия формата проекта {version} несовместима с этой сборкой")
            name = data.get("archive_path", data.get("archive", "runs"))
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Некорректный путь к архиву проекта")
            windows = PureWindowsPath(name)
            target = (folder / name).resolve()
            if windows.drive or windows.root or ".." in windows.parts or target == folder or not target.is_relative_to(folder):
                raise ValueError("Путь к архиву выходит за пределы проекта")
            if "archive" in data and "archive_path" in data and (folder / data["archive"]).resolve() != target:
                raise ValueError("Старый и новый ключи архива указывают на разные папки")
            archives.add(target)
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            problem(path, error)
    archives.update(Path(path).resolve() for path in roots)
    for root in sorted(archives):
        try:
            if not root.exists():
                continue
            if not root.is_dir():
                raise ValueError("По пути архива найден файл")
            for path in archive_members(root):
                try:
                    if not path.exists():
                        continue
                    if not path.resolve().is_relative_to(root):
                        raise ValueError("Файл находится за пределами архива")
                    if path.name == POINTER:
                        recording = external_recording(path, formats)
                        recordings.append(recording)
                        issues.extend(recording["issues"])
                        if recording["status"] != "verified":
                            continue
                        if "tree" not in recording["verified"]:
                            warnings.append({"path": recording["resolved_path"],
                                             "message": "Старый указатель не содержит контрольную сумму дерева записи"})
                    else:
                        require_version(file_version(path), formats[path.name])
                    scanned[path.name] = scanned.get(path.name, 0) + 1
                except (OSError, ValueError, csv.Error, RuntimeError) as error:
                    problem(path, error)
        except (OSError, ValueError, RuntimeError) as error:
            problem(root, error)
    unavailable = sorted({row["path"] for row in issues if row.get("code") == "unavailable"})
    return {"compatible": not issues, "archives": [str(path) for path in sorted(archives)],
            "checked": scanned, "unavailable_paths": unavailable,
            "external_recordings": recordings, "issues": issues, "warnings": warnings}


def data_archive_sources(data):
    data = Path(data)
    return {"projects": (data,)} if (data / MANIFEST).exists() else {"roots": (data / "runs",)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Проверка форматов архива перед обновлением")
    parser.add_argument("--project", type=Path, action="append", default=[])
    parser.add_argument("--archive", type=Path, action="append", default=[])
    parser.add_argument("--data", type=Path)
    args = parser.parse_args(argv)
    defaults = data_archive_sources(args.data) if args.data else {}
    if not (defaults or args.project or args.archive):
        parser.error("Укажите --project, --archive или --data")
    report = check_archives(projects=(*args.project, *defaults.get("projects", ())),
                            roots=(*args.archive, *defaults.get("roots", ())))
    print(json.dumps(report, indent=2))
    return 0 if report["compatible"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
