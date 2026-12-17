from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.catalogue import normalized_name
from gcrp.geometry import Region
from gcrp.jobs import Queue, Worker
from gcrp.research import Research
from gcrp.storage import Store


@pytest.fixture
def research(tmp_path):
    r=Research(Store(tmp_path))
    samples={"omega":("NGC  5139","omega Cen","GCl 24"),
             "tuc":("NGC   104","47 Tuc"),
             "m3":("M   3","NGC 5272","Shared 3"),
             "m13":("M  13","NGC 6205","Shared 3"),
             "m30":("M 30","NGC 7099"),
             "x":("2MASS J00363352+4039450","M31 GC 51398"),
             "other":("NGC 2808","GCl 13"),
             "arp":("Cl Arp 2","Arp 2"),
             "pal":("Cl Pal 5","Pal 5"),
             "terzan":("Terzan 5","Terzan 11"),
             "old":("Old name","NGC 5139")}
    samples.update({f"n{i}":(f"NGC {8000+i}",) for i in range(19)})
    with r.store.connection() as db:
        db.execute("INSERT INTO catalogue_sources VALUES ('s','fixture','1','today','{}')")
        for key,names in samples.items():
            db.execute("INSERT INTO clusters(id,primary_name,status,host_galaxy,gaia_status,ra_deg,dec_deg) VALUES (?,?,?,?,?,10,4)",
                       (key,names[0],"merged" if key=="old" else "confirmed","M 31" if key=="x" else "Milky Way",
                        "sources_available" if key=="m3" else "not_assessed"))
            for name in names:
                db.execute("INSERT INTO cluster_aliases VALUES (?,?,?,'s')",(key,name,normalized_name(name)))
        db.execute("INSERT INTO clusters(id,primary_name,status) VALUES ('only','New 001','candidate')")
    return r


def test_known_spellings_and_unchanged_catalogue_identifiers(research):
    c=research.catalogue
    for cid,variants in {
        "m3":["M3","М 3","м-003","Мессье №3","Messier 3","NGC 5272","Ь3"],
        "m13":["М 13","Большое шаровое скопление в Геркулесе","Hercules","6205","NGC 06205","Мессье 13"],
        "omega":["NGC5139","omega centauri","ω Cen","Ω centauri","ОМЕГА ЦЕНТАВРА","5139","НГС 5139","тпс5139","GCl 24"],
        "tuc":["47 Тукана","47 Tucanae","47 Tuc","NGC-104","НГЦ 0104"],
        "arp":["Арп 2","Arp2"],"terzan":["Терзан 5"],"pal":["Паломар 5","Palomar 5"],
        "only":["New 001"]
    }.items():
        for text in variants:
            page=c.find(text)
            assert [row["id"] for row in page.rows]==[cid],text
            assert page.total==1
    assert c.find("13").rows[0]["id"]=="m13"
    assert c.find("47").rows[0]["id"]=="tuc"
    assert "NGC 6205" in c.find("6205").rows[0]["search_aliases"]
    assert "Омега Центавра" in c.find("NGC 5139").rows[0]["search_aliases"]
    assert normalized_name("Омега Центавра")==""
    assert "Омега Центавра" not in c.get("omega")["aliases"]


def test_fuzzy_hints_do_not_launch_or_change_digits(research):
    c=research.catalogue
    for term,correct in [("Омега Центвара","Омега Центавра"),("NCG 5139","NGC 5139"),("Терзн 5","Terzan 5")]:
        page=c.find(term)
        assert page.total==0 and page.suggestions==(correct,)
        assert not c.search(term)
        with pytest.raises(ValueError):
            c.resolve_exact(term)
    for text in ["NGC 5138","NGC51389","?!", "%_*","неизвестное","🪐","51398x"]:
        assert c.find(text).total==0 and not c.find(text).suggestions
    assert c.resolve_exact("М13")["id"]=="m13"
    assert c.resolve_exact("ω Cen")["id"]=="omega"
    for term in ["NGC 513","Shared 3","13","", "??"]:
        with pytest.raises(ValueError):
            c.resolve_exact(term)


def test_prefix_does_not_merge_objects_or_join_subobject_numbers(research):
    with research.store.connection() as db:
        db.execute("INSERT INTO cluster_aliases VALUES ('other','Cl Terzan 5','CLTERZAN5','s')")
        db.execute("INSERT INTO cluster_aliases VALUES ('x','Cl Pal 13 9','CLPAL139','s')")
    assert {r["id"] for r in research.catalogue.search("Терзан 5")}=={"terzan","other"}
    assert research.catalogue.search("Pal 139")==[]
    assert research.catalogue.search("Cl Pal 13 9")[0]["id"]=="x"
    with pytest.raises(ValueError):
        research.catalogue.resolve_exact("Terzan 5")


def test_unique_paging_and_live_filters(research):
    c=research.catalogue
    assert len(c.search("shared3"))==2
    first=c.find("NGC8",limit=12)
    second=c.find("NGC8",offset=12)
    assert first.total==second.total==19
    assert [r["id"] for r in first.rows+second.rows]==[f"n{i}" for i in range(19)]
    assert c.find("NGC8",host="M 31").total==0
    assert c.find("NGC8",with_research=True).total==0
    assert not c.find("M3",host="M 31").rows
    assert c.find("M",gaia_status="sources_available").total==1
    research.create("n13",Region(10,4,1),products=[])
    found=c.find("NGC8",with_research=True)
    assert found.total==1 and found.rows[0]["research_count"]==1
    with research.store.connection() as db:
        db.execute("INSERT INTO cluster_aliases VALUES ('n13','Test new','TESTNEW','s')")
    assert c.find("Test new").rows[0]["id"]=="n13"


def test_live_ui_suggestions_paging_filters_return_and_recent(research,monkeypatch):
    st.cache_resource.clear()
    monkeypatch.setenv("GCRP_DATA_DIR",str(research.store.root))
    monkeypatch.setenv("GCRP_NO_KEYRING","1")
    monkeypatch.setattr(Worker,"start",lambda worker:worker)
    queue=Queue(research)
    r1=research.create("m13",Region(10,4,1),products=[])
    r2=research.create("omega",Region(10,4,1),products=[])
    number=queue.get(queue.enqueue(r1["id"]))["display_id"]
    script=Path(__file__).parents[1]/"src/gcrp/ui.py"
    app=AppTest.from_file(str(script),default_timeout=20).run()
    def click(label):
        next(b for b in app.button if b.label==label).click().run()
        assert not app.exception
    def search(term,key="catalogue_search"):
        app.text_input(key=key).set_value(term).run()
        assert not app.exception
    app.sidebar.radio[0].set_value("Каталог").run()
    click("Омега Центавра")
    assert app.text_input(key="catalogue_search").value=="Омега Центавра"
    assert app.button(key="open-omega")
    search("NGC 8")
    click("Далее")
    assert app.button(key="open-n18")
    search("М3")
    assert app.button(key="open-m3") and not any(b.key=="open-m30" for b in app.button)
    app.checkbox(key="catalogue_saved").check().run()
    click("Сбросить фильтры")
    assert app.button(key="open-m3")
    search("NCG 5139")
    click("NGC 5139")
    assert app.text_input(key="catalogue_search").value=="NGC 5139"
    click("NGC 5139")
    click("К каталогу")
    assert app.text_input(key="catalogue_search").value=="NGC 5139"
    app.sidebar.radio[0].set_value("Исследования").run()
    search("6205","research_filter")
    assert app.button(key="open-research-"+r1["id"])
    assert not any(b.key=="open-research-"+r2["id"] for b in app.button)
    search(number,"research_filter")
    assert app.button(key="open-research-"+r1["id"])
    click("Новое исследование")
    assert app.button(key="recent-omega")
    search("NGC8","new_cluster_search")
    click("Далее")
    click("NGC 8013")
    click("Выбрать другое скопление")
    assert app.text_input(key="new_cluster_search").value=="NGC8"
    assert app.button(key="choose-cluster-n13")
    search("47 Тукана","new_cluster_search")
    click("NGC 104")
    assert any(b.label=="Запустить исследование" for b in app.button)
    assert len(research.list())==2 and len(queue.list())==1
    st.cache_resource.clear()
