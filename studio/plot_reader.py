from dataclasses import dataclass, replace
from pathlib import Path

from .plot_cache import PlotCache, weight_index, weight_series
from .results import index_run, match_series, read_series


def fingerprint(directory, restore=False):
    files = ("results.csv", "journal.jsonl") if restore else ("results.csv",)
    result = []
    for name in files:
        try:
            info = (directory / name).stat()
        except FileNotFoundError:
            if name == "results.csv":
                raise
            result.append(None)
        else:
            result.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(result)


@dataclass(frozen=True)
class PlotRequest:
    run: object
    series: object
    cycle: int
    comparison: object | None
    restore_order: bool
    region: tuple[float, float] | None
    points: int


class PlotReader:
    def __init__(self, cache=None):
        self.cache = cache or PlotCache()

    def index(self, directory, check=lambda: None):
        before = fingerprint(directory)
        key = "index", directory, before
        result = self.cache.get(key)
        if result is None:
            result = index_run(directory, check_cancel=check)
            check()
            if before != fingerprint(directory):
                raise ValueError("CSV изменился во время чтения. Обновите список прогонов.")
            self.cache.put(key, result, weight_index(result))
        return result

    def series(self, directory, series, cycle, restore, region, points, check):
        directory = Path(directory)
        before = fingerprint(directory, restore)
        identity = directory, before, series, cycle
        key = "plot", identity, restore, region, points
        result = self.cache.get(key)
        if result is not None:
            return result
        index_key = "window", identity
        windows = self.cache.get(index_key) if series.trace else None
        result = read_series(directory, series, cycle, restore, region, plot_limit=points,
                             build_windows=windows is None, windows=windows, check_cancel=check)
        if before != fingerprint(directory, restore):
            raise ValueError("CSV изменился во время чтения. Обновите список прогонов.")
        if result.windows is not None:
            # Weight includes the record, its four values, and the slot in the tuple.
            self.cache.put(index_key, result.windows, 512 + len(result.windows) * 256)
            result = replace(result, windows=None)
        self.cache.put(key, result, weight_series(result))
        return result

    def read(self, request, check):
        run, series, cycle = request.run, request.series, request.cycle
        compared, restore, region, points = request.comparison, request.restore_order, request.region, request.points
        baseline = self.series(run.directory, series, cycle, restore, region, points, check)
        other, note = None, ""
        if compared:
            comparison_index = self.index(compared.directory, check)
            compatible = match_series(series, comparison_index)
            if compatible and (not compatible.trace or cycle in comparison_index[compatible]):
                other = self.series(compared.directory, compatible, cycle, restore, region, points, check)
                if baseline.axis_x != other.axis_x:
                    other = None
                    note = "Для сравнения выберите одинаковый порядок точек"
            else:
                note = "Для сравнения нужен ряд с теми же осями и номером цикла"
        return run, series, baseline, compared, other, note
