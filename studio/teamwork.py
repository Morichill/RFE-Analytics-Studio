from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from getpass import getuser
import json
from uuid import uuid4

from .file_io import atomic_json
from .projects import MANIFEST, ViewDefaults, load_project, map_plan_paths, portable_reference, resolve_reference
from .resource_lock import resource_lease


TEAM_STATE = "team-state.json"
SHARED_LABELS = {"title": "Название проекта", "default_plan": "План при открытии",
                 "ui_scale": "Масштаб проекта", "contrast": "Тема проекта"}


def operator_name(value=""):
    value = value.strip() or getuser()
    if not value or len(value) > 120 or len(value.splitlines()) != 1:
        raise ValueError("Укажите имя оператора в одну строку, до 120 символов")
    return value


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def shared_values(project):
    return {"title": project.title, "default_plan": project.default_plan, **asdict(project.view)}


@dataclass(frozen=True)
class SettingConflict:
    key: str
    before: object
    current: object
    proposed: object


class SharedSettingsConflict(ValueError):
    def __init__(self, conflicts):
        super().__init__("Настройки изменились в другом окне")
        self.conflicts = tuple(conflicts)


@dataclass(frozen=True)
class SharedTemplate:
    name: str
    revision: int
    actor: str
    time: str
    plan: dict

    def recipe(self, project):
        from .experiment import Recipe

        data = json.loads(json.dumps(self.plan))
        map_plan_paths(data, lambda value: resolve_reference(project.root, value))
        return Recipe.from_data(data)


class SharedTemplateConflict(ValueError):
    def __init__(self, expected, current, proposed):
        super().__init__("Общий шаблон изменился в другом окне")
        self.expected, self.current, self.proposed = expected, current, proposed


@dataclass
class TeamState:
    templates: dict[str, SharedTemplate] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    pending: dict | None = None

    @classmethod
    def read(cls, path):
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        try:
            if (data["schema"] != 1 or not isinstance(data["templates"], list)
                    or not isinstance(data["events"], list) or not valid_events(data["events"])
                    or data["pending"] is not None and
                    (not valid_events((data["pending"],)) or data["pending"]["action"] != "settings")):
                raise ValueError("Некорректный файл общих настроек и шаблонов")
            templates = {}
            for record in data["templates"]:
                template = SharedTemplate(**record)
                key = template_key(template.name)
                if (key in templates or type(template.revision) is not int or template.revision < 1
                        or not isinstance(template.plan, dict) or not isinstance(template.actor, str)
                        or not isinstance(template.time, str)):
                    raise ValueError("Некорректный общий шаблон")
                templates[key] = template
            return cls(templates, data["events"], data["pending"])
        except (KeyError, TypeError) as error:
            raise ValueError("Некорректный файл общих настроек и шаблонов") from error

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {"schema": 1, "templates": [asdict(item) for item in self.templates.values()],
                           "events": self.events, "pending": self.pending})

    def recover(self, current, path):
        if self.pending is None:
            return
        values = shared_values(current)
        observed = {key: values[key] for key in self.pending["changes"]}
        before, after = ({key: entry[field] for key, entry in self.pending["changes"].items()}
                         for field in ("before", "after"))
        if observed == after:
            self.events.append(self.pending)
        elif observed != before:
            self.events.append({**self.pending, "status": "interrupted", "observed": observed})
        self.pending = None
        self.write(path)


def valid_events(events):
    for event in events:
        if (not isinstance(event, dict) or not all(isinstance(event.get(key), str)
                for key in ("id", "time", "actor", "action", "target"))
                or not isinstance(event.get("changes"), dict)):
            return False
        if any(not isinstance(change, dict) or not {"before", "after"} <= change.keys()
               for change in event["changes"].values()):
            return False
        if event["action"] == "settings" and event["changes"].keys() - SHARED_LABELS.keys():
            return False
    return True


def event(action, target, actor, changes):
    return {"id": uuid4().hex, "time": now(), "actor": operator_name(actor),
            "action": action, "target": target, "changes": changes}


def project_lease(project):
    # Clients can mount the same project under different absolute paths.
    return resource_lease(MANIFEST, "Совместная работа", project.root / ".project-locks")


def current_project(project):
    current = load_project(project.root)
    if any(getattr(project, key) != getattr(current, key) for key in
           ("archive_path", "plans_path", "state_path", "resources_path")):
        raise ValueError("Структура проекта изменилась в другом окне. Откройте проект заново.")
    return current


def team_state(project):
    with project_lease(project):
        current = current_project(project)
        path = current.state / TEAM_STATE
        state = TeamState.read(path)
        state.recover(current, path)
        return state


def update_shared_settings(project, title, view, default_plan, *, actor="", resolutions=None):
    from .experiment import Recipe

    proposed = {"title": title.strip(), "default_plan": default_plan, **asdict(view)}
    original = shared_values(project)
    resolutions = resolutions or {}
    with project_lease(project):
        current = current_project(project)
        path = current.state / TEAM_STATE
        state = TeamState.read(path)
        state.recover(current, path)
        remote = shared_values(current)
        merged = dict(remote)
        conflicts = []
        for key, local in proposed.items():
            if local == original[key] or local == remote[key]:
                continue
            if remote[key] != original[key]:
                reviewed, choice = resolutions.get(key, (None, None))
                if reviewed != remote[key] or choice not in {"mine", "shared"}:
                    conflicts.append(SettingConflict(key, original[key], remote[key], local))
                    continue
                if choice == "shared":
                    continue
            merged[key] = local
        if conflicts:
            raise SharedSettingsConflict(conflicts)
        changes = {key: {"before": remote[key], "after": value} for key, value in merged.items() if value != remote[key]}
        if not changes:
            return current
        updated = replace(current, title=merged["title"], default_plan=merged["default_plan"],
                          view=ViewDefaults(merged["ui_scale"], merged["contrast"])).validate()
        if "default_plan" in changes and updated.plan:
            if not updated.plan.is_file():
                raise ValueError("Выбранный план по умолчанию отсутствует")
            Recipe.load(updated.plan)
        state.pending = event("settings", current.title, actor, changes)
        state.write(path)
        updated.save()
        state.recover(updated, path)
        return updated


def template_key(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or len(name.strip().splitlines()) != 1:
        raise ValueError("Укажите название общего шаблона в одну строку, до 120 символов")
    return name.strip().casefold()


def publish_template(project, name, recipe, actor, expected=None):
    from .methods import sample_series_marker

    key = template_key(name)
    notes = recipe.metadata.notes
    if sample_series_marker(notes):
        notes = notes.partition("\n")[2]
    normalized = replace(recipe, revision="", repeat_of="",
                         metadata=replace(recipe.metadata, notes=notes)).normalized()
    plan = {"version": 2, **asdict(normalized)}
    map_plan_paths(plan, lambda value: portable_reference(project.root, value))
    plan = json.loads(json.dumps(plan, ensure_ascii=False, allow_nan=False))
    with project_lease(project):
        current_state = current_project(project)
        path = current_state.state / TEAM_STATE
        state = TeamState.read(path)
        state.recover(current_state, path)
        current = state.templates.get(key)
        if current and current.name == name.strip() and current.plan == plan:
            return current
        new = SharedTemplate(name.strip(), current.revision + 1 if current else 1, operator_name(actor), now(), plan)
        if current != expected:
            raise SharedTemplateConflict(expected, current, new)
        state.templates[key] = new
        state.events.append(event("template", new.name, actor,
                                  {"revision": {"before": current.revision if current else None, "after": new.revision}}))
        state.write(path)
        return new
