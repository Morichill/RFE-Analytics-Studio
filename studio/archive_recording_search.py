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


def repair_found_recording(recording, candidates, formats):
    result = {"pointer": recording["pointer"], "stored_path": recording["stored_path"],
              "status": "not_found", "verified_paths": [], "rejected_paths": []}
    try:
        verified = candidates
        if len(candidates) > 1:
            verified = []
            for folder in candidates:
                candidate = external_recording(Path(recording["pointer"]), formats, replacement=folder)
                if candidate["pointer_sha256"] != recording["pointer_sha256"]:
                    raise ValueError("Указатель записи изменился. Повторите проверку архива.")
                if candidate["status"] == "verified":
                    verified.append(folder)
                else:
                    result["rejected_paths"].append({"path": str(folder), "issues": candidate["issues"]})
        if len(verified) > 1:
            result["status"] = "ambiguous"
            result["verified_paths"] = list(map(str, verified))
        elif verified:
            attempt = repair_recording_path(recording, verified[0], formats=formats)
            result["status"] = "saved" if attempt["saved"] else "unverified"
            result["path_check"] = attempt
            if attempt["saved"]:
                result["verified_paths"] = list(map(str, verified))
            else:
                result["rejected_paths"].append({"path": str(verified[0]), "issues": attempt["issues"]})
        elif candidates:
            result["status"] = "unverified"
    except (OSError, ValueError, RuntimeError) as error:
        result.update(status="error", message=str(error))
    return result


def search_and_repair_recordings(recordings, folder, *, formats=FORMATS):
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
    results = [repair_found_recording(row, matches[row["manifest_sha256"]], formats) for row in eligible.values()]
    saved = sum(row["status"] == "saved" for row in results)
    return {"folder": str(folder), "saved": saved, "total": len(results),
            "scan_issues": issues, "recordings": results}
