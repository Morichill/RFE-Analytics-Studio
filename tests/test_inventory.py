from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from studio.experiment import Step
from studio.inventory import Inventory, correlate, group_usb, parse_usb
from studio.model import Device
from studio.profiles import DeviceProfiles


def usb_row(vendor="5345", product="1235", serial="00000001", **changes):
    row = {
        "instance_id": f"USB\\VID_{vendor}&PID_{product}\\{serial}",
        "reported_name": "ODP3063", "container": "usb-container", "problem": 0,
    }
    return {**row, **changes}


class InventoryTests(unittest.TestCase):
    def test_device_classification_does_not_infer_exact_model_from_family(self):
        owon = parse_usb(usb_row(problem=28))
        gw = parse_usb(usb_row("2184", "005F", "TESTGWUSB", reported_name="LCR Meter Virtual COM Port", problem=28))
        rigol = parse_usb(usb_row("1AB1", "8805", "TESTSCOPE0001", reported_name="DS1000Z Series", device_class="WPD"))
        self.assertEqual((owon.model, owon.state), ("OWON ODP3063", "driver_missing"))
        self.assertEqual((gw.expected_model, gw.confidence), ("GW Instek LCR-76100", "family"))
        self.assertEqual((rigol.state, rigol.model), ("mtp", "Rigol · DS1000Z Series"))
        self.assertIsNone(parse_usb(usb_row("10C4", "EA60", reported_name="CP210x USB to UART Bridge")))

    def test_container_deduplicates_interfaces_but_not_identical_serials_on_two_devices(self):
        left = usb_row()
        child = usb_row(instance_id="USB\\VID_5345&PID_1235&MI_00\\8&1&0&00", reported_name="ODP3063")
        right = usb_row(container="different-container")
        self.assertEqual(len(group_usb([left, child])), 1)
        detected = group_usb([left, right])
        endpoint = Device("owon", "USB0::0x5345::0x1235::00000001::INSTR", "OWON,ODP3063,00000001,1", "visa")
        self.assertEqual([item.state for item in correlate(detected, [endpoint], {})], ["visible", "visible"])

    def test_cypress_boot_interface_is_not_a_ready_spectrometer(self):
        boot = parse_usb(usb_row("0547", "2131", "6&1&0&4",
                                 reported_name="Cypress USB Generic Driver EEPROM Missing"))
        self.assertEqual((boot.kind, boot.confidence, boot.state), ("s100", "family", "ccd_boot"))
        self.assertIsNone(parse_usb(usb_row("0547", "2131", reported_name="Cypress board")))

    def test_serial_correlates_com_metadata_and_keeps_stable_binding(self):
        physical = parse_usb(usb_row("2184", "005F", "TESTGWUSB", reported_name="LCR Meter Virtual COM Port"))
        gw = Device("gw", "COM5", "LCR-76100", "serial")
        ports = {"COM5": SimpleNamespace(serial_number="TESTGWUSB", vid=0x2184, pid=0x005F)}
        linked, = correlate([physical], [gw], ports)
        self.assertEqual(linked.endpoint, "COM5")
        with TemporaryDirectory() as folder:
            profiles = DeviceProfiles(Path(folder) / "devices.sqlite3")
            profiles.change(linked.key, alias="Рабочий LCR")
            first = profiles.decorate(Inventory("2026-01-01", [linked], [gw], []), record=True)
            stable = first.ready[0].stable_id
            moved = Device("gw", "COM11", "LCR-76100", "serial")
            updated, = correlate([physical], [moved], {"COM11": ports["COM5"]})
            later = profiles.decorate(Inventory("2026-01-02", [updated], [moved], []), record=True)
            self.assertEqual(Step("gw", "measure", {}, stable).bind(later.ready).address, "COM11")
            self.assertEqual(later.ready[0].alias, "Рабочий LCR")
            self.assertEqual(len(profiles.history(linked.key, "2026-01-02", "2026-01-02")), 1)

    def test_operator_confirmation_preserves_transport_state(self):
        item = parse_usb(usb_row("1AB1", "8805", "TESTSCOPE0001", reported_name="DS1000Z Series", device_class="WPD"))
        with TemporaryDirectory() as folder:
            profiles = DeviceProfiles(Path(folder) / "devices.sqlite3")
            profiles.change(item.key, alias="Осциллограф", model="DS1202Z-E", basis="Шильдик")
            with self.assertRaises(ValueError):
                profiles.change("another", alias="ОСЦИЛЛОГРАФ")
            report = profiles.decorate(Inventory("2026-12-23", [item], [], []), record=True)
            self.assertEqual(report.usb[0].model, "DS1202Z-E")
            self.assertEqual(report.usb[0].state, "mtp")
            self.assertFalse(report.ready)
            profiles.decorate(Inventory("2026-12-24", [], [], []), record=True)
            self.assertEqual(profiles.history(item.key)[0][2], "Отключение")
