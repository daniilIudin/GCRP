from __future__ import annotations

from html import escape
import json
from pathlib import Path

from .storage import digest_file


def build_report(research, run_id, output):
    """Create a standalone report. The file extension selects its format."""
    output = Path(output)
    extension = output.suffix.lower()
    if extension in (".pdf", ".docx"):
        from .paper_content import load_paper_report
        from .print_report import write_paper_report

        return write_paper_report(load_paper_report(research, run_id), output)
    if extension not in (".html", ".htm", ""):
        raise ValueError("Формат отчёта должен быть HTML, PDF или DOCX.")
    return _build_html_report(research, run_id, output)


def _build_html_report(research,run_id,output):
    """Self-contained, readable report linked to immutable scientific inputs."""
    import pandas as pd
    from .chart_guide import SCATTER_PLOTS, reading_guide, scatter_color, scatter_figure
    import plotly.io as pio

    run=research.get(run_id);folder=Path(run["folder"])
    report=json.loads((folder/"report.json").read_text())
    cluster=json.loads((folder/"catalogue_snapshot.json").read_text())
    from .cluster_identity import saved_review,summary
    from .study_quality import diagnostics, quality_figures, summary as diagnostic_summary, NOTES
    from .chart_guide import DISTRIBUTIONS, GUIDES, RADIAL, radial_figure
    from .explore import histogram_figure
    review=saved_review(folder)
    failed=review.get("status")=="failed_scientific_check"
    data=pd.read_parquet(folder/"normalized.parquet",columns=["source_id","parallax","radial_velocity","x_deg","y_deg","pmra","pmdec",
        "phot_bp_mean_mag","phot_rp_mean_mag","phot_g_mean_mag"])
    members=pd.read_parquet(folder/"membership.parquet",columns=["source_id","p_member"])
    data=data.merge(members,on="source_id",how="left",validate="one_to_one")
    if failed:data["p_member"]=float("nan")
    plot=data.sample(min(20000,len(data)),random_state=42).copy()
    plot["BP−RP"]=plot.phot_bp_mean_mag-plot.phot_rp_mean_mag
    plot["source_id"]=plot.source_id.astype(str)
    plots=[]
    for i, name in enumerate(SCATTER_PLOTS):
        color = scatter_color(plot)
        figure = scatter_figure(plot, name, color, include_title=True)
        plots.append("<p>"+escape(reading_guide(name, color))+"</p>")
        plots.append(pio.to_html(figure,full_html=False,include_plotlyjs=True if i==0 else False))
    def add_chart(title,guide,figure):
        plots.append("<h3>"+escape(title)+"</h3><p>"+escape(guide)+"</p>")
        plots.append(pio.to_html(figure,full_html=False,include_plotlyjs=False))
    for title,(field,axis,bins) in DISTRIBUTIONS.items():
        fig=histogram_figure([("Все звёзды",data)],field,axis,bins)
        if fig is not None:add_chart(title,GUIDES[title],fig)
    if (folder/"radial_profile.csv").is_file():
        profile=pd.read_csv(folder/"radial_profile.csv")
        if failed:profile=profile.drop(columns="density_members",errors="ignore")
        add_chart(RADIAL,GUIDES[RADIAL],radial_figure(profile))
    d=diagnostics(folder,failed)
    plots.append("<h2>Качество исследования</h2>")
    plots.extend("<p>"+escape(text)+"</p>" for text in diagnostic_summary(d,folder))
    plots.append("<p>Охват относится к обнаруженным источникам. Полнота реальной популяции неизвестна.</p>")
    for title,fig in quality_figures(d).items():
        add_chart(title,NOTES[title],fig)
    from .fast_models import describe
    check=summary(review)+" "+describe(report.get("ensemble"))
    params=pd.DataFrame([{"parameter":name,**p} for name,p in report["parameters"].items()])
    breakdown=("Группа не прошла проверку. Оценки членства и зависимые параметры скрыты." if failed else
               pd.DataFrame(list(report["membership_counts"].items()),columns=["category","sources"]).to_html(index=False,escape=True)+
               "<h2>Расчётные параметры</h2>"+params.to_html(index=False,escape=True))
    body=f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(cluster['primary_name'])} · GCRP</title>
<style>body{{font:16px/1.55 system-ui;max-width:1200px;margin:40px auto;padding:0 24px;color:#17283e}}h1{{font-size:38px}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border:1px solid #cbd5df;padding:8px;text-align:left}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f0f4f8;padding:16px}}.notice{{background:#fff4cf;padding:18px;border-left:4px solid #d4a02b}}</style>
<style>body{{overflow-wrap:anywhere}}table{{display:block;overflow-x:auto;overflow-wrap:normal}}@media(max-width:600px){{body{{margin:18px auto;padding:0 12px}}h1{{font-size:28px}}}}</style>
<p>GAIA DR4 GLOBULAR CLUSTER RESEARCH PLATFORM</p><h1>{escape(cluster['primary_name'])}</h1>
<p>Исследование {escape(run_id)} · {escape(report['created_at'])}</p>
<div class="notice">{escape(check)} Статус {escape(report['status'])}. Вероятности условны на модель; ограничения и результаты внешних проверок приведены ниже. Полная научная валидация не объявлена.</div>
<h2>Выборка и членство</h2><p>Загружено {len(data):,} источников. Область: RA {run['config']['region']['ra']:.6f}°, Dec {run['config']['region']['dec']:.6f}°, радиус {run['config']['region']['radius_deg']:.4f}°.</p>
<p>Для трёх точечных диаграмм выбрано {len(plot):,} из {len(data):,} источников. На каждом графике видны точки с нужными измерениями. Остальные графики и расчёты используют всю сохранённую выборку с нужными измерениями.</p>
{breakdown}
<p>Интервалы условны на вероятности членства и модель. ΣP относится к источникам с рассчитанной вероятностью; источники без P не считаются звёздами поля.</p>
{''.join(plots)}<h2>Неоценённые параметры</h2><pre>{escape(json.dumps(report['not_estimated'],ensure_ascii=False,indent=2))}</pre>
<h2>Ограничения</h2><pre>{escape(json.dumps(report['limitations'],ensure_ascii=False,indent=2))}</pre>
<h2>Конфигурация</h2><pre>{escape(json.dumps(run['config'],ensure_ascii=False,indent=2))}</pre>"""
    for path in sorted((folder/"validation").glob("*/metrics.json")):
        metrics=json.loads(path.read_text())
        keys={"known_positive":"Членов с оценкой P", "known_negative":"Звёзд поля с оценкой P",
              "precision_among_labelled_sources":"Точность отбора", "recall_among_scored_labelled_positives":"Recall среди оценённых",
              "selection_recall_including_unscored_positives":"Recall с учётом неоценённых", "scoring_coverage_known_positives":"Доля известных членов с оценкой P"}
        summary=pd.DataFrame([{"Показатель":label,"Значение":metrics[key]} for key,label in keys.items() if key in metrics])
        body+=f"<h2>Внешнее сопоставление</h2><p>{escape(metrics['independence'])}</p>"+summary.to_html(index=False,escape=True,na_rep="—")
        body+=f"<details><summary>Полные метрики и ограничения</summary><pre>{escape(json.dumps(metrics,ensure_ascii=False,indent=2))}</pre></details>"
    for path in sorted((folder/"sensitivity").glob("*/manifest.json")):
        variants=json.loads(path.read_text())
        body+="<h2>Устойчивость вероятностей</h2>"+pd.DataFrame(variants["runs"]).to_html(index=False,escape=True)
    structures=[json.loads(path.read_text()) for path in (folder/"structure").glob("*/report.json")]
    if structures and not failed:
        latest=max(structures,key=lambda item:item["created_at"])
        body+="<h2>Наблюдаемая структура</h2><p>Центр и радиусы относятся к зарегистрированным источникам с весами P.</p>"
        body+=pd.DataFrame([latest["estimate"]]).to_html(index=False,escape=True)
        body+=f"<details><summary>Пространственная чувствительность и происхождение</summary><pre>{escape(json.dumps(latest,ensure_ascii=False,indent=2))}</pre></details>"
    if not failed and (folder/"radial_profile.csv").exists():
        body+="<h2>Наблюдаемый радиальный профиль</h2>"+pd.read_csv(folder/"radial_profile.csv").to_html(index=False,escape=True)
    body+="<h2>Источники и воспроизводимость</h2><p>Gaia DR4 / ESA / DPAC; Gaia@AIP. Литературные значения остаются отдельными публикационными записями. Неравенство результатов не доказывает преимущество нового релиза.</p>"
    if not failed and (folder/"literature_comparison.csv").exists():body+=pd.read_csv(folder/"literature_comparison.csv").to_html(index=False,escape=True)
    body+=f"<p>SHA-256 исходного отчёта JSON: {digest_file(folder/'report.json')}. Версия алгоритма: {escape(run['algorithm'])}. Исходный код анализа сохранён в implementation-source.zip.</p></html>"
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True);output.write_text(body,encoding="utf-8")
    return output
