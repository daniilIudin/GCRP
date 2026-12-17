from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re

from .storage import digest_file


CATEGORY_NAMES = {
    "high_probability_member": "Член с высокой вероятностью",
    "probable_member": "Вероятный член",
    "uncertain": "Неопределённое членство",
    "probable_field": "Вероятная звезда поля",
    "high_probability_field": "Звезда поля с высокой вероятностью",
    "insufficient_data": "Недостаточно данных для оценки P",
}
PARAMETER_NAMES = {
    "pmra": "Собственное движение по RA*",
    "pmdec": "Собственное движение по Dec",
    "parallax": "Параллакс",
    "radial_velocity": "Лучевая скорость",
    "observed_member_expectation": "Сумма вероятностей членства",
    "distance": "Расстояние",
    "half_light_radius": "Радиус половинного света",
    "metallicity": "Металличность [Fe/H]",
}
UNITS = {"mas": "мсд", "mas/yr": "мсд/год", "km/s": "км/с", "arcmin": "угл. мин",
         "kpc": "кпк", "detected sources": "источники", "dex": "dex"}
NOT_ESTIMATED = {
    "distance_from_Gaia": "Расстояние по Gaia требует проверки нулевой точки DR4 и пространственных ковариаций.",
    "age": "Оценка возраста требует изохрон, модели поглощения и функции отбора.",
    "dynamical_mass": "Динамическая масса требует модели движения, расстояния и поправок на двойные звёзды и неполноту.",
    "cluster_metallicity": "Для оценки металличности скопления нужна калиброванная модель химического состава.",
    "population_completeness": "Полнота популяции требует более глубоких независимых наблюдений или тестов с искусственными звёздами.",
    "tidal_tails": "Проверка приливных хвостов требует модели поля Галактики и орбиты.",
}


@dataclass(frozen=True)
class Text:
    value: str
    style: str = "body"
    url: str | None = None


@dataclass(frozen=True)
class Table:
    headers: tuple[str, ...]
    rows: list[tuple[str, ...]]
    widths: tuple[float, ...]
    numeric_columns: frozenset[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class PaperReport:
    title: str
    subtitle: str
    sections: list[list[Text | Table]]


def _integer(value):
    return "н/д" if value is None else f"{int(value):,}".replace(",", "\u00a0")


def _number(value, digits=4):
    return "н/д" if value is None or not math.isfinite(value) else f"{value:.{digits}f}".replace(".", ",")


def _percent(value):
    return "н/д" if value is None else _number(100 * value, 2) + " %"


def _date(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc)
    return stamp.strftime("%Y-%m-%d %H:%M UTC")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _validation_family(metrics):
    independence = metrics.get("independence", "")
    path_components = metrics.get("reference_path", "").replace("\\", "/").split("/")
    if "hugs-v1" in path_components or independence.startswith("HST"):
        return "HUGS", "HST, HUGS"
    if "vb2021-v2" in path_components:
        return "VB2021", "Vasiliev и Baumgardt, Gaia EDR3"
    return "other", "Внешняя эталонная выборка"


def _validation_blocks(folder):
    records = {}
    for path in folder.glob("validation/*/metrics.json"):
        data = _read(path)
        family, label = _validation_family(data)
        # Each family displays its latest audit. Unidentified external data
        # retain distinct IDs rather than being grouped by a guessed catalogue.
        key = family if family != "other" else data.get("reference_sha256", path.parent.name)
        if key not in records or data.get("created_at", "") > records[key][1].get("created_at", ""):
            records[key] = (label, data, path.parent.name, family)
    if not records:
        return [Text("Для этого запуска в хранилище нет внешнего сопоставления.")], []
    blocks, sources, series = [], [], []
    for label, data, identity, family in sorted(records.values(), key=lambda x: (x[3] == "HUGS", x[0])):
        recall = data.get("recall_among_scored_labelled_positives", data.get("recall_among_detected_labelled_sources"))
        precision = data.get("precision_among_labelled_sources") if data.get("known_negative") else None
        series.append((label, [
            _number(data.get("threshold"), 2),
            _integer(data.get("matched_rows")),
            _integer(data.get("known_positive")) + " / " + _integer(data.get("known_negative")),
            _percent(precision),
            _percent(recall),
            _percent(data.get("selection_recall_including_unscored_positives")),
        ]))
        if family == "HUGS":
            caveat = "Относительные собственные движения HST получены другим инструментом. Система координат связана с Gaia DR1."
            sources.append(Text("HUGS, каталоги HST. MAST/STScI, DOI 10.17909/T9810F.", "small", "https://doi.org/10.17909/T9810F"))
        elif family == "VB2021":
            caveat = "Исследования используют общие наблюдения Gaia, поэтому сравнение описывает согласие двух оценок."
            sources.append(Text("Vasiliev и Baumgardt, каталоги шаровых скоплений Gaia EDR3. DOI 10.5281/zenodo.4891252.", "small", "https://doi.org/10.5281/zenodo.4891252"))
        else:
            caveat = "Независимость этой выборки проверяется по манифесту внешнего сопоставления."
        if precision is None and data.get("known_negative") == 0:
            caveat += " Точность отбора не оценена: тест не содержит размеченных звёзд поля с оценкой P."
        blocks.append(Text(f"{label}. {caveat} Версия проверки {identity}.", "small"))
    names = ["Порог вероятности P", "Сопоставленные источники", "Оценённые метки (члены / поле)",
             "Точность отбора среди размеченных", "Доля отобранных членов с оценкой P",
             "Доля отобранных членов с учётом неоценённых"]
    tables = []
    for start in range(0, len(series), 2):
        selected = series[start:start + 2]
        widths = (.74, .26) if len(selected) == 1 else (.56, .24, .20)
        tables.append(Table(("Показатель", *(label for label, _ in selected)),
                            [(name, *(column[i] for _, column in selected)) for i, name in enumerate(names)],
                            widths, frozenset(range(1, len(selected) + 1))))
    return [*tables, *blocks], sources


def _structure_blocks(folder):
    reports = [_read(path) for path in folder.glob("structure/*/report.json")]
    if not reports:
        return [Text("Отдельная оценка наблюдаемой структуры для этого запуска не сохранена.", "small")]
    latest = max(reports, key=lambda item: item.get("created_at", ""))
    estimate = latest.get("estimate", {})
    if estimate.get("status") != "estimated":
        return [Text("Для оценки наблюдаемой структуры недостаточно весов членства.", "small")]
    uncertainty = latest.get("spatial_uncertainty", {})
    errors = uncertainty.get("standard_errors", {})
    definitions = (
        ("Центр RA, °", "centroid_icrs_ra_deg"), ("Центр Dec, °", "centroid_icrs_dec_deg"),
        ("Сдвиг центра к востоку, угл. мин", "centroid_east_offset_arcmin"),
        ("Сдвиг центра к северу, угл. мин", "centroid_north_offset_arcmin"),
        ("Радиус половины веса, угл. мин", "half_weight_radius_arcmin"),
        ("Моментная эллиптичность", "projected_moment_ellipticity"),
    )
    rows = [(label, _number(estimate.get(name)), _number(errors.get(name))) for label, name in definitions]
    angle = "major_axis_position_angle_deg_east_of_north"
    if uncertainty.get("position_angle_status") == "local_axial_scatter_reportable":
        rows.append(("Позиционный угол, ° от севера к востоку", _number(estimate.get(angle), 2), _number(errors.get(angle), 2)))
    caveat = ("Радиус рассчитан по весам P зарегистрированных источников. Ошибка по секторам характеризует "
              "чувствительность к исключению участка неба при фиксированной модели членства.")
    if uncertainty.get("position_angle_status") == "undefined_or_unstable_under_sector_deletion":
        caveat += " Позиционный угол неустойчив при исключении отдельных секторов."
    return [Text("Наблюдаемая структура", "subheading"),
            Table(("Параметр", "Оценка", "Ошибка по секторам"), rows, (.57, .18, .25), frozenset({1, 2})),
            Text(caveat, "small")]


def _literature_table(cluster):
    rows = []
    for item in cluster.get("literature", []):
        name = item.get("parameter")
        bibcode = item.get("bibcode")
        if name not in {"distance", "half_light_radius", "metallicity", "radial_velocity", "pmra", "pmdec"} or not bibcode:
            continue
        if item.get("value") is None:
            continue
        value = _number(item["value"], 3)
        if item.get("uncertainty") is not None:
            value += " ± " + _number(item["uncertainty"], 3)
        unit = item.get("unit", "")
        rows.append((PARAMETER_NAMES[name], value + " " + UNITS.get(unit, unit), bibcode))
    if not rows:
        return []
    return [Text("Опубликованные значения", "subheading"),
            Table(("Параметр", "Опубликовано", "Библиографический код"), rows, (.43, .25, .32), frozenset({1}))]


def load_paper_report(research, run_id) -> PaperReport:
    run = research.get(run_id)
    folder = Path(run["folder"])
    report_path = folder / "report.json"
    if not report_path.is_file():
        raise ValueError("Печатный отчёт доступен после сохранения результатов исследования.")
    report, cluster = _read(report_path), _read(folder / "catalogue_snapshot.json")
    model_path = folder / "model.json"
    model = _read(model_path) if model_path.is_file() else {}
    region = run["config"]["region"]
    name = " ".join(cluster["primary_name"].split())
    counts = report["membership_counts"]
    from .cluster_identity import saved_review,summary
    status = summary(saved_review(folder)) or "Исследовательский результат. Вероятности членства требуют внешней калибровки."
    if report.get("model_converged", model.get("converged")) is False:
        status += " Критерий сходимости модели в этом запуске не достигнут."
    from .fast_models import describe
    if report.get("ensemble"):
        status += " " + describe(report["ensemble"])
    scope = report.get("ingestion_scope", {})
    positional = scope.get("positional_tables", [])
    used = ", ".join(positional) if positional else "см. манифест запуска"
    total = _integer(report.get("sources"))
    sample = [Text("Выборка и вероятности членства", "heading"),
              Text(f"В области радиусом {_number(region['radius_deg'], 4)}° сохранено {total} источников. "
                   f"Центр запроса: RA {_number(region['ra'], 5)}°, Dec {_number(region['dec'], 5)}°. "
                   f"Позиционные таблицы: {used}."),
              Text(status),
              Table(("Категория", "Источники"),
                    [(label, _integer(counts[key])) for key, label in CATEGORY_NAMES.items() if key in counts],
                    (.78, .22), frozenset({1}))]
    parameters = report.get("parameters", {})
    rows = []
    for name_key, item in parameters.items():
        large = name_key == "observed_member_expectation"
        digits = 1 if large or name_key == "radial_velocity" else 4
        lower, upper = item.get("lower"), item.get("upper")
        interval = _number(lower, digits) + " до " + _number(upper, digits) if lower is not None and upper is not None else "н/д"
        unit = item.get("unit", "")
        rows.append((PARAMETER_NAMES.get(name_key, name_key), _number(item.get("value"), digits), interval, UNITS.get(unit, unit)))
    if not rows:
        rows.append(("Нет надёжной оценки", "—", "—", "—"))
    sample.extend([Text("Расчётные параметры", "heading"),
                   Table(("Параметр", "Оценка", "Условный интервал", "Единица"), rows,
                         (.36, .15, .31, .18), frozenset({1, 2})),
                   Text("Интервалы отражают неопределённость внутри текущей модели. Сумма P описывает только зарегистрированные источники с оценкой членства. RA* учитывает cos(Dec).", "small")])
    validation, citations = _validation_blocks(folder)
    checks = [Text("Внешнее сопоставление", "heading"), *validation,
              Text("Метрики отбора относятся к сопоставленным размеченным источникам. Доля отобранных членов в этом тесте характеризует алгоритм отбора, а полнота обнаружения Gaia требует отдельных наблюдений.", "small"),
              *_structure_blocks(folder)]
    limits = [Text("Ограничения и происхождение", "heading")]
    missing_groups = []
    if scope.get("positional_tables_not_yet_included"):
        missing_groups.append("В расчёт этого запуска не вошли " + ", ".join(scope["positional_tables_not_yet_included"]) + ".")
    if not scope.get("TAP_products") and not scope.get("delivery_products"):
        missing_groups.append("Дополнительные продукты TAP и Data Delivery не входят в сохранённый анализ этого запуска.")
    if report.get("ingestion_issues"):
        missing_groups.append(f"В журнале загрузки есть записи об ошибках ({len(report['ingestion_issues'])}). Их статус сохранён в JSON запуска.")
    if missing_groups:
        limits.append(Text(" ".join(missing_groups)))
    limits.extend(Text(NOT_ESTIMATED[key], "small") for key in report.get("not_estimated", {}) if key in NOT_ESTIMATED)
    limits.extend(_literature_table(cluster))
    limits.extend([Text("Проверка воспроизводимости", "subheading"),
                   Text("Запуск " + run_id + "\nАлгоритм " + run["algorithm"], "small"),
                   Text("SHA-256 основного отчёта\n" + digest_file(report_path), "hash")])
    normalized_hash = report.get("inputs", {}).get("normalized_sha256")
    if normalized_hash and re.fullmatch(r"[0-9a-f]{64}", normalized_hash):
        limits.append(Text("SHA-256 нормализованной таблицы\n" + normalized_hash, "hash"))
    limits.append(Text("Полные таблицы, параметры расчёта и журналы запросов доступны в локальном архиве этого запуска.", "small"))
    limits.append(Text("Источники", "subheading"))
    limits.append(Text("Gaia DR4, данные ESA и Gaia DPAC. Доступ через Gaia@AIP.", "small", "https://gaia.aip.de/metadata/gaiadr4/"))
    if any(item.get("bibcode") == "1996AJ....112.1487H" for item in cluster.get("literature", [])):
        limits.append(Text("Harris, каталог параметров шаровых скоплений (редакция 2010).", "small", "https://physics.mcmaster.ca/Fac_Harris/mwgc.dat"))
    limits.extend(citations)
    return PaperReport(title=f"{name}. Исследовательский отчёт",
                       subtitle=f"Gaia DR4 Globular Cluster Research Platform\nРасчёт выполнен {_date(report['created_at'])}",
                       sections=[sample, checks, limits])
