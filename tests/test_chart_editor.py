from types import SimpleNamespace

import pandas as pd

from gcrp import chart_editor as editor
from gcrp.chart_editor import BUILTINS, _guide, _tags, templates, field_order, heading
from gcrp.custom_chart import DEFAULT, KINDS, make_figure, presets
from gcrp.storage import Store


def test_templates_do_not_require_missing_photometry_or_membership():
    options=field_order(["ruwe","pmdec","pmra_error","pmra","radius_deg"])
    available=templates(options,{})
    assert list(available)==["Собственные движения","Плотность движений"]
    assert all(item["color"] is None for item in available.values())
    assert options[-1]=="pmra_error"
    assert next(iter(templates(["ra"],{}).values()))["kind"]=="Гистограмма"
    assert BUILTINS["Цвет и яркость"]==DEFAULT


def test_template_names_and_reuse_without_overwrite(tmp_path):
    store=Store(tmp_path)
    old=dict(DEFAULT,cutoff=80)
    presets(store,"Цвет и яркость",old)
    assert presets(store,"Цвет и яркость",DEFAULT,create_only=True) is None
    available=templates(["phot_g_mean_mag","BP−RP","p_member"],presets(store))
    assert available["Цвет и яркость"]["cutoff"]==0
    assert available["Мои · Цвет и яркость"]["cutoff"]==80


def test_swap_moves_log_scale_and_reorients_magnitude(monkeypatch):
    state=dict(ax="phot_g_mean_mag",ay="parallax",alogx=True,alogy=False,aflip=False,
               bthreshold=95,athreshold=80,arules=["parallax"])
    state.update({"amin-parallax":2.,"amax-parallax":3.})
    monkeypatch.setattr(editor,"st",SimpleNamespace(session_state=state))
    editor._swap("a")
    assert (state["ax"],state["ay"])==("parallax","phot_g_mean_mag")
    assert state["aflip"] and state["alogy"] and not state["alogx"]
    editor._swap("a")
    assert not state["aflip"] and state["alogx"]
    editor._clear_filters("a")
    assert state["amin-parallax"] is state["amax-parallax"] is None
    assert not state["arules"] and state["athreshold"]==0
    assert state["bthreshold"]==95 and state["ax"]=="phot_g_mean_mag"


def test_ready_handoff_and_reset_are_scoped(monkeypatch):
    state={"editor-id-fields-2-x":"parallax","editor-else-fields-1-x":"ra","star_id":"88"}
    monkeypatch.setattr(editor,"st",SimpleNamespace(session_state=state))
    editor.edit_ready("id","Цвет — звёздная величина",90)
    assert state["editor-id-from-ready"]==("Цвет и яркость",90)
    assert state["plots-mode-id"]=="Своя диаграмма"
    assert state["star_id"]=="88" and state["editor-else-fields-1-x"]=="ra"
    assert "editor-id-fields-2-x" not in state


def test_angular_map_does_not_stretch_or_constrain_other_plots():
    stars=pd.DataFrame(dict(source_id=["1","2"],x_deg=[1.,2.],y_deg=[4.,5.]))
    spec=dict(BUILTINS["Карта источников"],color=None)
    for kind in (KINDS[0],KINDS[2]):
        fig,_=make_figure(stars,dict(spec,kind=kind))
        assert fig.layout.yaxis.scaleanchor=="x" and fig.layout.yaxis.scaleratio==1
    other,_=make_figure(stars,dict(spec,log_x=True))
    assert other.layout.yaxis.scaleanchor is None


def test_chart_text_follows_measurements_and_cuts():
    spec=dict(DEFAULT,cutoff=90,log_x=False,log_y=False,errors=False,
              filters=[dict(key="radius_deg",lo=0.,hi=.3)])
    assert heading(spec)=="Цвет и яркость"
    assert "сверху" in _guide(spec,False)
    assert "снизу" in _guide(dict(spec,flip=False),False)
    assert "Членство ≥ 90%" in _tags(spec,False)
    assert "Радиус, ° 0…0.3" in _tags(spec,False)
