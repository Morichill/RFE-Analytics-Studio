from dataclasses import asdict, dataclass
import json
from pathlib import Path
from uuid import uuid4

from .experiment import Step, timestamp


@dataclass(frozen=True)
class Block:
    name: str
    revision: int
    created: str
    steps: tuple[Step, ...]
    group: str = ""

    @property
    def caption(self):
        return " · ".join(filter(None, (self.group, self.name, f"v{self.revision}", f"{len(self.steps)} шаг.")))

    @property
    def origin(self):
        return " · ".join(filter(None, (self.group, self.name, f"v{self.revision}")))

    def normalized(self):
        if not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 80:
            raise ValueError("Укажите имя блока до 80 символов")
        if not isinstance(self.group, str) or len(self.group.strip()) > 60:
            raise ValueError("Имя группы должно содержать до 60 символов")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("Некорректная версия блока")
        if not self.steps or len(self.steps) > 1000:
            raise ValueError("Блок должен содержать от 1 до 1000 шагов")
        return Block(self.name.strip(), self.revision, self.created,
                     tuple(step.normalized() for step in self.steps), self.group.strip())


class BlockLibrary:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.is_file():
            return ()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if data["version"] != 1:
                raise ValueError("Неизвестная версия библиотеки блоков")
            return tuple(Block(row["name"], row["revision"], row["created"],
                               tuple(Step(**step) for step in row["steps"]), row.get("group", "")).normalized()
                         for row in data["blocks"])
        except (KeyError, TypeError) as error:
            raise ValueError("Некорректный файл библиотеки блоков") from error

    def append(self, name, steps, group=""):
        existing = self.load()
        draft = Block(name, 1, timestamp(), tuple(steps), group).normalized()
        key = draft.group.casefold(), draft.name.casefold()
        revision = 1 + max((row.revision for row in existing
                            if (row.group.casefold(), row.name.casefold()) == key), default=0)
        block = Block(draft.name, revision, draft.created, draft.steps, draft.group)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f".{self.path.name}.{uuid4().hex}")
        try:
            data = {"version": 1, "blocks": [asdict(item) for item in (*existing, block)]}
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp.replace(self.path)
        finally:
            temp.unlink(missing_ok=True)
        return block
