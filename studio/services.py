from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
import sys
from threading import Lock, get_ident
from time import monotonic
import traceback


@dataclass(frozen=True)
class ServiceSettings:
    io_seconds: float = 2.0
    cleanup_seconds: float = 2.0
    camera_overhead: float = 10.0

    def normalized(self):
        bounds = ((self.io_seconds, 0.1, 120), (self.cleanup_seconds, 0.1, 20), (self.camera_overhead, 0.1, 120))
        if any(type(value) not in (int, float) or not low <= value <= high for value, low, high in bounds):
            raise ValueError("Тайм-аут I/O и камеры — 0,1–120 с, очистки — 0,1–20 с")
        return self


active_monitor = ContextVar("active_service_monitor", default=None)
exchange_trace = None


def settings():
    monitor = active_monitor.get()
    return monitor.settings if monitor else ServiceSettings()


class ServiceMonitor:
    def __init__(self, options):
        self.settings = options.normalized()
        self.lock = Lock()
        self.current = {}
        self.notices = []

    @contextmanager
    def activated(self):
        token = active_monitor.set(self)
        try:
            yield
        finally:
            active_monitor.reset(token)

    @contextmanager
    def operation(self, resource, action, limit):
        thread = get_ident()
        item = {"resource": resource, "action": action, "start": monotonic(), "limit_s": limit, "noticed": False}
        with self.lock:
            previous = self.current.get(thread)
            self.current[thread] = item
        try:
            yield
        except Exception as error:
            elapsed = monotonic() - item["start"]
            if isinstance(error, TimeoutError) or elapsed >= limit:
                context = traceback.extract_tb(error.__traceback__)
                with self.lock:
                    self.notices.append(self.diagnostic(item, elapsed, context, type(error).__name__))
            raise
        finally:
            with self.lock:
                if previous is None:
                    self.current.pop(thread, None)
                else:
                    self.current[thread] = previous

    @staticmethod
    def diagnostic(item, elapsed, stack, state):
        return {"resource": item["resource"], "operation": item["action"], "elapsed_s": round(elapsed, 3),
                "limit_s": item["limit_s"], "status": state,
                "stack": [f"{frame.filename}:{frame.lineno} · {frame.name}" for frame in stack[-12:]]}

    def snapshot(self):
        with self.lock:
            current = []
            for thread, item in self.current.items():
                elapsed = monotonic() - item["start"]
                if elapsed >= item["limit_s"] and not item["noticed"]:
                    frame = sys._current_frames().get(thread)
                    stack = traceback.extract_stack(frame) if frame else []
                    self.notices.append(self.diagnostic(item, elapsed, stack, "задержка"))
                    item["noticed"] = True
                current.append({key: value for key, value in item.items() if key != "start"} | {"elapsed_s": elapsed})
            return current, tuple(self.notices[-20:])

    def drain(self):
        with self.lock:
            entries = tuple(self.notices)
            self.notices.clear()
            return entries


def observe(resource, action, limit=None):
    monitor = active_monitor.get()
    return monitor.operation(resource, action, limit if limit is not None else monitor.settings.io_seconds) if monitor else nullcontext()


@contextmanager
def record_exchange(operation, request):
    trace = exchange_trace
    reply = []
    if trace is None:
        yield reply
        return
    from .model import Cancelled
    from .protocol_trace import trace_frame

    status = "completed"
    try:
        yield reply
    except Cancelled:
        status = "cancelled"
        raise
    except Exception:
        status = "failed"
        raise
    finally:
        trace.write(trace_frame(operation, request, reply[0] if reply else None, status))


class ObservedConnection:
    def __init__(self, connection, address):
        object.__setattr__(self, "connection", connection)
        object.__setattr__(self, "address", address)

    def __getattr__(self, name):
        attribute = getattr(self.connection, name)
        if not callable(attribute) or name not in ("read", "write", "query", "receive", "read_bytes", "read_raw", "flush"):
            return attribute

        def call(*args, **kwargs):
            request = args[0] if args else kwargs.get("message", kwargs.get("cmd", kwargs.get("data")))
            with observe(self.address, name), record_exchange(name, request) as frame:
                reply = attribute(*args, **kwargs)
                frame.append(reply)
                return reply

        return call

    def __setattr__(self, name, value):
        setattr(self.connection, name, value)
