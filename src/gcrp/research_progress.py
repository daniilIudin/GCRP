from __future__ import annotations

from dataclasses import dataclass, replace
import json
from math import ceil
from pathlib import Path

from .geometry import Region
from .ingest import POSITIONAL, region_manifest_path
from .progress_scale import delivery_steps, phase_fractions, retained_fractions


PHASES = ("Загрузка Gaia", "Подготовка таблиц", "Расчёт членства")
RUN_STATES = {
    "planned": "Запланировано", "downloading": "Загрузка Gaia", "normalizing": "Подготовка таблиц",
    "data_ready": "Данные готовы", "data_ready_partial": "Часть данных загружена",
    "analysing": "Расчёт членства", "analysed_unvalidated": "Результаты готовы", "interrupted": "Прервано",
}


@dataclass(frozen=True)
class TableProgress:
    name: str
    received: int
    total: int | None
    packages: tuple[int, int] | None = None
    reduced_page_size: int | None = None
    original_page_size: int | None = None


@dataclass(frozen=True)
class ResearchProgress:
    label: str
    phases: tuple[str, ...]
    table: TableProgress | None = None
    detail: str | None = None
    packages: tuple[int, int] | None = None
    tap_plan: tuple[int, int] | None = None
    tap_full_scope: bool = False
    parallel_packages: tuple[tuple[str, int, int], ...] = ()
    supplemental_packages: tuple[int, int] | None = None
    partial_tables: tuple[int, int] | None = None
    preparation_steps: int | None = None
    analysis_steps: int | None = None
    tap_tables: tuple[int, int] | None = None
    delivery: tuple[int, int] | None = None
    fractions: tuple[float, float, float] = (0., 0., 0.)
    action: str = ""

    @property
    def overall(self) -> float:
        if self.completed == len(PHASES):
            return 1.
        return min(.999, sum(self.fractions) / len(PHASES))

    @property
    def completed(self) -> int:
        return self.phases.count("complete")


def read_checkpoint(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _current_download(root, config, checkpoint, datasets):
    stage, active_table = checkpoint.get("stage"), checkpoint.get("table")
    if stage == "images":
        return None, "Изображения плотных областей"
    if stage == "delivery":
        return None, "Получение дополнительных файлов Gaia"
    previous = datasets.get("positional", {})
    # Older builds advanced the checkpoint before checking whether any
    # positional table had actually passed its final COUNT.
    if stage == "supplemental" and (not previous or any(
            item.get("status") == "complete" for item in previous.values())):
        detail = "Дополнительные таблицы Gaia"
        return None, f"{detail} · {active_table}" if active_table else detail

    if not config.get("region"):
        return None, None
    region = Region(**config["region"])
    namespace = config.get("data_snapshot", "shared_release_cache")
    if namespace == "shared_release_cache":
        namespace = ""
    tables = config.get("positional", POSITIONAL)
    for name in (active_table,) if stage == "positional" and active_table in tables else tables:
        manifest = read_checkpoint(region_manifest_path(root, name, region, namespace))
        if manifest.get("status", previous.get(name, {}).get("status")) == "complete":
            continue
        if not manifest and previous.get(name, {}).get("status") == "interrupted" and name != active_table:
            continue
        pages = manifest.get("pages", ())
        received = sum(page["rows"] for page in pages)
        total = manifest.get("expected_rows")
        page_size = manifest.get("position_page_rows")
        packages = ((len(pages), len(pages) + ceil(max(0, total-received)/page_size))
                    if total is not None and page_size else None)
        reductions = manifest.get("page_reductions")
        table = TableProgress(name, received, total, packages, page_size if reductions else None,
                              reductions[0]["from_rows"] if reductions else None)
        if total is not None and received == total:
            return table, "Проверка полноты таблицы"
        return table, None
    return None, "Проверка сохранённых данных"


def research_progress(root: Path, run: dict, job: dict | None = None) -> ResearchProgress:
    folder = Path(run["folder"])
    state = run["state"]
    config = run.get("config") or json.loads(run.get("config_json", "{}"))
    job_state = job["state"] if job else None
    label = RUN_STATES.get(state, state)
    phases = ["pending"] * len(PHASES)
    datasets = read_checkpoint(folder / "datasets.json")
    partial = state == "data_ready_partial" or any(
        item.get("status") != "complete"
        for group in ("positional", "products") for item in datasets.get(group, {}).values()
    ) or datasets.get("images", {}).get("status") == "interrupted" or datasets.get("delivery_waiting_for_complete_source_scope")
    normalized = (folder / "normalized.parquet").is_file()
    prepared = state in {"data_ready", "data_ready_partial", "analysing", "analysed_unvalidated"} or normalized
    if (prepared or state == "normalizing") and state != "downloading":
        phases[0] = "partial" if partial else "complete"
    if prepared and state not in {"downloading", "normalizing"}:
        phases[1] = "complete"
    if state == "analysed_unvalidated":
        phases[2] = "complete"
        from .cluster_identity import saved_review
        if saved_review(folder).get("status")=="failed_scientific_check":
            label = "Расчёт завершён · проверьте членство"

    current = {"downloading": 0, "normalizing": 1, "analysing": 2}.get(state)
    table = detail = None
    checkpoint = read_checkpoint(folder / "ingestion_progress.json") if current in {0,1} or partial or state == "interrupted" else {}
    preparation_steps = None
    analysis_steps = None
    if current == 1 or (state == "interrupted" and checkpoint.get("stage") == "normalizing"):
        preparation_steps = read_checkpoint(folder / "normalization_progress.json").get("steps_completed")
    if current == 2 or (state == "interrupted" and normalized):
        stage = read_checkpoint(folder / "analysis_progress.json").get("stage")
        analysis_steps = {"primary_membership": 0, "comparison_methods": 1, "summary": 2, "complete": 3}.get(stage)
        detail = {"primary_membership": "Расчёт вероятностей членства",
                  "comparison_methods": "Оценки сохранены · проверка результатов",
                  "summary": "Подготовка результатов"}.get(stage)
    if current == 0:
        table, detail = _current_download(root, config, checkpoint, datasets)

    if job_state == "queued":
        label = "Ожидаем повтора" if job.get("retry_at") else "В очереди"
    elif job_state == "cancelled" and state != "analysed_unvalidated":
        label = "На паузе"
        if current is not None:
            phases[current] = "stopped"
    elif current is not None:
        phases[current] = "running"
    if state == "interrupted":
        failed = 2 if job and job.get("operation") == "analyse" else next(
            (index for index, status in enumerate(phases) if status != "complete"), 2,
        )
        if preparation_steps is not None and preparation_steps < 3 and failed != 2:
            phases[0] = "partial" if partial else "complete"
            failed = 1
        phases[failed] = "stopped" if job_state == "cancelled" else "interrupted"
        if failed == 0:
            table, detail = _current_download(root, config, checkpoint, datasets)
    # Queue status wins over the previous attempt's interrupted checkpoint.
    if job_state == "queued" and job.get("retry_at") and state != "interrupted":
        phases[0] = "retry"
    if state == "interrupted" and job_state in ("queued", "running"):
        phases[failed] = ("running" if job_state == "running" else
                          "retry" if job.get("retry_at") else "queued")
        if job_state == "running":
            label = "Возобновляем работу"
    packages = (checkpoint["batches_done"], checkpoint["batches_total"]) if "batches_total" in checkpoint else None
    plan = checkpoint.get("tap_plan")
    parallel = tuple((table, done, total)
                     for table, (done, total) in checkpoint.get("batches_by_table", {}).items())
    supplemental = checkpoint.get("supplemental_packages")
    tap_tables = checkpoint.get("tap_tables")
    partial_tables = None
    if phases[0] == "partial":
        tables = [item for group in ("positional", "products") for item in datasets.get(group, {}).values()]
        if any(item.get("status") != "complete" for item in tables):
            partial_tables = (sum(item.get("status") == "complete" for item in tables), len(tables))
    progress = ResearchProgress(
        label=label, phases=tuple(phases), table=table, detail=detail, packages=packages,
        tap_plan=tuple(plan) if plan else None, tap_full_scope=bool(checkpoint.get("tap_full_scope")),
        parallel_packages=parallel, supplemental_packages=tuple(supplemental) if supplemental else None,
        partial_tables=partial_tables, preparation_steps=preparation_steps, analysis_steps=analysis_steps,
        tap_tables=tuple(tap_tables) if tap_tables else None, delivery=delivery_steps(config, datasets),
    )
    raw = phase_fractions(progress, config, datasets)
    fractions = retained_fractions(root, run.get("id"), raw)
    action = _action(progress, state, job_state, checkpoint)
    if job_state == "queued" and job.get("retry_at"):
        action = "Загрузка продолжится автоматически"
    elif job_state == "running" and state == "interrupted":
        action = "Проверяем сохранённые данные"
    return replace(progress, fractions=fractions, action=action)


def _action(progress, state, job_state, checkpoint):
    if state == "analysed_unvalidated":
        return "Расчёт завершён по неполной выборке" if "partial" in progress.phases else ""
    if job_state == "queued":
        return "Ждём своей очереди"
    if job_state == "cancelled":
        return "Останавливаемся на контрольной точке" if state in {"downloading", "normalizing", "analysing"} else "Исследование на паузе"
    if state == "interrupted":
        if progress.table and progress.table.total is not None and progress.table.received == progress.table.total:
            return "Все строки сохранены. Проверка их количества не завершена."
        return "Проверьте причину сбоя в карточке исследования."
    if state == "data_ready_partial":
        return "Часть данных ещё нужно загрузить"
    if state == "normalizing":
        return {1: "Объединяем измерения звёзд", 2: "Создаём индекс для поиска звёзд",
                3: "Сохраняем подготовленную таблицу"}.get(progress.preparation_steps, "Сопоставляем звёзды из разных таблиц")
    if state == "analysing":
        return {1: "Сохраняем оценки членства", 2: "Формируем отчёт",
                3: "Сохраняем результаты"}.get(progress.analysis_steps, "Оцениваем вероятность принадлежности звёзд к скоплению")
    if state == "data_ready":
        return "Таблицы готовы к расчёту"
    if state == "planned":
        return "Подготавливаем запрос к Gaia" if job_state == "running" else "Ожидаем запуска"
    if state != "downloading":
        return progress.label
    if checkpoint.get("stage") == "images":
        return "Загружаем изображения плотных областей"
    if checkpoint.get("stage") == "delivery":
        return "Получаем дополнительные файлы Gaia"
    if progress.table:
        if progress.table.total is None:
            return "Узнаём, сколько строк в выбранной области"
        if progress.table.received == progress.table.total:
            return "Сверяем число полученных строк с Gaia"
        if progress.table.reduced_page_size:
            return f"После обрыва загружаем до {progress.table.reduced_page_size:,} строк за раз".replace(",", " ")
        return "Скачиваем данные о звёздах"
    if progress.tap_tables and progress.tap_tables[0] == progress.tap_tables[1]:
        return "Завершаем загрузку таблиц"
    if checkpoint.get("stage") == "supplemental":
        return "Загружаем дополнительные таблицы Gaia"
    return "Проверяем сохранённые данные"
