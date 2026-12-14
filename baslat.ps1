# Скрипт полной подготовки и локального запуска системы AtikRota в ОС Windows
# Поднимает PostgreSQL 16 и OSRM в Docker Compose, готовит граф Бартына, локальные библиотеки и запускает FastAPI

param(
    [switch]$SadeceKurulum,
    [switch]$VeriyiSifirla
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ProjeKoku = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendKlasoru = Join-Path $ProjeKoku "backend"
$SanalOrtamKlasoru = Join-Path $BackendKlasoru ".venv"
$SanalPythonYolu = Join-Path $SanalOrtamKlasoru "Scripts\python.exe"
$HaritaBetigiYolu = Join-Path $ProjeKoku "harita_verisi\bartin_indir_ve_hazirla.py"
$HaritaPbfYolu = Join-Path $ProjeKoku "harita_verisi\bartin.osm.pbf"
$VendorBetigiYolu = Join-Path $ProjeKoku "frontend\static\vendor\kutuphaneleri_indir.py"

# Находит реальный интерпретатор Python 3.11+ на Windows, обходя пустые заглушки Microsoft Store (WindowsApps)
function GercekPythonBul {
    $YerelKurulumYolu = Join-Path $env:LOCALAPPDATA "Python\bin\python.exe"
    if (Test-Path $YerelKurulumYolu) {
        return $YerelKurulumYolu
    }
    $TumAdaylar = Get-Command python -All -ErrorAction SilentlyContinue
    foreach ($Aday in $TumAdaylar) {
        if ($Aday.Source -notlike "*\Microsoft\WindowsApps\*") {
            return $Aday.Source
        }
    }
    $PyBaslatici = Get-Command py -ErrorAction SilentlyContinue
    if ($PyBaslatici -and ($PyBaslatici.Source -notlike "*\Microsoft\WindowsApps\*")) {
        return $PyBaslatici.Source
    }
    throw "Gerçek bir Python 3.11+ kurulumu bulunamadı. Lütfen python.org üzerinden Python yükleyin."
}

Write-Host "=== [AtıkRota] Yerel Kurulum ve Başlatma Betiği ===" -ForegroundColor Cyan

# Шаг 1. Создание локального виртуального окружения backend/.venv и установка зависимостей
if (-not (Test-Path $SanalPythonYolu)) {
    $SistemPython = GercekPythonBul
    Write-Host "[1/6] Sanal ortam oluşturuluyor: $SanalOrtamKlasoru ($SistemPython)..." -ForegroundColor Yellow
    & $SistemPython -m venv $SanalOrtamKlasoru
}

Write-Host "[2/6] Python bağımlılıkları kontrol ediliyor (requirements.txt)..." -ForegroundColor Yellow
& $SanalPythonYolu -m pip install --disable-pip-version-check -r (Join-Path $BackendKlasoru "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Python bağımlılıkları yüklenemedi." }

# Шаг 2. Скачивание локальных фронтенд-библиотек (Leaflet, Chart.js, Alpine.js, Tailwind CSS)
Write-Host "[3/6] Yerel ön yüz kütüphaneleri hazırlanıyor (frontend/static/vendor/)..." -ForegroundColor Yellow
& $SanalPythonYolu $VendorBetigiYolu
if ($LASTEXITCODE -ne 0) { throw "Yerel ön yüz kütüphaneleri indirilemedi." }

# Шаг 3. Скачивание вырезанного дорожного графа провинции Бартын (bartin.osm.pbf)
if (-not (Test-Path $HaritaPbfYolu)) {
    Write-Host "[4/6] Bartın ili yol grafiği (bartin.osm.pbf) indiriliyor..." -ForegroundColor Yellow
    & $SanalPythonYolu $HaritaBetigiYolu --sadece-indir
    if ($LASTEXITCODE -ne 0) { throw "Bartın harita dosyası (bartin.osm.pbf) oluşturulamadı." }
} else {
    Write-Host "[4/6] Bartın harita dosyası mevcut: $HaritaPbfYolu" -ForegroundColor Green
}

# Шаг 4. Запуск фоновых сервисов PostgreSQL 16 и OSRM через Docker Compose
Write-Host "[5/6] Arka plan servisleri başlatılıyor (PostgreSQL 16 + OSRM)..." -ForegroundColor Yellow
Push-Location $ProjeKoku
try {
    docker compose up -d
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose servisleri başlatılamadı. Docker Desktop açık mı?" }
} finally {
    Pop-Location
}

# Ожидаем готовности маршрутизатора OSRM (включая первичную MLD-индексацию bartin.osm.pbf) и PostgreSQL
Write-Host "[AtıkRota] PostgreSQL ve OSRM servislerinin hazır olması bekleniyor..." -ForegroundColor Yellow
$HazirMi = $false
for ($Deneme = 1; $Deneme -le 60; $Deneme++) {
    try {
        $OsrmYaniti = Invoke-RestMethod -Uri "http://127.0.0.1:5000/nearest/v1/driving/32.337500,41.634400?number=1" -TimeoutSec 3 -ErrorAction Stop
        if ($OsrmYaniti.code -eq "Ok") {
            $HazirMi = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $HazirMi) {
    throw "OSRM servisi 120 saniye içinde hazır duruma geçemedi. 'docker compose logs osrm' çıktısını kontrol edin."
}

# Шаг 5. Применение схемы sema.sql и заселение 250 контейнеров Бартына
Write-Host "[6/6] Veritabanı şeması (sema.sql) ve 250 konteyner başlangıç verisi doğrulanıyor..." -ForegroundColor Yellow
Push-Location $BackendKlasoru
try {
    if ($VeriyiSifirla) {
        & $SanalPythonYolu -m uygulama.veri_katmani.baslangic_verisi --sifirla
    } else {
        & $SanalPythonYolu -m uygulama.veri_katmani.baslangic_verisi
    }
    if ($LASTEXITCODE -ne 0) { throw "Başlangıç verisi yüklenemedi." }
} finally {
    Pop-Location
}

if ($SadeceKurulum) {
    Write-Host "=== [AtıkRota] Kurulum ve 250 konteyner veri hazırlığı başarıyla tamamlandı! ===" -ForegroundColor Green
    exit 0
}

# Определяем локальный IPv4 ноутбука в Wi-Fi сети для подключения Android-планшета
$YerelIpListesi = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.InterfaceAlias -notlike "*WSL*" -and $_.InterfaceAlias -notlike "*Docker*" } |
    Select-Object -ExpandProperty IPAddress
if ($YerelIpListesi) {
    foreach ($Ip in $YerelIpListesi) {
        Write-Host "[Tablet Wi-Fi Adresi] Sürücü uygulamasında Sunucu Adresi: http://${Ip}:8000" -ForegroundColor Cyan
    }
}

Write-Host "=== [AtıkRota] Sunucu başlatılıyor: http://127.0.0.1:8000 ===" -ForegroundColor Green
Push-Location $BackendKlasoru
try {
    & $SanalPythonYolu -m uvicorn uygulama.ana_uygulama:uygulama --workers 1 --host 0.0.0.0 --port 8000
} finally {
    Pop-Location
}
