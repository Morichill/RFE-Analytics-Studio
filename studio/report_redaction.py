from dataclasses import asdict, dataclass
from datetime import datetime
import math

from .reports import LEVELS, REASONS, ReportOptions


PUBLIC_UNITS = frozenset({"", "В", "А", "Вт", "Ом", "кОм", "Гц", "кГц", "МГц", "с", "мс", "нм",
                          "град", "рад", "К", "°C", "Ф", "мкФ", "нФ", "пФ", "Гн", "%", "отсч."})
PUBLIC_STATUS = frozenset({"Завершён", "Остановлен", "Вне допуска", "Ошибка"})
CATEGORIES = ("автор", "заметки и свободный текст", "идентификаторы прогона и образца",
              "идентификаторы приборов и калибровок", "ссылки и контрольные суммы", "рисунок",
              "пользовательские имена метрик", "исходные даты")


@dataclass(frozen=True)
class RedactionPlan:
    replacement: str = "[скрыто]"
    retain_metrics: bool = True
    private_codes: tuple[str, ...] = ()

    def validate(self):
        if (not self.replacement.strip() or len(self.replacement) > 60 or len(self.private_codes) > 100
                or any(not code.strip() or len(code) > 200 for code in self.private_codes)
                or any(code.casefold() in self.replacement.casefold() for code in self.private_codes)):
            raise ValueError("Проверьте текст замены и список личных кодов")


def number(value):
    return value if type(value) is int or (type(value) is float and math.isfinite(value)) else None


def anonymize_report(report, plan=RedactionPlan()):
    plan.validate()
    source = report["machine"]
    label = plan.replacement
    codes = {code.casefold() for code in plan.private_codes}

    def public_number(value):
        return number(value) if str(value).casefold() not in codes else None

    metrics = []
    for index, row in enumerate(source.get("metrics", ()), 1):
        if not plan.retain_metrics:
            break
        unit = row.get("unit")
        values = {key: public_number(row.get(key)) for key in ("n", "mean", "min", "max")}
        if values["mean"] is not None:
            metrics.append({"name": f"{label} {index}", "unit": unit if unit in PUBLIC_UNITS else "", **values})
    reasons = [{"kind": item["kind"], "severity": item.get("severity") if item.get("severity") in LEVELS else "info",
                "detail": "", "line": "", **{key: public_number(item.get(key)) for key in ("cycle", "step", "measurement")}}
               for item in source.get("reasons", ()) if item.get("kind") in REASONS]
    categories = list(CATEGORIES)
    status = source.get("status")
    if status not in PUBLIC_STATUS:
        status = label
    return {"schema": 2, "author": label, "manual_notes": "", "created": datetime.now().date().isoformat(),
            "options": asdict(ReportOptions(sections=("status", "metrics") if plan.retain_metrics else ("status",),
                                            sources=(), include_figure=False)),
            "figure_png": "", "machine": {"recipe": label, "revision": "", "sample": label, "run_id": "",
                                          "status": status, "details": "", "demo": source.get("demo") is True,
                                          "devices": [], "device_rows": [], "calibrations": [],
                                          "sources": {}, "missing_sources": [], "metrics": metrics,
                                          "reasons": reasons, "checked_at": "", "finished_at": ""},
            "redactions": categories}
