API_VERSION = 2


class Adapter:
    def identify(self):
        return "RFE · учебный вольтметр"

    def configure(self, arguments):
        self.mode = arguments["mode"]
        self.offset = arguments.get("offset", 0.0)

    def acquire(self):
        voltage = 2.5 if self.mode == "dc" else 1.0
        return {"Напряжение, В": voltage + self.offset, "Режим": self.mode}

    def close(self):
        pass
