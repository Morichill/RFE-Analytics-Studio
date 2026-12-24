from decimal import Decimal

from .experiment import Step
from .planning import Limit


def sequence(text):
    steps = []
    seen = set()
    for row in text.splitlines():
        if not row.strip():
            continue
        fields = row.split()
        if len(fields) != 4:
            raise ValueError("Для каждой строки укажите канал, напряжение, ток и паузу после включения")
        channel, voltage, current, delay = fields
        channel = int(channel)
        if channel in seen:
            raise ValueError(f"Канал {channel} указан повторно")
        seen.add(channel)
        steps.extend((Step("owon", "set", {"channel": channel, "volts": voltage, "amps": current}),
                      Step("owon", "output_on", {"channel": channel}),
                      Step("wait", "wait", {"seconds": delay})))
    if not steps:
        raise ValueError("Добавьте хотя бы один канал")
    return tuple(step.normalized() for step in steps)


def ramp(text):
    fields = text.split()
    if len(fields) != 6:
        raise ValueError("Укажите канал, начальное и конечное напряжение, шаг, ток и интервал")
    raw_channel, raw_first, raw_last, raw_increment, current, delay = fields
    channel = int(raw_channel)
    if channel not in (1, 2, 3):
        raise ValueError("Номер канала должен быть от 1 до 3")
    first, last, increment = (Decimal(item.replace(",", ".")) for item in (raw_first, raw_last, raw_increment))
    if (not all(value.is_finite() and value % Decimal("0.001") == 0 for value in (first, last, increment))
            or first == last or increment <= 0):
        raise ValueError("Шаг и границы напряжения задаются с разрешением 0,001 В")
    if not all(0 <= value <= (6 if channel == 3 else 30) for value in (first, last)):
        raise ValueError("Границы напряжения выходят за диапазон канала")
    count = int(abs(last - first) // increment) + 1
    if count > 200:
        raise ValueError("Профиль допускает до 200 точек")
    direction = 1 if first < last else -1
    values = [first + direction * increment * index for index in range(count)]
    if values[-1] != last:
        values.append(last)
    if len(values) > 200:
        raise ValueError("Профиль допускает до 200 точек")
    current_limit = float(current.replace(",", "."))
    if current_limit <= 0.002:
        raise ValueError("Для контроля запаса по току задайте предел больше 2 мА")
    steps = []
    for voltage in values:
        steps.append(Step("owon", "set", {"channel": channel, "volts": float(voltage), "amps": current}))
        if len(steps) == 1:
            steps.append(Step("owon", "output_on", {"channel": channel}))
        steps.append(Step("wait", "wait", {"seconds": delay}))
        steps.append(Step("owon", "power", {"channel": channel}, limit=Limit("Запас по току", minimum=0.002)))
    return tuple(step.normalized() for step in steps)
