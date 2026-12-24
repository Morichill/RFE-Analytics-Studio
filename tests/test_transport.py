from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from studio.instruments import SerialScpi, binary_block, open_serial
from studio.resource_lock import resource_lease
from studio.transport import SerialProfile, parse_address


class TransportTests(unittest.TestCase):
    def test_com_profile_is_passed_to_serial_driver(self):
        endpoint, profile = parse_address("com7@115200,7,E,2,2.5")
        self.assertEqual(endpoint, "COM7")
        with patch("studio.instruments.serial.Serial") as constructor:
            port = open_serial(endpoint, 9600, 0.3, profile)
        constructor.assert_called_once_with(baudrate=115200, bytesize=7, parity="E", stopbits=2,
                                            timeout=2.5, write_timeout=2.5)
        self.assertEqual(port.port, "COM7")
        port.open.assert_called_once()

    def test_serial_profile_validates_limits(self):
        self.assertEqual(parse_address("COM5@9600"), ("COM5", SerialProfile(9600)))
        for address in ("COM5@0", "COM5@9600,9,N,1,1", "COM5@9600,8,N,1.5,1", "COM5@9600,8,N,1,nan"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                parse_address(address)

    def test_linux_serial_paths_preserve_case_and_options(self):
        self.assertEqual(parse_address("/dev/ttyUSB0"), ("/dev/ttyUSB0", None))
        address = "/dev/serial/by-id/usb-Sample_Adapter"
        self.assertEqual(parse_address(f"{address}@115200"), (address, SerialProfile(115200)))

    def test_network_endpoints(self):
        self.assertEqual(parse_address("tcp://192.168.1.50:5025"), ("TCPIP0::192.168.1.50::5025::SOCKET", None))
        self.assertEqual(parse_address("vxi11://rigol/inst0"), ("TCPIP0::rigol::inst0::INSTR", None))
        self.assertEqual(parse_address("hislip://rigol"), ("TCPIP0::rigol::hislip0::INSTR", None))
        for address in ("tcp://192.168.1.50:99999", "tcp://999.1.1.1:5025", "vxi11://[::1]",
                        "tcp://user@192.168.1.50:5025", "ftp://example.com"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                parse_address(address)

    def test_scpi_configured_terminator_and_partial_reply(self):
        serial = Mock(port="COM4")
        _, profile = parse_address("COM4@9600,8,N,1,1.5,CR,CRLF")
        scpi = SerialScpi(serial, profile)
        serial.read_until.side_effect = [b"*IDN?\r", b"LCR-76100\r", b"unfinished"]
        self.assertEqual(scpi.query("*IDN?"), "LCR-76100")
        serial.write.assert_called_once_with(b"*IDN?\r\n")
        self.assertEqual(scpi.response_bytes, len(b"*IDN?\rLCR-76100\r"))
        with self.assertRaises(TimeoutError):
            scpi.query("FETC?")

    def test_truncated_binary_block_is_rejected(self):
        scope = Mock(read_termination="\n")
        scope.read_bytes.side_effect = [b"#1", b"4", b"\x05\n"]
        with self.assertRaisesRegex(ValueError, "неполный"):
            binary_block(scope, ":WAV:DATA?", newline=True)
        self.assertEqual(scope.read_termination, "\n")

    def test_lock_identifies_owner_across_application_processes(self):
        code = (
            "from studio.resource_lock import resource_lease,ResourceBusy\n"
            "from pathlib import Path\n"
            "import sys\n"
            "try:\n"
            " with resource_lease('com99','Другой процесс',Path(sys.argv[1])): print('acquired')\n"
            "except ResourceBusy as error: print(error)\n"
        )
        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            with resource_lease("COM99", "Первый процесс", path):
                result = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(path)],
                                        capture_output=True, encoding="utf-8", timeout=10, check=True)
                self.assertIn("Первый процесс", result.stdout)
            result = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(path)],
                                    capture_output=True, encoding="utf-8", timeout=10, check=True)
            self.assertEqual(result.stdout.strip(), "acquired")
