from datetime import datetime


SOCIAL_FIELDS = {"operator", "author", "notes", "manual_notes", "sample", "alias", "material",
                 "serial", "serial_number", "identity", "address", "stack", "label", "detail", "args",
                 "target", "variables", "query", "value", "values", "recipe", "path", "directory",
                 "stable_id", "device", "instance_id", "container", "endpoint", "location", "associated_com",
                 "serial_profile", "source", "message", "observed_name", "operator_basis"}


def anonymize(value, omitted=SOCIAL_FIELDS):
    if isinstance(value, dict):
        return {key: ("[скрыто]" if key.casefold() in omitted else anonymize(item, omitted))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [anonymize(row, omitted) for row in value]
    return value


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")
