import os
from pathlib import Path
from stat import S_ISREG

from .archive_compatibility import (FORMATS, can_repair_recording, external_recording, repair_recording_path,
                                    validate_capabilities)
from .archive_files import RECORDING_MANIFEST, safe_path
from .file_io import file_digest


def find_recording_manifests(folder, fingerprints):
    candidates = {fingerprint: [] for fingerprint in fingerprints}
    issues = []

    def problem(error):
        issues.append({"path": str(error.filename or folder), "message": str(error)})

    for parent, directories, files in os.walk(folder, onerror=problem):
        directory = Path(parent)
        directories[:] = sorted(name for name in directories
                                if not (directory / name).is_symlink() and not (directory / name).is_junction())
        if RECORDING_MANIFEST not in files:
            continue
        path = directory / RECORDING_MANIFEST
        try:
            safe_path(directory, RECORDING_MANIFEST)
            if not S_ISREG(path.stat().st_mode):
                raise ValueError("Манифест длительной записи не является обычным файлом")
            fingerprint = file_digest(path)
        except (OSError, ValueError) as error:
            issues.append({"path": str(path), "message": str(error)})
            continue
        if fingerprint in candidates:
            candidates[fingerprint].append(directory)
    return candidates, issues


def preview_recording(recording, candidates, formats):
    result = {"pointer": recording["pointer"], "stored_path": recording["stored_path"],
              "status": "not_found", "verified_paths": [], "rejected_paths": []}
    try:
        for folder in candidates:
            candidate = external_recording(Path(recording["pointer"]), formats, replacement=folder)
            if candidate["pointer_sha256"] != recording["pointer_sha256"]:
                raise ValueError("Указатель записи изменился. Повторите проверку архива.")
            if candidate["status"] == "verified":
                result["verified_paths"].append(str(folder))
            else:
                result["rejected_paths"].append({"path": str(folder), "issues": candidate["issues"]})
        if len(result["verified_paths"]) > 1:
            result["status"] = "ambiguous"
        elif result["verified_paths"]:
            result["status"] = "verified"
        elif candidates:
            result["status"] = "unverified"
    except (OSError, ValueError, RuntimeError) as error:
        result.update(status="error", verified_paths=[], message=str(error))
    return result


def preview_recording_search(recordings, folder, *, formats=FORMATS):
    validate_capabilities(formats)
    folder = Path(folder)
    if not folder.is_absolute():
        raise ValueError("Укажите абсолютный путь к папке поиска")
    folder = folder.resolve()
    if not folder.is_dir():
        raise ValueError(f"Папка поиска недоступна · {folder}")
    eligible = {row["pointer"]: row for row in recordings if can_repair_recording(row)}
    fingerprints = {row["manifest_sha256"] for row in eligible.values()}
    matches, issues = find_recording_manifests(folder, fingerprints) if fingerprints else ({}, [])
    results = [preview_recording(row, matches[row["manifest_sha256"]], formats) for row in eligible.values()]
    return {"folder": str(folder), "scan_issues": issues, "recordings": results}


def save_recording_choices(recordings, preview, choices, *, formats=FORMATS, write_change=None):
    allowed = {row["pointer"]: row["verified_paths"] for row in preview["recordings"]}
    sources = {row["pointer"]: row for row in recordings if can_repair_recording(row)}
    if any(pointer not in sources or folder not in allowed.get(pointer, ()) for pointer, folder in choices.items()):
        raise ValueError("Выберите проверенную копию из предпросмотра.")
    results = []
    for pointer, folder in choices.items():
        try:
            result = repair_recording_path(sources[pointer], folder, formats=formats, write_change=write_change)
        except (OSError, ValueError, RuntimeError) as error:
            result = {"pointer": pointer, "resolved_path": folder, "saved": False, "message": str(error)}
        results.append(result)
    return {"saved": sum(row["saved"] for row in results), "total": len(results), "recordings": results}
