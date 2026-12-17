import json
from unittest.mock import MagicMock

import pytest
from streamlit.testing.v1 import AppTest

from gcrp import __version__
from gcrp import desktop_ui as ui

URL, OTHER = "http://127.0.0.1:64300", "http://127.0.0.1:61008"
INSTANCE, CONTROL = "a" * 48, "b" * 48


@pytest.mark.parametrize("url", [
    "", "https://example.org:80", "http://localhost:80", "http://127.0.0.1:0",
    "http://127.0.0.1:65536", URL + "/open", URL + "?x=1", URL + "@example.org",
])
def test_no_control_request_to_untrusted_url(monkeypatch, url):
    client = MagicMock()
    monkeypatch.setattr(ui.http.client, "HTTPConnection", client)
    assert ui.read_session(url, INSTANCE) is None
    client.assert_not_called()


def test_session_checks_response_before_enabling_confirmation(monkeypatch):
    connection = MagicMock()
    client = MagicMock(return_value=connection)
    monkeypatch.setattr(ui.http.client, "HTTPConnection", client)
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.getheader.return_value = INSTANCE
    good = dict(version=__version__, control=CONTROL,
                others=[dict(name="Other", url=OTHER), dict(name="Self", url=URL),
                        dict(name="Bad", url="https://example.org")])
    response.read.return_value = json.dumps(good).encode()
    result = ui.read_session(URL, INSTANCE)
    client.assert_called_once_with("127.0.0.1", 64300, timeout=2)
    connection.request.assert_called_once_with("GET", "/sessions", headers={"X-GCRP-Panel": __version__})
    assert result.others == (("Other", OTHER),)
    assert result.control == CONTROL and CONTROL not in repr(result)
    response.getheader.return_value = "c" * 48
    assert ui.read_session(URL, INSTANCE) is None
    response.getheader.return_value = INSTANCE
    response.status = 303
    assert ui.read_session(URL, INSTANCE) is None
    response.status = 200
    for data in (b"not json", b"{}", json.dumps(dict(good, version="0")).encode(),
                 json.dumps(dict(good, control='"bad')).encode()):
        response.read.return_value = data
        assert ui.read_session(URL, INSTANCE) is None
    connection.request.side_effect = TimeoutError
    assert ui.read_session(URL, INSTANCE) is None
    assert connection.close.call_count == client.call_count


PANEL = """
import streamlit as st
from types import SimpleNamespace
from gcrp.desktop_ui import show_desktop_controls
queue = SimpleNamespace(list=lambda **kw: st.session_state.get('jobs', []))
worker = SimpleNamespace(waiting_for_worker=SimpleNamespace(is_set=lambda: st.session_state.get('external', False)))
show_desktop_controls(queue, worker)
"""


def test_controls_on_demand_cancel_and_warning(monkeypatch):
    monkeypatch.delenv("GCRP_LAUNCHER_URL", raising=False)
    read = MagicMock(return_value=ui.DesktopSession(URL, CONTROL, (("GCRP 0.4.5", OTHER),)))
    monkeypatch.setattr(ui, "read_session", read)
    app = AppTest.from_string(PANEL).run()
    assert not app.exception and not app.button
    monkeypatch.setenv("GCRP_LAUNCHER_URL", URL)
    monkeypatch.setenv("GCRP_LAUNCHER_INSTANCE", INSTANCE)
    app.run()
    assert not app.exception and any("GCRP работает" in x.value for x in app.sidebar.markdown)
    read.assert_not_called()
    app.sidebar.button[0].click().run()
    read.assert_called_once_with(URL, INSTANCE)
    assert not app.exception
    assert [link.proto.url for link in app.get("link_button")] == [URL, OTHER]
    assert not app.get("html")
    app.session_state["jobs"] = [dict(state="running", cluster_name="M3", display_id="GCRP-000090")]
    app.sidebar.button[1].click().run()
    assert not app.exception and any("Приостановить" in x.value for x in app.warning)
    assert any("GCRP-000090" in x.value for x in app.markdown)
    assert any("GCRP 0.4.5" in x.value for x in app.caption)
    body = app.get("html")[0].proto.body
    assert f'action="{URL}/stop"' in body and 'method="post"' in body and OTHER not in body
    next(b for b in app.button if b.label == "Отмена").click().run()
    assert not app.exception and not app.get("html")
    app.session_state["external"] = True
    app.sidebar.button[1].click().run()
    assert any("Очередь ведёт другой сеанс" in x.value for x in app.info)
    assert not app.warning
    read.return_value = None
    app.sidebar.button[1].click().run()
    assert not app.exception and not app.get("html")
    assert any("Не удалось проверить сеанс" in x.value for x in app.sidebar.warning)
