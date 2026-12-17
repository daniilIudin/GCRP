$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8:backslashreplace"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Создание окружения Python"
    py -3.11 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 is required; environment creation failed." }
}
$stamp = ((Get-FileHash requirements.lock.txt).Hash + (Get-FileHash pyproject.toml).Hash + (Get-FileHash desktop\proxy_preflight.py).Hash)
$stampPath = ".venv\gcrp-install-stamp.txt"
if (-not (Test-Path $stampPath) -or (Get-Content $stampPath -Raw).Trim() -ne $stamp) {
    Write-Host "Проверка подключения к PyPI"
    $socksWheel = "desktop\vendor\PySocks-1.7.1-py3-none-any.whl"
    if ((Get-FileHash $socksWheel -Algorithm SHA256).Hash -ne "2725bd0a9925919b9b51739eea5f9e2bae91e83288108a9ad338b2e3a4435ee5") {
        throw "Контрольная сумма PySocks не совпадает. Перекачайте исходники GCRP."
    }
    $previousPipConfig = $env:PIP_CONFIG_FILE
    try {
        $env:PIP_CONFIG_FILE = "nul"
        & .venv\Scripts\python.exe -m pip --isolated install --disable-pip-version-check --no-index --no-deps $socksWheel
        if ($LASTEXITCODE -ne 0) { throw "Не удалось установить PySocks из локального файла." }
        & .venv\Scripts\python.exe desktop\proxy_preflight.py
        if ($LASTEXITCODE -ne 0) { throw "Проверьте настройки прокси и запустите скрипт ещё раз." }
        Write-Host "Установка библиотек"
        & .venv\Scripts\python.exe -m pip --isolated install --disable-pip-version-check --index-url https://pypi.org/simple -r requirements.lock.txt
        if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. Retry this launcher after resolving the error." }
        & .venv\Scripts\python.exe -m pip install --no-deps -e .
        if ($LASTEXITCODE -ne 0) { throw "GCRP installation failed." }
    } finally {
        $env:PIP_CONFIG_FILE = $previousPipConfig
    }
    Set-Content -Path $stampPath -Value $stamp
}
$env:OMP_NUM_THREADS = "2"
$env:OPENBLAS_NUM_THREADS = "2"
$env:LOKY_MAX_CPU_COUNT = "2"
& .venv\Scripts\python.exe -m streamlit run src\gcrp\ui.py --server.address 127.0.0.1 --server.headless false
