"""Session controls for dashboards started by the native GCRP launcher."""

from dataclasses import dataclass, field
import base64
import binascii
import http.client
import json
import ipaddress
from urllib.parse import urlencode, urlsplit
import os
import re

import streamlit as st

from . import __version__


def _local_url(value):
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", str(value))
    return bool(match and int(match[1]) <= 65535)


def _identifier(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{48}", value))


@dataclass(frozen=True)
class DesktopSession:
    url: str
    control: str = field(repr=False)
    others: tuple[tuple[str, str], ...]


def read_session(url, instance):
    """Ask only the launcher that started this dashboard. No proxy or redirects."""
    if not _local_url(url) or not _identifier(instance):
        return None
    connection = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=2)
    try:
        connection.request("GET", "/sessions", headers={"X-GCRP-Panel": __version__})
        with connection.getresponse() as response:
            if response.status != 200 or response.getheader("X-GCRP-Instance") != instance:
                return None
            data = json.loads(response.read(65536))
        if data["version"] != __version__ or not _identifier(data["control"]):
            return None
        others = tuple((item["name"], item["url"]) for item in data["others"]
                       if _local_url(item["url"]) and item["url"] != url and isinstance(item["name"], str))
        return DesktopSession(url, data["control"], others)
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError):
        return None
    finally:
        connection.close()


def _show_work(queue, worker, *, confirming=False):
    jobs = queue.list(states=("running", "queued"))
    running = next((job for job in jobs if job["state"] == "running"), None)
    if running:
        st.write(f'Сейчас выполняется {running["cluster_name"]} · {running["display_id"]}.')
    queued = sum(job["state"] == "queued" for job in jobs)
    if queued:
        st.caption(f"Ожидают запуска · {queued}")
    if worker.waiting_for_worker.is_set():
        st.info("Очередь ведёт другой сеанс. Выход из этой панели не остановит его работу.")
    elif jobs:
        if confirming:
            st.warning("Выход прервёт работу этой панели. Чтобы сохранить прогресс на ближайшей контрольной точке, "
                       "нажмите «Отмена», откройте исследование, выберите «Приостановить» и дождитесь паузы.")
        st.caption("Очередь сможет продолжить работу в другом сеансе или при следующем запуске GCRP.")
    else:
        st.caption("В очереди нет активных исследований.")


@st.dialog("Управление сеансами")
def _manage(session, queue, worker):
    st.markdown(f"**GCRP {__version__}** · текущий сеанс")
    _show_work(queue, worker)
    st.link_button("Открыть страницу запуска", session.url, icon=":material/open_in_new:", width="stretch")
    if session.others:
        st.markdown("**Другие запущенные версии**")
        st.caption("Выберите версию, чтобы открыть её панель или завершить её сеанс. "
                   "Перед выходом проверьте, закончилась ли загрузка.")
        for name, url in session.others:
            st.link_button(name, url, icon=":material/open_in_new:", width="stretch")
    else:
        st.caption("Других запущенных версий не обнаружено.")
    st.caption("Закрытие вкладки оставляет GCRP в работе. Для выхода используйте «Завершить работу GCRP» в боковом меню.")


@st.dialog("Завершить работу GCRP?")
def _confirm_exit(session, queue, worker):
    st.write(f"Сеанс GCRP {__version__} завершится для всех его вкладок. Сохранённые данные останутся на компьютере.")
    _show_work(queue, worker, confirming=True)
    if session.others:
        st.caption("Продолжат работу другие версии — " + ", ".join(name for name, _ in session.others) + ".")
    cancel, confirm = st.columns(2)
    if cancel.button("Отмена", width="stretch"):
        st.rerun()
    # A native form replaces the disconnected dashboard with the launcher's reply.
    # Both interpolated values are strictly validated in read_session.
    with confirm:
        st.html(f"""
        <form action="{session.url}/stop" method="post" style="margin:0">
          <input type="hidden" name="control" value="{session.control}">
          <button type="submit" style="width:100%;min-height:2.5rem;padding:.25rem .5rem;
            border:1px solid #f89895;border-radius:.5rem;color:#321011;background:#ffaba7;
            font:inherit;font-weight:600;cursor:pointer">Завершить сеанс</button>
        </form>""")


def show_desktop_controls(queue, worker):
    url = os.getenv("GCRP_LAUNCHER_URL", "")
    instance = os.getenv("GCRP_LAUNCHER_INSTANCE", "")
    if is_network_panel() or not _local_url(url) or not _identifier(instance):
        return False
    with st.sidebar:
        st.markdown(":green[●] **GCRP работает**")
        manage = st.button("Управление сеансами", icon=":material/layers:", width="stretch")
        exit_requested = st.button("Завершить работу GCRP", icon=":material/power_settings_new:", width="stretch")
        lan = st.button("Локальная сеть",icon=":material/wifi:",width="stretch")
    if lan:
        network_settings(url,instance)
    if manage or exit_requested:
        session = read_session(url, instance)
        if session is None:
            st.sidebar.warning("Не удалось проверить сеанс. Откройте GCRP через значок приложения и попробуйте снова.")
        elif manage:
            _manage(session, queue, worker)
        else:
            _confirm_exit(session, queue, worker)
    return True


def is_network_panel():
    """The launcher pins the local authority. A LAN client cannot supply its own marker."""
    headers = st.context.headers
    authority = os.getenv("GCRP_LOCAL_AUTHORITY", "")
    return bool(headers.get("X-GCRP-Remote") or (authority and headers.get("Host") != authority))


def network_request(url,instance,action="",ip=""):
    if not _local_url(url) or not _identifier(instance) or is_network_panel():
        return None
    connection = http.client.HTTPConnection("127.0.0.1",int(url.rsplit(":",1)[1]),timeout=3)
    headers = {"X-GCRP-Panel":__version__,"X-GCRP-Instance":instance}
    try:
        if action:
            headers["Content-Type"]="application/x-www-form-urlencoded"
            connection.request("POST","/lan",urlencode({"action":action,"ip":ip}),headers)
        else:
            connection.request("GET","/lan",headers=headers)
        with connection.getresponse() as response:
            if response.status!=200 or response.getheader("X-GCRP-Instance")!=instance:
                return None
            state=json.loads(response.read(32768))
        if not isinstance(state,dict):
            return None
        if state.get("url"):
            address=urlsplit(state["url"])
            if (address.scheme!="https" or not ipaddress.IPv4Address(address.hostname).is_private
                    or not address.port or address.geturl()!=f"https://{address.hostname}:{address.port}"
                    or not re.fullmatch("[0-9]{8}",state["code"])
                    or not re.fullmatch("[0-9A-F]{64}",state["fingerprint"])):
                return None
        return state
    except (OSError,http.client.HTTPException,KeyError,TypeError,ValueError):
        return None
    finally:
        connection.close()


def _network_qr(state):
    prefix = "data:image/png;base64,"
    uri = state.get("qr")
    if not isinstance(uri, str) or not uri.startswith(prefix):
        return None
    try:
        data = base64.b64decode(uri[len(prefix):], validate=True)
    except binascii.Error:
        return None
    return data if data.startswith(b"\x89PNG\r\n\x1a\n") else None


@st.dialog("Локальная сеть")
def network_settings(url,instance):
    action,ip=st.session_state.pop("network-action",("",""))
    state=network_request(url,instance,action,ip)
    if state is None:
        st.error("Нет связи с приложением. Откройте GCRP ещё раз.")
        return
    def request(command,ip=""):
        st.session_state["network-action"]=(command,ip)

    if state.get("error"):
        st.warning(state["error"])
    if state.get("url"):
        st.markdown(":green[●] **Доступ включён**")
        qr = _network_qr(state)
        if qr:
            picture, instructions = st.columns([1, 1.45], vertical_alignment="center")
            picture.image(qr, width="stretch")
            instructions.write("Подключите телефон к той же сети. Наведите камеру на QR-код или откройте адрес вручную.")
            instructions.code(state["url"],language=None)
        else:
            st.write("На телефоне или другом компьютере в этой сети откройте адрес")
            st.code(state["url"],language=None)
        with st.expander("Показать код входа и отпечаток"):
            st.code(state["code"],language=None)
            st.caption("GCRP создаёт локальный сертификат. Браузер может показать предупреждение. "
                       "Сравните отпечаток SHA-256 в сведениях о сертификате с этим значением. "
                       "При несовпадении не вводите код.")
            st.code(state["fingerprint"],language=None,wrap_lines=True)
        with st.expander("Если на телефоне пустая вкладка"):
            activity = state.get("activity") or {}
            st.caption("Последние события от других устройств по часам основного компьютера")
            st.text(f"Начало HTTPS · {activity.get('hello') or 'нет попыток'}\n"
                    f"Запрос формы входа · {activity.get('page') or 'не поступал'}\n"
                    f"Вход по коду · {activity.get('login') or 'ещё не выполнен'}")
            st.button("Обновить сведения", key="refresh-network-check")
            st.caption("Если попыток нет, проверьте Wi-Fi и адрес. Если есть попытка HTTPS, но нет запроса формы, "
                       "браузер мог отклонить сертификат. При about:blank в Chrome на iPhone вставьте адрес целиком "
                       "в строку Safari. Вводите код только после проверки отпечатка.")
        st.caption("Смена кода или отключение доступа отсоединит все сетевые устройства. "
                   "Задачи и вкладки на этом компьютере продолжат работу.")
        reset,stop=st.columns(2)
        reset.button("Сменить код",on_click=request,args=("rotate",),width="stretch")
        stop.button("Отключить доступ",on_click=request,args=("disable",),width="stretch")
    else:
        st.write("Подключите телефон или другой компьютер к той же сети Wi-Fi или Ethernet.")
        choices={item["ip"]:item["name"] for item in state.get("interfaces") or []}
        if choices:
            selected=st.selectbox("Подключение",list(choices),format_func=lambda ip:f"{ip} · {choices[ip]}")
            st.button("Включить доступ",type="primary",width="stretch",on_click=request,args=("enable",selected))
        else:
            st.info("Нет подходящего локального IPv4-адреса. Подключитесь к сети и обновите список.")
        st.button("Обновить список",icon=":material/refresh:",key="refresh-lan")
        if state.get("error"):
            st.button("Забыть сеть",on_click=request,args=("disable",))
    st.caption("Передавайте код только доверенным людям. Они смогут видеть и скачивать данные, "
               "управлять проектами, запускать и приостанавливать исследования через ваш доступ к Gaia. "
               "Профиль, управление сеансами и хранилищем останутся на основном компьютере.")
    st.caption("GCRP запомнит сетевой интерфейс и подсеть. После перезапуска код изменится.")
