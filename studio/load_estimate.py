from dataclasses import dataclass

from .flow import compile_flow
from .planning import parse_column
from .e7_status import segment_frequencies


@dataclass(frozen=True)
class Estimate:
    actions_max: int
    records_max: int
    plotted_points_max: int
    programmed_seconds: float
    estimated_bytes: int
    unknown_wait: tuple[str, ...]

    def summary(self):
        unknown = "\n".join(f"• {item}" for item in self.unknown_wait)
        facts = (f"До {self.actions_max:,} действий и {self.records_max:,} записей результатов\n"
                 f"До {self.plotted_points_max:,} точек графиков по принятой оценке\n"
                 f"Заданные задержки и экспозиции — до {self.programmed_seconds:g} с\n"
                 f"Ориентировочный объём — {self.estimated_bytes / (1024 * 1024):.2f} МиБ\n\n"
                 "Объём оценён по 250 байт на строку CSV и 600 байт на событие журнала. "
                 "Принято до 1200 точек на осциллограмму и 4096 точек на спектр. "
                 "Загрузка приборов и ожидания вне таймеров сценария могут увеличить длительность.")
        return f"{facts}\n\n{unknown}" if unknown else facts


def estimate_load(recipe):
    recipe = recipe.normalized()
    _, blocks, actions = compile_flow(recipe.flow, recipe.steps, recipe.repeats)
    maxima = {}
    if recipe.sweep_plan:
        compiled = recipe.sweep_plan.compile(recipe.steps)
        columns = ((key, max(values)) for group in compiled.columns for key, values in group)
    else:
        columns = (item for row in recipe.cycle_table for item in row.items())
    for column, value in columns:
        row, key = parse_column(column)
        overrides = maxima.setdefault(row, {})
        overrides[key] = max(overrides.get(key, value), value)
    multiplicities = [1] * len(recipe.steps)

    def accumulate(spans):
        for span in spans:
            for index in range(span.first - 1, span.last):
                multiplicities[index] *= span.spec.count
            accumulate(span.children)

    accumulate(blocks)
    records = points = scalar_rows = 0
    programmed_seconds = 0.0
    unknown = set()
    for index, step in enumerate(recipe.steps, 1):
        if not step.enabled:
            continue
        args = step.resolve(recipe.variables).args.copy()
        for key in maxima.get(index, {}):
            args[key] = max(args[key], maxima[index][key])
        for key in step.formulas.keys() - step.sources.keys():
            args[key] = max(args[key], step.formula_value(key, recipe.variables))
        if step.sources:
            unknown.add("Длительность шага с аргументом из предыдущего показания зависит от измерения.")
        multiplier = multiplicities[index - 1] * recipe.repeats
        if step.kind == "wait":
            if step.action == "operator":
                unknown.add("Ручная контрольная точка ждёт решения оператора.")
            else:
                programmed_seconds += args["seconds"] * multiplier
            continue
        results = args["points"] if step.kind == "e7" and step.action == "sweep" else 1
        if step.kind == "e7" and step.action == "segments":
            results = len(segment_frequencies(args["segments"]))
        if step.kind == "rigol" and step.action == "memory":
            results = (args["point_count"] + args["block_points"] - 1) // args["block_points"]
            points += args["point_count"] * multiplier
        records += results * multiplier
        scalar_rows += results * (12 + len(step.calculations)) * multiplier
        programmed_seconds += args.get("settle", 0) * args.get("averages", 1) * results * multiplier
        if step.monitor:
            programmed_seconds += step.monitor.timeout * multiplier
        if step.retry:
            programmed_seconds += step.retry.delay * (step.retry.attempts - 1) * multiplier
        if step.kind == "s100":
            programmed_seconds += args["exposure_ms"] * args["averages"] * multiplier / 1000
            points += 4096 * multiplier
            if args["sync"] == "Внешний фронт":
                unknown.add("При внешнем триггере S-100 время прихода импульса неизвестно.")
        if step.kind == "rigol" and step.action == "capture":
            points += 1200 * multiplier
        if step.kind == "rigol" and step.action == "dual":
            points += 2400 * multiplier
    actions *= recipe.repeats
    return Estimate(actions, records, points, programmed_seconds,
                    (points + scalar_rows) * 250 + (actions * 2 + records) * 600, tuple(sorted(unknown)))
