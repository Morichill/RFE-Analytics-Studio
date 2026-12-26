"""Read-only format preflight shared by the Windows and Linux installers."""

import argparse
import csv
import json
from pathlib import Path, PureWindowsPath

from .archive_links import REGISTRY
from .project_format import MANIFEST, SUPPORTED_SCHEMAS


LEGACY_CSV_HEADER = ("Время", "Цикл", "Шаг", "Прибор", "Адрес", "Действие", "Измерение",
                     "Параметр", "Значение", "Ед.", "X", "Y", "Ось X", "Ось Y")
CSV_HEADER = (*LEGACY_CSV_HEADER, "Источник значения")
FORMATS = {
    "results.csv": (1, 2),
    "recipe.json": (1, 2),
    "manifest.json": (1,),
    "journal.jsonl": (0, 1),
    "recording.json": (1,),
    "recording-location.json": (1, 2),
    "series.json": (1, 2),
    REGISTRY: (1,),
}
VERSION_FIELDS = {
    "recipe.json": "version",
    "manifest.json": "schema_version",
    "recording.json": "version",
}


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


def archive_members(root):
    names = ("results.csv", "recipe.json", "manifest.json", "journal.jsonl",
             "recording.json", "recording-location.json")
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
    """Inspect local archive headers and manifests without opening large payloads."""
    validate_capabilities(formats)
    scanned, issues, archives, warnings = {}, [], set(), []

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
                    supported = formats[path.name]
                    version = file_version(path)
                    if type(version) is not int or version not in supported:
                        raise ValueError(f"Формат {version if version is not None else 'не распознан'} · "
                                         f"поддерживаются версии {', '.join(map(str, supported))}")
                    scanned[path.name] = scanned.get(path.name, 0) + 1
                    if path.name == "recording-location.json" and not (path.parent / "recording.json").is_file():
                        warnings.append({"path": str(path), "message": "Содержимое внешней записи не проверялось"})
                except (OSError, ValueError, csv.Error, RuntimeError) as error:
                    problem(path, error)
        except (OSError, ValueError, RuntimeError) as error:
            problem(root, error)
    return {"compatible": not issues, "archives": [str(path) for path in sorted(archives)],
            "checked": scanned, "issues": issues, "warnings": warnings}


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
