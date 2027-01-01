import json
import os
from queue import Queue
import sys
from threading import Thread


CLI_COMMANDS = frozenset({"validate", "run", "export", "import-legacy", "import-metadata",
                          "replay-journal", "fit-series", "fit-series-batch"})


class EventOutput:
    MAX_PENDING = 256
    FLUSH_SECONDS = 1.0

    def __init__(self, mode):
        self.mode = mode
        self.stream = sys.stdout
        try:
            self.fd = self.stream.fileno()
        except (AttributeError, OSError, ValueError):
            self.fd = None
        self.closed = False
        self.sequence = 0
        self.dropped = 0
        self.pending = None
        self.writer = None

    def record(self, event, data):
        content = {"schema": 1, "event": event, **data}
        if self.mode == "events":
            self.sequence += 1
            content["seq"] = self.sequence
        return content

    def write(self, record):
        if self.closed:
            return
        try:
            if self.mode == "text":
                fields = " · ".join(f"{key}={value}" for key, value in record.items()
                                    if key not in {"schema", "event"})
                self.stream.write(f"{record['event']} · {fields}\n")
                self.stream.flush()
                return
            line = json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n"
            if self.fd is None:
                self.stream.write(line)
                self.stream.flush()
            else:
                # The event writer may wait for a pipe subscriber. Raw writes keep
                # the Python stdout buffer unlocked if the process has to exit.
                data = line.encode("ascii")
                offset = 0
                while offset < len(data):
                    offset += os.write(self.fd, data[offset:])
        except (OSError, ValueError):
            self.closed = True
            if self.mode == "text" and self.stream is sys.__stdout__ and self.fd is not None:
                try:
                    with open(os.devnull, "w") as sink:
                        os.dup2(sink.fileno(), self.fd)
                except OSError:
                    pass

    def drain(self):
        while not self.closed:
            record, last = self.pending.get()
            self.write(record)
            if last:
                return

    def progress(self, event, **data):
        if self.mode != "events" or self.closed:
            return
        if self.pending is None:
            self.pending = Queue(self.MAX_PENDING + 1)
            self.writer = Thread(target=self.drain, daemon=True, name="studio-stdout")
            self.writer.start()
        record = self.record(event, data)
        if self.pending.qsize() >= self.MAX_PENDING:
            self.dropped += 1
        else:
            self.pending.put_nowait((record, False))

    def finish(self, event, **data):
        if self.mode == "events":
            data["progress_dropped"] = self.dropped
        record = self.record(event, data)
        if self.writer is None:
            self.write(record)
        elif not self.closed:
            self.pending.put_nowait((record, True))
            self.writer.join(self.FLUSH_SECONDS)
