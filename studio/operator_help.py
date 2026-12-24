from pathlib import Path
import re


SECTIONS = {
    "bench": ("Рабочий стол", "Workbench"),
    "devices": ("Подключения", "Connections"),
    "recipe": ("Эксперимент", "Experiment"),
    "results": ("Результаты", "Results"),
    "instrument": ("Прибор", "Instrument"),
    "diagnostics": ("Диагностика", "Diagnostics"),
    "release": ("Квалификация и ввод в эксплуатацию", "Qualification and commissioning"),
}


def operator_section(root, locale, screen, role, app_version):
    english = locale == "en"
    path = Path(root) / ("OPERATOR.en.md" if english else "OPERATOR.md")
    text = path.read_text(encoding="utf-8-sig")
    marker = re.search(r"(?m)^(?:Версия|Version) (\d+\.\d+\.\d+)\.", text)
    if marker is None:
        raise ValueError("В руководстве отсутствует номер версии")
    version = marker[1]
    key = screen if screen in SECTIONS else "instrument"
    if role == "maintenance":
        key = "release" if key in {"recipe", "results"} else "diagnostics"
    heading = SECTIONS[key][english]
    contents = re.split(r"(?m)^## ", text)
    for section in contents[1:]:
        title, _, body = section.partition("\n")
        if title.strip() == heading:
            return {"title": heading, "text": body.strip(), "version": version,
                    "stale": app_version.split("-", 1)[0] != version, "path": path}
    raise ValueError(f"В руководстве отсутствует раздел «{heading}»")
