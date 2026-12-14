# -*- coding: utf-8 -*-
"""
Главная точка входа серверного приложения AtikRota на фреймворке FastAPI (ana_uygulama.py).

РОЛЬ ФАЙЛА В АРХИТЕКТУРЕ (СЛОИСТЫЙ МОНОЛИТ):
Этот файл собирает все 3 слоя сервера (представление, бизнес-логику и данные) в единое веб-приложение:
1. Управляет жизненным циклом сервера при включении и выключении (lifespan / yasam_dongusu).
2. Настраивает политику CORS, чтобы Android-планшет водителя мог обращаться к ноутбуку по Wi-Fi.
3. Раздаёт локальные файлы фронтенда (/static) и загруженные фотографии препятствий (/media/engeller).
4. Открывает диагностический эндпоинт /api/saglik и (в следующих фичах) подключает роутеры API и WebSocket.

ВАЖНО ДЛЯ ЗАПУСКА:
Сервер всегда запускается строго с одним рабочим процессом (--workers 1), так как единые часы
симуляции и открытые WebSocket-соединения хранятся в оперативной памяти процесса:
    uvicorn uygulama.ana_uygulama:uygulama --workers 1 --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from uygulama.ayarlar import ENGEL_MEDYA_KLASORU, STATIK_KLASORU
from uygulama.veri_katmani.baslangic_verisi import baslangic_verisini_yukle
from uygulama.veri_katmani.osrm_istemcisi import OsrmIstemcisi
from uygulama.veri_katmani.veritabani import VERITABANI


def altyapi_durumunu_getir() -> dict[str, Any]:
    """
    Проверяет в реальном времени состояние обоих фоновых контейнеров (PostgreSQL 16 и OSRM)
    и считает количество строк во всех 15 таблицах базы данных.

    Используется для самодиагностики при старте и для проверки готовности стенда перед защитой.
    """
    # Проверяем, отвечает ли PostgreSQL на тестовый запрос SELECT 1
    veritabani_hazir = VERITABANI.veritabani_hazir_mi()
    # Если БД доступна — запрашиваем количество записей в каждой из 15 таблиц (например, konteynerler: 250)
    sayilar = VERITABANI.tablo_sayilarini_getir() if veritabani_hazir else {}

    # Проверяем, отвечает ли локальный маршрутизатор OSRM на порту 5000 по точке центра Бартына
    with OsrmIstemcisi() as osrm_istemcisi:
        osrm_hazir = osrm_istemcisi.servis_hazir_mi()

    return {
        "sistem_adi": "AtıkRota — Bartın Dinamik Atık Toplama Sistemi",
        "durum": "HAZIR" if (veritabani_hazir and osrm_hazir) else "KISMI_HAZIR",
        "veritabani_hazir_mi": veritabani_hazir,
        "osrm_hazir_mi": osrm_hazir,
        "tablo_sayilari": sayilar,
    }


@asynccontextmanager
async def yasam_dongusu(_: FastAPI) -> AsyncIterator[None]:
    """
    Асинхронный менеджер жизненного цикла FastAPI:
    - Код ДО ключевого слова `yield` выполняется ровно один раз при старте сервера;
    - Код ПОСЛЕ `yield` выполняется при остановке сервера (например, по нажатию Ctrl+C).
    """
    # Гарантируем, что папки для статики и фотографий препятствий физически существуют на диске
    ENGEL_MEDYA_KLASORU.mkdir(parents=True, exist_ok=True)
    STATIK_KLASORU.mkdir(parents=True, exist_ok=True)

    # Автоматическая инициализация при первом старте:
    # если база и OSRM запущены, накатываем схему sema.sql и (если таблицы пусты) заселяем 250 баков Бартына
    if VERITABANI.veritabani_hazir_mi():
        with OsrmIstemcisi() as osrm_istemcisi:
            if osrm_istemcisi.servis_hazir_mi():
                baslangic_verisini_yukle(veritabani=VERITABANI, osrm_istemcisi=osrm_istemcisi)

    try:
        # Передаём управление работающему веб-серверу FastAPI
        yield
    finally:
        # При выключении сервера аккуратно закрываем все открытые соединения с PostgreSQL
        VERITABANI.havuzu_kapat()


def uygulama_olustur() -> FastAPI:
    """
    Фабрика создания экземпляра FastAPI.
    Оформлена отдельной функцией, чтобы в автотестах можно было легко создавать чистый экземпляр приложения.
    """
    # StaticFiles требует, чтобы монтируемые папки существовали уже в момент вызова mount()
    ENGEL_MEDYA_KLASORU.mkdir(parents=True, exist_ok=True)
    STATIK_KLASORU.mkdir(parents=True, exist_ok=True)

    yeni_uygulama = FastAPI(
        title="AtıkRota API",
        description="Bartın İli Doluluk Oranı Verilerine Dayalı Dinamik Atık Toplama ve Rota Optimizasyon Sistemi",
        version="1.0.0",
        lifespan=yasam_dongusu,
    )

    # ЗАЧЕМ НУЖЕН CORS (Cross-Origin Resource Sharing):
    # Мобильное приложение водителя в Capacitor на планшете открывает страницу с внутреннего адреса capacitor://localhost,
    # а запросы шлёт по Wi-Fi на IP ноутбука (например, http://192.168.1.25:8000). Без этих заголовков WebView
    # заблокировал бы междоменные запросы из соображений безопасности.
    yeni_uygulama.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Раздаём локальные библиотеки (Leaflet, Chart.js, Alpine.js, Tailwind CSS) без интернета по пути /static/...
    yeni_uygulama.mount("/static", StaticFiles(directory=str(STATIK_KLASORU)), name="statik_dosyalar")

    # Раздаём загруженные водителями фотографии дорожных препятствий по пути /media/engeller/...
    yeni_uygulama.mount(
        "/media/engeller",
        StaticFiles(directory=str(ENGEL_MEDYA_KLASORU)),
        name="engel_fotograflari",
    )

    @yeni_uygulama.get("/api/saglik", tags=["Altyapı"])
    def saglik_kontrolu() -> dict[str, Any]:
        """Диагностический маршрут проверки здоровья БД, OSRM и таблиц (открывается в браузере или через Swagger /docs)."""
        return altyapi_durumunu_getir()

    return yeni_uygulama


# Экземпляр приложения, который подхватывает сервер uvicorn при запуске
uygulama: FastAPI = uygulama_olustur()
