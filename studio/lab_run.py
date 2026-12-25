from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .lab_analysis import CurveDeviation, analyze_batch, compare_to_reference
from .lab_templates import BatchTemplate
from .results import describe_run


ANALYSIS_TEMPLATE_FILE = "analysis-template.json"
ANALYSIS_CHECK_FILE = "analysis-check.json"
ANALYSIS_LIMIT_MESSAGE = "Проверка по шаблону · вне допуска"


def load_analysis_template(path):
    template, raw = BatchTemplate.load_snapshot(Path(path))
    if template.limits.rmse is None and template.limits.max_abs is None:
        raise ValueError("Для автоматической проверки задайте хотя бы один допуск в шаблоне")
    return template, raw


def load_run_template(recipe):
    template, raw = load_analysis_template(recipe.analysis_template)
    if template.series.trace:
        if template.cycle > recipe.repeats:
            raise ValueError("Цикл из шаблона анализа отсутствует в сценарии")
        if recipe.storage_mode == "metrics":
            raise ValueError("Для шаблона анализа включите запись исходных кривых")
    return template, raw


def analysis_report(template, raw):
    return {"schema": 1, "template": template.name, "template_file": ANALYSIS_TEMPLATE_FILE,
            "template_sha256": sha256(raw).hexdigest(),
            "reference_run": template.reference.run.directory.name,
            "limits": asdict(template.limits), "series": asdict(template.series),
            "cycle": template.cycle, "region": template.region, "restore_order": template.restore_order}


def check_run_analysis(template, directory, check_cancel):
    run = describe_run(directory)
    batch = analyze_batch(template.analysis, [run], template.series, template.cycle, template.region,
                          template.restore_order, check_cancel=check_cancel, progress=lambda *_: None, template=template)
    row = batch.rows[1]
    outcome = {"input": row.provenance}
    if row.error:
        return {**outcome, "status": "unavailable", "detail": row.error}
    deviation = compare_to_reference(batch, 0).rows[1]
    check_cancel()
    if not isinstance(deviation, CurveDeviation):
        return {**outcome, "status": "unavailable", "detail": str(deviation)}
    metrics = deviation.metrics()
    return {**outcome, "metrics": metrics, "comparison_range": [float(deviation.x[0]), float(deviation.x[-1])],
            "status": template.limits.verdict(metrics), "detail": ""}
