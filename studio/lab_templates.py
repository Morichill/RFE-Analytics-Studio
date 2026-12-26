from dataclasses import asdict, dataclass, replace
import json
from math import isfinite
from pathlib import Path

from .analysis_tools import samples
from .file_io import atomic_json
from .lab_analysis import Analysis, BatchRow, ComparisonLimits, SavedFunction
from .lab_math import MAX_POINTS, FunctionSnapshot, LabFunction
from .results import Run, Series


TEMPLATE_FILTER = "JSON (*.json)"
TEMPLATE_KIND = "lab_batch_template"
MAX_TEMPLATE_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True)
class BatchTemplate:
    name: str
    analysis: Analysis
    series: Series
    cycle: int | None
    region: tuple[float, float] | None
    restore_order: bool
    reference: BatchRow
    limits: ComparisonLimits

    @classmethod
    def load(cls, path):
        return cls.load_snapshot(path)[0]

    @classmethod
    def load_snapshot(cls, path):
        if not path.is_file():
            raise ValueError(f"Файл шаблона анализа недоступен · {path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_TEMPLATE_BYTES + 1)
        if len(raw) > MAX_TEMPLATE_BYTES:
            raise ValueError("Файл шаблона пакетного анализа слишком велик")
        data = json.loads(raw.decode("utf-8-sig"))
        try:
            if type(data["schema"]) is not int or data["schema"] not in (1, 2) or data["kind"] != TEMPLATE_KIND:
                raise ValueError
            preset = SavedFunction.from_record(**data["preset"])
            if data["schema"] == 2:
                preset = replace(preset, snapshot=FunctionSnapshot.from_record(data["function_graph"], preset.function))
                analysis = Analysis.prepare(preset, ())
            else:
                functions = tuple(LabFunction(**record).normalized() for record in data["functions"])
                if (len(functions) > 64 or len({fn.name for fn in functions}) != len(functions)
                        or any(fn.name == preset.function.name for fn in functions)):
                    raise ValueError
                analysis = replace(Analysis.prepare(preset, ()), functions=functions)
            defaults = tuple(data["default_labels"])
            reference = data["reference"]
            run = reference["run"]
            labels = reference["axes"]
            if (not isinstance(data["default_labels"], list) or not isinstance(labels, list)
                    or len(defaults) != 2 or len(labels) != 2
                    or not all(isinstance(value, str) for value in (*defaults, *labels))
                    or not isinstance(run["name"], str) or not run["name"]
                    or run["name"] in {".", ".."} or any(char in run["name"] for char in "/\\:")
                    or not isinstance(run["title"], str) or type(run["demo"]) is not bool
                    or len(reference["x"]) > MAX_POINTS or len(reference["y"]) > MAX_POINTS
                    or not isinstance(reference["input"], dict)):
                raise ValueError
            x, y = samples(reference["x"], reference["y"])
            base = BatchRow(Run(Path(run["name"]), run["title"], "completed", run["demo"]),
                            {**reference["input"], "reference_snapshot": True}, (x, y, *labels),
                            metrics=reference.get("metrics"), reference_snapshot=True)
            series = Series(**data["series"])
            cycle, region, restore_order = data["cycle"], data["region"], data["restore_order"]
            if (not all(isinstance(value, str) for key, value in data["series"].items() if key != "trace")
                    or type(series.trace) is not bool or type(restore_order) is not bool
                    or (series.trace and (type(cycle) is not int or cycle < 1))
                    or (not series.trace and (cycle is not None or region is not None))
                    or (region is not None and (len(region) != 2 or not all(map(isfinite, region)) or region[0] >= region[1]))):
                raise ValueError
            if base.metrics is not None and (not isinstance(base.metrics, dict)
                                             or not all(map(isfinite, base.metrics.values()))):
                raise ValueError
            analysis = replace(analysis, default_labels=defaults)
            template = cls(path.stem.removesuffix(".lab-template"), analysis, series, cycle,
                           tuple(region) if region is not None else None, restore_order, base,
                           ComparisonLimits(**data["limits"]))
            return template, raw
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ValueError("Неверный формат шаблона пакетного анализа") from error


def save_batch_template(path, result, comparison, limits):
    if path.suffix.casefold() != ".json":
        raise ValueError("Для шаблона укажите файл JSON")
    if any(path.resolve().is_relative_to(row.run.directory.resolve()) for row in result.rows if not row.reference_snapshot):
        raise ValueError("Выберите папку вне исходного прогона")
    reference = result.rows[comparison.reference_index]
    x, y, xlabel, ylabel = reference.curve
    snapshot = result.analysis.preset.snapshot
    atomic_json(path, {
        "schema": 2 if snapshot is not None else 1, "kind": TEMPLATE_KIND, "preset": result.analysis.preset.record(),
        **({"function_graph": snapshot.record()} if snapshot is not None else
           {"functions": [asdict(fn) for fn in result.analysis.functions]}),
        "default_labels": result.analysis.default_labels,
        "series": asdict(result.series), "cycle": result.cycle, "region": result.region,
        "restore_order": result.restore_order, "limits": asdict(limits),
        "reference": {"run": {"name": reference.run.directory.name, "title": reference.run.title,
                             "demo": reference.run.demo},
                      "input": reference.provenance, "axes": [xlabel, ylabel],
                      "x": x.tolist(), "y": y.tolist(), "metrics": reference.metrics},
    })
