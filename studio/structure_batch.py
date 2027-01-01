"""Run independent .rfefit inputs and retain only their scalar summaries."""
from dataclasses import dataclass
from pathlib import Path
import re
from uuid import uuid4

from .localization import tr
from .structure_compare import CHECK_HEAD, CHECK_STATUS
from .structure_series import load_series


UNITS = {"thickness_nm": "nm", "roughness_nm": "nm", "strain_pct": "%",
         "density_e_a3": "e/Å³", "mu_cm": "cm⁻¹", "edge_shift_ev": "eV", "clock_offset_s": "s"}

STATUS = {"completed": "Уточнено", "fixed": "Параметры фиксированы", "invalid": "Ошибка файла",
          "failed": "Ошибка уточнения", "cancelled": "Прервано", "not_run": "Не запущено"}
START = {"original": "Исходные значения", "saved": "Сохранённые оценки"}
ESTIMATE_STATUS = {"ok": "Уточнено", "weak": "Слабая чувствительность",
                   "lower_bound": "Нижняя граница", "upper_bound": "Верхняя граница",
                   "singular": "Не разделяются", "constrained": "1σ недоступна", "correlated": "Сильная связь"}

SERIES_HEAD = ("№", "Файл серии", "Измерение", "GIXRD", "XRR", "Старт", "Состояние", "Rwp до", "Rwp после",
               "Rwp основного скана", "Rwp в файле", "Расчётов профиля", "Подробности")
PARAMETER_HEAD = ("№ серии", "Файл серии", "Область", "Фаза", "Элемент", "Параметр", "Единица", "Старт",
                  "Мин.", "Макс.", "Оценка", "1σ общая", "1σ подгонки", "1σ эталона", "1σ времени", "Состояние", "Rwp после")


@dataclass(frozen=True)
class BatchEstimate:
    target: int | str
    phase: str
    element: str
    parameter: str
    unit: str
    initial: float
    lower: float
    upper: float
    value: float
    sigma: float | None
    statistical: float | None
    calibration: float | None
    timing: float | None
    status: str


@dataclass(frozen=True)
class BatchSeries:
    path: str
    status: str
    name: str = ""
    gixrd: int | None = None
    xrr: int | None = None
    start: str = ""
    saved_rwp: float | None = None
    initial_rwp: float | None = None
    rwp: float | None = None
    primary_rwp: float | None = None
    evaluations: int | None = None
    parameters: tuple[BatchEstimate, ...] = ()
    error: str = ""


def _estimate(series, result, estimate):
    v = estimate.variable
    layer = result.geometry.layers[v.layer] if v.layer is not None else None
    return BatchEstimate(v.target, series.phases[layer.phase].label if layer else "",
                         layer.edge_symbol if layer and v.field == "edge_shift_ev" else "",
                         v.field, UNITS[v.field], estimate.initial, v.lower, v.upper, estimate.value,
                         estimate.stderr, estimate.statistical, estimate.calibration, estimate.timing, estimate.status)


def _calculate(path, use_saved, cancel, progress):
    source = str(path)
    try:
        series = load_series(path)
    except (OSError, ValueError, ArithmeticError, RuntimeError) as error:
        return BatchSeries(source, "invalid", error=str(error))
    saved_rwp = series.rwp
    start = "saved" if use_saved and series.solution else "original"
    metadata = dict(name=series.scans[0].name, gixrd=len(series.scans), xrr=len(series.xrr),
                    start=start, saved_rwp=saved_rwp)
    if cancel is not None and cancel.is_set():
        return BatchSeries(source, "cancelled", **metadata)
    try:
        if start == "saved":
            series = series.from_solution()
        fit = series.refine(cancel=cancel, progress=progress)
    except (OSError, ValueError, ArithmeticError, RuntimeError) as error:
        if cancel is not None and cancel.is_set():
            return BatchSeries(source, "cancelled", **metadata)
        return BatchSeries(source, "failed", error=str(error), **metadata)
    if cancel is not None and cancel.is_set():
        return BatchSeries(source, "cancelled", **metadata)
    report = fit.refinement
    return BatchSeries(source, "completed" if report else "fixed", **metadata,
                       initial_rwp=report.initial_rwp if report else None,
                       rwp=fit.joint_rwp, primary_rwp=fit.rwp,
                       evaluations=report.evaluations if report else None,
                       parameters=tuple(_estimate(series, fit, e) for e in report.estimates) if report else ())


def run_batch(paths, *, use_saved=False, cancel=None, progress=None):
    """Emit (index, total, path, evaluations, best_rwp) before each series and during its fit."""
    paths = tuple(paths)
    results = []
    total = len(paths)
    for i, path in enumerate(paths, 1):
        if cancel is not None and cancel.is_set():
            results.extend(BatchSeries(str(p), "not_run") for p in paths[i-1:])
            break

        def update(calls, rwp):
            if progress is not None:
                progress(i, total, str(path), calls, rwp)

        update(0, None)
        results.append(_calculate(path, use_saved, cancel, update if progress else None))
    return tuple(results)


def series_row(i, row):
    status = STATUS[row.status]
    if any(p.status != "ok" for p in row.parameters):
        status = "Уточнено с предупреждениями"
    return (i, row.path, row.name, row.gixrd, row.xrr, tr(START.get(row.start, "")), tr(status),
            row.initial_rwp, row.rwp, row.primary_rwp, row.saved_rwp, row.evaluations, tr(row.error))


def estimate_row(i, row, estimate):
    target = estimate.target
    if isinstance(target, str):
        target = tr({"series": "Вся серия", "substrate": "Подложка"}[target])
    return (i, row.path, target, estimate.phase, estimate.element, estimate.parameter, estimate.unit, estimate.initial,
            estimate.lower, estimate.upper, estimate.value, estimate.sigma, estimate.statistical, estimate.calibration,
            estimate.timing, tr(ESTIMATE_STATUS[estimate.status]), row.rwp)


_XML_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def export_batch_xlsx(path, results, comparison=None):
    """Write filterable sheets, with numerical cells and atomic replacement."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError("Для отчёта выберите файл с расширением .xlsx.")
    book = Workbook()
    summary = book.active
    summary.title = tr("Серии")
    parameters = book.create_sheet(tr("Параметры"))

    def write(sheet, header, rows, widths, percent=(), numeric=()):
        sheet.append(tuple(map(tr, header)))
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="204054")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.row_dimensions[1].height = 30
        for row_idx, values in enumerate(rows, 2):
            for col, value in enumerate(values, 1):
                cell = sheet.cell(row_idx, col)
                if isinstance(value, str):
                    cell.value = _XML_CONTROLS.sub("", value)
                    cell.data_type = "s"
                else:
                    cell.value = value
                    if col in percent:
                        cell.number_format = "0.0000%"
                    elif col in numeric:
                        cell.number_format = "0.000000E+00"
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.freeze_panes = "C2"
        sheet.auto_filter.ref = sheet.dimensions

    temp = path.with_suffix(f".{uuid4().hex}.xlsx")
    try:
        statuses, checks = comparison.evaluate(results) if comparison else ((), ())
        extra = ("Контроль допуска",) if comparison else ()
        write(summary, SERIES_HEAD + extra,
              (series_row(i, r) + ((tr(CHECK_STATUS[statuses[i-1]]),) if comparison else ())
               for i, r in enumerate(results, 1)),
              (6, 48, 34, 9, 9, 21, 21, 13, 13, 17, 13, 14, 54) + ((27,) if comparison else ()),
              percent=(8, 9, 10, 11))
        write(parameters, PARAMETER_HEAD,
              (estimate_row(i, r, p) for i, r in enumerate(results, 1) for p in r.parameters),
              (9, 48, 17, 24, 10, 22, 10, 15, 15, 15, 15, 15, 15, 15, 15, 21, 13), percent=(17,),
              numeric=range(8, 16))
        if comparison:
            write(book.create_sheet(tr("Сравнение с опорной серией")), CHECK_HEAD, checks,
                  (9, 42, 27, 21, 17, 24, 10, 11, 17, 17, 17, 17, 42), numeric=range(9, 13))
        book.save(temp)
        temp.replace(path)
    finally:
        book.close()
        temp.unlink(missing_ok=True)
