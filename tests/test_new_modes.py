from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import unittest

import numpy as np

from studio.analysis_tools import fft_trace, impedance_fit, spectrum_peaks
from studio.archive_catalog import ArchiveCatalog, TraceTable
from studio.datasets import inspect_dataset
from studio.e7_status import E7Frame, segment_frequencies
from studio.experiment import Recipe, Step, run_recipe
from studio.gw_lcr import decoded_reading, profile_for
from studio.instruments import measure_e7
from studio.metrology import Calibration, Reference, Uncertainty
from studio.power_program import ramp, sequence
from studio.quality_analysis import confidence, histogram
from studio.results import index_run
from studio.simulator import Simulator
from studio.spectrum_processing import DarkFrame, spectrum_roi


class AddedModesTests(unittest.TestCase):
    def test_bias_write_and_readback(self):
        state = E7Frame(1000, 100, 0, 0.1, 128, 0, 0, 0)
        established = E7Frame(1000, 100, 0, 0.2, 128, 0, 0, 0)
        with patch("studio.instruments.e7_frame", side_effect=[state, established]), patch("studio.instruments.e7_command") as write:
            row, = measure_e7(None, "bias", {"bias": 0.2}, Event())
        write.assert_called_once_with(None, 70, bytes((0, 2)))
        self.assertEqual(row.values["Смещение считано"], 0.2)
        self.assertEqual(segment_frequencies("100 1000 3 log; 1000 2000 3 linear"), [100, 316, 1000, 1500, 2000])

    def test_typed_lcr_and_power_sequence(self):
        self.assertIn("E8.12", profile_for("LCR-76100,REV E8.12,SERIAL,Good Will").caption)
        with self.assertRaises(ValueError):
            profile_for("LCR-76100,REV E7.00,SERIAL,Good Will")
        row, units = decoded_reading("1.2e-12,1e20,OUT ,AUX-OK,VendorX", "Cp-D")
        self.assertEqual((row["Cp"], row["D"], row["Код результата 3"], units["Cp"]),
                         (1.2e-12, None, "VendorX", "Ф"))
        steps = sequence("\n".join(("2 1 0.02 0.1", "1 2 0.11 0")))
        self.assertEqual([step.args["channel"] for step in steps if step.action == "output_on"], [2, 1])
        steps = ramp("1 0 0.31 0.1 0.02 0")
        self.assertEqual([step.args["volts"] for step in steps if step.action == "set"], [0, 0.1, 0.2, 0.3, 0.31])

    def test_dark_conditions_and_roi_interpolation(self):
        dark = DarkFrame.create("SS1-181", 2, 22, [1, 2, 3])
        self.assertEqual(dark.subtract("SS1181", 2, 23, 2, [10, 10, 10]), [9, 8, 7])
        with self.assertRaisesRegex(ValueError, "Температура"):
            dark.subtract("SS1181", 2, 30, 2, [10, 10, 10])
        self.assertEqual(spectrum_roi([0, 1, 2], [0, 1, 0], "0.5 1.5")["Интеграл в окне"], 0.75)

    def test_dataset_catalog_and_integrity(self):
        backend = Simulator(delay_scale=0)
        devices, _ = backend.discover([])
        with TemporaryDirectory() as work:
            state, _, path = run_recipe(Recipe("Ёлочка", 1, (Step("rigol", "dual", {}),)),
                                        devices, backend, work, Event(), lambda *_: None)
            self.assertEqual(state, "completed")
            _, report = inspect_dataset(path, True)
            self.assertIn("Считываемых точек в блоках: 2400", report)
            catalog = ArchiveCatalog(work)
            catalog.update()
            hit, = catalog.query("елочка")
            catalog.tag(hit.path, "Серия", True)
            self.assertEqual(len(catalog.query(tag="серия", favorites=True)), 1)
            series = next(row for row in index_run(path) if row.axis_y == "CH2, В")
            index = TraceTable(path)
            index.prepare()
            count, page = index.page(series, 1, 500, 20, 1)
            self.assertEqual((count, len(page)), (1200, 20))
            with (path / "traces.bin").open("ab") as stream:
                stream.write(b"x")
            self.assertIn("traces.bin · файл изменён", inspect_dataset(path, True)[1])

    def test_numeric_domains(self):
        calibration = Calibration("COM3", "2020-01-01", "2099-01-01", "Эталон", "Cp", "нФ",
                                  (Reference(1, 2, "нФ"), Reference(2, 4, "нФ")))
        self.assertAlmostEqual(calibration.normalized().coefficients()[0], 2)
        self.assertEqual(Uncertainty("Cp", "нФ", {"ref": 3, "read": 4}).calculate()["combined"], 5)
        peaks, _ = spectrum_peaks(list(range(7)), [0, 1, 3, 1, 0, 2, 0], 1, 0, 0)
        self.assertEqual([row[0] for row in peaks], [2, 5])
        f = np.arange(1000) / 1000
        axis, amplitude, _ = fft_trace(f, np.sin(2 * np.pi * 40 * f), "hann")
        self.assertEqual(round(axis[np.argmax(amplitude)]), 40)
        z = [(f, 10, -1 / (2 * np.pi * f * 1e-6), "S") for f in (50, 100, 1000, 5000)]
        _, _, _, fit = impedance_fit(z, "series_RC")
        self.assertAlmostEqual(fit["C, Ф"], 1e-6)
        self.assertEqual(histogram([0, 0, 0], 10)[0][0][2], 3)
        (mean, low, high), _ = confidence([0, 1, 2, 3], 0.95, "mean", "bootstrap", 500, 3)
        self.assertTrue(low < mean < high)
