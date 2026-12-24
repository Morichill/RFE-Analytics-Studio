from dataclasses import dataclass

from .flow import READ_ONLY


@dataclass(frozen=True)
class ParallelGroup:
    steps: tuple[str, ...]
    staged: bool = False

    def normalized(self, by_id):
        if not isinstance(self.steps, (tuple, list)) or not 2 <= len(self.steps) <= 8:
            raise ValueError("Параллельная группа содержит от 2 до 8 шагов")
        if type(self.staged) is not bool:
            raise ValueError("Некорректная настройка подготовки группы")
        try:
            members = sorted((by_id[identity] for identity in self.steps), key=lambda pair: pair[0])
        except KeyError as error:
            raise ValueError("Один из шагов параллельной группы отсутствует") from error
        rows = [row for row, _ in members]
        if rows != list(range(rows[0], rows[0] + len(rows))):
            raise ValueError("Шаги параллельной группы должны идти подряд")
        for row, step in members:
            if not step.enabled or (step.kind, step.action) not in READ_ONLY or step.monitor or step.retry or step.sources:
                raise ValueError(f"Шаг {row} · в группу допускается независимое одиночное чтение")
        return ParallelGroup(tuple(step.id for _, step in members), self.staged), tuple(rows)


def compile_groups(entries, steps, flow=(), bound=None):
    if not isinstance(entries, (tuple, list)) or len(entries) > 100:
        raise ValueError("Допустимо до 100 параллельных групп")
    by_id = {step.id: (row, step) for row, step in enumerate(steps, 1) if step.id}
    try:
        regions = [(by_id[block.first][0], by_id[block.last][0]) for block in flow]
    except KeyError as error:
        raise ValueError("Шаг, на который ссылается блок управления, отсутствует") from error
    normalized, groups, used = [], {}, set()
    for group in entries:
        if not isinstance(group, ParallelGroup):
            raise ValueError("Некорректная запись параллельной группы")
        group, rows = group.normalized(by_id)
        if used.intersection(rows):
            raise ValueError("Шаг включён в несколько параллельных групп")
        if any(rows[0] <= last and first <= rows[-1] for first, last in regions):
            raise ValueError("Параллельная группа пересекается с условием или вложенным циклом")
        if bound is not None:
            devices = [bound[row - 1] for row in rows]
            resources = [device.stable_id or device.address.upper() for device in devices]
            if len(set(resources)) != len(resources):
                raise ValueError(f"Шаги {rows[0]}–{rows[-1]} используют один ресурс")
        used.update(rows)
        normalized.append(group)
        groups[rows[0]] = group, rows
    return tuple(normalized), groups
