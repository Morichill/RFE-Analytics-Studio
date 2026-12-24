import json
import os
from pathlib import Path
from math import isfinite
from queue import Empty, Queue
import re
import subprocess
from threading import Thread
from time import monotonic

from .model import Device, Result, pause
from .services import observe, settings as service_settings
from .spectrum_processing import DarkFrame, pick_exposure, spectrum_roi, wavelength_profile


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "OLD" / "#SS1-181" / "SDK"
CALIBRATION = SDK.parent / "SS1-181_calibr.txt"
SYNC = {"ПК": 1, "Внешний фронт": 16, "Выходной импульс": 32}


def sdk_directory():
    if configured := os.environ.get("STUDIO_CCD_SDK"):
        return Path(configured).expanduser().resolve()
    if managed := os.environ.get("STUDIO_DATA"):
        candidate = Path(managed) / "sdk" / "S-100"
        if candidate.is_dir():
            return candidate.resolve()
    return SDK


def wavelengths(path):
    rows = {}
    with Path(path).open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            parts = line.replace(",", ".").split()
            if len(parts) >= 2 and parts[0].isdigit():
                rows[int(parts[0])] = float(parts[1])
    result = [rows.get(index) for index in range(len(rows))]
    if not result or any(value is None or not isfinite(value) for value in result):
        raise ValueError(f"Файл калибровки должен содержать все каналы от нуля: {path}")
    return result


def spectrum_result(x, y, axis, args):
    peak = max(range(len(y)), key=y.__getitem__)
    return Result(
        {"Пик": x[peak], "Интенсивность": y[peak], "Экспозиция": args["exposure_ms"],
         "Кадры": args["averages"]},
        {"Пик": "нм" if axis != "Канал" else "канал", "Интенсивность": "отсч.",
         "Экспозиция": "мс"},
        x, y, axis, "Интенсивность, отсч.",
    )


def spectrum_temperature(args):
    raw = args.get("temperature", "").strip()
    value = float(raw.replace(",", ".")) if raw else None
    if value is not None and (not isfinite(value) or not -100 <= value <= 150):
        raise ValueError("Введите температуру в °C или оставьте поле пустым")
    return value


def apply_dark_file(device, action, args, data):
    file = args.get("dark_file", "").strip()
    if not file or action != "background" and args.get("subtract") != "Вкл":
        return data, {}
    serial = device.address.split("::")[-1]
    exposure = args["exposure_ms"]
    temperature = spectrum_temperature(args)
    if action == "background":
        frame = DarkFrame.create(serial, exposure, temperature, data)
        frame.save(file)
        return data, {"Эталонный фон": file, "Фон записан": frame.time, "Температура фона": frame.temperature}
    frame = DarkFrame.load(file)
    adjusted = frame.subtract(serial, exposure, temperature, args.get("temperature_window", 2), data)
    return adjusted, {"Эталонный фон": file, "Фон записан": frame.time,
                      "Температура фона": frame.temperature, "Фон повторно использован": True}


def apply_background(backgrounds, device, action, args, data):
    key = device.address, args["exposure_ms"]
    if action == "background":
        backgrounds[key] = data
    elif args["subtract"] == "Вкл":
        background = backgrounds.get(key)
        if background is None or len(background) != len(data):
            raise ValueError("Сначала зарегистрируйте фон этого прибора при той же экспозиции")
        return [signal - dark for signal, dark in zip(data, background, strict=True)]
    return data


class SpectrumBridge:
    def __init__(self):
        self.process = None
        self.backgrounds = {}

    def start(self):
        if os.name != "nt":
            raise RuntimeError("SDK спектрометра поддерживает Windows")
        sdk = sdk_directory()
        if not (sdk / "CCDUSBDCOM01.dll").is_file():
            raise RuntimeError("Укажите папку CCD SDK через STUDIO_CCD_SDK или поместите SDK в Data/sdk/S-100")
        windows = Path(os.environ["SystemRoot"])
        powershell = windows / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
        if not powershell.is_file():
            powershell = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.process = subprocess.Popen(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
             "& $env:RFE_CCD_BRIDGE"],
            cwd=sdk, env={**os.environ, "STUDIO_CCD_SDK": str(sdk), "RFE_CCD_BRIDGE": str(ROOT / "ccd_bridge.ps1")},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.lines = Queue()
        Thread(target=self.read_lines, args=(self.process.stdout, self.lines), daemon=True).start()

    @staticmethod
    def read_lines(stream, lines):
        for line in stream:
            lines.put(line)
        lines.put(None)

    def call(self, operation, *, timeout=None, cancel=None, **options):
        timeout = service_settings().camera_overhead if timeout is None else timeout
        resource = f"CCD::{options.get('device', 'SDK')}"
        with observe(resource, operation, timeout):
            return self.request(operation, timeout, cancel, options)

    def request(self, operation, timeout, cancel, options):
        if self.process is None or self.process.poll() is not None:
            self.close()
            self.start()
        try:
            self.process.stdin.write(json.dumps({"op": operation, **options}) + "\n")
            self.process.stdin.flush()
            end = monotonic() + timeout
            while monotonic() < end:
                if cancel is not None:
                    pause(cancel)
                try:
                    line = self.lines.get(timeout=0.1)
                except Empty:
                    continue
                if line is None:
                    raise RuntimeError("Процесс SDK S-100 завершился")
                if line.startswith("RFE_ERROR "):
                    raise RuntimeError(line.removeprefix("RFE_ERROR ").strip())
                if line.startswith("RFE_OK "):
                    return json.loads(line.removeprefix("RFE_OK "))
            raise TimeoutError("SDK S-100 не ответил вовремя")
        except Exception:
            self.close(force=True)
            raise

    def discover(self):
        devices = []
        for row in self.call("scan"):
            serial_or_id = row["serial"] or row["id"]
            identity = row["identity"]
            if not row["serial"] or not re.match(r"SS\d", row["serial"], flags=re.I):
                identity = f"CCD SDK · {identity}"
            devices.append(Device("s100", f"CCD::{serial_or_id}", identity, "ccd"))
        return devices

    def capture(self, device, action, args, cancel):
        if action == "auto_exposure":
            if args["sync"] != "ПК":
                raise ValueError("Подбор экспозиции требует запуск от ПК")
            return pick_exposure(lambda exposure: self.capture(
                device, "capture", {**args, "exposure_ms": exposure, "subtract": "Выкл", "roi": "", "averages": 1}, cancel),
                args["exposure_min"], args["exposure_max"], args["peak_target"], args["noise_floor"])
        serial_or_id = device.address.split("::")[-1]
        exposure = args["exposure_ms"]
        calibration = None
        metadata, calibration_range = {}, None
        if action == "arm":
            args = {**args, "sync": "Внешний фронт"}
        temperature = spectrum_temperature(args)
        if args["x_axis"] == "нм":
            path = args["calibration"].strip()
            if not path and re.sub(r"[^A-Z0-9]", "", serial_or_id.upper()) not in {"SS1181", "181"}:
                raise ValueError("Для этого S-100 укажите файл калибровки или выберите ось «канал»")
            calibration, details, calibration_range = wavelength_profile(path or CALIBRATION, serial_or_id, wavelengths)
            metadata.update(details)
        if args.get("subtract") == "Вкл" and not args.get("dark_file") and (device.address, exposure) not in self.backgrounds:
            raise ValueError("Сначала зарегистрируйте фон этого прибора при той же экспозиции")
        counts = None
        for _ in range(args["averages"]):
            pause(cancel)
            try:
                data = self.call(
                    "capture", timeout=(args["trigger_timeout"] if action == "arm"
                                        else service_settings().camera_overhead) + exposure / 1000, cancel=cancel,
                    device=serial_or_id, exposure=exposure, sync=SYNC[args["sync"]],
                )
            except TimeoutError as error:
                if action == "arm":
                    raise TimeoutError("S-100 · внешний запуск не подтверждён до тайм-аута, кадр отсутствует") from error
                raise
            if not data:
                raise RuntimeError("Спектрометр вернул пустой кадр")
            if counts is None:
                counts = [0] * len(data)
            counts = [total + sample for total, sample in zip(counts, data, strict=True)]
        y = [value / args["averages"] for value in counts]
        if calibration is not None and len(calibration) != len(y):
            raise ValueError("Калибровка не соответствует числу каналов кадра")
        if args.get("dark_file"):
            y, details = apply_dark_file(device, action, args, y)
            metadata.update(details)
        else:
            y = apply_background(self.backgrounds, device, action, args, y)
        x = calibration if calibration is not None else list(range(len(y)))
        result = spectrum_result(x, y, "λ, нм" if calibration is not None else "Канал", args)
        if action == "arm":
            metadata.update({"Режим": "Внешний фронт", "Статус запуска": "Кадр получен"})
        if temperature is not None:
            metadata["Температура оператора"] = temperature
            result.units["Температура оператора"] = "°"
        result.values.update(metadata)
        if args.get("roi"):
            result.values.update(spectrum_roi(x, y, args["roi"], calibration_range))
            coordinate = "нм" if calibration is not None else "канал"
            result.units.update({"Пик в окне": coordinate, "Высота пика": "отсч.", "Интеграл в окне": f"отсч.×{coordinate}"})
        return result

    def close(self, *, force=False):
        if self.process is None:
            return
        process, self.process = self.process, None
        limit = service_settings().cleanup_seconds
        if force and process.poll() is None:
            process.kill()
        process.stdin.close()
        try:
            process.wait(timeout=limit if force else min(0.4, limit))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=limit)
        process.stdout.close()
