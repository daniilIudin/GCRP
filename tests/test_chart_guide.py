import pandas as pd
import pytest

from gcrp.chart_guide import (
    AXES, COLOR_GUIDES, DISTRIBUTIONS, GUIDES, RADIAL, SCATTER_PLOTS, radial_figure,
    reading_guide, recovery_figure, reliability_figure, scatter_color, scatter_figure,
)


def test_guides_cover_every_chart_and_only_describe_visible_scale():
    assert set(GUIDES) == {*DISTRIBUTIONS, *SCATTER_PLOTS, RADIAL}
    for title in GUIDES:
        assert 0 < len(reading_guide(title)) < 150
    title = "Карта источников"
    data = pd.DataFrame({"radius_deg": [.1, .2]})
    assert scatter_color(data) == "radius_deg"
    data["p_member"] = [float("nan"), float("nan")]
    assert COLOR_GUIDES["radius_deg"] in reading_guide(title, scatter_color(data))
    data.loc[0, "p_member"] = .88
    assert COLOR_GUIDES["p_member"] in reading_guide(title, scatter_color(data))
    assert scatter_color(data.iloc[:0]) is None
    assert reading_guide(title, None) == GUIDES[title]


@pytest.mark.parametrize("name", SCATTER_PLOTS)
def test_scatter_labels_and_magnitude_direction(name):
    x, y, _ = SCATTER_PLOTS[name]
    data = pd.DataFrame({"source_id": ["913000000000000001"], x: [.8], y: [2.1], "p_member": [.85]})
    fig = scatter_figure(data, name, scatter_color(data))
    assert fig.layout.xaxis.title.text == AXES[x] and fig.layout.yaxis.title.text == AXES[y]
    assert (fig.layout.yaxis.autorange == "reversed") == (y == "phot_g_mean_mag")
    assert fig.layout.coloraxis.colorbar.tickformat == ".0%"
    assert tuple(fig.data[0].marker.color) == (.85,)


def test_profiles_and_validation_match_their_guides():
    density = pd.DataFrame({"outer_arcmin":[1,2], "density_detected":[4.,2.], "density_members":[3.,.5]})
    fig = radial_figure(density)
    assert [trace.name for trace in fig.data] == ["Все в выборке", "Члены по оценке модели"]
    assert tuple(fig.data[1].y) == (3.,.5)
    detected_only = radial_figure(density.assign(density_members=float("nan")))
    assert [trace.name for trace in detected_only.data] == ["Все в выборке"]
    check = reliability_figure(pd.DataFrame({"mean_probability":[.8],"reference_positive_fraction":[.6]}))
    line, = check.layout.shapes
    assert (line.x0,line.y0,line.x1,line.y1,line.line.dash) == (0,0,1,1,"dash")
    matches = recovery_figure(pd.DataFrame({"radius_lower_arcmin":[0,.5],"radius_upper_arcmin":[.5,1],
                                           "F606W_lower":[13,13],"recovery_fraction":[.4,.8]}))
    assert [curve.name for curve in matches.data] == ["0–0.5′","0.5–1′"]
    assert matches.layout.yaxis.tickformat == ".0%"
