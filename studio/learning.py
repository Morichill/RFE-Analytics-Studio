from dataclasses import dataclass
import json


@dataclass(frozen=True)
class Lesson:
    key: str
    title: str
    goal: str
    hint: str
    page: str


@dataclass(frozen=True)
class Route:
    title: str
    lessons: tuple[Lesson, ...]


ROUTES = {
    "first-run": Route("Первый прогон", (
        Lesson("devices", "Подключения", "Найдите виртуальные приборы.",
               "В разделе «Подключения» нажмите кнопку опроса и дождитесь появления виртуальных приборов.", "devices"),
        Lesson("capture", "Осциллограмма", "Получите трассу Rigol с виртуального входа.",
               "На панели Rigol выберите осциллограмму CH1 и выполните чтение.", "rigol"),
        Lesson("run", "Эксперимент", "Завершите демонстрационный эксперимент.",
               "На рабочем столе загрузите демо-сценарий, затем запустите его в разделе «Эксперимент».", "bench"),
        Lesson("archive", "Результаты", "Откройте числовой ряд виртуального прогона.",
               "Выберите в архиве демонстрационный прогон, прибор и ряд.", "results"),
    )),
    "reference": Route("Сравнение с эталоном", (
        Lesson("trace", "Трасса модели", "Откройте виртуальный ряд с осью X.",
               "Выберите осциллограмму или спектр из демо-прогона. Для упражнения можно выполнить демо-сценарий дважды.", "results"),
        Lesson("fit", "Сопоставление", "Постройте сравнение в общей области измерений.",
               "Выберите второй прогон и нажмите «Сравнить синтетику и опыт». Для двух демо-прогонов разрешите виртуальный эталон.", "results"),
        Lesson("report", "Отчёт", "Сохраните метрики, границы и допущения сравнения.",
               "В окне сравнения проверьте число точек за пределами общей области и сохраните отчёт JSON.", "results"),
    )),
}


class LearningProgress:
    KEY = "learning_progress"

    def __init__(self, settings):
        self.settings = settings
        self.current = "first-run"
        self.completed = {}
        self.issue = ""
        if not settings.contains(self.KEY):
            route = ROUTES[self.current]
            count = max(0, min(len(route.lessons), settings.value("tutorial_index", 0, type=int)))
            self.completed[self.current] = [lesson.key for lesson in route.lessons[:count]]
            return
        try:
            data = json.loads(settings.value(self.KEY, "", type=str))
            if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
                raise ValueError
            current, completed = data.get("route"), data.get("completed")
            if not isinstance(current, str) or current not in ROUTES or not isinstance(completed, dict):
                raise ValueError
            for name, keys in completed.items():
                if name not in ROUTES or not isinstance(keys, list):
                    raise ValueError
                expected = [lesson.key for lesson in ROUTES[name].lessons[:len(keys)]]
                if keys != expected:
                    raise ValueError
            self.current, self.completed = current, completed
        except (ValueError, TypeError):
            self.issue = "Прогресс повреждён. Маршрут открыт с первого задания."

    @property
    def count(self):
        return len(self.completed.get(self.current, ()))

    @property
    def lesson(self):
        lessons = ROUTES[self.current].lessons
        return lessons[self.count] if self.count < len(lessons) else None

    def save(self):
        self.settings.setValue(self.KEY, json.dumps({"schema": 1, "route": self.current, "completed": self.completed}))
        self.settings.sync()
        self.issue = ""

    def select(self, route):
        if route not in ROUTES:
            raise ValueError("Неизвестный учебный маршрут")
        if route != self.current:
            self.current = route
            self.save()

    def complete(self, key):
        if self.lesson is None or self.lesson.key != key:
            return False
        self.completed.setdefault(self.current, []).append(key)
        self.save()
        return True

    def reset(self):
        self.completed.pop(self.current, None)
        self.save()
