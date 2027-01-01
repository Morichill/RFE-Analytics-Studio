"""Self-contained, versioned GIXRD/XRR fit inputs. No paths are followed on import."""
from dataclasses import dataclass, fields, is_dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
from ase.data import atomic_numbers

from .crystal import Crystal
from .diffraction_io import Doublet, MAX_BYTES, Scan
from .energy_calibration import (ClockSettings, EnergyCalibration, MultiPointCalibration,
                                 ReferencePoint, Timeline, calibrated_wave)
from .epitaxy import ScanInput, Superlattice, fit_epitaxy_series
from .epitaxy_refinement import LayerVariable, ParameterSpace, update_stack
from .gixrd_optics import Layer, Stack
from .xray_dispersion import CorrectionCurve, Dispersion
from .xrr import XrrInput


FORMAT = "rfe.structure-series"
VERSION = 1
_FORMAT_ERROR = "Проверьте структуру файла серии и типы значений."
_TOO_LARGE = "Файл серии превышает 64 МиБ. Сохраните меньше сканов."


@dataclass(frozen=True)
class StructureSeries:
    phases: tuple[Crystal, ...]
    geometry: Stack
    model: Superlattice
    scans: tuple[ScanInput, ...]
    xrr: tuple[XrrInput, ...]
    variables: tuple[LayerVariable, ...]
    wavelength: float
    wavelength2: float | None
    ratio: float
    fwhm: float
    eta: float
    zero: float
    limits: tuple[float, float]
    poisson: bool
    substrate_formula: str | None
    anomalous: bool
    curves: tuple[CorrectionCurve, ...]
    solution: tuple[float, ...] = ()
    rwp: float | None = None

    @property
    def reference(self):
        return next((s.calibration for s in (*self.scans, *self.xrr) if s.calibration is not None), None)

    @property
    def primary(self):
        first = self.scans[0]
        return calibrated_wave(self.wavelength, first.calibration, minutes=first.time_min)

    def validate(self):
        if not (1 <= len(self.phases) <= 8 and self.scans):
            raise ValueError("Для серии нужны от одной до восьми фаз и хотя бы один GIXRD-скан.")
        if not (1e-5 <= self.wavelength <= 10 and .0001 <= self.ratio <= 1 and
                .01 <= self.fwhm <= 3 and 0 <= self.eta <= 1 and -1 <= self.zero <= 1 and
                len(self.limits) == 2 and 0 <= self.limits[0] < self.limits[1] <= 180):
            raise ValueError("Проверьте параметры излучения и профиля сохранённой серии.")
        if self.wavelength2 is not None:
            Doublet(self.wavelength, self.wavelength2, self.ratio)
        if not (all(-99 <= v <= 99 for v in self.model.hkl) and self.model.sigma_parallel >= .00001):
            raise ValueError(_FORMAT_ERROR)
        self.geometry.repeated(self.model.repeats)
        self.geometry.hosts(len(self.phases))
        if any(layer.phase in (None, -1) for layer in self.geometry.layers):
            raise ValueError("Для сверхрешётки назначьте каждому слою одну фазу CIF.")
        if self.scans[0].incidence_deg != self.geometry.incidence_deg:
            raise ValueError("Угол основного скана не совпадает с углом модели.")
        reference = self.reference
        for s in (*self.scans, *self.xrr):
            if s.calibration and s.calibration != reference:
                raise ValueError("Для одной серии выберите один общий эталон.")
            if s.timeline:
                s.timeline.acquisition(len(s.scan.angle))
            if s.time_min is not None and not 0 <= s.time_min <= 1e7:
                raise ValueError(_FORMAT_ERROR)
            if not (0 <= s.energy_fwhm_ev <= 100 and 0 < s.effective_wavelength(self.wavelength) <= 10):
                raise ValueError(_FORMAT_ERROR)
            if isinstance(s, XrrInput):
                s.coordinates(s.effective_wavelength(self.wavelength))
                s.sigma()
                if not 0 <= s.resolution_deg <= 1 or not 0 <= s.footprint_deg <= 10:
                    raise ValueError(_FORMAT_ERROR)
            elif not 0 < s.incidence_deg < 90 or (s.limits is not None and
                                                  not (len(s.limits) == 2 and 0 <= s.limits[0] < s.limits[1] <= 180)):
                raise ValueError("Проверьте угол и границы GIXRD-скана.")
        if self.substrate_formula is not None:
            Dispersion.from_stack(self.geometry, self.phases, self.substrate_formula,
                                  anomalous=self.anomalous, curves=self.curves)
        elif reference or self.curves:
            raise ValueError("Для калибровки по эталону включите табличную дисперсию.")
        clock = getattr(reference, "clock", None)
        if self.variables or (clock and clock.refine):
            space = ParameterSpace(self.geometry, self.variables, self.model.repeats, self.primary, clock)
            if self.solution and (len(self.solution) != len(space.variables) or
                                  not np.all((space.lower <= self.solution) & (self.solution <= space.upper))):
                raise ValueError("Результат подгонки выходит за границы сохранённого набора.")
        elif self.solution:
            raise ValueError(_FORMAT_ERROR)
        if bool(self.solution) != (self.rwp is not None) or self.rwp is not None and self.rwp < 0:
            raise ValueError(_FORMAT_ERROR)

    def from_solution(self):
        """Advance the start without treating a saved vector as a fresh fit."""
        if not self.solution:
            raise ValueError("В серии нет сохранённого результата.")
        source = self.reference
        new = replace(self, solution=(), rwp=None)
        if isinstance(source, MultiPointCalibration) and source.clock.refine:
            scale = replace(source, clock=replace(source.clock, offset_s=self.solution[-1]))

            def corrected(entries):
                return tuple(replace(s, calibration=scale) if s.calibration else s for s in entries)

            new = replace(new, scans=corrected(self.scans), xrr=corrected(self.xrr))
        geometry = update_stack(new.geometry, new.variables, self.solution[:len(new.variables)], new.primary)
        new = replace(new, geometry=geometry)
        new.validate()
        return new

    def refine(self, *, cancel=None, progress=None):
        dispersion = None
        if self.substrate_formula is not None:
            dispersion = Dispersion.from_stack(self.geometry, self.phases, self.substrate_formula,
                                               anomalous=self.anomalous, curves=self.curves)
        return fit_epitaxy_series(
            self.scans, self.phases, self.geometry, self.model, self.wavelength,
            wavelength2=self.wavelength2, ratio=self.ratio, fwhm=self.fwhm, eta=self.eta, zero=self.zero,
            limits=self.limits, poisson=self.poisson, xrr=self.xrr, variables=self.variables,
            dispersion=dispersion, cancel=cancel, progress=progress)


def _wire(value):
    if is_dataclass(value):
        # Store only constructor inputs, never derived arrays, files or executable objects.
        return {f.name: (_wire(getattr(value, f.name)) if f.name != "calibration"
                         else value.calibration is not None) for f in fields(value) if f.init}
    if isinstance(value, np.ndarray):
        if np.iscomplexobj(value):
            return [value.real.tolist(), value.imag.tolist()]
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, (tuple, list)):
        return [_wire(v) for v in value]
    return value


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def save_series(path, series):
    series.validate()
    payload = _wire(series)
    payload["reference"] = _wire(series.reference)
    content = _encoded(payload)
    if len(content) > MAX_BYTES:
        raise ValueError(_TOO_LARGE)
    envelope = {"format": FORMAT, "version": VERSION, "sha256": sha256(content).hexdigest(), "series": payload}
    data = _encoded(envelope)
    if len(data) > MAX_BYTES:
        raise ValueError(_TOO_LARGE)
    dest = Path(path)
    tmp = dest.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def _build(kind, record, **nested):
    """Whitelist the fields of each declared constructor. Never load a class by file name."""
    declared = {f.name: f.type for f in fields(kind) if f.init}
    if not isinstance(record, dict) or record.keys() != declared.keys():
        raise ValueError(_FORMAT_ERROR)
    values = {**record, **nested}
    for name, value in values.items():
        if name in nested:
            continue
        expected = declared[name]
        if expected in (str | None, int | None, float | None):
            if value is None:
                continue
            expected = expected.__args__[0]
        if expected is float:
            if type(value) not in (int, float) or not np.isfinite(float(value)):
                raise ValueError(_FORMAT_ERROR)
        elif expected not in (str, bool, int) or type(value) is not expected:
            raise ValueError(_FORMAT_ERROR)
    return kind(**values)


def _array(values):
    result = np.asarray(values)
    if result.dtype.kind not in "iuf" or not np.isfinite(result).all():
        raise ValueError(_FORMAT_ERROR)
    return result.astype(float, copy=False)


def _numbers(values):
    a = _array(values)
    if a.ndim != 1:
        raise ValueError(_FORMAT_ERROR)
    return tuple(map(float, a))


def _crystal(item):
    symbols = tuple(item["symbols"])
    model = _build(Crystal, item, symbols=symbols, cell=_array(item["cell"]), positions=_array(item["positions"]),
                   occupancy=_array(item["occupancy"]), b_iso=_array(item["b_iso"]))
    n = len(symbols)
    if (not 1 <= n <= 4096 or not model.label.strip() or model.cell.shape != (3, 3) or
            not np.isfinite(model.volume) or model.volume < 1e-6 or
            model.positions.shape != (n, 3) or model.occupancy.shape != (n,) or model.b_iso.shape != (n,) or
            not all(atomic_numbers.get(symbol) for symbol in symbols) or model.mass <= 0 or
            np.any((model.occupancy <= 0) | (model.occupancy > 1)) or np.any(model.b_iso < 0)):
        raise ValueError("Некорректная кристаллическая структура в файле серии.")
    _, sites = np.unique(np.round(model.positions % 1, 6) % 1, axis=0, return_inverse=True)
    if np.any(np.bincount(sites, weights=model.occupancy) > 1.00001):
        raise ValueError("Суммарная заселённость позиции больше единицы.")
    return model


def _curve(item):
    real, imag = map(_array, item["correction"])
    if real.shape != imag.shape:
        raise ValueError(_FORMAT_ERROR)
    return _build(CorrectionCurve, item, energy=_array(item["energy"]), correction=real + 1j * imag)


def _entry(item, kind, reference):
    source = item["scan"]
    doublet = _build(Doublet, source["doublet"]) if source["doublet"] is not None else None
    scan = _build(Scan, source, angle=_array(source["angle"]), intensity=_array(source["intensity"]), doublet=doublet)
    if type(item["calibration"]) is not bool or item["calibration"] and reference is None:
        raise ValueError(_FORMAT_ERROR)
    timeline = item["timeline"]
    if timeline is not None:
        def duration(x):
            return _numbers(x) if isinstance(x, list) else float(_array(x))
        timeline = _build(Timeline, timeline, times=_numbers(timeline["times"]),
                          exposure_s=duration(timeline["exposure_s"]), time_sigma_s=duration(timeline["time_sigma_s"]))
    extra = {}
    if kind is ScanInput:
        extra["limits"] = _numbers(item["limits"]) if item["limits"] is not None else None
    else:
        extra["uncertainty"] = _array(item["uncertainty"]) if item["uncertainty"] is not None else None
    return _build(kind, item, scan=scan, calibration=reference if item["calibration"] else None,
                  timeline=timeline, **extra)


def _read(data):
    source = data.pop("reference")
    reference = None
    if source is not None:
        if "points" in source:
            if len(source["points"]) > 256:
                raise ValueError(_FORMAT_ERROR)
            points = tuple(_build(ReferencePoint, p) for p in source["points"])
            reference = _build(MultiPointCalibration, source, points=points, clock=_build(ClockSettings, source["clock"]))
        else:
            reference = _build(EnergyCalibration, source)
    layers = tuple(_build(Layer, row) for row in data["geometry"]["layers"])
    hkl = tuple(data["model"]["hkl"])
    if any(type(n) is not int for n in hkl):
        raise ValueError(_FORMAT_ERROR)
    values = _build(StructureSeries, data,
                    phases=tuple(_crystal(row) for row in data["phases"]),
                    geometry=_build(Stack, data["geometry"], layers=layers),
                    model=_build(Superlattice, data["model"], hkl=hkl),
                    scans=tuple(_entry(row, ScanInput, reference) for row in data["scans"]),
                    xrr=tuple(_entry(row, XrrInput, reference) for row in data["xrr"]),
                    variables=tuple(_build(LayerVariable, row) for row in data["variables"]),
                    curves=tuple(_curve(row) for row in data["curves"]),
                    limits=_numbers(data["limits"]), solution=_numbers(data["solution"]))
    if reference and not values.reference:
        raise ValueError(_FORMAT_ERROR)
    values.validate()
    if values.solution:
        values.from_solution()
    return values


def load_series(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(_TOO_LARGE)
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(doc, dict) or doc.get("format") != FORMAT:
            raise ValueError("Выберите файл серии GIXRD и XRR.")
        if type(doc.get("version")) is not int or doc["version"] != VERSION:
            raise ValueError("Версия файла серии не поддерживается.")
        payload = doc["series"]
        if sha256(_encoded(payload)).hexdigest() != doc["sha256"]:
            raise ValueError("Контрольная сумма серии не совпадает. Откройте неповреждённую копию.")
        return _read(payload)
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError,
            json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(_FORMAT_ERROR) from exc
