from streamlit.testing.v1 import AppTest


def test_guide_renders_without_research_or_credentials():
    app = AppTest.from_string("from gcrp.guide_ui import show_guide\nshow_guide(lambda: None)").run()
    assert not app.exception
    assert app.title[0].value == "Как пользоваться GCRP"
    assert app.button[0].label == "Открыть исследования"
    guide = " ".join(item.value for item in app.markdown)
    for label in ("Запустить исследование", "Продолжить исследование", "Звёзды", "Запросы Gaia", "GCRP-000001",
                  "Переотправить как новую", "CSV", "FITS", "Parquet", "PDF", "DOCX",
                  "общий прогресс исследования", "Завершить работу GCRP", "Завершить сеанс", "Открыть страницу запуска"):
        assert label in guide
