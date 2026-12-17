from __future__ import annotations

import sqlite3

import streamlit as st

from .config import delete_token, normalize_token, save_token
from .display_preferences import TIME_STYLES, format_display_time, load_time_style, save_time_style
from .download_preferences import load_parallel_download, save_parallel_download
from .maintenance import cleanup_candidates, remove_candidates, storage_sizes, vacuum_database
from .profile import check_access, latest_access_check
from .storage import utc_now


ACCESS_LABELS = {
    "available": "Служба ответила",
    "unauthorized": "Требуется действительный токен",
    "forbidden": "Служба отклонила доступ",
    "quota": "Сработало ограничение квоты или частоты",
    "http_error": "Служба вернула неожиданный HTTP-ответ",
    "timeout": "Истекло время ожидания",
    "unreachable": "Связаться со службой не удалось",
    "transport_error": "Ошибка сетевого соединения",
}


def show_display_settings(root):
    key = "gcrp-time-style"

    def save_selection():
        try:
            save_time_style(root, st.session_state[key])
        except OSError:
            st.session_state["time_style_save_error"] = True

    with st.expander("Настройки"):
        style = st.radio("Формат даты и времени", list(TIME_STYLES),
                         index=list(TIME_STYLES).index(load_time_style(root)),
                         format_func=TIME_STYLES.__getitem__, key=key, on_change=save_selection)
        st.caption(f"Пример · {format_display_time(utc_now(), style)}")
        if st.session_state.pop("time_style_save_error", False):
            st.warning("Не удалось сохранить настройку. Формат действует в текущем сеансе.")
    return style


def show_latest_access(settings, time_style="numeric"):
    result = latest_access_check(settings.data_dir)
    if not result:
        st.caption("Проверку доступа ещё не запускали.")
        return
    st.caption(f"Последняя проверка · {format_display_time(result['checked_at'], time_style)} · {result['mode']}")
    st.table([
        {"Служба": check["service"], "HTTP": str(check["http_status"] or "—"),
         "Результат": ACCESS_LABELS[check["state"]]}
        for check in result["checks"]
    ])


def show_profile(settings, refresh_settings, time_style="numeric"):
    with st.expander("Профиль", expanded=False):
        st.code(settings.masked_mode)
        if settings.credential_source in ("environment", "dotenv"):
            source = "переменной окружения" if settings.credential_source == "environment" else "файла .env"
            st.caption(f"Активный токен задан в {source}. Он имеет приоритет над системным хранилищем.")
        if settings.keyring_unavailable:
            st.caption("Системное хранилище токенов недоступно или отключено в конфигурации.")
        notice = st.session_state.pop("gaia_profile_notice", "")
        if notice:
            st.success(notice)
        with st.form("gaia_profile", clear_on_submit=True):
            value = st.text_input("Токен Gaia@AIP", type="password", autocomplete="off")
            save = st.form_submit_button("Сохранить в системном хранилище")
        remove = st.button("Удалить сохранённый токен")
        if save or remove:
            _update_token(save, value, refresh_settings)
        show_access_check_button(settings, "profile")
        show_latest_access(settings, time_style)
        st.caption("Проверка открывает службы. Доступ к отдельному продукту и остаток квоты определяются архивом.")


def show_access_check_button(settings, scope):
    if st.button("Проверить доступ", key=f"gaia-check-{scope}"):
        try:
            with st.spinner("Проверяем TAP и Data Delivery…"):
                check_access(settings)
        except OSError:
            st.error("Не удалось сохранить результат проверки.")


def show_download_mode(settings, refresh_settings):
    root = settings.data_dir
    with st.expander("Режим загрузки"):
        st.caption(f"Одновременно до {settings.tap_parallel_tables} дополнительных таблиц TAP. "
                   "Выбор применяется при следующем запуске или возобновлении.")
        with st.form("gaia-load-mode"):
            parallel = st.checkbox("Загружать две таблицы одновременно", value=load_parallel_download(root))
            apply = st.form_submit_button("Применить режим загрузки", type="primary")
        if apply:
            try:
                save_parallel_download(root, parallel)
            except OSError as error:
                st.error(str(error))
            else:
                refresh_settings()
                st.toast("Режим загрузки сохранён.")
                st.rerun()


def _update_token(save, value, refresh_settings):
    if save:
        try:
            normalize_token(value)
        except ValueError:
            st.error("Введите выданный Gaia@AIP токен без пробелов и переносов внутри.")
            return
    try:
        if save:
            save_token(value)
        else:
            delete_token()
    except Exception:
        st.error("Системное хранилище отклонило операцию. Проверьте доступ к связке ключей или диспетчеру учётных данных.")
        return
    refresh_settings()
    st.session_state["gaia_profile_notice"] = "Токен сохранён." if save else "Сохранённый токен удалён."
    st.rerun()


def _size(count):
    if count < 1024:
        return f"{count} Б"
    for unit in ("КиБ", "МиБ", "ГиБ", "ТиБ"):
        count /= 1024
        if count < 1024 or unit == "ТиБ":
            return f"{count:.1f} {unit}"


def show_storage(store, queue):
    st.title("Хранилище")
    sizes = storage_sizes(store)
    st.metric("Данные GCRP на диске", _size(sum(sizes.values())))
    with st.expander("Что занимает место и где лежат данные"):
        st.code(str(store.root))
        labels = {"SQLite": "База исследований", "research": "Результаты исследований", "regions": "Выборки по областям",
                  "products": "Дополнительные таблицы", "reports": "Отчёты", "backups": "Резервные копии"}
        st.dataframe([{"Раздел": labels.get(name,name), "Размер": _size(size)}
                      for name, size in sorted(sizes.items(),key=lambda item:-item[1])], hide_index=True, width="stretch")
    with st.expander("Сжать базу данных"):
        busy = bool(queue.list(states=("queued", "running"), limit=1))
        if busy:
            st.caption("Сжатие доступно после завершения активных исследований.")
        if st.button("Сжать базу", disabled=busy):
            try:
                before, after = vacuum_database(store)
            except sqlite3.Error:
                st.error("Сжать базу не удалось. Проверьте свободное место и повторите после завершения операций.")
            else:
                st.success(f"Размер базы до операции {_size(before)}, после {_size(after)}.")
    cleanup = st.expander("Удалить старые копии",key="storage-cleanup",on_change="rerun")
    if cleanup.open:
        with cleanup:
            show_storage_cleanup(store)


def show_storage_cleanup(store):
    candidates = {item.relative: item for item in cleanup_candidates(store)}
    if not candidates:
        st.info("Нет резервных копий или свободных снимков схемы, доступных для удаления.")
        return
    st.caption("Снимки, связанные с исследованиями, исключены из списка. Удаление резервной копии убирает возможность отката соответствующего переноса каталога.")
    selected = st.multiselect("Файлы и папки для удаления", list(candidates),
                              format_func=lambda name: f"{name} · {_size(candidates[name].bytes)}")
    confirm = st.checkbox("Подтверждаю безвозвратное удаление выбранных файлов", disabled=not selected)
    if st.button("Удалить выбранное", disabled=not confirm or not selected):
        try:
            removed = remove_candidates(store, selected)
        except (ValueError, OSError, sqlite3.Error):
            st.error("Операция остановилась. Обновите список перед повторной попыткой.")
        else:
            st.success(f"Удалено объектов: {len(removed)}. Размер файлов {_size(sum(item.bytes for item in removed))}.")
