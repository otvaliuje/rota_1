# -*- coding: utf-8 -*-
"""
Скрипт скачивания локальных копий фронтенд-библиотек (kutuphaneleri_indir.py).

ЗАЧЕМ ОН НУЖЕН В ПРОЕКТЕ:
Если подключать карты Leaflet, графики Chart.js, реактивность Alpine.js и стили Tailwind CSS
через внешние ссылки в интернете (CDN), то при слабом или отсутствующем интернете в аудитории
на защите страницы откроются пустыми и без дизайна.
Этот скрипт один раз скачивает все нужные файлы прямо на диск ноутбука в `frontend/static/vendor/`,
после чего наш сервер FastAPI раздаёт их локально без единого запроса во внешний интернет!
"""

from __future__ import annotations

import argparse
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import TypedDict


class KutuphaneKaydi(TypedDict):
    """Структура описания одного скачиваемого файла библиотеки (путь на диске, зеркала и минимальный размер)."""

    goreli_yol: str
    kaynak_adresler: tuple[str, ...]
    en_az_boyut_bayt: int


# Строгий перечень версий фронтенд-библиотек:
# - leaflet.js + leaflet.css + 5 картинок маркеров (интерактивные карты OpenStreetMap);
# - chart.min.js (столбчатые и линейные графики сравнения Статики и Динамики для статьи TÜBİTAK);
# - alpine.min.js (лёгкая реактивность таблиц и кнопок на HTML-страницах без React и без сборщиков);
# - tailwind.min.css (готовый CSS-файл утилитарных стилей без мигания экрана при загрузке).
# У каждого файла указаны два независимых зеркала (unpkg и jsdelivr) на случай сбоя одного из них.
YEREL_KUTUPHANE_LISTESI: tuple[KutuphaneKaydi, ...] = (
    {
        "goreli_yol": "leaflet.js",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js",
        ),
        "en_az_boyut_bayt": 120_000,
    },
    {
        "goreli_yol": "leaflet.css",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css",
        ),
        "en_az_boyut_bayt": 12_000,
    },
    {
        "goreli_yol": "images/marker-icon.png",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/images/marker-icon.png",
        ),
        "en_az_boyut_bayt": 1_000,
    },
    {
        "goreli_yol": "images/marker-icon-2x.png",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/images/marker-icon-2x.png",
        ),
        "en_az_boyut_bayt": 2_000,
    },
    {
        "goreli_yol": "images/marker-shadow.png",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/images/marker-shadow.png",
        ),
        "en_az_boyut_bayt": 500,
    },
    {
        "goreli_yol": "images/layers.png",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/images/layers.png",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/images/layers.png",
        ),
        "en_az_boyut_bayt": 500,
    },
    {
        "goreli_yol": "images/layers-2x.png",
        "kaynak_adresler": (
            "https://unpkg.com/leaflet@1.9.4/dist/images/layers-2x.png",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/images/layers-2x.png",
        ),
        "en_az_boyut_bayt": 1_000,
    },
    {
        "goreli_yol": "chart.min.js",
        "kaynak_adresler": (
            "https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js",
            "https://unpkg.com/chart.js@4.4.7/dist/chart.umd.min.js",
        ),
        "en_az_boyut_bayt": 150_000,
    },
    {
        "goreli_yol": "alpine.min.js",
        "kaynak_adresler": (
            "https://cdn.jsdelivr.net/npm/alpinejs@3.14.8/dist/cdn.min.js",
            "https://unpkg.com/alpinejs@3.14.8/dist/cdn.min.js",
        ),
        "en_az_boyut_bayt": 35_000,
    },
    {
        "goreli_yol": "tailwind.min.css",
        "kaynak_adresler": (
            "https://cdn.jsdelivr.net/npm/tailwindcss@2.2.19/dist/tailwind.min.css",
            "https://unpkg.com/tailwindcss@2.2.19/dist/tailwind.min.css",
        ),
        "en_az_boyut_bayt": 100_000,
    },
)


def tek_dosyayi_indir(
    hedef_yol: Path,
    kaynak_adresler: tuple[str, ...],
    en_az_boyut_bayt: int,
    zaman_asimi_sn: int = 45,
) -> int:
    """
    Скачивает один файл, перебирая резервные зеркала, с тремя степенями защиты:
    1. Проверка минимального размера `en_az_boyut_bayt` (защита от оборванной загрузки).
    2. Проверка первых байт на `<!doctype html` / `<html` (иногда публичный Wi-Fi роутер или прокси
       вместо JavaScript-файла возвращает веб-страницу входа в сеть со статусом 200 OK!).
    3. Атомарная запись через временный файл `.gecici` с переименованием `replace()`,
       чтобы при выключении питания на диске не остался битый файл.
    """
    son_hata: Exception | None = None
    for adres in kaynak_adresler:
        istek = urllib.request.Request(
            adres,
            headers={"User-Agent": "AtikRota-Yerel-Kurulum/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(istek, timeout=zaman_asimi_sn) as yanit:
                icerik = yanit.read()
                if len(icerik) < en_az_boyut_bayt:
                    raise ValueError(
                        f"Размер ответа ({len(icerik)} байт) меньше ожидаемого порога ({en_az_boyut_bayt} байт)."
                    )
                if hedef_yol.suffix in {".js", ".css"}:
                    baslangic_metni = icerik[:200].lstrip().lower()
                    if baslangic_metni.startswith(b"<!doctype html") or baslangic_metni.startswith(b"<html"):
                        raise ValueError("Вместо кода библиотеки получена HTML-страница ошибки.")

                hedef_yol.parent.mkdir(parents=True, exist_ok=True)
                gecici_yol = hedef_yol.with_suffix(hedef_yol.suffix + ".gecici")
                gecici_yol.write_bytes(icerik)
                gecici_yol.replace(hedef_yol)
                return len(icerik)
        except (urllib.error.URLError, TimeoutError, ValueError) as hata:
            son_hata = hata

    raise RuntimeError(f"Dosya indirilemedi ({hedef_yol.name}): {son_hata}")


def tum_kutuphaneleri_hazirla(
    hedef_klasor: Path | None = None,
    zorla_indir: bool = False,
) -> dict[str, int]:
    """
    Проходит по всему списку библиотек: если файл уже скачан на диск и прошёл проверку размера,
    повторно интернет не расходуется (мгновенный старт в офлайне!).
    """
    taban_klasor = hedef_klasor or Path(__file__).resolve().parent
    sonuclar: dict[str, int] = {}

    for kayit in YEREL_KUTUPHANE_LISTESI:
        hedef_dosya = taban_klasor / kayit["goreli_yol"]
        en_az_boyut = kayit["en_az_boyut_bayt"]

        if hedef_dosya.exists() and not zorla_indir and hedef_dosya.stat().st_size >= en_az_boyut:
            mevcut_boyut = hedef_dosya.stat().st_size
            sonuclar[kayit["goreli_yol"]] = mevcut_boyut
            print(f"[AtıkRota] Yerel kütüphane hazır: {kayit['goreli_yol']} ({mevcut_boyut} bayt)")
            continue

        print(f"[AtıkRota] İndiriliyor: {kayit['goreli_yol']} ...")
        indirilen_boyut = tek_dosyayi_indir(
            hedef_yol=hedef_dosya,
            kaynak_adresler=kayit["kaynak_adresler"],
            en_az_boyut_bayt=en_az_boyut,
        )
        sonuclar[kayit["goreli_yol"]] = indirilen_boyut
        print(f"[AtıkRota] Kaydedildi: {kayit['goreli_yol']} ({indirilen_boyut} bayt)")

    return sonuclar


def eksik_kutuphaneleri_listele(hedef_klasor: Path | None = None) -> list[str]:
    """Возвращает список файлов библиотек, которых ещё нет в локальной папке vendor."""
    taban_klasor = hedef_klasor or Path(__file__).resolve().parent
    eksikler: list[str] = []
    for kayit in YEREL_KUTUPHANE_LISTESI:
        dosya = taban_klasor / kayit["goreli_yol"]
        if not dosya.exists() or dosya.stat().st_size < kayit["en_az_boyut_bayt"]:
            eksikler.append(kayit["goreli_yol"])
    return eksikler


def komut_satiri_calistir() -> None:
    """Позволяет запустить скачивание библиотек отдельной командой из терминала или из baslat.ps1."""
    ayristirici = argparse.ArgumentParser(
        description="Ön yüz (Leaflet, Chart.js, Alpine.js, Tailwind CSS) dosyalarını yerel klasöre indirir."
    )
    ayristirici.add_argument(
        "--zorla-indir",
        action="store_true",
        help="Dosyalar mevcut olsa bile tamamını yeniden indirir.",
    )
    argumanlar = ayristirici.parse_args()
    tum_kutuphaneleri_hazirla(zorla_indir=argumanlar.zorla_indir)


if __name__ == "__main__":
    try:
        komut_satiri_calistir()
    except Exception as genel_hata:
        print(f"[Hata] Yerel kütüphane indirme işlemi başarısız oldu: {genel_hata}", file=sys.stderr)
        sys.exit(1)
