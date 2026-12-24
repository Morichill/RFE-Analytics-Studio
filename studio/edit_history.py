from dataclasses import dataclass


@dataclass(frozen=True)
class EditState:
    steps: tuple
    cycle_table: tuple
    selected: tuple[int, ...]


class EditHistory:
    def __init__(self, maximum=100):
        self.maximum = maximum
        self.previous = []
        self.next = []

    def record(self, state):
        self.previous.append(state)
        if len(self.previous) > self.maximum:
            del self.previous[0]
        self.next.clear()

    def undo(self, current):
        if not self.previous:
            return None
        self.next.append(current)
        return self.previous.pop()

    def redo(self, current):
        if not self.next:
            return None
        self.previous.append(current)
        return self.next.pop()

    def clear(self):
        self.previous.clear()
        self.next.clear()
