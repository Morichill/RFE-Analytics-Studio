"""Reproduce a joint refinement from its portable, self-contained input file."""
from dataclasses import replace
from hashlib import sha256
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from studio.energy_calibration import EnergyCalibration, Timeline
from studio.__main__ import main
from studio.epitaxy import (ScanInput, fit_epitaxy_series, simulated_shift_series,
                            simulated_superlattice, simulated_xrr)
from studio.epitaxy_refinement import LayerVariable
from studio.structure_series import StructureSeries, load_series, save_series
from studio.xray_dispersion import CorrectionCurve, Dispersion


def _fit(series):
    return fit_epitaxy_series(series.scans, series.phases, series.geometry, series.model, series.wavelength,
                              wavelength2=series.wavelength2, ratio=series.ratio, fwhm=series.fwhm,
                              eta=series.eta, zero=series.zero, poisson=series.poisson,
                              limits=series.limits, variables=series.variables, xrr=series.xrr)


class StructureSeriesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        primary, phases, geometry, model = simulated_superlattice()
        detector = replace(primary, angle=primary.angle[::4], intensity=primary.intensity[::4])
        xrr = simulated_xrr()
        cls.series = StructureSeries(
            phases=tuple(phases), geometry=geometry, model=model,
            scans=(ScanInput("Серия SiGe", detector, detector.incidence_deg),),
            xrr=(replace(xrr, uncertainty=xrr.sigma()),),
            variables=(LayerVariable(1, "strain_pct", 1.4, 2.2),),
            wavelength=detector.wavelength, wavelength2=detector.doublet.alpha2, ratio=detector.doublet.ratio,
            fwhm=.045, eta=.15, zero=0., limits=(52., 59.), poisson=True,
            substrate_formula=None, anomalous=True, curves=())

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "Структура SiGe.rfefit"

    def test_from_cif_to_same_joint_gixrd_xrr_profiles(self):
        original = _fit(self.series)
        values = tuple(e.value for e in original.refinement.estimates)
        series = replace(self.series, solution=values, rwp=original.refinement.final_rwp)
        save_series(self.path, series)
        restored = load_series(self.path)
        self.assertEqual(restored.scans[0].name, "Серия SiGe")
        self.assertEqual(restored.scans[0].scan.doublet, series.scans[0].scan.doublet)
        self.assertEqual(restored.limits, series.limits)
        self.assertEqual(restored.geometry, series.geometry)
        self.assertEqual(restored.model, series.model)
        self.assertEqual(restored.variables, series.variables)
        self.assertEqual(restored.solution, series.solution)
        self.assertEqual(restored.rwp, series.rwp)
        np.testing.assert_array_equal(restored.xrr[0].uncertainty, series.xrr[0].uncertainty)
        for before, after in zip(series.phases, restored.phases, strict=True):
            self.assertEqual((before.label, before.symbols, before.mass), (after.label, after.symbols, after.mass))
            for name in ("cell", "positions", "occupancy", "b_iso"):
                np.testing.assert_array_equal(getattr(before, name), getattr(after, name))
        repeat = _fit(restored)
        self.assertAlmostEqual(repeat.refinement.final_rwp, series.rwp)
        np.testing.assert_allclose(repeat.calculated, original.calculated)
        np.testing.assert_allclose(repeat.xrr[0].fit.calculated, original.xrr[0].fit.calculated)
        resumed = restored.from_solution()
        self.assertEqual(resumed.geometry.layers[1].strain_pct, values[0])
        self.assertFalse(resumed.solution)
        self.assertIsNone(resumed.rwp)
        self.assertEqual(restored.geometry, series.geometry)

    def test_shared_time_calibration_and_resume_on_reverse_xrr(self):
        detector, phases, stack, model, scans, xrr = simulated_shift_series(decay_demo=True)
        first = ScanInput("Cu", detector, detector.incidence_deg)
        clock = scans[0].timeline
        # Per-point durations and timing errors must not collapse to a midpoint.
        n = len(clock.times)
        timeline = Timeline(clock.times, tuple(np.linspace(1., 2., n)), tuple(np.linspace(.5, 1., n)))
        timed = replace(scans[0], timeline=timeline, limits=(36.5, 39.5))
        variables = tuple(LayerVariable(i, "edge_shift_ev", -5., 5.) for i in range(2))
        series = replace(self.series, phases=tuple(phases), geometry=stack, model=model, limits=(51., 60.),
                         scans=(first, timed, scans[1]), xrr=xrr, variables=variables, substrate_formula="Si",
                         solution=(-1.5, 1.9, 24.), rwp=.01)
        save_series(self.path, series)
        archived = json.loads(self.path.read_text(encoding="utf-8"))["series"]
        self.assertNotIn("covariance", archived["reference"])
        self.assertNotIn("coefficients", archived["reference"])
        loaded = load_series(self.path)
        self.assertEqual(loaded.scans[1].timeline, timeline)
        self.assertEqual(loaded.scans[1].limits, timed.limits)
        self.assertIsNone(loaded.scans[0].calibration)
        np.testing.assert_allclose(loaded.reference.coefficients, series.reference.coefficients)
        np.testing.assert_allclose(loaded.reference.covariance, series.reference.covariance)
        self.assertEqual(loaded.reference.clock, series.reference.clock)
        for entry in (*loaded.scans[1:], *loaded.xrr):
            self.assertIs(entry.calibration, loaded.reference)
        reverse = loaded.xrr[0]
        times = reverse.timeline.sample(len(reverse.scan.angle))
        self.assertTrue(np.all(np.diff(times) < 0))
        np.testing.assert_array_equal(times, xrr[0].timeline.sample(len(reverse.scan.angle)))
        resumed = loaded.from_solution()
        self.assertIsNone(resumed.scans[0].calibration)
        self.assertEqual(resumed.xrr[0].timeline, reverse.timeline)
        for entry in (*resumed.scans[1:], *resumed.xrr):
            self.assertEqual(entry.calibration.clock, replace(loaded.reference.clock, offset_s=24.))
        self.assertEqual(tuple(layer.edge_shift_ev for layer in resumed.geometry.layers), (-1.5, 1.9))
        self.assertEqual(loaded.reference.clock.offset_s, 0.)
        self.assertFalse(resumed.solution)
        self.assertIsNone(resumed.rwp)

        # If the primary detector is calibrated, a changed clock offset also
        # changes the wavelength used to convert a density into a critical angle.
        density = LayerVariable(1, "density_e_a3", 1., 3.)
        optical = replace(series, scans=(timed,), geometry=replace(stack, incidence_deg=timed.incidence_deg),
                          wavelength=timed.scan.wavelength, wavelength2=None, limits=timed.limits,
                          variables=(density,), solution=(2., 24.))
        save_series(self.path, optical)
        next_start = load_series(self.path).from_solution()
        self.assertNotEqual(next_start.primary, optical.primary)
        self.assertAlmostEqual(density.value(next_start.geometry, next_start.primary), 2., places=11)

    def test_external_anomalous_table_and_single_reference_are_embedded(self):
        with TemporaryDirectory() as source:
            path = Path(source) / "Поправки Ge.csv"
            path.write_text("energy_eV;f_prime;f_double_prime\n11100;-4;1\n11110;-8;3\n", encoding="utf-8")
            curve = CorrectionCurve.from_csv(path, "Ge", layer=1)
            cal = EnergyCalibration("Ge", 11103., 11103.5, .02, .05, source="reference.csv")
            series = replace(self.series, substrate_formula="Si", curves=(curve,),
                             xrr=(replace(self.series.xrr[0], calibration=cal),))
            save_series(self.path, series)
        loaded = load_series(self.path)
        self.assertIsNone(loaded.scans[0].calibration)
        self.assertEqual(loaded.xrr[0].calibration, cal)
        self.assertEqual(loaded.curves[0].name, path.name)
        np.testing.assert_array_equal(loaded.curves[0].correction, curve.correction)
        dispersion = Dispersion.from_stack(loaded.geometry, loaded.phases, loaded.substrate_formula,
                                          curves=loaded.curves)
        self.assertEqual(dispersion.source("Ge", 11105., 1), path.name)
        self.assertEqual(dispersion.source("Ge", 11105.), "Henke")
        self.assertAlmostEqual(dispersion.spectrum("Ge", 11105., 1), -6+2j)
        different = replace(series.scans[0], calibration=replace(cal, name="Другой эталон"))
        with self.assertRaises(ValueError):
            save_series(self.path, replace(series, scans=(different,)))
        self.assertEqual(load_series(self.path).reference, cal)

    def test_invalid_format_version_and_changed_payload(self):
        save_series(self.path, self.series)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        for invalid in ({"format": "another-app"}, {"version": True}, {"version": 999}):
            self.path.write_text(json.dumps({**doc, **invalid}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_series(self.path)
        doc["series"]["scans"][0]["scan"]["intensity"][0] += 1
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            load_series(self.path)
        for damaged in (b"", b"{", b"[]", b"\xff"):
            self.path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                load_series(self.path)

    def test_schema_and_physical_limits_are_checked_independently_of_checksum(self):
        save_series(self.path, self.series)
        content = self.path.read_text(encoding="utf-8")
        for keys, value in (
            (("phases", 0, "occupancy", 0), 1.2), (("phases", 0, "symbols", 0), "Fake"),
            (("phases", 0, "cell", 0), [0, 0, 0]), (("phases", 0, "positions"), []),
            (("phases", 0, "b_iso", 0), -1.), (("model", "hkl", 0), True),
            (("geometry", "layers", 1, "phase"), 9), (("limits",), [80., 30.]),
            (("poisson",), 1), (("scans", 0, "calibration"), True), (("scans", 0, "incidence_deg"), 40.),
            (("scans", 0, "scan", "intensity"), [1.]), (("xrr", 0, "uncertainty", 0), 0.),
            (("variables", 0, "field"), "invalid"), (("unknown_field",), "external.dat"),
        ):
            with self.subTest(keys=keys):
                doc = json.loads(content)
                item = doc["series"]
                for key in keys[:-1]:
                    item = item[key]
                item[keys[-1]] = value
                payload = json.dumps(doc["series"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                doc["sha256"] = sha256(payload.encode("utf-8")).hexdigest()
                self.path.write_text(json.dumps(doc), encoding="utf-8")
                with self.assertRaises(ValueError) as raised:
                    load_series(self.path)
                self.assertNotIn("Контрольная сумма", str(raised.exception))

    def test_solution_requires_a_matching_parameter_box_and_score(self):
        with self.assertRaises(ValueError):
            self.series.from_solution()
        for values, score in (((1.7, 1.8), .1), ((3.,), .1), ((1.7,), None), ((), .1), ((1.7,), -.2)):
            with self.subTest(values=values, score=score), self.assertRaises(ValueError):
                save_series(self.path, replace(self.series, solution=values, rwp=score))
        self.assertFalse(self.path.exists())

    def test_file_limits_and_interrupted_save_keep_previous_copy(self):
        save_series(self.path, self.series)
        original = self.path.read_bytes()
        with patch("studio.structure_series.MAX_BYTES", len(original) - 1):
            with self.assertRaises(ValueError):
                load_series(self.path)
            with self.assertRaises(ValueError):
                save_series(self.path, self.series)
        with patch.object(Path, "replace", side_effect=OSError("cannot replace")), self.assertRaises(OSError):
            save_series(self.path, replace(self.series, zero=.05))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_command_checks_reproduces_and_exports_a_saved_series(self):
        baseline = _fit(self.series).refinement
        series = replace(self.series, solution=(baseline.estimates[0].value,), rwp=baseline.final_rwp)
        save_series(self.path, series)

        def invoke(*args):
            output = StringIO()
            with redirect_stdout(output), patch("studio.cli.Instruments", side_effect=AssertionError):
                code = main(["fit-series", str(self.path), *args])
            return code, json.loads(output.getvalue())

        output_path = self.path.with_suffix(".csv")
        code, result = invoke("--check-only")
        self.assertEqual(code, 0)
        self.assertTrue(result["has_saved_fit"])
        self.assertEqual(result["xrr_count"], 1)
        self.assertFalse(output_path.exists())
        self.assertEqual(invoke("--check-only", "--csv", str(output_path))[0], 2)
        code, result = invoke("--from-saved", "--csv", str(output_path))
        self.assertEqual(code, 0)
        self.assertAlmostEqual(result["rwp"], baseline.final_rwp)
        self.assertEqual(result["estimates"][0]["parameter"], "strain_pct")
        self.assertIn("calculated", output_path.read_text(encoding="utf-8-sig"))
        self.assertEqual(load_series(self.path).solution, series.solution)
        self.path.write_text("invalid", encoding="utf-8")
        code, result = invoke()
        self.assertEqual((code, result["code"]), (2, "invalid_series"))
