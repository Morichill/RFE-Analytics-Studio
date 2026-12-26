from collections import defaultdict
from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from statistics import median
from tempfile import TemporaryFile

from .cli import validate_resources
from .experiment import Recipe, bind_recipe
from .lab_run import load_run_template
from .methods import sample_series_marker
from .recovery import DiskGuard


@dataclass(frozen=True)
class PreviewRow:
    position: int
    sample: str
    repeat: int
    estimate: float | None
    observations: int
    sample_specific: bool
    problems: tuple[str, ...]
    lot: str = ""


def timing_key(recipe):
    data = asdict(recipe)
    for field in ("name", "metadata", "sample", "revision", "repeat_of", "analysis_template"):
        data.pop(field)
    for step in data["steps"]:
        step.pop("id", None)
    for variable in data["variables"]:
        variable.pop("minimum")
        variable.pop("maximum")
    return data


def history_times(runs, plans, demo):
    expected = timing_key(plans[0])
    all_times = []
    samples = defaultdict(list)
    for run in sorted(runs, key=lambda item: item.directory.name, reverse=True):
        if run.demo != demo:
            continue
        try:
            manifest = json.loads((run.directory / "manifest.json").read_text(encoding="utf-8-sig"))
            seconds = manifest["elapsed_s"]
            if (manifest["status"] != "completed" or type(seconds) not in (int, float)
                    or not isfinite(seconds) or seconds < 0):
                continue
            archived = Recipe.load(run.directory / "recipe.json")
            if timing_key(archived) != expected:
                continue
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            continue
        all_times.append(seconds)
        samples[run.sample.casefold()].append(seconds)
        if len(all_times) == 100:
            break
    return all_times, samples


def recipe_resources(recipe, devices, stand, *, reserved=None):
    problems = []
    checks = [lambda: bind_recipe(recipe, devices, stand),
              lambda: validate_resources(recipe, reserved_load_outputs=reserved)]
    if recipe.analysis_template:
        checks.append(lambda: load_run_template(recipe))
    for check in checks:
        try:
            check()
        except (OSError, ValueError) as error:
            problems.append(str(error))
    return tuple(problems)


def archive_resources(output, reserve):
    try:
        path = Path(output).resolve()
        guard = DiskGuard(path, reserve)
        if not guard.path.is_dir():
            return ("Путь архива занят файлом",)
        guard.check(path)
        with TemporaryFile(dir=guard.path):
            pass
    except OSError as error:
        return (str(error),)
    return ()


def preview_series(plans, runs, devices, stand, demo, output):
    times, samples = history_times(runs, plans, demo)
    common = archive_resources(output, max(plan.disk_reserve_mib for plan in plans))
    rows = []
    reserved = set()
    for plan in plans:
        position, _, _, repeat = sample_series_marker(plan.metadata.notes)
        own = samples.get(plan.metadata.sample.casefold())
        observations = own or times
        rows.append(PreviewRow(position, plan.metadata.sample, repeat, median(observations) if observations else None,
                               len(observations), bool(own), recipe_resources(plan, devices, stand, reserved=reserved),
                               plan.sample.lot.code if plan.sample and plan.sample.lot else ""))
    return tuple(rows), common
