API_VERSION = 1


class Adapter:
    def identify(self):
        return "Учебный виртуальный термометр"

    def configure(self, arguments):
        self.zero = arguments["zero"]

    def acquire(self):
        return {"Температура, °C": 23.5 + self.zero}

    def close(self):
        pass
