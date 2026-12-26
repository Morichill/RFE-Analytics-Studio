from contextlib import closing
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .datasets import atomic_json, file_digest
from .project_format import MANIFEST, SCHEMA, SUPPORTED_SCHEMAS
from .resource_lock import resource_lease
from .stands import Role, Stand, StandStore


SETTINGS = ("stands.json", "samples.json", "blocks.json", "devices.sqlite3", "report-templates.json",
            "virtual-sample.json", "lab-functions.json", "series-searches.json", "scpi-channels.json")
TEMPLATES = {"empty": "Пустой проект", "bench": "С текущим стендом и планами",
             "electrical": "Электрические измерения · OWON, GW Instek и Rigol"}
FILE_ARGUMENTS = {"calibration", "dark_file", "load_file"}
PROJECT_REFERENCE = "project:/"


def project_path(root, name):
    root = Path(root).resolve()
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Укажите относительный путь проекта")
    value = Path(name)
    if value.is_absolute() or value.drive or ".." in value.parts:
        raise ValueError(f"Путь проекта должен быть относительным · {name}")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"Путь за пределами проекта · {name}")
    return path


@dataclass(frozen=True)
class ViewDefaults:
    ui_scale: int = 100
    contrast: bool = False

    def validate(self):
        if type(self.ui_scale) is not int or not 80 <= self.ui_scale <= 160 or type(self.contrast) is not bool:
            raise ValueError("Масштаб проекта должен быть от 80 до 160%, тема должна быть выбрана из списка")
        return self


def effective_view(defaults, personal):
    values = {}
    origins = {}
    for key in ("ui_scale", "contrast"):
        values[key] = personal[key] if key in personal else getattr(defaults, key)
        origins[key] = "Личная настройка" if key in personal else "Настройка проекта"
    return ViewDefaults(**values).validate(), origins


@dataclass(frozen=True)
class ProjectOrigin:
    title: str
    manifest_sha256: str = ""


@dataclass(frozen=True)
class Project:
    root: Path
    title: str
    archive_path: str = "runs"
    state_path: str = ".studio-state"
    plans_path: str = "plans"
    template: str = "empty"
    resources_path: str = "resources"
    default_plan: str = ""
    view: ViewDefaults = ViewDefaults()
    origin: ProjectOrigin | None = None

    @property
    def archive(self):
        return project_path(self.root, self.archive_path)

    @property
    def state(self):
        return project_path(self.root, self.state_path)

    @property
    def plans(self):
        return project_path(self.root, self.plans_path)

    @property
    def resources(self):
        return project_path(self.root, self.resources_path)

    @property
    def plan(self):
        return project_path(self.plans, self.default_plan) if self.default_plan else None

    def validate(self):
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("Укажите название проекта")
        paths = (self.archive, self.state, self.plans, self.resources)
        if any(path.is_relative_to(other) or other.is_relative_to(path)
               for index, path in enumerate(paths) for other in paths[index + 1:]):
            raise ValueError("Архив, планы, настройки и ресурсы должны находиться в отдельных папках")
        if any(path.exists() and not path.is_dir() for path in paths):
            raise ValueError("По пути папки проекта найден файл")
        if not isinstance(self.default_plan, str) or (self.plan and self.plan.suffix.casefold() != ".json"):
            raise ValueError("План по умолчанию должен быть файлом JSON в папке планов")
        if self.template not in {*TEMPLATES, "copy"}:
            raise ValueError("Неизвестный шаблон проекта")
        self.view.validate()
        if self.origin is not None and (not isinstance(self.origin.title, str) or
                                        not isinstance(self.origin.manifest_sha256, str)):
            raise ValueError("Некорректное происхождение проекта")
        return self

    def save(self):
        self.validate()
        self.root.mkdir(parents=True, exist_ok=True)
        settings = asdict(self)
        del settings["root"]
        atomic_json(self.root / MANIFEST, {"version": SCHEMA, **settings})


def decode_project(root, raw):
    root = Path(root).resolve()
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Некорректный манифест проекта")
    version = data.pop("version", None)
    if type(version) is not int or version not in SUPPORTED_SCHEMAS:
        raise ValueError(f"Версия проекта {version} не поддерживается")
    changes = []
    if version < SCHEMA:
        if "archive" in data:
            old = data.pop("archive")
            if "archive_path" in data and project_path(root, old) != project_path(root, data["archive_path"]):
                raise ValueError("Старый и новый ключи архива указывают на разные папки")
            data.setdefault("archive_path", old)
            changes.append("Преобразовать старый ключ архива")
        if "resources_path" not in data:
            occupied = [project_path(root, data.get(key, default)) for key, default in
                        (("archive_path", "runs"), ("state_path", ".studio-state"), ("plans_path", "plans"))]
            name, number = "resources", 1
            while (not (root / name).is_dir() and (root / name).exists()) or any(
                project_path(root, name).is_relative_to(path) or path.is_relative_to(project_path(root, name))
                for path in occupied
            ):
                number += 1
                name = f"project-resources-{number}"
            data["resources_path"] = name
        changes += ["Записать папку ресурсов и значения интерфейса проекта",
                    f"Версия структуры · {version} → {SCHEMA}"]
    try:
        data["view"] = ViewDefaults(**data.get("view", {}))
        if data.get("origin") is not None:
            data["origin"] = ProjectOrigin(**data["origin"])
        return Project(root, **data).validate(), changes
    except TypeError as error:
        raise ValueError("Неизвестные или отсутствующие параметры проекта") from error


def migration(root):
    root = Path(root).resolve()
    return decode_project(root, (root / MANIFEST).read_bytes())


def load_project(root, migrate=False, expected=None):
    root = Path(root).resolve()
    source = root / MANIFEST
    raw = source.read_bytes()
    project, changes = decode_project(root, raw)
    if changes:
        if not migrate:
            raise ValueError("У проекта старая версия. Сначала выполните миграцию в меню «Проект»")
        with resource_lease(str(source), "Миграция проекта", root / ".project-locks"):
            if source.read_bytes() != raw or (expected is not None and expected != sha256(raw).hexdigest()):
                raise ValueError("Манифест изменился. Откройте предпросмотр заново")
            version = json.loads(raw.decode("utf-8-sig"))["version"]
            backup = root / f"{MANIFEST}.v{version}.backup"
            try:
                with backup.open("xb") as stream:
                    stream.write(raw)
            except FileExistsError:
                if backup.read_bytes() != raw:
                    raise ValueError("Найдена резервная копия другого манифеста")
            project.resources.mkdir(parents=True, exist_ok=True)
            project.save()
    return project


def update_project(project, title, view, default_plan):
    source = project.root / MANIFEST
    with resource_lease(str(source), "Редактирование проекта", project.root / ".project-locks"):
        if load_project(project.root) != project:
            raise ValueError("Проект изменился в другом окне. Откройте его заново")
        updated = replace(project, title=title.strip(), view=view, default_plan=default_plan).validate()
        if updated.plan and not updated.plan.is_file():
            raise ValueError("Выбранный план по умолчанию отсутствует")
        updated.save()
    return updated


def project_root_for(path):
    return next((parent for parent in Path(path).resolve().parents if (parent / MANIFEST).is_file()), None)


def map_plan_paths(data, transform):
    if not isinstance(data, dict):
        return data
    file_variables = set()
    steps = data.get("steps")
    for step in steps if isinstance(steps, (tuple, list)) else ():
        if isinstance(step, dict) and isinstance(step.get("args"), dict):
            for key in FILE_ARGUMENTS & step["args"].keys():
                value = step["args"][key]
                if isinstance(value, str) and value:
                    step["args"][key] = transform(value)
            bindings = step.get("bindings")
            if isinstance(bindings, dict):
                file_variables.update(bindings[key] for key in FILE_ARGUMENTS & bindings.keys()
                                      if isinstance(bindings[key], str))
    variables = data.get("variables")
    for item in variables if isinstance(variables, (tuple, list)) else ():
        if (isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"] in file_variables
                and isinstance(item.get("value"), str) and item["value"]):
            item["value"] = transform(item["value"])
    for key in ("repeat_of", "analysis_template"):
        if isinstance(data.get(key), str) and data[key]:
            data[key] = transform(data[key])
    return data


def portable_reference(root, value):
    path = Path(value)
    if path.is_absolute():
        resolved = path.resolve()
        if resolved != root and resolved.is_relative_to(root):
            return PROJECT_REFERENCE + resolved.relative_to(root).as_posix()
    return value


def verify_archive_copy(source, target):
    if (target / "recording.json").is_file():
        from .recording import verify_recording
        if verify_recording(target).get("status") not in {"completed", "cancelled", "failed"}:
            raise ValueError(f"Длительная запись ещё выполняется · {source.name}")
        return
    manifest = target / "manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8-sig"))
            for name, metadata in data["assets"].items():
                asset = project_path(target, name)
                if not asset.is_file() or file_digest(asset) != metadata["sha256"]:
                    raise ValueError(f"Нарушена целостность копии · {source.name}/{name}")
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError(f"Неверный манифест архивной записи · {source.name}") from error
    elif file_digest(source / "results.csv") != file_digest(target / "results.csv"):
        raise ValueError(f"Результаты изменились во время копирования · {source.name}")


def resolve_reference(root, value):
    if value.startswith(PROJECT_REFERENCE):
        if root is None:
            raise ValueError(f"Для ссылки нужна рабочая папка проекта · {value}")
        return str(project_path(root, value.removeprefix(PROJECT_REFERENCE)))
    return value


def copy_path(source, target, *, snapshot_sqlite=True):
    if source.is_symlink() or source.is_junction():
        raise ValueError(f"Символическая ссылка в данных проекта · {source}")
    if source.is_dir():
        target.mkdir(exist_ok=True, parents=True)
        for child in source.iterdir():
            copy_path(child, target / child.name, snapshot_sqlite=snapshot_sqlite)
    elif snapshot_sqlite and source.suffix == ".sqlite3":
        with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
              closing(sqlite3.connect(target)) as copy):
            original.backup(copy)
    elif source.suffix not in {".lock"} and not source.name.endswith(("-wal", "-shm", "-journal")):
        shutil.copy2(source, target)


@dataclass(frozen=True)
class CopySelection:
    plans: bool = True
    resources: bool = True
    revisions: bool = True
    runs: tuple[str, ...] = ()


ELECTRICAL_ROLES = (Role("Источник", "owon", ""), Role("Импеданс", "gw", ""),
                    Role("Осциллограф", "rigol", ""))


def template_issues(kind, source, devices):
    roles = ELECTRICAL_ROLES if kind == "electrical" else ()
    missing = []
    if kind == "bench" and source:
        stands, active = StandStore(source.state / "stands.json").load(Stand("default", "Основной стенд"))
        roles = next(stand.roles for stand in stands if stand.id == active)
        if source.plan:
            from .experiment import Recipe
            recipe = Recipe.load(source.plan)
            for kind in sorted({step.kind for step in recipe.steps if step.enabled and step.kind != "wait"}):
                if not any(role.kind == kind for role in roles):
                    roles += (Role(kind, kind, ""),)
    for role in roles:
        try:
            role.resolve(devices)
        except ValueError as error:
            missing.append(str(error))
    return missing


def rewrite_plan_files(folder, source_root, revisions=False):
    for path in folder.rglob("*.json"):
        try:
            original = json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, UnicodeError):
            continue
        data = original.get("recipe") if revisions and isinstance(original, dict) else original
        if isinstance(data, dict) and isinstance(data.get("steps"), list):
            before = json.dumps(data)
            map_plan_paths(data, lambda value: portable_reference(source_root, value))
            if json.dumps(data) != before:
                atomic_json(path, original)


def prepare_project(root, title, source=None, archive=False, template=False, *, kind=None, selection=None):
    root = Path(root).resolve()
    mode = kind or ("bench" if source and template else "copy" if source else "empty")
    if mode not in {*TEMPLATES, "copy"} or (mode in {"bench", "copy"} and source is None):
        raise ValueError("Укажите источник для выбранного шаблона или копии")
    source = source if mode in {"bench", "copy"} else None
    if source and (root.is_relative_to(source.root.resolve()) or source.root.resolve().is_relative_to(root)):
        raise ValueError("Копия должна находиться вне дерева исходного проекта")
    if root.exists():
        raise ValueError("Выберите новую папку проекта")
    selection = selection or CopySelection()
    if source:
        manifest = source.root / MANIFEST
        origin = ProjectOrigin(source.title, sha256(manifest.read_bytes()).hexdigest() if manifest.is_file() else "")
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".rfe-project-", dir=root.parent) as temp:
        staged = Path(temp) / "project"
        if source:
            target = replace(source, root=staged, title=title, template=mode, origin=origin,
                             default_plan=source.default_plan if selection.plans else "")
        else:
            target = Project(staged, title, template=mode,
                             default_plan="electrical.json" if mode == "electrical" else "")
        target.validate()
        target.state.mkdir(parents=True)
        target.archive.mkdir(parents=True)
        target.plans.mkdir(parents=True)
        target.resources.mkdir(parents=True)
        if source:
            selected = ("stands.json", "blocks.json") if mode == "bench" else SETTINGS
            for name in selected:
                if (source.state / name).exists():
                    copy_path(source.state / name, target.state / name)
            if selection.plans and source.plans.exists():
                copy_path(source.plans, target.plans)
                rewrite_plan_files(target.plans, source.root.resolve())
            if selection.resources and source.resources.exists():
                copy_path(source.resources, target.resources)
            revisions = source.state / "revisions"
            if mode == "copy" and selection.revisions and revisions.exists():
                copy_path(revisions, target.state / "revisions")
                rewrite_plan_files(target.state / "revisions", source.root.resolve(), revisions=True)
            if mode == "copy" and archive and source.archive.exists():
                copy_path(source.archive, target.archive, snapshot_sqlite=False)
            elif mode == "copy":
                for name in sorted(set(selection.runs)):
                    original = project_path(source.archive, name)
                    if not (original / "results.csv").is_file() and not (original / "recording.json").is_file():
                        raise ValueError(f"Архивная запись отсутствует · {name}")
                    copied = project_path(target.archive, name)
                    copy_path(source.archive / name, copied, snapshot_sqlite=False)
                    verify_archive_copy(original, copied)
        if mode == "electrical":
            from .experiment import Recipe, Step
            stand = Stand("electrical", TEMPLATES[mode], roles=ELECTRICAL_ROLES)
            StandStore(target.state / "stands.json").save((stand,), stand.id)
            steps = tuple(Step(role.kind, "measure", {"channel": 1} if role.kind in {"rigol", "owon"} else {},
                               role.key) for role in stand.roles)
            Recipe("Электрические измерения", 1, steps).save(target.plan)
        if not (target.state / "stands.json").exists():
            StandStore(target.state / "stands.json").save((Stand("default", "Основной стенд"),), "default")
        target.save()
        staged.rename(root)
    return load_project(root)
