from dataclasses import asdict, dataclass
from datetime import datetime
from html import escape
import json
from math import isfinite
from pathlib import Path
import re

from .datasets import atomic_json, file_digest
from .localization import tr
from .model import NAMES
from .resource_lock import resource_lease
from .results import PARAMETER, UNIT, VALUE, describe_run, result_rows


SECTIONS = {"stand": "Состав стенда", "status": "Статус и причины", "metrics": "Метрики"}
REQUIRED = {"status"}
SOURCE_FILES = ("recipe.json", "results.csv", "journal.jsonl", "import.json")
TEMPLATES = {"standard": "Полный протокол", "summary": "Краткий итог", "measurement": "Измерения и допуски"}
REVISION_NAME = re.compile(r"report-(\d{6})\.json")
LEVELS = {"error": "Ошибка", "limit": "Вне допуска", "warning": "Предупреждение", "info": "Сведения"}
REASONS = {"limit": "Нарушение допуска", "calibration_drift": "Контроль дрейфа", "skipped": "Шаг пропущен",
           "power_start_error": "Ошибка включения", "step_interval": "Состояние шага",
           "step": "Состояние шага", "finish": "Завершение прогона", "journal": "Состояние журнала",
           "service": "Диагностика обмена", "retry": "Повтор чтения"}


@dataclass(frozen=True)
class ReportOptions:
    sections: tuple = tuple(SECTIONS)
    metrics: tuple = ()
    landscape: bool = False
    margin_mm: int = 12
    sources: tuple = SOURCE_FILES[:3]
    template: str = "standard"
    paper: str = "A4"
    header: bool = True
    footer: bool = True
    include_figure: bool = True

    def normalized(self):
        sections = tuple(self.sections)
        if not REQUIRED.issubset(sections) or not set(sections) <= SECTIONS.keys() or len(set(sections)) != len(sections):
            raise ValueError("Раздел «Статус и причины» обязателен")
        if type(self.margin_mm) is not int or not 5 <= self.margin_mm <= 30:
            raise ValueError("Поля страницы должны быть в пределах 5–30 мм")
        if self.paper not in {"A4", "Letter"} or any(type(value) is not bool for value in
                (self.landscape, self.header, self.footer, self.include_figure)):
            raise ValueError("Неизвестные параметры печати")
        if not isinstance(self.template, str) or not self.template.strip():
            raise ValueError("Укажите название шаблона")
        if not all(name in SOURCE_FILES for name in self.sources):
            raise ValueError("Неизвестный источник протокола")
        if not all(isinstance(item, str) for item in self.metrics):
            raise ValueError("Укажите текстовые названия метрик")
        return ReportOptions(sections, tuple(self.metrics), self.landscape, self.margin_mm,
                             tuple(dict.fromkeys(self.sources)), self.template.strip(), self.paper,
                             self.header, self.footer, self.include_figure)


def report_presets():
    return {"standard": ReportOptions(),
            "summary": ReportOptions(("status",), sources=("recipe.json", "journal.jsonl"),
                                     template="summary", include_figure=False),
            "measurement": ReportOptions(("status", "metrics"), sources=("results.csv", "journal.jsonl"),
                                         template="measurement")}


def load_templates(path):
    if path is None or not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("templates"), list):
        raise ValueError("Неподдерживаемый формат шаблонов отчёта")
    templates = {}
    try:
        for record in raw["templates"]:
            options = ReportOptions(**record).normalized()
            if options.template in TEMPLATES or options.template in templates:
                raise ValueError("Повторяющееся имя шаблона отчёта")
            templates[options.template] = options
    except TypeError as error:
        raise ValueError("Неподдерживаемые параметры шаблона отчёта") from error
    return templates


def save_template(path, options):
    options = options.normalized()
    if options.template in TEMPLATES:
        raise ValueError("Имя встроенного шаблона зарезервировано")
    path.parent.mkdir(parents=True, exist_ok=True)
    with resource_lease(f"report-template:{path.resolve()}", "Сохранение шаблона"):
        stored = load_templates(path)
        if options.template in stored:
            raise ValueError("Шаблон с этим именем уже существует")
        stored[options.template] = options
        atomic_json(path, {"schema": 1, "templates": [asdict(item) for item in stored.values()]})


def reason_kind(event, row):
    status = row.get("status")
    if event == "limit" and row.get("pass") is False:
        return "limit"
    if event == "power_start_error" or event in {"step", "step_interval", "finish"} and (
            row.get("error") or status == "failed"):
        return "error"
    if event == "calibration_drift" and status != "accepted":
        return "limit" if status == "out_of_limit" else "warning"
    if (event in {"step", "step_interval", "finish"} and status == "cancelled") or event in {"service", "retry"}:
        return "warning"
    if event == "skipped":
        return "info"
    if event == "step" and status == "out_of_limit":
        return "limit"
    return None


def journal_snapshot(journal):
    start, finish, reasons = {}, {}, []
    if not journal.is_file():
        return start, finish, reasons
    latest = None
    with journal.open(encoding="utf-8-sig") as file:
        for line, text in enumerate(file, 1):
            try:
                row = json.loads(text)
                if not isinstance(row, dict):
                    raise ValueError
            except ValueError:
                reasons.append({"kind": "journal", "severity": "warning", "line": line,
                                "detail": "Повреждённая строка журнала"})
                continue
            event = row.get("event")
            if event == "start" and not start:
                start = row
            elif event == "finish":
                finish = row
            context = {key: row.get(key) for key in ("cycle", "step", "measurement")}
            if event == "result":
                latest = (context, line)
            level = reason_kind(event, row)
            if not level:
                continue
            detail = row.get("error") or row.get("detail")
            if event == "limit":
                value = row.get("value")
                low, high = row.get("min"), row.get("max")
                detail = f"{row.get('parameter', '')} = {value}   [{low if low is not None else '−∞'}, {high if high is not None else '+∞'}]"
            reason = {"kind": event, "severity": level, "line": line,
                      "detail": detail or row.get("status") or "", **context}
            if latest and context["measurement"] is not None and context == latest[0]:
                reason["point_line"] = latest[1]
            reasons.append(reason)
    order = tuple(LEVELS)
    return start, finish, sorted(reasons, key=lambda row: (order.index(row["severity"]), row["line"]))


def device_rows(devices, calibrations):
    rows = []
    for device in devices:
        identity = device.get("identity") or ""
        parts = [part.strip() for part in identity.split(",")]
        kind = device.get("kind")
        demo = device.get("transport") == "demo"
        standard = len(parts) >= 3 and not demo
        if standard and kind == "gw" and parts[0].upper().startswith("LCR-"):
            model, serial = parts[0], parts[2] if parts[1].upper().startswith("REV") else ""
        elif standard and kind in {"owon", "rigol", "gw"}:
            model, serial = parts[1], parts[2]
        else:
            model, serial = identity or "", ""
        keys = {device.get(key) for key in ("identity", "address", "stable_id")} - {None, ""}
        rows.append({"model": device.get("operator_model") or device.get("model") or model or NAMES.get(kind, "—"),
                     "serial": device.get("serial_number") or device.get("serial") or serial,
                     "address": device.get("address") or "",
                     "identification": "Симуляция" if demo else "Ручная идентификация" if device.get("operator_model")
                     or not identity else "Ответ прибора",
                     "calibrations": [item.copy() for item in calibrations if item.get("device") in keys]})
    return rows


def build_report(directory, options, author, notes="", figure=""):
    directory = Path(directory)
    options = options.normalized()
    if not author.strip():
        raise ValueError("Укажите автора редакции")
    present = {name: directory / name for name in SOURCE_FILES if (directory / name).is_file()}
    before = {name: path.stat() for name, path in present.items()}
    run = describe_run(directory)
    start, finish, reasons = journal_snapshot(directory / "journal.jsonl")
    metrics = {}
    if "metrics" in options.sections:
        for row in result_rows(directory, strict=True):
            name, unit = row[PARAMETER], row[UNIT]
            if not name or (options.metrics and name not in options.metrics):
                continue
            try:
                value = float(row[VALUE])
            except ValueError:
                continue
            if not isfinite(value):
                continue
            item = metrics.setdefault((name, unit), {"name": name, "unit": unit, "n": 0, "mean": 0.0,
                                                     "min": value, "max": value})
            item["n"] += 1
            weight = 1 / item["n"]
            item["mean"] = item["mean"] * (1 - weight) + value * weight
            item["min"], item["max"] = min(item["min"], value), max(item["max"], value)
    sources = {name: file_digest(present[name]) for name in options.sources if name in present}
    for name, path in present.items():
        first, last = before[name], path.stat()
        if (first.st_size, first.st_mtime_ns, first.st_ino) != (last.st_size, last.st_mtime_ns, last.st_ino):
            raise ValueError("Архив изменился во время сборки протокола")
    devices = start.get("devices") or []
    calibrations = start.get("calibrations") or []
    return {"schema": 2, "author": author.strip(), "manual_notes": notes, "created": datetime.now().isoformat(),
            "options": asdict(options), "figure_png": figure if options.include_figure else "", "machine": {
                "recipe": run.title, "revision": start.get("revision") or "", "sample": run.sample,
                "run_id": directory.name, "demo": run.demo, "status": run.status, "details": finish.get("detail") or "",
                "devices": devices, "calibrations": calibrations, "device_rows": device_rows(devices, calibrations),
                "checked_at": start.get("time") or "", "finished_at": finish.get("time") or "",
                "reasons": reasons, "metrics": list(metrics.values()), "sources": sources,
                "missing_sources": [name for name in options.sources if name not in sources]}}


def revisions(directory):
    return sorted(path for path in (Path(directory) / "reports").glob("report-*.json")
                  if REVISION_NAME.fullmatch(path.name))


def history_signature(directory):
    return tuple((path.name, file_digest(path)) for path in revisions(directory))


def load_revision(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    fields = {"machine", "options", "author", "created", "manual_notes"}
    if not isinstance(data, dict) or data.get("schema") not in {1, 2} or not fields <= data.keys():
        raise ValueError("Неподдерживаемый файл редакции протокола")
    return data


def save_revision(directory, report, expected, parent=None):
    target = Path(directory) / "reports"
    target.mkdir(exist_ok=True)
    with resource_lease(f"report:{target.resolve()}", "Сохранение редакции протокола"):
        current = history_signature(directory)
        if tuple(expected) != current and tuple(expected) != tuple(name for name, _ in current):
            raise ValueError("Появилась новая редакция или изменился сохранённый файл. Обновите список перед сохранением")
        parent = parent or (current[-1][0] if current else None)
        if parent and parent not in dict(current):
            raise ValueError("Исходная редакция больше недоступна")
        version = int(REVISION_NAME.fullmatch(current[-1][0])[1]) + 1 if current else 1
        if version > 999999:
            raise ValueError("Достигнут предел числа редакций протокола")
        path = target / f"report-{version:06d}.json"
        atomic_json(path, {**report, "version": version, "parent": parent,
                           "parent_sha256": dict(current).get(parent)})
    return path


def html_text(value):
    return escape(str(value if value is not None else ""))


def report_html(report, figure_size=None):
    machine, options = report["machine"], report["options"]
    sections = options["sections"]
    sources = machine.get("sources", {})

    def title(value):
        return html_text(tr(value))

    def wrap(value):
        chunks = re.split(r"(\s+)", str(value or "—"))
        return html_text("".join("\u200b".join(chunk[i:i + 20] for i in range(0, len(chunk), 20)) for chunk in chunks))

    def source_link(name, line=None):
        caption = html_text(name) if line is None else f'{html_text(name)}, {title("строка")} {line}'
        if name not in sources:
            return caption
        address = f"source/{name}" if line is None else f"journal/{line}"
        return f'<a href="report:{address}">{caption}</a>'

    def table(headers, rows, widths):
        header = "".join(f'<th width="{width}%" bgcolor="#e6edf2">{title(name)}</th>'
                         for name, width in zip(headers, widths, strict=True))
        cells = "".join("<tr>" + "".join(f'<td valign="top">{cell}</td>' for cell in row) + "</tr>" for row in rows)
        return f'<table width="100%" border="1" bordercolor="#bac9d3" cellspacing="0" cellpadding="4"><thead><tr>{header}</tr></thead>{cells}</table>'

    lines = [f'<h1>{title("Протокол измерений")}</h1><h2>{html_text(machine["recipe"])}</h2>']
    if report.get("version"):
        lines.append(f'<p>{title("Редакция")} {report["version"]}</p>')
    preset = options.get("template") or "standard"
    lines.append(f'<p>{title("Шаблон")} · {title(TEMPLATES.get(preset, preset))}<br>'
                 f'{title("Версия сценария")} {html_text(machine["revision"] or "—")} · '
                 f'{title("Образец")} {html_text(machine["sample"] or "—")}'
                 + (f' · {title("Симуляция")}' if machine["demo"] else '') + '</p>')
    if "stand" in sections:
        lines += [f'<h2>{title("Состав стенда")}</h2>',
                  f'<p>{title("Снимок прогона")} {html_text(machine["checked_at"]) or title("недоступен")}</p>']
        devices = machine.get("device_rows")
        if devices is None:
            devices = device_rows(machine.get("devices", []), machine.get("calibrations", []))
        rows = []
        for device in devices:
            calibration = "<br>".join(f'{wrap(row.get("reference"))}<br>{html_text(row.get("date"))} · '
                                      f'{title("до")} {html_text(row.get("expires"))}' for row in device["calibrations"])
            rows.append((wrap(device["model"]), wrap(device["serial"]),
                         f'{wrap(device["address"])}<br>{title(device["identification"])}', calibration or "—"))
        if rows:
            lines.append(table(("Модель", "Серийный номер", "Подключение", "Калибровка"), rows, (23, 18, 30, 29)))
        else:
            lines.append(f'<p>{title("В архиве отсутствует снимок приборов")}</p>')
    detail = f' · {title(machine["details"])}' if machine["details"] else ""
    lines += [f'<h2>{title("Статус и причины")}</h2><p><b>{title(machine["status"])}</b>{detail}</p>']
    for reason in machine["reasons"]:
        severity = LEVELS.get(reason.get("severity"), "")
        text = f'{title(severity)} · ' if severity else ''
        text += title(REASONS.get(reason["kind"], reason["kind"]))
        if reason.get("cycle") is not None:
            text += f' · {title("Цикл")} {html_text(reason["cycle"])}'
        if reason.get("step") is not None:
            text += f' · {title("Шаг")} {html_text(reason["step"])}'
        if reason.get("measurement") is not None:
            text += f' · {title("Измерение")} {html_text(reason["measurement"])}'
        text += f' · {title(reason["detail"])} · {source_link("journal.jsonl", reason["line"])}'
        if reason.get("point_line"):
            text += f' · {title("Исходная точка")} {source_link("journal.jsonl", reason["point_line"])}'
        lines.append(f'<p>{text}</p>')
    if "metrics" in sections:
        rows = [(wrap(tr(item["name"])), html_text(item["n"]), f'{item["mean"]:.7g}', title(item["unit"]))
                for item in machine["metrics"]]
        lines.append(f'<h2>{title("Метрики")}</h2>')
        if rows:
            lines.append(table(("Название", "N", "Среднее", "Ед."), rows, (47, 13, 23, 17)))
        else:
            lines.append(f'<p>{title("В выбранных метриках нет числовых значений")}</p>')
    if report.get("figure_png") and figure_size:
        width, height = figure_size
        lines.append(f'<p style="page-break-before:always"><b>{title("График прогона")}</b><br>'
                     f'<img src="report:figure" width="{width}" height="{height}"></p>')
    if sources or machine.get("missing_sources"):
        lines.append(f'<h2>{title("Источники")}</h2><ul>')
        lines.extend(f'<li>{source_link(name)} · SHA-256 {wrap(digest)}</li>' for name, digest in sources.items())
        lines.extend(f'<li>{html_text(name)} · {title("недоступен")}</li>' for name in machine.get("missing_sources", ()))
        lines.append("</ul>")
    lines.append(f'<h2>{title("Запись оператора")}</h2><p>{html_text(report["author"])} · {html_text(report["created"])}</p>'
                 f'<p>{html_text(report["manual_notes"]).replace(chr(10), "<br>")}</p>')
    return "".join(lines)
