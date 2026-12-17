from urllib.parse import urlsplit
from pip._vendor import requests
from pip._vendor.requests.utils import get_environ_proxies, select_proxy

endpoints = (
    ("PyPI", "https://pypi.org/simple/pysocks/"),
    ("файлы PyPI", "https://files.pythonhosted.org/packages/8d/59/b4572118e098ac8e46e399a1dd0f2d85403ce8bbaad9ec79373ed6badaf9/PySocks-1.7.1-py3-none-any.whl"),
)
for name, endpoint in endpoints:
    try:
        proxy = select_proxy(endpoint, get_environ_proxies(endpoint))
        scheme = urlsplit(proxy or "").scheme.lower()
        if not scheme.startswith("socks"):
            print(f"{name}: SOCKS не выбран настройками Python", flush=True)
            continue
        if scheme not in {"socks4", "socks4a", "socks5", "socks5h"}:
            print(f"{name}: неизвестная схема SOCKS. Укажите версию протокола в настройках прокси.", flush=True)
            raise SystemExit(3)
        with requests.head(endpoint, timeout=(6, 10), allow_redirects=False) as response:
            response.raise_for_status()
        print(f"{name}: HTTPS через {scheme} доступен", flush=True)
    except Exception as error:
        print(f"{name}: проверка прокси не прошла ({type(error).__name__})", flush=True)
        raise SystemExit(4)
