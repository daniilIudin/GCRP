<div align="center">

<img src="docs/assets/banner.svg" alt="GCRP — Gaia DR4 Globular Cluster Research Platform" width="100%">

<br>

[![Последний релиз](https://img.shields.io/github/v/release/daniilIudin/GCRP?style=flat-square&color=6DD9CD&label=%D1%80%D0%B5%D0%BB%D0%B8%D0%B7)](https://github.com/daniilIudin/GCRP/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/daniilIudin/GCRP/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/daniilIudin/GCRP/actions/workflows/ci.yml)
[![Скачиваний](https://img.shields.io/github/downloads/daniilIudin/GCRP/total?style=flat-square&color=6DD9CD&label=%D1%81%D0%BA%D0%B0%D1%87%D0%B8%D0%B2%D0%B0%D0%BD%D0%B8%D0%B9)](https://github.com/daniilIudin/GCRP/releases)
[![License](https://img.shields.io/badge/license-MIT-6DD9CD?style=flat-square)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11-3776AB?style=flat-square)
![Платформы](https://img.shields.io/badge/macOS%20(Apple%20Silicon)%20%C2%B7%20Windows%20x64-132139?style=flat-square)

[English](README.md) · **Русский**

**Локальная научная платформа для воспроизводимого анализа шаровых скоплений по данным Gaia DR4.**
Выберите скопление, загрузите наблюдения из Gaia, оцените вероятность членства звёзд и получите диаграммы, карты и отчёты. Всё работает на вашем компьютере, сервер и GPU не нужны.

[Скачать](#скачать) · [Что умеет](#что-умеет) · [Быстрый старт](#быстрый-старт) · [Документация](#документация)

</div>

---

## Скачать

| | Файл | Требования |
|---|---|---|
| <img src="https://cdn.simpleicons.org/apple/EDF4FF" height="18"> **macOS** | [**GCRP-mac-arm64.zip**](https://github.com/daniilIudin/GCRP/releases/latest/download/GCRP-mac-arm64.zip) | macOS 14 или новее, Apple Silicon (M1 и новее) |
| <img src="https://cdn.simpleicons.org/windows11/6DD9CD" height="18"> **Windows** | [**GCRP-windows-x64.exe**](https://github.com/daniilIudin/GCRP/releases/latest/download/GCRP-windows-x64.exe) | Windows 11 x64, права администратора не нужны |

Эти ссылки всегда ведут на **последний стабильный релиз**. Контрольные суммы: [SHA256SUMS](https://github.com/daniilIudin/GCRP/releases/latest/download/SHA256SUMS). Предыдущие версии с номерами в названиях файлов: [все релизы](https://github.com/daniilIudin/GCRP/releases).

**Перед первым запуском:**

1. Установите [CPython 3.11](https://www.python.org/downloads/release/python-3119/). При первом открытии GCRP скачает научные библиотеки из PyPI (нужен интернет, один раз).
2. **macOS:** распакуйте ZIP, перенесите `GCRP.app` в «Программы» и откройте. Приложение не нотаризовано Apple, поэтому система может заблокировать первый запуск. Откройте «Системные настройки → Конфиденциальность и безопасность» и нажмите «Всё равно открыть».
3. **Windows:** запустите `.exe`. У установщика нет сертификата подписи, поэтому SmartScreen может показать предупреждение: «Подробнее → Выполнить в любом случае». Сборка для Windows проверена командой проекта на Windows 11 x64, об ошибках пишите в [issues](https://github.com/daniilIudin/GCRP/issues/new/choose).
4. Для загрузки новых наблюдений нужен токен [Gaia@AIP](https://gaia.aip.de/). Просмотр уже полученных результатов работает без сети.

Подробно: [установка, обновление и выход](desktop/INSTALL.md).

> Версия исходного кода в этой ветке: **1.1.1**

## Что умеет

- **Каталог скоплений.** Более 40 тысяч объектов из SIMBAD и каталога Харриса, поиск по основным и альтернативным названиям, номеру и популярным русским названиям.
- **Надёжная загрузка из Gaia DR4.** Полные конусы без глобального `TOP N`, сохранённые задания, продолжение с проверенного фрагмента после обрыва, понятное состояние автоповторов.
- **Вероятность членства.** Смесовая модель с учётом ошибок, ковариаций и пропусков. Можно сравнить XD, CatBoost, случайный лес, GMM и HDBSCAN. Для звезды виден разбор оценки.
- **Диаграммы и «Лаборатория».** Цвет — звёздная величина, собственные движения, профили. Выделяйте группу рамкой или лассо, сохраняйте её и выгружайте данные.
- **Карта неба.** Снимок DSS2 с положениями Gaia и векторами движения.
- **Свои графики.** Конструктор с фильтрами, шкалами, трендом, корреляциями и наложением до четырёх запусков. PNG, SVG, HTML.
- **Сравнение скоплений и исследований**, серии запусков, проекты и архив.
- **Экспорт.** CSV, FITS, Parquet, PDF, DOCX и автономный HTML-отчёт.
- **Воспроизводимость.** Для каждого запуска сохраняются конфигурация, версии библиотек, контрольные суммы и снимок кода.
- **Доступ с телефона** в локальной сети по HTTPS и QR-коду (включается явно).

> **Научная оговорка.** Вероятности членства не откалиброваны извне, а в плотных ядрах скоплений модель имеет известные ограничения. Результаты требуют проверки по литературе. См. [методологию](docs/methodology.md) и [протокол проверок](docs/verification_protocol.md).

## Быстрый старт

1. Скачайте и запустите приложение (см. выше).
2. В разделе **Каталог** найдите скопление, например `NGC 5272` (M 3), нажмите **Начать исследование**, выберите модели и нажмите **Запустить исследование**.
3. Дождитесь загрузки. Прогресс виден в карточке исследования, а при обрыве связи GCRP продолжит сам.
4. Когда исследование появится в **Исследования → Готовые**, откройте его: **Диаграммы**, **Лаборатория**, **Карта неба**, **Экспорт**.

Из командной строки (установка из исходников):

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt      # Windows: .venv\Scripts\python.exe
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -m streamlit run src/gcrp/ui.py              # откройте http://127.0.0.1:8501
```

```sh
gcrp catalogue --search "NGC 5139"            # поиск в каталоге
gcrp new-run "NGC 5272" --plan-only           # посмотреть план загрузки
gcrp new-run "NGC 5272" --radius 0.75         # запустить исследование
```

## Документация

| | |
|---|---|
| [Руководство пользователя](docs/user_guide.md) | Все разделы приложения пошагово |
| [Установка и обновление](desktop/INSTALL.md) | macOS, Windows, локальная сеть |
| [Методология](docs/methodology.md) | Как оценивается членство и что это значит |
| [Архитектура](docs/architecture.md) | Устройство проекта |
| [Проверки и ограничения](docs/verification_protocol.md) | Что проверено, а что нет |
| [История изменений](CHANGELOG.md) | Что нового в каждой версии |
| [Технический справочник](docs/reference.ru.md) | Статус, запуск из исходников, команды, данные и наука |
| [Сборка установщиков](desktop/BUILD.md) | Для разработчиков |
| [Участие в разработке](CONTRIBUTING.md) | Как предложить изменение |
| [Безопасность](SECURITY.md) | Как сообщить об уязвимости |

## Участие

Ошибки и идеи принимаются в [Issues](https://github.com/daniilIudin/GCRP/issues/new/choose), код — через pull request. Правила описаны в [CONTRIBUTING.md](CONTRIBUTING.md). Не публикуйте свой токен Gaia@AIP в issue.

## Лицензия

[MIT](LICENSE). Встроенные шрифты и сторонние библиотеки сохраняют свои лицензии, см. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Благодарности и данные

Результаты GCRP опираются на Gaia DR4 ([ESA/Gaia/DPAC](https://gea.esac.esa.int/archive/documentation/GDR4/)), [Gaia@AIP](https://gaia.aip.de/cms/services/scripted-access/), [SIMBAD](https://simbad.cds.unistra.fr/), каталог [Харриса](https://physics.mcmaster.ca/Fac_Harris/mwgc.dat), [Vasiliev–Baumgardt v2](https://doi.org/10.5281/zenodo.4891252) и [HUGS](https://doi.org/10.17909/T9810F). Сохраняйте acknowledgement ESA/Gaia/DPAC/AIP в публикациях. Сторонние компоненты перечислены в [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
