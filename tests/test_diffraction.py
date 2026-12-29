import csv
from dataclasses import replace
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from studio.app import Studio
from studio.diffraction import assignments, detect_peaks, fit_mixture, identify, lattice_fft, radial_profile, two_theta
from studio.diffraction_dialog import DiffractionDialog
from studio.diffraction_io import Doublet, load_image, load_scan
from studio.powder_catalog import PowderCatalog
from studio.projects import prepare_project


# Original artificial patterns, no PDF-2 database content.
FIRST = [(3.2, 100), (2.5, 65), (2, 30), (1.4, 15)]
SECOND = [(3.7, 100), (2.2, 80), (1.65, 50)]


def pattern(number, name, formula, rir, lines, status="P"):
    def record(kind, text):
        return f"{text:<71}{status}{number}C{kind}".encode("ascii")

    rows = [record("1", ""), record("6", name), record("7", formula), record("G", f"D   {rir:>6}")]
    for offset in range(0, len(lines), 3):
        slots = "".join(f"{d:7.5f}{intensity:3}   1 -2  3   " for d, intensity in lines[offset:offset + 3])
        rows.append(record("I", slots))
    rows.append(record("K", ""))
    return b"".join(rows)


def simulated_xrd():
    angle = np.arange(10, 90, 0.01)
    y = 12 + angle / 10
    for lines, fraction, rir in ((FIRST, 0.6, 2), (SECOND, 0.4, 1)):
        for d, strength in lines:
            y += fraction * rir * strength * np.exp(-0.5 * ((angle - two_theta(d, 1.5406)) / 0.08)**2)
    return angle, y


def simulated_saed():
    grid = np.arange(401) - 200
    radius = np.hypot(grid[:, None], grid)
    points = sum(32000 * np.exp(-0.5 * ((radius - 240 / d) / 1.2)**2) for d, _ in FIRST)
    points[radius < 6] = 65535
    return points.astype(np.uint16)


class DiffractionTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.folder = self.root / "Карточки" / "Pcpdfwin" / "PDF2"
        self.folder.mkdir(parents=True)
        self.catalog_path = self.folder / "PDF2.DAT"
        self.catalog_path.write_bytes(pattern("010001", "Model A", "A B2", 2, FIRST)
                                      + pattern("010002", "Old A", "A", 3, FIRST, "D")
                                      + pattern("020001", "Model B", "B", 1, SECOND))
        self.catalog = PowderCatalog(self.root / "Карточки")

    def test_pdf2_and_simulated_mixture(self):
        self.assertEqual(self.catalog.find("Model"), [0, 1])
        self.assertEqual(self.catalog.find("AB2"), [0])
        self.assertFalse(self.catalog.find("01-0002"))
        first, second = self.catalog.card(0), self.catalog.card(1)
        self.assertEqual(first.lines[1].hkl, "1 -2 3")
        self.assertEqual(first.lines[3].d, 1.4)
        peaks = detect_peaks(*simulated_xrd(), 1.5406, 0.05)
        matched = identify(self.catalog, peaks, 0.003)
        self.assertEqual([(m.index, m.hits, m.residual) for m in matched], [(0, 4, False), (1, 3, True)])
        self.assertEqual(len(assignments(first, peaks, 0.003)), 4)
        fit = fit_mixture([first, second], peaks, 0.003)
        np.testing.assert_allclose(fit.mass, [0.6, 0.4], atol=0.005)
        np.testing.assert_allclose(fit.signal, [0.75, 0.25], atol=0.005)
        self.assertLess(fit.residual, 0.01)
        self.assertIsNone(fit_mixture([first, replace(second, rir=None)], peaks, 0.003).mass)
        with self.assertRaises(ValueError):
            fit_mixture([first, first], peaks, 0.003)
        self.assertTrue(np.isnan(two_theta(0.5, 1.5406)))
        self.catalog_path.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            PowderCatalog(self.folder)

    def test_saed_ring_positions_without_xrd_quantification(self):
        pixels = simulated_saed()
        profile = radial_profile(pixels, (200, 200), 12)
        peaks = detect_peaks(*profile, 240, 0.05, electron=True)
        np.testing.assert_allclose(peaks.d, [d for d, _ in FIRST], rtol=0.003)
        self.assertEqual(identify(self.catalog, peaks, 0.005)[0].index, 0)
        with self.assertRaises(ValueError):
            fit_mixture([self.catalog.card(0), self.catalog.card(1)], peaks, 0.005)
        with self.assertRaises(ValueError):
            radial_profile(pixels, (10, 40), 15)
        with self.assertRaises(ValueError):
            detect_peaks(*profile, 0, 0.05, electron=True)
        with self.assertRaises(ValueError):
            detect_peaks(np.arange(20), np.ones(20), 1.54, 0.05)

    def test_hrtem_fft_uses_the_cropped_size_and_pixel_pitch(self):
        x = np.arange(408)
        lattice = np.cos(2 * np.pi * x / 10) + 0.5 * np.cos(2 * np.pi * x / 8)
        transform = lattice_fft(np.tile(lattice, (400, 1)))
        self.assertEqual(transform.shape, (400, 400))
        peaks = detect_peaks(*radial_profile(transform, (200, 200), 8), 400 * 0.25, 0.1, electron=True)
        np.testing.assert_allclose(peaks.d, [2.5, 2.0], rtol=0.005)
        self.assertEqual(identify(self.catalog, peaks, 0.005)[0].index, 0)

    def test_bruker_binary_scans(self):
        path = self.root / "scan.raw"
        raw = bytearray(712 + 304 + 8)
        raw[:7] = b"RAW1.01"
        struct.pack_into("<I", raw, 12, 1)
        struct.pack_into("<IIdd", raw, 712, 304, 3, 10, 20)
        struct.pack_into("<d", raw, 712 + 176, 0.02)
        struct.pack_into("<d", raw, 712 + 240, 1.5406)
        struct.pack_into("<4d", raw, 624, 1.54056, 1.54439, 1.39222, 0.48)
        struct.pack_into("<I", raw, 712 + 256, 8)
        path.write_bytes(raw + struct.pack("<3f", 100, 200, 300))
        scan = load_scan(path)
        np.testing.assert_allclose(scan.angle, [20, 20.02, 20.04])
        np.testing.assert_allclose(scan.intensity, [100, 200, 300])
        self.assertAlmostEqual(scan.wavelength, 1.5406)
        self.assertEqual(scan.doublet, Doublet(1.54056, 1.54439, 0.48))
        raw = bytearray(61 + 8 + 160)
        raw[:7] = b"RAW4.00"
        struct.pack_into("<III", raw, 61, 10, 8, 160)
        raw[101:115] = b"Locked Coupled"
        struct.pack_into("<ddI", raw, 69 + 72, 10, 1, 3)
        struct.pack_into("<I", raw, 69 + 136, 4)
        path.write_bytes(raw + struct.pack("<3f", 2, 4, 6))
        np.testing.assert_allclose(load_scan(path).angle, [10, 11, 12])
        segment = bytearray(120)
        struct.pack_into("<II", segment, 0, 30, len(segment))
        struct.pack_into("<4d", segment, 80, 1.78897, 1.79285, 1.62079, 0.45)
        path.write_bytes(raw[:69] + segment + raw[69:] + struct.pack("<3f", 2, 4, 6))
        self.assertEqual(load_scan(path).doublet, Doublet(1.78897, 1.79285, 0.45))
        path.write_bytes(raw)
        with self.assertRaises(ValueError):
            load_scan(path)

    def test_optional_radiation_presets(self):
        for suffix, data in (
            ("xrdml", '<xrdMeasurements xmlns="urn:example"><usedWavelength><kAlpha1>1.54</kAlpha1>'
                      '<kAlpha2>1.544</kAlpha2><ratioKAlpha2KAlpha1>0.49</ratioKAlpha2KAlpha1>'
                      '</usedWavelength><dataPoints><positions axis="2Theta">'
                      '<listPositions>10 11 12</listPositions></positions><counts>1 2 3</counts>'
                      '</dataPoints></xrdMeasurements>'),
            ("uxd", "_WL1=1.54\n_WL2=1.544\n_WLRATIO=0.49\n_START=10\n_STEPSIZE=1\n_COUNTS\n1 2 3"),
        ):
            path = self.root / f"scan.{suffix}"
            path.write_text(data, encoding="utf-8")
            self.assertEqual(load_scan(path).doublet, Doublet(1.54, 1.544, 0.49))
            path.write_text(data.replace("0.49", "0"), encoding="utf-8")
            self.assertIsNone(load_scan(path).doublet)
            self.assertEqual(load_scan(path).wavelength, 1.54)

    def test_fixed_incidence_only_for_detector_scans(self):
        path = self.root / "film.uxd"
        uxd = "_DRIVE='2THETA'\n_THETA=1.25\n_START=10\n_STEPSIZE=1\n_COUNTS\n1 2 3"
        path.write_text(uxd)
        self.assertEqual(load_scan(path).incidence_deg, 1.25)
        path.write_text(uxd.replace("2THETA", "COUPLED"))
        self.assertIsNone(load_scan(path).incidence_deg)
        path = self.root / "film.xrdml"
        path.write_text('<xrdMeasurements><dataPoints><positions axis="Omega" unit="deg">'
                        '<commonPosition>1.8</commonPosition></positions><positions axis="2Theta">'
                        '<listPositions>10 11 12</listPositions></positions><counts>1 2 3</counts>'
                        '</dataPoints></xrdMeasurements>')
        self.assertEqual(load_scan(path).incidence_deg, 1.8)
        path = self.root / "film.raw"
        raw = bytearray(61 + 160 + 64)
        raw[:7] = b"RAW4.00"
        struct.pack_into("<I", raw, 61, 160)
        raw[93:106] = b"Detector Scan"
        struct.pack_into("<ddI", raw, 61 + 72, 10, 1, 3)
        struct.pack_into("<II", raw, 61 + 136, 4, 64)
        struct.pack_into("<II", raw, 221, 50, 64)
        raw[233:238] = b"Theta"
        struct.pack_into("<d", raw, 221 + 56, 1.75)
        path.write_bytes(raw + struct.pack("<3f", 100, 200, 300))
        scan = load_scan(path)
        self.assertEqual(scan.incidence_deg, 1.75)
        np.testing.assert_allclose(scan.angle, [10, 11, 12])
        struct.pack_into("<I", raw, 225, 0)
        path.write_bytes(raw + struct.pack("<3f", 100, 200, 300))
        with self.assertRaises(ValueError):
            load_scan(path)

    def test_xml_and_text_scans(self):
        path = self.root / "scan.brml"
        xml = ("<RawData><DataRoutes><DataRoute><Datum>1,0,10,5,1</Datum>"
               "<Datum>1,1,11,5.5,2</Datum><Datum>1,2,12,6,3</Datum></DataRoute></DataRoutes></RawData>")
        with ZipFile(path, "w") as archive:
            archive.writestr("Experiment0/RawData0.xml", xml)
        np.testing.assert_allclose(load_scan(path).angle, [10, 11, 12])
        with ZipFile(path, "a") as archive:
            archive.writestr("Experiment1/RawData0.xml", xml)
        with self.assertRaises(ValueError):
            load_scan(path)
        for suffix, data in (
            ("xrdml", '<xrdMeasurements xmlns="urn:example"><dataPoints><positions axis="2Theta">'
                      '<startPosition>10</startPosition><endPosition>12</endPosition></positions>'
                      '<counts>1 2 3</counts></dataPoints></xrdMeasurements>'),
            ("uxd", "; scan\n_WL1=1.5406\n_START=10\n_STEPSIZE=1\n_COUNTS\n1 2 3"),
            ("uxd", "_2THETACOUNTS\n10 1\n11 2\n12 3"),
            ("csv", "2theta;I\n10,0;1\n11,0;2\n12,0;3"),
            ("xy", "# angle I\n10 1\n11 2\n12 3"),
        ):
            path = self.root / f"scan.{suffix}"
            path.write_text(data, encoding="utf-8")
            scan = load_scan(path)
            np.testing.assert_allclose(scan.angle, [10, 11, 12])
            np.testing.assert_allclose(scan.intensity, [1, 2, 3])
        for invalid in ("10 1\n12 nan\n13 4", "10 1\n11 2\n10 3"):
            path.write_text(invalid)
            with self.assertRaises(ValueError):
                load_scan(path)

    def test_studio_simulator_from_catalog_to_csv_and_calibrated_image(self):
        app = QApplication.instance() or QApplication([])
        settings = QSettings(str(self.root / "test.ini"), QSettings.Format.IniFormat)
        settings.setValue("diffraction/pdf2", str(self.catalog_path))
        with patch("studio.app.QSettings", return_value=settings):
            studio = Studio(demo=True, initial_scan=False, project=prepare_project(self.root / "demo", "Demo"),
                            ui_language="ru")
        self.addCleanup(studio.close)
        dialog = DiffractionDialog(studio)
        self.addCleanup(dialog.close)
        dialog.show()

        def wait():
            deadline = monotonic() + 20
            while dialog.timer.isActive() and monotonic() < deadline:
                app.processEvents()
                sleep(0.01)
            self.assertFalse(dialog.timer.isActive(), dialog.status.text())

        wait()
        path = self.root / "example.xy"
        np.savetxt(path, np.column_stack(simulated_xrd()))
        dialog.load(path, False)
        wait()
        dialog.calculate.click()
        wait()
        self.assertEqual(dialog.candidates.rowCount(), 2, dialog.status.text())
        for row in (0, 1):
            dialog.candidates.item(row, 0).setCheckState(Qt.CheckState.Checked)
        dialog.fit.click()
        self.assertAlmostEqual(dialog.mixture.mass[0], 0.6, delta=0.005)
        out = self.root / "export.csv"
        with patch("studio.diffraction_dialog.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            dialog.export.click()
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertAlmostEqual(float(rows[-1][-1]), 40, delta=0.5)
        dialog.wave.setValue(1.7)
        self.assertFalse(dialog.export.isEnabled())
        self.assertIsNone(dialog.mixture)
        pixels = simulated_saed()
        path = self.root / "rings.png"
        image = QImage(pixels.data, 401, 401, pixels.strides[0], QImage.Format.Format_Grayscale16)
        self.assertTrue(image.save(str(path)))
        np.testing.assert_array_equal(load_image(path), pixels)
        dialog.load(path, True)
        wait()
        self.assertEqual(dialog.constant.value(), 0)
        dialog.click_mode.setCurrentIndex(1)
        with patch("studio.diffraction_dialog.QInputDialog.getDouble", return_value=(3.2, True)):
            dialog.measure_at(275, 200)
        self.assertEqual(dialog.constant.value(), 240)
        dialog.calculate.click()
        wait()
        self.assertEqual(dialog.measured.rowCount(), 4, dialog.status.text())
        self.assertEqual(dialog.card.number, "01-0001")
        self.assertTrue(dialog.candidates.isColumnHidden(0))
        self.assertEqual(list(dialog.report())[0][-1], "SAED")
