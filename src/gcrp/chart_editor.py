"""Streamlit workspace for a run. Templates store chart settings, never a sample or group."""
from contextlib import nullcontext
from html import escape

import streamlit as st

from .chart_guide import DISTRIBUTIONS
from .custom_chart import (
    DEFAULT, KINDS, LABELS, SCORES, _combined, _comparison, _label, _stats,
    available, chart_html, input_columns, load_view, presets, vector_figure,
)
from .explore_ui import number
from .lab_ui import MODES, current_ids, on_region, count_caption, region_widget

CUSTOM = "Своя диаграмма"
SAVED = "Мои · "
MAGNITUDES = {"phot_g_mean_mag", "phot_bp_mean_mag", "phot_rp_mean_mag"}
POPULAR = ("BP−RP", "phot_g_mean_mag", "p_member", "radius_deg", "parallax", "pmra", "pmdec",
           "pm_total", "radial_velocity", "x_deg", "y_deg", "ra", "dec", "teff", "mh", "ruwe")
BUILTINS = {
    "Цвет и яркость": DEFAULT,
    "Собственные движения": dict(DEFAULT, x="pmra", y="pmdec", flip=False),
    "Карта источников": dict(DEFAULT, x="x_deg", y="y_deg", flip=False),
    "Движение по радиусу": dict(DEFAULT, x="radius_deg", y="pm_total", flip=False),
    "Параллакс по радиусу": dict(DEFAULT, x="radius_deg", y="parallax", flip=False),
    "Распределение вероятностей": dict(DEFAULT, kind=KINDS[1], x="p_member", flip=False),
    "Плотность движений": dict(DEFAULT, kind=KINDS[2], x="pmra", y="pmdec", flip=False),
    **{title: dict(DEFAULT, kind=KINDS[1], x=x, bins=bins, flip=False)
       for title, (x, _, bins) in DISTRIBUTIONS.items()},
}
FIELD_HELP = {
    "BP−RP": "Разность звёздных величин BP и RP. Чем больше значение, тем краснее звезда.",
    "phot_g_mean_mag": "Видимая звёздная величина Gaia. Чем меньше число, тем ярче звезда.",
    "radius_deg": "Угловое расстояние от центра области. Один градус равен 60 угловым минутам.",
    "pm_total": "Скорость движения по небу в миллисекундах дуги за год.",
    "pmra": "Восточная составляющая собственного движения с учётом склонения.",
    "pmdec": "Северная составляющая собственного движения.",
    "radial_velocity": "Положительная скорость означает удаление от наблюдателя.",
    "parallax": "Видимое годичное смещение, в миллисекундах дуги. Измеренные значения могут быть отрицательными.",
    "p_member": "Оценка модели от 0 до 100%. Внешняя калибровка необходима.",
    "ruwe": "Показатель согласия астрометрической модели с наблюдениями Gaia.",
}


def field_order(options):
    return sorted(options, key=lambda x: POPULAR.index(x) if x in POPULAR else
                  len(POPULAR) + int(x.endswith(("_error", "_corr"))))


def templates(options, saved):
    """Offer useful starting points even with no photometry or probabilities."""
    choices = {}
    for title, spec in BUILTINS.items():
        if spec["x"] not in options or (spec["kind"] != KINDS[1] and spec["y"] not in options):
            continue
        color = spec["color"] if spec["color"] in options and spec["kind"] == KINDS[0] else None
        choices[title] = dict(spec, color=color)
    if not choices:
        choices["По доступным данным"] = dict(DEFAULT, x=options[0], y=options[-1], color=None,
            kind=KINDS[1] if len(options)==1 else KINDS[0], flip=options[-1] in MAGNITUDES)
    choices.update({SAVED + name: spec for name, spec in saved.items()})
    return choices


def _base(identity):
    return "editor-" + identity + "-"


def _reset(prefix):
    # A new set of widget keys also resets controls currently hidden by a different chart type.
    root = prefix + "fields-"
    for key in list(st.session_state):
        if key.startswith(root):
            del st.session_state[key]
    st.session_state[prefix + "revision"] = st.session_state.get(prefix + "revision", 0) + 1
    st.session_state.pop(prefix + "from-ready", None)


def edit_ready(identity, title, cutoff):
    prefix = _base(identity)
    _reset(prefix)
    st.session_state[prefix + "from-ready"] = (
        "Цвет и яркость" if title == "Цвет — звёздная величина" else title, cutoff)
    st.session_state["plots-mode-" + identity] = CUSTOM


def _swap(key):
    state = st.session_state
    state[key+"x"], state[key+"y"] = state[key+"y"], state[key+"x"]
    state[key+"logx"], state[key+"logy"] = state[key+"logy"], state[key+"logx"]
    _orient(key)


def _orient(key):
    st.session_state[key+"flip"] = st.session_state[key+"y"] in MAGNITUDES


def _forget_bounds(key, fields):
    for field in fields:
        if field not in st.session_state[key+"rules"]:
            for bound in ("min-", "max-"):
                st.session_state[key+bound+field] = None


def _clear_filters(key):
    st.session_state[key+"rules"] = []
    st.session_state[key+"threshold"] = 0
    for widget in list(st.session_state):
        if widget.startswith((key+"min-", key+"max-")):
            st.session_state[widget] = None


def _filters(key, cfg, options):
    prior = {r["key"]:r for r in cfg.get("filters", []) if r["key"] in options}
    fields = st.multiselect("Фильтры по измерениям", options, default=list(prior), format_func=LABELS.get,
        placeholder="Введите название величины", key=key+"rules", select_all=False, persist_state="session",
        on_change=_forget_bounds, args=(key, options))
    rules = []
    problem = None
    for field in fields:
        defaults = prior.get(field, {})
        a,b = st.columns(2, gap="xsmall")
        low = a.number_input(LABELS[field]+" · от", value=defaults.get("lo"), format="%.8g",
                             placeholder="Без ограничения", key=key+"min-"+field, persist_state="session")
        high = b.number_input(LABELS[field]+" · до", value=defaults.get("hi"), format="%.8g",
                              placeholder="Без ограничения", key=key+"max-"+field, persist_state="session")
        if low is not None and high is not None and low > high:
            problem = LABELS[field]+" — нижняя граница больше верхней. Исправьте границы в фильтрах."
            st.error(problem)
        if low is not None or high is not None:
            rules.append(dict(key=field, lo=low, hi=high))
    if fields:
        st.caption("Действуют все условия сразу. Границы включены. Вероятности задаются в процентах.")
    if fields:
        st.button("Очистить фильтры", key=key+"clear-rules", on_click=_clear_filters, args=(key,),
                  icon=":material/filter_alt_off:", width="stretch")
    return rules, problem


def _select_field(label, key, choices, value, *, orient=None):
    if key in st.session_state and st.session_state[key] not in choices:
        del st.session_state[key]
    current = st.session_state.get(key, value)
    hint = FIELD_HELP.get(current, "Начните вводить название, чтобы найти величину.")
    return st.selectbox(label, choices, index=choices.index(value), key=key, persist_state="session",
        format_func=lambda x: LABELS[x] if x else "Один цвет", help=hint,
        on_change=_orient if orient else None, args=(orient,) if orient else ())


def _controls(key, cfg, options, choices, has_group):
    kind = st.segmented_control("Тип диаграммы", KINDS, default=cfg["kind"], required=True,
        key=key+"kind", width="stretch", wrap=False, label_visibility="collapsed", persist_state="session")
    scatter, hist = kind == KINDS[0], kind == KINDS[1]
    x = _select_field("Ось X · по горизонтали", key+"x", options,
                      cfg["x"] if cfg["x"] in options else options[0])
    y, color, flip, ly, errors, trend = None, None, False, False, False, False
    if not hist:
        default_y = cfg.get("y")
        if default_y not in options or (cfg["kind"] == KINDS[1] and default_y == x):
            default_y = next((v for v in options if v != x), x)
        with st.container(horizontal=True, vertical_alignment="bottom", gap="xsmall"):
            y = _select_field("Ось Y · по вертикали", key+"y", options, default_y, orient=key)
            st.button("Поменять оси", icon=":material/swap_vert:", help="Поменять оси X и Y местами",
                      key=key+"swap", on_click=_swap, args=(key,))
    only = has_group and st.checkbox("Только выделенная группа", key=key+"group", persist_state="session")
    measures = st.container(gap="xsmall")
    overlay = []
    if not only and kind != KINDS[2] and choices:
        with st.popover("Сравнить исследования", icon=":material/layers:", width="stretch",
                        key=key+"compare"):
            st.caption("Выберите ещё до трёх запусков. Каждый получит свой цвет. Оси и фильтры будут общими.")
            extra = [uid for uid in st.session_state.get(key+"overlay",[]) if uid in choices]
            if len(extra) != len(st.session_state.get(key+"overlay",[])):
                st.session_state[key+"overlay"] = extra
            overlay = st.multiselect("Дополнительные исследования", list(choices), format_func=lambda uid:_label(choices[uid]),
                     max_selections=3, key=key+"overlay", placeholder="Выберите исследования", persist_state="session")
            if overlay:
                st.caption("Уберите дополнительные запуски, чтобы снова выделять звёзды. В разных запусках одна звезда может встречаться несколько раз.")
                st.button("Убрать наложение", key=key+"uncompare", on_click=st.session_state.__setitem__, args=(key+"overlay", []))
    with measures:
        if scatter and not overlay:
            color = _select_field("Цвет точек", key+"color", [None,*options],
                                  cfg["color"] if cfg.get("color") in options else None)
        bins = cfg["bins"] if scatter else st.slider("Число интервалов", 5, 150, cfg["bins"], key=key+"bins", persist_state="session")
        cutoff = 0
        if "p_member" in options:
            cutoff = st.slider("Минимальная вероятность членства", 0, 100, cfg["cutoff"],
                format="%d%%", key=key+"threshold", persist_state="session",
                help="При 0% порога нет. Чтобы включить звёзды без оценок, выберите «Один цвет» и измерения Gaia по обеим осям.")
    with st.container(horizontal=True, gap="xsmall"):
        with st.popover("Фильтры", icon=":material/tune:", key=key+"filters", width="stretch"):
            rules, problem = _filters(key, cfg, options)
        with st.popover("Шкалы", icon=":material/straighten:", key=key+"scales", width="stretch"):
            lx = st.checkbox("Логарифм X", value=cfg.get("log_x",False), key=key+"logx", persist_state="session")
            if not hist:
                ly = st.checkbox("Логарифм Y", value=cfg.get("log_y",False), key=key+"logy", persist_state="session")
                flip = st.checkbox("Перевернуть ось Y", value=cfg["flip"] if y == cfg.get("y") else y in MAGNITUDES,
                                   key=key+"flip", persist_state="session")
                st.caption("Для звёздных величин яркие звёзды обычно показывают сверху.")
            st.caption("Логарифмическая шкала показывает только положительные значения.")
    if not hist:
        trend = st.checkbox("Линия тренда и корреляция", value=cfg.get("trend",False), key=key+"fit",
                            persist_state="session", help="Коэффициенты Пирсона и Спирмена появятся под диаграммой.")
    if scatter:
        errors = st.checkbox("Показать погрешности", value=cfg.get("errors",False), key=key+"errors",
            persist_state="session", help="Отрезки ±1σ для доступных измерений. В этом режиме на экране до 2 400 точек.")
    if x == y:
        problem = "Выберите разные величины для X и Y или переключитесь на гистограмму."
    spec = dict(kind=kind, x=x, y=y, color=color, flip=flip, bins=bins, cutoff=cutoff, filters=rules,
                log_x=lx, log_y=ly, trend=trend, errors=errors)
    return spec, overlay, only, problem


def _save_menu(store, prefix, saved, picked, spec):
    with st.popover("Сохранить шаблон", icon=":material/bookmark_add:", width="stretch", key=prefix+"save-panel"):
        st.caption("Шаблон можно применять к другим исследованиям. Группу и дополнительные запуски выбирают отдельно.")
        with st.form(prefix+"new-template-"+str(len(saved)), border=False):
            name = st.text_input("Название шаблона", max_chars=70, placeholder="Например, яркие звёзды").strip()
            submit = st.form_submit_button("Сохранить", type="primary", width="stretch")
        if submit:
            if not name:
                st.warning("Укажите название шаблона.")
            elif name in saved:
                st.warning("Такое имя уже есть. Укажите другое название.")
            elif presets(store, name, spec, create_only=True) is None:
                st.warning("Шаблон с таким именем уже появился. Выберите другое имя.")
            else:
                st.session_state[prefix+"notice"] = "Шаблон сохранён в разделе «Мои»"
                st.rerun()
        if picked.startswith(SAVED) and st.checkbox("Удалить выбранный шаблон", key=prefix+"ask-"+picked):
            if st.button("Подтвердить удаление", key=prefix+"delete-"+picked):
                presets(store, picked[len(SAVED):])
                _reset(prefix)
                st.rerun()


def heading(spec):
    if spec["kind"] == KINDS[1]:
        return "Распределение вероятностей" if spec["x"] == "p_member" else "Гистограмма · " + LABELS[spec["x"]]
    for title, item in BUILTINS.items():
        if (spec["kind"],spec["x"],spec["y"]) == (item["kind"],item["x"],item["y"]):
            return title
    if spec["kind"] == KINDS[2]:
        return "Плотность звёзд"
    return LABELS[spec["y"]].split(",")[0]+" × "+LABELS[spec["x"]].split(",")[0]


def _guide(spec, overlay):
    x,y = spec["x"],spec["y"]
    if spec["kind"] == KINDS[1]:
        return "Высота столбца показывает, сколько звёзд попало в этот интервал."
    if spec["kind"] == KINDS[2]:
        return "Цвет показывает число звёзд в ячейке. Пустые ячейки прозрачны."
    if (x,y) == ("BP−RP","phot_g_mean_mag"):
        part = "Чем правее звезда, тем она краснее. Более яркие звёзды " + ("сверху." if spec["flip"] else "снизу.")
    elif (x,y) == ("pmra","pmdec"):
        part = "Звёзды рядом друг с другом на графике движутся по небу похожим образом."
    elif (x,y) == ("x_deg","y_deg"):
        part = "Точка (0, 0) отмечает центр области."
    elif x == "radius_deg":
        part = "Чем правее точка, тем дальше звезда от центра области на небе."
    else:
        part = "Одна точка соответствует одной звезде. Нажмите на неё, чтобы открыть измерения."
    if overlay:
        part = "Каждое исследование показано своим цветом."
    elif spec["color"] in SCORES:
        part += " Цвет показывает оценку членства."
    return part


def _tags(spec, only):
    tags = []
    if only: tags.append("Только группа")
    if spec["cutoff"]: tags.append(f'Членство ≥ {spec["cutoff"]}%')
    for r in spec["filters"]:
        a,b = r["lo"],r["hi"]
        bounds = f"{a:g}…{b:g}" if a is not None and b is not None else (f"≥ {a:g}" if a is not None else f"≤ {b:g}")
        tags.append(LABELS[r["key"]]+" "+bounds)
    for field, label in [("log_x","log X"),("log_y","log Y"),("errors","±1σ")]:
        if spec[field]: tags.append(label)
    return tags


def _preview(identity, prefix, key, spec, views, source_meta, ids, only, member_file, display_star, mobile):
    state = "star_"+identity
    selected = st.session_state.get(state)
    scatter = spec["kind"] == KINDS[0]
    overlay = len(views)>1
    fig,displays,fits,marks = _combined(views,spec,selected,ids)
    tags = _tags(spec,only)
    short = []
    for (name,rows),display,info in zip(views,displays,source_meta):
        text = (f"{name} · отобрано {number(len(rows))} из {number(info['total'])}. "
                f"Отсеяно условиями · {number(info['total']-info['eligible'])}. "
                f"Без нужных измерений · {number(info['missing'])}.")
        if spec["log_x"] or spec["log_y"]:text += f" Вне шкалы · {number(info['nonpositive'])}."
        if len(display)<len(rows):text += f" На экране {number(len(display))} точек."
        if spec["errors"]:
            for a in ("x","y"):
                column = "_err_"+a
                if column in display:text += f" С ошибкой {a.upper()} · {number(display[column].count())}."
        short.append(text)
    if overlay:
        summary = f"Сравнение · {len(views)} исследования"
    else:
        summary = f'<b>{number(len(views[0][1]))}</b> из {number(source_meta[0]["total"])} звёзд'
        if scatter and len(displays[0]) < len(views[0][1]):
            summary += " · показано "+number(len(displays[0]))
    with st.container(horizontal=True, vertical_alignment="center", gap="xsmall"):
        with st.container(gap=None):
            st.html(f'<div class="chart-heading">{escape(heading(spec))}</div><div class="chart-count">{summary}</div>')
        with st.popover("Скачать", icon=":material/download:", key=prefix+"download"):
            fmt = st.segmented_control("Формат снимка", ["PNG","SVG"], default="PNG", required=True,
                                       key=prefix+"format", persist_state="session")
            st.caption("Выберите формат, закройте это меню и нажмите значок камеры на графике.")
            if fmt=="SVG" and spec["kind"]==KINDS[2]:
                st.caption("В SVG карта плотности сохраняется как растровый слой.")
            export_spec = dict(spec,runs=source_meta,trend_results=fits,only_group=only)
            description = " · ".join(tags+short)
            st.download_button("Скачать диаграмму HTML", lambda:chart_html(output,identity,export_spec,description).encode(),
                f"gcrp-chart-{identity}.html","text/html",icon=":material/html:",on_click="ignore",width="stretch")
            st.caption("HTML открывается без сети. В нём сохраняются настройки и видимые данные, включая ID точек.")
    if tags:
        with st.container(horizontal=True, gap="xxsmall", vertical_alignment="center"):
            for tag in tags:st.badge(tag, color="primary")
            if spec["filters"] or spec["cutoff"]:
                st.button("Сбросить фильтры",type="tertiary",icon=":material/close:",key=key+"reset-rules",
                          on_click=_clear_filters,args=(key,))
    mode = "Масштаб"
    if scatter and not overlay:
        mode = st.segmented_control("Действие на графике", ["Масштаб","Рамка","Лассо"], default="Масштаб",
                required=True, key=key+"action", label_visibility="collapsed", persist_state="session")
    guide = _guide(spec,overlay)
    if mode != "Масштаб":
        guide = "Обведите область. Выделение учитывает и те звёзды, которые не показаны на экране."
    st.caption(guide)
    bar = (scatter and spec["color"]) or spec["kind"]==KINDS[2]
    fig.update_layout(dragmode=MODES[mode], height=406 if mobile else 490,
        margin=dict(l=5,r=9,t=34 if not overlay else 70,b=144 if bar else 18),
        hoverlabel=dict(namelength=-1), font_size=12)
    fig.update_xaxes(automargin=True,title_standoff=12)
    fig.update_yaxes(automargin=True,title_standoff=9)
    if bar:
        scale = fig.data[0].marker.colorbar if scatter else fig.data[0].colorbar
        # Plotly can paint horizontal titles over the ramp in narrow WebGL panels.
        title = scale.title.text
        scale.update(title_text="", tickangle=0, nticks=4 if mobile else 7)
        fig.add_annotation(x=.5, xref="paper", y=0, yref="paper", yanchor="top", yshift=-67,
                           text=title, showarrow=False, font_size=12)
    config = {"displayModeBar":True,"displaylogo":False,"modeBarButtonsToRemove":["select2d","lasso2d"],
        "toImageButtonOptions":dict(format=fmt.lower(),filename="gcrp-"+identity[:8],height=830,width=1320,scale=2 if fmt=="PNG" else 1)}
    output = vector_figure(fig) if fmt=="SVG" else fig
    if scatter and not overlay:
        widget = region_widget(identity,prefix+"scatter-"+mode+fmt)
        displayed = set(displays[0].source_id)
        if marks and marks[1]:displayed.update(row[0] for row in fig.data[-1].customdata)
        meta = {"spec":spec,"member_file":member_file,"diagram":CUSTOM,"group_filter":only}
        st.plotly_chart(output,width="stretch",key=widget,selection_mode=("points","box","lasso"),config=config,
             on_select=lambda:on_region(widget,identity,views[0][1],spec["x"],spec["y"],meta,displayed))
    else:
        st.plotly_chart(output,width="stretch",config=config,key=prefix+"plot-"+fmt)
    if marks:count_caption(*marks)
    if spec["errors"]:
        unavailable = [LABELS[spec[k]] for k in ("x","y")
                       if not any("_err_"+k in frame and frame["_err_"+k].notna().any() for frame in displays)]
        if unavailable:st.caption("Без отрезков погрешности · "+", ".join(unavailable))
    _stats(fits,spec)
    with st.expander("Какие данные попали на график", icon=":material/info:"):
        for text in short:st.caption(text)
        if scatter:
            st.caption("На больших графиках показана выборка. Статистика и выделение области используют все подходящие строки.")
            if spec["color"]:
                st.caption("Для цвета нужны измерения. Чтобы включить звёзды без этих значений, выберите «Один цвет».")
        if spec["errors"]:
            st.caption("Для BP−RP предполагается независимость ошибок. Для полного движения учитывается корреляция компонент. Отрезки до нуля на логарифмической шкале могут обрезаться.")
        if overlay:
            st.caption("Видимые звёздные величины зависят от расстояния и поглощения. Одна звезда может встречаться в нескольких запусках.")
    if scatter and selected and not overlay:
        if not views[0][1].source_id.eq(selected).any():st.caption("Выбранная звезда вне отбора или без нужных измерений.")
        st.button("Снять выбор звезды",on_click=st.session_state.pop,args=(state,None),key=prefix+"clear")
        display_star(identity,selected)


def show_custom(store, identity, folder, version, member_file, display_star, *, research=None):
    options = field_order(available(str(folder),version,member_file))
    if not options:
        st.info("В исследовании нет доступных числовых измерений.")
        return
    saved = presets(store)
    choices = templates(options, saved)
    prefix = _base(identity)
    notice = st.session_state.pop(prefix+"notice", None)
    if notice:st.toast(notice, icon=":material/check_circle:")
    selector = prefix+"template"
    ready = st.session_state.get(prefix+"from-ready")
    if ready:
        title, cutoff = ready
        if title in choices:
            choices[title] = dict(choices[title],cutoff=cutoff)
            if st.session_state.get(selector) != title:
                st.session_state[selector] = title
        else:
            st.warning("Для этого графика не хватает измерений. Выберите другой шаблон.")
    if selector in st.session_state and st.session_state[selector] not in choices:
        del st.session_state[selector]
        _reset(prefix)
    key = prefix+"fields-"+str(st.session_state.get(prefix+"revision",0))+"-"
    ids = current_ids(identity)
    mobile = any(s in st.context.headers.get("User-Agent","").lower() for s in ("iphone","mobile","android","ipad"))
    runs = _comparison(research,identity)
    with st.container(key="chart-layout"):
        controls, preview = st.columns([.34,.66],gap="small")
    with controls, st.container(key="chart-tools",border=True,gap="xsmall"):
        with st.container(horizontal=True,vertical_alignment="bottom",gap="xsmall"):
            picked = st.selectbox("Шаблон", list(choices),key=selector,persist_state="session",
                on_change=_reset,args=(prefix,),help="Выберите начальный график. Свои настройки можно сохранить для других исследований.")
            st.button("Вернуть настройки шаблона",key=prefix+"reset",icon=":material/restart_alt:",help="Вернуть настройки шаблона",
                      on_click=_reset,args=(prefix,))
        cfg = choices[picked]
        missing = [LABELS.get(f,f) for f in input_columns(cfg) if f not in options]
        if missing:
            st.warning("В этом исследовании недоступны некоторые поля. Проверьте замены. "+", ".join(missing))
        with st.expander("Настроить график",icon=":material/tune:",key=prefix+"mobile") if mobile else nullcontext():
            spec,overlay,only,problem = _controls(key,cfg,options,runs,bool(len(ids)))
            if not problem:
                _save_menu(store,prefix,saved,picked,spec)
    with preview, st.container(key="chart-preview",border=True,gap="xsmall"):
        if missing and not st.checkbox("Применить доступные поля без пропущенных условий", key=key+"ignore"):
            st.info("Выберите другой шаблон или проверьте подстановки и подтвердите их.")
            return
        if problem:
            st.info(problem)
            if spec["filters"] or spec["cutoff"]:
                st.button("Сбросить фильтры",key=key+"invalid",on_click=_clear_filters,args=(key,))
            return
        values,stats = load_view(folder,version,member_file,spec,ids if only else None)
        if not len(values):
            st.markdown("**Ни одна звезда не подошла**")
            st.caption(f"Из {number(stats['total'])} источников после условий осталось {number(stats['eligible'])}. "
                       f"Без измерений · {number(stats['missing'])}. Вне логарифмической шкалы · {number(stats['nonpositive'])}.")
            if spec["filters"] or spec["cutoff"]:
                st.button("Сбросить фильтры",on_click=_clear_filters,args=(key,),key=key+"empty")
            if spec["color"]:st.caption("Попробуйте «Один цвет», чтобы не требовать ещё одно измерение.")
            st.button("Начать заново",on_click=_reset,args=(prefix,),key=key+"default")
            return
        primary = research.get(identity) if research is not None else None
        cluster = research.catalogue.get(primary["cluster_id"]) if primary else None
        label = " ".join(cluster["primary_name"].split())+" · "+identity[:8] if cluster else identity[:8]
        views = [(label,values)]
        meta = [dict(run_id=identity,label=label,member_file=member_file,**stats)]
        for uid in overlay:
            run = runs[uid]
            fields = available(run["folder"],run["updated_at"],"membership.parquet")
            missing = [LABELS[f] for f in input_columns(spec) if f not in fields]
            if missing:
                st.warning(_label(run)+" · нет полей "+", ".join(missing))
                continue
            extra,counts = load_view(run["folder"],run["updated_at"],"membership.parquet",spec)
            if not len(extra):
                st.info(_label(run)+" · после отбора нет точек.")
                continue
            views.append((_label(run),extra))
            meta.append(dict(run_id=uid,label=_label(run),member_file="membership.parquet",**counts))
        _preview(identity,prefix,key,spec,views,meta,ids,only,member_file,display_star,mobile)
