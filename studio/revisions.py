from dataclasses import asdict, dataclass, fields, replace
import json
from pathlib import Path
from uuid import uuid4

from .experiment import Recipe, timestamp
from .projects import map_plan_paths, portable_reference, resolve_reference


@dataclass(frozen=True)
class Revision:
    id: str
    parent: str
    date: str
    comment: str
    recipe: Recipe

    @property
    def caption(self):
        return f"{self.recipe.name} · {self.date[:19].replace('T', ' ')} · {self.id[:8]} · {self.comment}"


class RevisionLibrary:
    def __init__(self, path, project_root=None):
        self.path = Path(path)
        self.project_root = project_root

    def load(self):
        entries = []
        for path in self.path.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                recipe = Recipe.from_data(map_plan_paths(
                    data["recipe"], lambda value: resolve_reference(self.project_root, value)))
                if recipe.revision != path.stem:
                    raise ValueError("Идентификатор версии не совпадает с именем файла")
                entries.append(Revision(recipe.revision, data["parent"], data["date"], data["comment"], recipe))
            except (TypeError, ValueError, KeyError) as error:
                raise ValueError(f"{path.name} · {error}") from error
        return tuple(sorted(entries, key=lambda version: (version.date, version.id), reverse=True))

    def create(self, recipe, comment, parent=None):
        comment = comment.strip()
        if not 1 <= len(comment) <= 300:
            raise ValueError("Введите комментарий длиной до 300 символов")
        parent = recipe.revision if parent is None else parent
        identity = uuid4().hex
        snapshot = replace(recipe, revision=identity).normalized()
        revision = Revision(identity, parent, timestamp(), comment, snapshot)
        self.path.mkdir(parents=True, exist_ok=True)
        path = self.path / f"{identity}.json"
        temporary = path.with_suffix(".tmp")
        data = {"parent": parent, "date": revision.date, "comment": comment,
                "recipe": {"version": 2, **asdict(snapshot)}}
        if self.project_root is not None:
            map_plan_paths(data["recipe"], lambda value: portable_reference(self.project_root, value))
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return revision


def describe_changes(before, after):
    settings = {"name": "Название", "repeats": "Число циклов", "e7_sweep": "Развёртка",
                "metadata": "Сведения о запуске", "cycle_table": "Таблица циклов", "sample": "Паспорт образца",
                "variables": "Переменные проекта", "sweep_plan": "План многофакторной развёртки",
                "flow": "Условия и вложенные повторения", "disk_reserve_mib": "Резерв диска",
                "telemetry": "Настройки потока данных", "services": "Тайм-ауты служб",
                "parallel": "Группы независимых измерений", "sync": "Временная привязка",
                "calibrations": "Паспорта калибровки", "uncertainty": "Неопределённость"}
    lines = [text for field, text in settings.items() if getattr(before, field) != getattr(after, field)]
    previous = {step.id or -(row + 1): (row, step) for row, step in enumerate(before.steps)}
    for row, step in enumerate(after.steps):
        old = previous.pop(step.id or -(row + 1), None)
        if old is None:
            lines.append(f"Добавлен шаг {row + 1} · {step.label}")
            continue
        old_row, old_step = old
        if row != old_row:
            lines.append(f"Шаг {old_row + 1} → {row + 1} · {step.label}")
        changed = tuple(field.name for field in fields(step) if getattr(step, field.name) != getattr(old_step, field.name))
        if changed:
            if old_step.args != step.args:
                parameters = " · ".join(f"{key}: {old_step.args.get(key, '—')} → {step.args.get(key, '—')}"
                                        for key in sorted(old_step.args.keys() | step.args.keys())
                                        if old_step.args.get(key) != step.args.get(key))
                lines.append(f"Шаг {row + 1} · {step.label} · {parameters}")
            if any(field != "args" for field in changed):
                lines.append(f"Шаг {row + 1} · {old_step.label} → {step.label} · изменены свойства шага")
    lines.extend(f"Удалён шаг {row + 1} · {step.label}" for row, step in previous.values())
    return "\n".join(lines) or "Изменений нет"
