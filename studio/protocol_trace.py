import json
from pathlib import Path
from threading import Lock

from .model import ACTIONS
from .support import timestamp
from .support_package import SAFE_TIME, safe_text


TRACE_LIMIT = 2 * 1024 * 1024
BINARY_LIMIT = 64 * 1024
DIRECTIONS = {"query": "tx+rx", "write": "tx", "read": "rx", "receive": "rx",
              "read_bytes": "rx", "read_raw": "rx", "flush": "local", "simulate": "local"}
STATES = {"completed", "failed", "cancelled"}
COMMANDS = frozenset("""
    *IDN? *TRG APP:CURR? APP:VOLT? CHAN:OUTP:ALL CHAN:OUTP:ALL? CURR CURR? FETC? FREQ FREQ?
    FUNC FUNC? IDN? INST:NSEL INST:NSEL? LEV:VOLT LEV:VOLT? OUTP:MODE? OUTP:PARA? OUTP:SER?
    MEAS:VOLT:ALL? MEAS:CURR:ALL? SYST:RES? TRIG:SOUR TRIG:SOUR? CORR:OPEN CORR:SHOR
    CORR:OPEN:STAT? CORR:SHOR:STAT? :RUN :SING :STOP :TRIG:STAT? :CHAN1:DISP? :CHAN2:DISP?
    :CHAN1:SCAL :CHAN2:SCAL :CHAN1:SCAL? :CHAN2:SCAL? :TIM:SCAL :TIM:SCAL?
    :TIM:MAIN:SCAL :TIM:MAIN:SCAL? :MEAS:ITEM? :MEAS:FREQ? :MEAS:VPP?
    :WAV:PRE? :WAV:STAR? :WAV:STOP? :WAV:FORM :WAV:POIN:MODE :WAV:STAR
    :WAV:STOP :WAV:MODE :WAV:SOUR :WAV:DATA? VOLT VOLT?
    :TRIG:MODE :TRIG:MODE? :TRIG:EDGE:SOUR :TRIG:EDGE:SOUR? :TRIG:EDGE:SLOP :TRIG:EDGE:SLOP?
    :TRIG:EDGE:LEV :TRIG:EDGE:LEV? :TRIG:SWE :TRIG:SWE?
""".split())
DEMO_COMMANDS = frozenset(f"{kind}.{action}" for kind, actions in ACTIONS.items() for action in actions)
HIDDEN = "[скрыто]"


def sanitize_trace(record):
    operation = record.get("operation")
    if not isinstance(operation, str) or operation not in DIRECTIONS:
        raise ValueError
    command = record.get("command")
    valid_commands = DEMO_COMMANDS if operation == "simulate" else COMMANDS
    if not isinstance(command, str) or command not in valid_commands:
        command = HIDDEN
    length = record.get("response_size")
    length = length if type(length) is int and length >= 0 else None
    status = record.get("status")
    return {"time": safe_text(record.get("time"), SAFE_TIME), "operation": operation,
            "direction": DIRECTIONS[operation], "command": command,
            "request_type": "binary" if record.get("request_type") == "binary" else None,
            "response_size": length,
            "binary_summary": bool(record.get("binary_summary") is True and length is not None and length > BINARY_LIMIT),
            "status": status if isinstance(status, str) and status in STATES else None}


def trace_frame(action, request, reply, status):
    binary = isinstance(reply, (bytes, bytearray, memoryview))
    length = (reply.nbytes if isinstance(reply, memoryview) else len(reply)) if binary else None
    if isinstance(reply, str):
        length = len(reply.encode("utf-8", errors="replace"))
    command = request.split(maxsplit=1)[0].upper() if isinstance(request, str) and request.strip() else None
    if action == "simulate":
        command = request
    return {"operation": action, "command": command,
            "request_type": "binary" if isinstance(request, (bytes, bytearray, memoryview)) else None,
            "response_size": length, "binary_summary": binary and length > BINARY_LIMIT, "status": status}


class ExchangeTrace:
    def __init__(self, path, limit=TRACE_LIMIT):
        self.path = Path(path)
        self.previous = self.path.with_suffix(".previous.jsonl")
        self.limit = limit
        self.lock = Lock()
        self.issue = False

    def write(self, entry):
        row = sanitize_trace({"time": timestamp(), **entry})
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            try:
                if len(data) > self.limit:
                    raise ValueError
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.is_file() and self.path.stat().st_size + len(data) > self.limit:
                    self.path.replace(self.previous)
                with self.path.open("ab") as stream:
                    stream.write(data)
                self.issue = False
            except (OSError, ValueError):
                self.issue = True

    def snapshot(self):
        rows = []
        unavailable = []
        with self.lock:
            for path in (self.previous, self.path):
                try:
                    with path.open("rb") as stream:
                        data = stream.read(self.limit + 1)
                    if len(data) > self.limit:
                        raise ValueError
                except FileNotFoundError:
                    continue
                except (OSError, ValueError):
                    unavailable.append(path.name)
                    continue
                for line in data.splitlines()[-200:]:
                    try:
                        rows.append(sanitize_trace(json.loads(line)))
                    except (ValueError, AttributeError, RecursionError):
                        unavailable.append(path.name)
            return rows[-200:], sorted(set(unavailable)), self.issue
