from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath, PureWindowsPath

from .file_io import atomic_json
from .resource_lock import resource_lease


REGISTRY = ".rfe-archive-links.json"
MARKERS = {"run": "results.csv", "recording": "recording.json", "template": None}


def absolute_path(value):
    windows = PureWindowsPath(value)
    if windows.is_absolute():
        return windows
    posix = PurePosixPath(value)
    return posix if posix.is_absolute() else None


def link_key(value):
    path = absolute_path(value)
    if path is None:
        return None
    key = path.as_posix()
    return "windows:" + key.casefold() if isinstance(path, PureWindowsPath) else "posix:" + key


def read_registry(root):
    path = root / REGISTRY
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    links = data.get("links") if isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(links, dict) or any(not isinstance(value, str) for value in links.values()):
        raise ValueError("Повреждён реестр ссылок архива")
    return links


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("Путь ссылки выходит за пределы архива")
    return path


def resolve_archive_link(directory, value):
    key = link_key(value)
    if key is None:
        return value
    folder = Path(directory).resolve()
    for root in (folder, *folder.parents):
        if (root / REGISTRY).is_file():
            saved = read_registry(root).get(key)
            if saved is not None:
                return str(inside(root, saved))
            break
    return value


@dataclass(frozen=True)
class ArchiveLink:
    record: str
    kind: str
    original: str
    target: str
    status: str


def present(path, kind):
    marker = MARKERS[kind]
    return (path / marker).is_file() if marker else path.is_file()


def archive_records(root):
    for folder in (root, root / "demo"):
        if not folder.is_dir():
            continue
        for run in sorted(folder.iterdir()):
            if not run.is_dir() or run.is_symlink() or not run.resolve().is_relative_to(root):
                continue
            yield from ((run / name, source) for name, source in (
                ("recipe.json", "recipe"), ("journal.jsonl", "journal"), ("recording-location.json", "pointer"),
            ) if (run / name).is_file())
    reports = root / "series-reports"
    if reports.is_dir():
        for file in sorted(reports.glob("*/series.json")) + sorted(reports.glob("*/revisions/*/series.json")):
            if file.resolve().is_relative_to(root):
                yield file, "series"


def stored_links(data, source):
    if source == "series":
        return [(job.get("result"), "run") for job in data.get("jobs", ())]
    if source == "pointer":
        return [(data.get("target"), "recording")]
    links = [(data.get("repeat_of"), "run")]
    if source == "recipe":
        links.append((data.get("analysis_template"), "template"))
    else:
        links.append(((data.get("resumed_from") or {}).get("directory"), "run"))
    return links


def preview_archive_links(archive, former="", *, check=lambda: None):
    root = Path(archive).resolve()
    if not root.is_dir():
        raise ValueError("Архив недоступен")
    old = absolute_path(former) if former else None
    if former and (old is None or ".." in old.parts):
        raise ValueError("Укажите прежний абсолютный путь архива")
    registry = read_registry(root)
    rows = []
    for file, source in archive_records(root):
        check()
        record = file.relative_to(root).as_posix()
        try:
            with file.open(encoding="utf-8-sig") as stream:
                data = json.loads(stream.readline()) if source == "journal" else json.load(stream)
            links = stored_links(data, source)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            rows.append(ArchiveLink(record, "", "", str(error), "unreadable"))
            continue
        for value, kind in links:
            if not isinstance(value, str) or not value:
                continue
            try:
                absolute = absolute_path(value)
                key = link_key(value)
                target = Path(value)
                if key in registry:
                    target = inside(root, registry[key])
                    status = "verified" if present(target, kind) else "missing"
                elif old is not None and type(absolute) is type(old) and absolute.is_relative_to(old):
                    target = inside(root, Path(*absolute.relative_to(old).parts))
                    status = "proposed" if present(target, kind) and target != Path(value) else (
                        "verified" if present(target, kind) else "missing")
                else:
                    if absolute is None:
                        if source == "recipe" and value.startswith("project:/"):
                            from .projects import project_root_for, resolve_reference

                            target = Path(resolve_reference(project_root_for(file), value))
                        else:
                            target = ((file.parent if source == "recipe" else root) / value).resolve()
                        if not target.is_relative_to(root) and not value.startswith("project:/"):
                            raise ValueError("Путь ссылки выходит за пределы архива")
                    status = "verified" if present(target, kind) else "missing"
                rows.append(ArchiveLink(record, kind, value, str(target), status))
            except (OSError, ValueError) as error:
                rows.append(ArchiveLink(record, kind, value, str(error), "unreadable"))
    return tuple(rows)


def repair_archive_links(archive, former, preview, *, check=lambda: None):
    root = Path(archive).resolve()
    with resource_lease(str(root), "Исправление ссылок архива", root / ".rfe-locks"):
        if preview != preview_archive_links(root, former, check=check):
            raise ValueError("Ссылки изменились. Выполните предпросмотр заново")
        links = read_registry(root)
        updates = {link_key(row.original): Path(row.target).relative_to(root).as_posix()
                   for row in preview if row.status == "proposed"}
        check()
        if updates:
            atomic_json(root / REGISTRY, {"schema": 1, "links": links | updates})
        return preview_archive_links(root, former, check=check)


def verify_moved_archive(root, former="", *, check=lambda: None):
    from .series_reports import series_report_history, verify_series_report

    links = preview_archive_links(root, former, check=check)
    reports, errors = series_report_history(root)
    problems = []
    checked = 0
    for report in reports:
        check()
        try:
            result = verify_series_report(root, report)
        except (OSError, ValueError) as error:
            errors.append(str(error))
            continue
        files = [(entry["run"], entry["files"]) for entry in result["inputs"]]
        files.append((str(report.folder), result["outputs"]))
        for location, entries in files:
            for name, entry in entries.items():
                if entry["status"] == "verified":
                    checked += 1
                elif entry["status"] != "unrecorded":
                    problems.append({"location": location, "file": name, **entry})
    return {"links": links, "verified_checksums": checked, "checksum_problems": problems, "read_errors": errors}
