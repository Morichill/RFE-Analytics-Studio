from dataclasses import asdict, dataclass
from datetime import date
import json

from .archive_catalog import searchable
from .file_io import atomic_json
from .resource_lock import resource_lease


@dataclass(frozen=True)
class SeriesQuery:
    text: str = ""
    sample: str = ""
    operator: str = ""
    template: str = ""
    status: str = ""
    since: str = ""
    until: str = ""

    def __post_init__(self):
        if any(not isinstance(value, str) for value in asdict(self).values()):
            raise ValueError("Неверный формат сохранённого запроса")
        for value in (self.since, self.until):
            if value:
                date.fromisoformat(value)

    def matches(self, report, entries):
        if self.status and report.status != self.status:
            return False
        day = report.generated.date().isoformat()
        if (self.since and day < self.since) or (self.until and day > self.until):
            return False
        if any((self.sample, self.operator, self.template)) and not any(
            (not self.sample or searchable(self.sample) in searchable(sample))
            and (not self.operator or searchable(self.operator) in searchable(operator))
            and (not self.template or searchable(self.template) in searchable(f"{template} {digest}"))
            for sample, operator, template, digest, _, _ in entries
        ):
            return False
        corpus = searchable(" ".join((report.series, report.revision, *(value for entry in entries for value in entry))))
        return all(token in corpus for token in searchable(self.text).split())


def read_queries(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("queries"), dict):
        raise ValueError("Неверный формат сохранённого запроса")
    try:
        return {name: SeriesQuery(**query) for name, query in data["queries"].items()}
    except TypeError as error:
        raise ValueError("Неверный формат сохранённого запроса") from error


def save_query(path, name, query):
    with resource_lease(str(path.resolve()), "Сохранённые запросы серий", path.parent / ".locks"):
        queries = read_queries(path)
        queries[name] = query
        atomic_json(path, {"schema": 1, "queries": {name: asdict(value) for name, value in queries.items()}})
