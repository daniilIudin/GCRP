"""Short, shared reading guides for the dashboard and the HTML report."""

SCATTER_PLOTS = {
    "Карта источников": ("x_deg", "y_deg", False),
    "Цвет — звёздная величина": ("BP−RP", "phot_g_mean_mag", True),
    "Собственные движения": ("pmra", "pmdec", False),
}
DISTRIBUTIONS = {
    "Параллаксы": ("parallax", "Параллакс, mas", 80),
    "Лучевые скорости": ("radial_velocity", "Лучевая скорость, км/с", 50),
}
RADIAL = "Радиальный профиль"

AXES = {
    "x_deg": "Смещение к востоку, °",
    "y_deg": "Смещение к северу, °",
    "BP−RP": "Цвет BP−RP",
    "phot_g_mean_mag": "Звёздная величина G",
    "pmra": "Движение к востоку, mas/год",
    "pmdec": "Движение к северу, mas/год",
    "p_member": "Членство",
    "radius_deg": "Радиус, °",
}

GUIDES = {
    "Карта источников": "Каждая точка — звезда на небе. Координаты (0, 0) отмечают центр выбранной области.",
    "Цвет — звёздная величина": "Чем выше звезда, тем ярче она выглядит с Земли. Чем правее, тем она краснее.",
    "Собственные движения": "Близкие точки — звёзды, которые движутся по небу примерно одинаково. Ищите плотную группу.",
    "Параллаксы": "У близких звёзд параллакс обычно больше. Чем выше столбец, тем больше звёзд в этом диапазоне.",
    "Лучевые скорости": "Слева от нуля звёзды приближаются к нам, справа — удаляются. Высокий столбец означает много звёзд с похожей скоростью.",
    RADIAL: "Чем правее, тем дальше от центра. Чем выше линия, тем больше звёзд на единицу площади неба.",
}

COLOR_GUIDES = {
    "p_member": "Цвет точки показывает вероятность принадлежности к скоплению по оценке модели.",
    "radius_deg": "Цвет точки показывает угловое расстояние от центра области.",
}

PROGRESS_GUIDE = "Каждая треть кольца — один этап. Цвет показывает выполненную часть, а процент в центре — общий прогресс."
RELIABILITY_GUIDE = (
    "Каждая точка — группа звёзд с похожей оценкой. Чем ближе точка к пунктиру, "
    "тем лучше прогноз модели совпадает с долей членов в эталонной выборке."
)
RECOVERY_GUIDE = (
    "Правее расположены более тусклые звёзды. Чем ниже линия, тем меньше доля звёзд Hubble, "
    "для которых нашлась однозначная пара в Gaia. Каждая линия — отдельное кольцо вокруг центра."
)


def scatter_color(data):
    if "p_member" in data and data["p_member"].notna().any():
        return "p_member"
    if "radius_deg" in data and data["radius_deg"].notna().any():
        return "radius_deg"
    return None


def reading_guide(title, color=None):
    note = GUIDES[title]
    if color in COLOR_GUIDES:
        note += " " + COLOR_GUIDES[color]
    return note


def radial_figure(radial):
    import plotly.express as px

    curves = {"density_detected": "Все в выборке"}
    if "density_members" in radial and radial["density_members"].notna().any():
        curves["density_members"] = "Члены по оценке модели"
    figure = px.line(radial.rename(columns=curves), x="outer_arcmin", y=list(curves.values()),
                     markers=True, labels={"outer_arcmin": "Радиус кольца, ′", "variable": "",
                                           "value": "Звёзд на 1 кв. угл. мин."})
    figure.update_layout(legend=dict(orientation="h", yanchor="top", y=-.24), margin=dict(t=15))
    return figure


def reliability_figure(bins):
    import plotly.express as px

    figure = px.line(bins, x="mean_probability", y="reference_positive_fraction", markers=True,
                     labels={"mean_probability": "Средняя оценка модели",
                             "reference_positive_fraction": "Доля членов по эталону"})
    figure.add_shape(type="line", x0=0, x1=1, y0=0, y1=1, layer="below",
                     line=dict(color="#8194a9", dash="dash", width=2))
    figure.update_xaxes(range=[0, 1], tickformat=".0%")
    figure.update_yaxes(range=[0, 1], tickformat=".0%")
    return figure


def recovery_figure(values):
    import plotly.express as px

    rings = [f"{lo:g}–{hi:g}′" for lo, hi in zip(values.radius_lower_arcmin, values.radius_upper_arcmin)]
    figure = px.line(values.assign(ring=rings), x="F606W_lower", y="recovery_fraction", color="ring",
                     markers=True, labels={"F606W_lower": "Звёздная величина F606W",
                                           "recovery_fraction": "Доля совпадений", "ring": "Радиус"})
    figure.update_yaxes(range=[0, 1], tickformat=".0%")
    figure.update_layout(legend=dict(orientation="h", yanchor="top", y=-.24), margin=dict(t=15))
    return figure


def scatter_figure(data, name, color, *, include_title=False):
    import plotly.express as px

    x, y, reverse = SCATTER_PLOTS[name]
    figure = px.scatter(data, x=x, y=y, color=color, labels=AXES, hover_name="source_id",
                        title=name if include_title else None, color_continuous_scale="Tealrose",
                        range_color=(0, 1) if color == "p_member" else None, render_mode="webgl", opacity=.65)
    figure.update_traces(marker_size=3)
    if reverse:
        figure.update_yaxes(autorange="reversed")
    figure.update_layout(height=420, margin=dict(l=10, r=10, t=45 if include_title else 16, b=10))
    if color:
        figure.update_coloraxes(colorbar=dict(orientation="h", y=-.24, yanchor="top", thickness=10,
                                              tickformat=".0%" if color == "p_member" else None))
    return figure
