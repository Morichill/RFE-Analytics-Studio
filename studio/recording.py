from collections import deque
from dataclasses import asdict, dataclass
import json
from math import floor, isfinite
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from .datasets import atomic_json, file_digest
from .error_details import describe_error
from .experiment import Recipe, bind_recipe, timestamp
from .model import Cancelled, pause
from .recovery import DiskGuard, device_snapshot


SAFE_RECORD_ACTIONS = {("owon", "measure"), ("owon", "channels"), ("owon", "power"),
                       ("gw", "measure"), ("gw", "typed"), ("rigol", "measure"),
                       ("e7", "status"), ("s100", "capture")}


@dataclass(frozen=True)
class RecordingPlan:
    interval_s: float = 1.0
    count: int = 60
    rotate_s: float = 3600
    rotate_mib: float = 32
    trigger_step: int = 1
    trigger_parameter: str = ""
    threshold: float = 0.0
    direction: str = "rising"
    before: int = 0
    after: int = 0

    def normalized(self, recipe):
        bounds = ((self.interval_s, 0.05, 86400), (self.rotate_s, 0.1, 86400),
                  (self.rotate_mib, 0.001, 1024))
        if any(type(value) not in (int, float) or not low <= value <= high for value, low, high in bounds):
            raise ValueError("Проверьте период, размер и срок ротации")
        for value, low, high in ((self.count, 1, 1_000_000), (self.before, 0, 1000), (self.after, 0, 1000),
                                 (self.trigger_step, 1, len(recipe.steps))):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("Проверьте объём, предысторию и номер шага триггера")
        if (not isinstance(self.trigger_parameter, str) or self.direction not in ("rising", "falling")
                or type(self.threshold) not in (int, float) or not isfinite(self.threshold)):
            raise ValueError("Проверьте условие триггера")
        if recipe.flow or recipe.parallel or recipe.sweep_plan or recipe.cycle_table or recipe.e7_sweep:
            raise ValueError("Длительная запись использует линейный сценарий с постоянными параметрами")
        for step in recipe.steps:
            if step.enabled and ((step.kind, step.action) not in SAFE_RECORD_ACTIONS or step.sources
                                 or step.formulas or step.monitor or step.retry or step.calculations or step.limit):
                raise ValueError("Для длительной записи используйте простые операции чтения")
        if self.trigger_parameter and (self.before + self.after > 100 or
                any(step.enabled and step.kind == "s100" for step in recipe.steps)):
            raise ValueError("Триггер с предысторией использует скалярные чтения и до 100 соседних записей")
        return self


class Parts:
    def __init__(self, path, plan, manifest, disk):
        self.path, self.plan, self.manifest, self.disk = path, plan, manifest, disk
        self.stream = None
        self.count = len(manifest["parts"])
        self.size = 0

    def write(self, row):
        payload = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode()
        self.disk.check(self.path, len(payload) + 4096)
        if self.stream is not None and (self.size + len(payload) > self.plan.rotate_mib * 1024 * 1024
                                       or perf_counter() - self.opened >= self.plan.rotate_s):
            self.close()
        if self.stream is None:
            self.count += 1
            name = f"part-{self.count:05d}.jsonl"
            self.file = self.path / name
            while self.file.exists():
                self.count += 1
                self.file = self.path / f"part-{self.count:05d}.jsonl"
            self.stream = self.file.open("xb")
            self.opened = perf_counter()
            self.size = 0
            self.summary = {"file": self.file.name, "first": row["index"], "last": row["index"], "count": 0}
            self.manifest["active_part"] = self.file.name
            atomic_json(self.path / "recording.json", self.manifest)
        self.stream.write(payload)
        self.stream.flush()
        self.size += len(payload)
        self.summary["last"] = row["index"]
        self.summary["count"] += 1

    def close(self):
        if self.stream is None:
            return
        self.stream.close()
        self.stream = None
        self.manifest["parts"].append({**self.summary, "size": self.size, "sha256": file_digest(self.file)})
        self.manifest["active_part"] = ""
        atomic_json(self.path / "recording.json", self.manifest)


def verify_recording(path):
    root = Path(path)
    manifest = json.loads((root / "recording.json").read_text(encoding="utf-8"))
    if manifest.get("version") != 1:
        raise ValueError("Неизвестная версия сеанса")
    for part in manifest["parts"]:
        file = root / Path(part["file"]).name
        if not file.is_file() or file.stat().st_size != part["size"] or file_digest(file) != part["sha256"]:
            raise ValueError(f"{part['file']} · часть изменена или недоступна")
    return manifest


def recover_active_part(location, manifest, boundary):
    source_name = manifest.get("active_part")
    if not source_name:
        return
    source = location / Path(source_name).name
    recovered = location / f"recovered-{uuid4().hex[:8]}.jsonl"
    first = last = count = 0
    try:
        with source.open("rb") as stream, recovered.open("xb") as target:
            for line in stream:
                try:
                    row = json.loads(line)
                    index = row["index"]
                except (ValueError, KeyError, TypeError):
                    break
                if not line.endswith(b"\n") or type(index) is not int or index <= last or index >= boundary:
                    break
                target.write(line)
                first, last, count = first or index, index, count + 1
        if count:
            manifest["parts"].append({"file": recovered.name, "first": first, "last": last, "count": count,
                                      "size": recovered.stat().st_size, "sha256": file_digest(recovered)})
    finally:
        if not count:
            recovered.unlink(missing_ok=True)
    manifest.setdefault("interrupted_parts", []).append(source_name)
    manifest["active_part"] = ""


def run_recording(recipe, plan, devices, backend, root, cancel, events, stand, resume=None):
    recipe = recipe.normalized()
    if recipe.analysis_template:
        raise ValueError("Проверка по шаблону доступна при обычном запуске сценария")
    plan = plan.normalized(recipe)
    bound = bind_recipe(recipe, devices, stand)
    snapshot = list(device_snapshot(bound))
    if resume:
        location = Path(resume)
        manifest = verify_recording(location)
        if (manifest["status"] == "completed" or manifest["devices"] != snapshot or manifest["stand"] != stand.id
                or manifest["plan"] != asdict(plan) or Recipe.load(location / "recipe.json") != recipe):
            raise ValueError("Сеанс завершён или его настройки и подключения изменились")
        cursor = json.loads((location / "position.json").read_text(encoding="utf-8"))
        start = cursor["next"]
        if not 1 <= start <= plan.count + 1:
            raise ValueError("Повреждена контрольная точка длительной записи")
        recover_active_part(location, manifest, start)
        manifest.setdefault("gaps", []).append({"time": timestamp(), "index": start})
    else:
        location = Path(root).resolve() / f"recording-{uuid4().hex[:8]}"
        location.mkdir(parents=True)
        recipe.save(location / "recipe.json")
        manifest = {"version": 1, "plan": asdict(plan), "stand": stand.id, "devices": snapshot, "parts": []}
        start = 1
    disk = DiskGuard(location, recipe.disk_reserve_mib)
    manifest.update(status="running", detail="")
    manifest.pop("error", None)
    atomic_json(location / "recording.json", manifest)
    atomic_json(location / "position.json", {"next": start, "part": "", "time": timestamp()})
    events("directory", str(location))
    clock = perf_counter()
    due = clock
    previous_begin = None
    next_index = start
    parts = Parts(location, plan, manifest, disk)
    history = deque(maxlen=plan.before)
    prior = None
    post = 0
    last_written = 0
    state, detail = "completed", ""
    resource = ""
    operation = "Длительная запись"
    step_index = None
    try:
        for index in range(start, plan.count + 1):
            step_index = None
            pause(cancel, max(0, due - perf_counter()))
            began = perf_counter()
            late = max(0, floor((began - due) / plan.interval_s))
            samples = []
            trigger = None
            for step_index, (step, device) in enumerate(zip(recipe.steps, bound, strict=True), 1):
                if not step.enabled:
                    continue
                resource, operation = device.address, step.label
                for result in backend.execute(device, step.action, step.resolve(recipe.variables).args, cancel):
                    item = {"step": step_index, "device": device.address, "time": timestamp(),
                            "values": result.values, "units": result.units}
                    if result.x:
                        item["trace"] = {"x": result.x, "y": result.y, "x_axis": result.x_label, "y_axis": result.y_label}
                    samples.append(item)
                    if step_index == plan.trigger_step:
                        trigger = result.values.get(plan.trigger_parameter)
            resource, operation = "", "Длительная запись"
            row = {"index": index, "elapsed_s": round(began - clock, 6), "planned_s": round(due - clock, 6),
                   "interval_actual_s": round(began - previous_begin, 6) if previous_begin is not None else None,
                   "missed_ticks": late, "time": timestamp(),
                   "samples": samples}
            previous_begin = began
            if not plan.trigger_parameter:
                parts.write(row)
            else:
                crossing = False
                if type(trigger) in (float, int) and isfinite(trigger):
                    if prior is not None:
                        crossing = (prior < plan.threshold <= trigger if plan.direction == "rising"
                                    else prior > plan.threshold >= trigger)
                    prior = trigger
                else:
                    prior = None
                if crossing:
                    for earlier in history:
                        if earlier["index"] > last_written:
                            parts.write({**earlier, "trigger": "before"})
                            last_written = earlier["index"]
                    row["trigger"] = "repeated" if post else "event"
                    post = max(plan.after, post)
                elif post:
                    row["trigger"] = "after"
                    post -= 1
                if "trigger" in row:
                    parts.write(row)
                    last_written = index
                history.append(row)
            next_index = index + 1
            atomic_json(location / "position.json", {"next": next_index,
                       "part": parts.file.name if parts.stream else "", "time": timestamp()})
            events("recording_tick", (index, plan.count, late))
            due += (late + 1) * plan.interval_s
    except Cancelled as error:
        state, detail = "cancelled", str(error)
    except Exception as error:
        state, detail = "failed", str(error)
        if issue := getattr(error, "simulation_event", None):
            manifest["simulation_issue"] = issue
            events("simulation_issue", (index, {"step": step_index, **issue}))
        events("problem", (error, "recording", step_index))
        manifest["error"] = asdict(describe_error(error, operation, resource))
        events("failure_details", manifest["error"])
    finally:
        parts.close()
        manifest.update(status=state, detail=detail, next=next_index)
        atomic_json(location / "recording.json", manifest)
    return state, detail, location
