from dataclasses import dataclass
from threading import Event

from .experiment import Recipe, Step, run_recipe
from .planning import RunMetadata
from .simulator import Simulator


@dataclass(frozen=True)
class LearningExample:
    title: str
    instruction: str
    repeats: int
    readings: tuple

    def recipe(self):
        steps = tuple(Step(kind, action, dict(args), target=f"DEMO::{kind.upper()}")
                      for kind, action, args in self.readings)
        return Recipe(self.title, self.repeats, steps, metadata=RunMetadata(notes=self.instruction)).normalized()


EXAMPLES = {
    "bench": LearningExample(
        "Электрический стенд", "Сравните показания GW Instek, OWON и Rigol в таблице архива.", 3, (
            ("gw", "measure", {}),
            ("owon", "measure", {"channel": 1}),
            ("rigol", "measure", {"channel": 1}),
        )),
    "scope": LearningExample(
        "Два канала осциллографа", "Откройте обе осциллограммы в лаборатории и совместите их по времени.", 2, (
            ("rigol", "capture", {"channel": 1}),
            ("rigol", "capture", {"channel": 2}),
        )),
    "optics": LearningExample(
        "Спектр S-100", "Найдите пики спектра S-100 на шкале каналов и сравните два цикла.", 2, (
            ("s100", "capture", {"x_axis": "канал"}),
        )),
}


def run_example(example, archive, cancel=None):
    simulator = Simulator(delay_scale=0)
    devices, _ = simulator.discover(())
    state, detail, directory = run_recipe(example.recipe(), devices, simulator, archive / "demo",
                                          cancel if cancel is not None else Event(), lambda *_: None)
    if state != "completed":
        raise ValueError(f"{state} · {detail} · {directory}")
    return directory
