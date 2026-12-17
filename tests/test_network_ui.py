import json
from pathlib import Path
from unittest.mock import MagicMock

import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp import desktop_ui as ui
from gcrp.jobs import Worker


URL="http://127.0.0.1:62400"
ID="b"*48


def test_network_ui_requires_matching_controller(monkeypatch):
    monkeypatch.setattr(ui,"is_network_panel",lambda:False)
    client=MagicMock()
    monkeypatch.setattr(ui.http.client,"HTTPConnection",client)
    response=client.return_value.getresponse.return_value.__enter__.return_value
    response.status=200
    response.getheader.return_value="a"*48
    state={"url":"https://192.168.2.6:8502","code":"00112233","fingerprint":"A"*64}
    response.read.return_value=json.dumps(state).encode()
    assert ui.network_request(URL,ID) is None
    response.getheader.return_value=ID
    assert ui.network_request(URL,ID,"enable","192.168.2.6")==state
    assert client.return_value.request.call_args.args[:3]==("POST","/lan","action=enable&ip=192.168.2.6")
    for bad in ("http://192.168.2.6:8502","https://example.org:85","https://192.168.2.6:8502/abc"):
        response.read.return_value=json.dumps({**state,"url":bad}).encode()
        assert ui.network_request(URL,ID) is None
    client.reset_mock()
    monkeypatch.setattr(ui,"is_network_panel",lambda:True)
    assert ui.network_request(URL,ID,"disable") is None
    client.assert_not_called()


def test_network_client_has_science_without_machine_management(tmp_path,monkeypatch):
    monkeypatch.setenv("GCRP_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING","1")
    monkeypatch.setenv("GCRP_LAUNCHER_URL",URL)
    monkeypatch.setenv("GCRP_LAUNCHER_INSTANCE",ID)
    monkeypatch.setenv("GCRP_LOCAL_AUTHORITY","127.0.0.1:9000")
    monkeypatch.setattr(Worker,"start",lambda w:w)
    st.cache_resource.clear()
    try:
        app=AppTest.from_file(str(Path(__file__).parents[1]/"src/gcrp/ui.py"),default_timeout=20).run()
        assert not app.exception
        assert app.sidebar.radio[0].options==["Каталог","Исследования","Сравнение","Проекты","Поиск звезды","Инструкция"]
        assert not any(b.label in ("Управление сеансами","Локальная сеть","Завершить работу GCRP") for b in app.button)
        assert not any("Токен" in i.label for i in app.text_input)
        app.sidebar.radio[0].set_value("Сравнение").run()
        assert not app.exception and app.title[0].value=="Сравнение скоплений"
        assert any("двух разных скоплений" in msg.value for msg in app.info)
        app.sidebar.radio[0].set_value("Исследования").run()
        assert not app.exception and not app.get("file_uploader")
        assert any(b.label=="Новое исследование" for b in app.button)
        assert not any("ZIP" in i.label for i in app.text_input)
    finally:
        st.cache_resource.clear()


def test_lan_dialog_rotates_and_turns_off(monkeypatch):
    requests=[]
    state={"interfaces":[{"ip":"192.168.1.6","name":"en0"}],"url":"","error":""}
    def handle(url,instance,action,ip):
        requests.append((action,ip))
        if action in ("enable","rotate"):
            state.update(url="https://192.168.1.6:8502",code="00112233" if action=="enable" else "00445566",fingerprint="D"*64)
        if action=="disable":
            state["url"]=""
        return state
    monkeypatch.setattr(ui,"network_request",handle)
    app=AppTest.from_string("""
from gcrp.desktop_ui import network_settings
network_settings("http://127.0.0.1:62400","b"*48)
""").run()
    def click(label):
        next(b for b in app.button if b.label==label).click().run()
        assert not app.exception
    click("Включить доступ")
    assert ("enable","192.168.1.6") in requests
    assert "00112233" in [x.value for x in app.code]
    click("Сменить код")
    assert "00445566" in [x.value for x in app.code]
    click("Отключить доступ")
    assert not app.code


def test_qr_fallback_when_launcher_image_is_unavailable():
    for value in (None, "https://example.org/q.png", "data:image/png;base64,invalid!", "data:image/png;base64,VGVzdA=="):
        assert ui._network_qr({"qr": value}) is None
    assert ui._network_qr({"qr":"data:image/png;base64,iVBORw0KGgo="}) == b"\x89PNG\r\n\x1a\n"
