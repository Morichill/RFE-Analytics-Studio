import importlib.util
import json
from pathlib import Path
import sys


def main(request, response):
    message = json.loads(Path(request).read_text(encoding="utf-8"))
    try:
        spec = importlib.util.spec_from_file_location("rfe_external_adapter", message["entry"])
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if module.API_VERSION != message["api"]:
            raise ValueError("Версия Python-модуля отличается от манифеста")
        adapter = module.Adapter()
        operation = message["operation"]
        try:
            result = {"closed": True} if operation == "close" else {}
            if operation != "close":
                identity = adapter.identify()
                if not isinstance(identity, str) or not identity:
                    raise ValueError("identify() должен вернуть название прибора")
                result["identity"] = identity
            if operation in {"configure", "acquire"}:
                adapter.configure(message["args"])
                if operation == "configure":
                    result["configured"] = True
            if operation == "acquire":
                reading = adapter.acquire()
                if not isinstance(reading, dict):
                    raise ValueError("acquire() должен вернуть словарь показаний")
                result["reading"] = reading
        finally:
            adapter.close()
        content = json.dumps({"ok": True, "result": result}, allow_nan=False, ensure_ascii=False)
        if len(content.encode("utf-8")) > 8 * 1024 * 1024:
            raise ValueError("Ответ адаптера превышает 8 МиБ")
    except Exception as error:
        content = json.dumps({"ok": False, "error": f"{type(error).__name__} · {error}"[:1600]}, ensure_ascii=False)
    Path(response).write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
