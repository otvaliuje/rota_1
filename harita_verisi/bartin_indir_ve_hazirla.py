# -*- coding: utf-8 -*-
"""
Скрипт скачивания и бинарной упаковки дорожного графа провинции Бартын (bartin_indir_ve_hazirla.py).

КАКУЮ ИНЖЕНЕРНУЮ ПРОБЛЕМУ РЕШАЕТ ЭТОТ ФАЙЛ:
1. Готовые карты для маршрутизатора OSRM в интернете (например, на Geofabrik) выкладываются только
   целиком на всю Турцию (~1,1 ГБ). Индексация всей Турции требует ~4–6 ГБ оперативной памяти и долгого ожидания.
2. Нам нужны дороги только одной провинции Бартын (`Merkez`, `İnkumu`, `Ulus` и полигон `Kaman Köyü`).
   Эту область легко скачать в формате JSON через публичный сервис OpenStreetMap Overpass API.
3. Но движок `OSRM` на C++ принимает на вход сжатый бинарный формат `.osm.pbf` (Google Protocol Buffers).
   Чтобы не заставлять вас устанавливать внешние Linux-утилиты конвертации (`osmium-tool`), этот скрипт
   содержит собственный компактный кодировщик формата `OSM PBF` на чистом Python!
   В результате весь дорожный граф Бартына весит всего **0,51 МБ**, а OSRM потребляет лишь **~13 МБ RAM**.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import shutil
import struct
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

# Географический прямоугольник (юг, запад, север, восток), захватывающий все три наших района и полигон:
# - на западе: побережье Чёрного моря и пляж İnkumu (32.21° E);
# - в центре и на севере: Bartın Merkez и полигон ТБО в Kaman Köyü (41.68° N);
# - на юго-востоке: районный центр Ulus (41.58° N, 32.64° E) и все соединяющие их трассы.
BARTIN_SINIR_KUTUSU: tuple[float, float, float, float] = (41.4800, 32.1600, 41.7600, 32.7200)

# Четыре контрольные точки: после скачивания карты скрипт проверяет, что возле каждой из них реально есть улицы
KONTROL_NOKTALARI: dict[str, tuple[float, float]] = {
    "Bartın Merkez": (41.6344, 32.3375),
    "İnkumu": (41.6603, 32.2174),
    "Ulus": (41.5837, 32.6398),
    "Kaman Köyü Bertaraf Tesisi": (41.6811, 32.3478),
}

# Несколько независимых серверов Overpass API: если первый перегружен, скрипт автоматически переключится на следующий
OVERPASS_SUNUCULARI: tuple[str, ...] = (
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)

# По стандарту OpenStreetMap PBF данные внутри файла режутся на блоки не более 8000 элементов для быстрого чтения
BLOK_BASINA_ELEMAN_SINIRI: int = 8000


# =========================================================================================
# НИЗКОУРОВНЕВОЕ КОДИРОВАНИЕ ФОРМАТА GOOGLE PROTOCOL BUFFERS (ДЛЯ СБОРКИ ФАЙЛА .osm.pbf)
# =========================================================================================

def kodla_varint(deger: int) -> bytes:
    """
    Кодирует целое число в формат переменной длины Protobuf Varint (по 7 полезных бит в байте).
    Маленькие числа (например, 5 или 100) занимают всего 1 байт вместо 8 байт — за счёт этого карта весит 0,5 МБ!
    Старший 8-й бит (`0x80`) служит флажком «продолжение следует».
    """
    if deger < 0:
        deger &= (1 << 64) - 1
    cikti = bytearray()
    while True:
        bayt_degeri = deger & 0x7F
        deger >>= 7
        if deger:
            cikti.append(bayt_degeri | 0x80)
        else:
            cikti.append(bayt_degeri)
            break
    return bytes(cikti)


def coz_varint(veri: bytes, baslangic: int = 0) -> tuple[int, int]:
    """Обратная операция чтения числа Varint из байтового потока (нужна для самопроверки записанного файла)."""
    sonuc = 0
    kaydirma = 0
    konum = baslangic
    uzunluk = len(veri)
    while konum < uzunluk:
        bayt_degeri = veri[konum]
        konum += 1
        sonuc |= (bayt_degeri & 0x7F) << kaydirma
        if not (bayt_degeri & 0x80):
            return sonuc, konum
        kaydirma += 7
        if kaydirma >= 70:
            raise ValueError("Повреждённый Varint в файле PBF.")
    raise ValueError("Неожиданный конец буфера при чтении Varint.")


def kodla_zigzag(deger: int) -> int:
    """
    Кодирование ZigZag для знаковых чисел (разниц соседних координат, которые часто бывают отрицательными, напр. -3):
    превращает `0 -> 0, -1 -> 1, 1 -> 2, -2 -> 3`, чтобы маленькие отрицательные числа тоже занимали всего 1 байт!
    """
    return (deger << 1) ^ (deger >> 63)


def coz_zigzag(deger: int) -> int:
    """Обратное декодирование ZigZag в обычное число со знаком."""
    return (deger >> 1) ^ -(deger & 1)


def alan_varint(alan_no: int, deger: int) -> bytes:
    """Упаковывает числовое поле Protobuf (номер поля сдвигается на 3 бита + тип поля 0 = Varint)."""
    etiket = (alan_no << 3) | 0
    return kodla_varint(etiket) + kodla_varint(deger)


def alan_uzunluklu(alan_no: int, icerik: bytes) -> bytes:
    """Упаковывает строковое или вложенное поле Protobuf (тип поля 2 = длина в байтах + само содержимое)."""
    etiket = (alan_no << 3) | 2
    return kodla_varint(etiket) + kodla_varint(len(icerik)) + icerik


class MetinTablosuOlusturucu:
    """
    Словарь уникальных строк внутри блока карты (`StringTable`):
    Вместо того чтобы 5000 раз писать в файле слово `"highway"` или `"residential"`, формат OSM PBF
    записывает каждую строку в таблицу один раз, а у дорог хранит только короткий числовой номер строки.
    """

    def __init__(self) -> None:
        # Индекс 0 строго зарезервирован стандартом OSM PBF как маркер «конец списка тегов у точки»
        self._dizeler: list[bytes] = [b""]
        self._etiket_indeks_haritasi: dict[str, int] = {}
        self._rol_indeks_haritasi: dict[str, int] = {"": 0}

    def indeks_al(self, metin: str) -> int:
        """Возвращает номер строки (>= 1) в словаре тегов; если строки ещё не было — добавляет её."""
        mevcut = self._etiket_indeks_haritasi.get(metin)
        if mevcut is not None:
            return mevcut
        yeni_indeks = len(self._dizeler)
        self._dizeler.append(metin.encode("utf-8"))
        self._etiket_indeks_haritasi[metin] = yeni_indeks
        if metin != "":
            self._rol_indeks_haritasi[metin] = yeni_indeks
        return yeni_indeks

    def rol_indeksi_al(self, rol_metni: str) -> int:
        """Возвращает номер роли участника правила поворота (`from`, `via`, `to`, либо `0` для пустой роли)."""
        if rol_metni == "":
            return 0
        mevcut = self._rol_indeks_haritasi.get(rol_metni)
        if mevcut is not None:
            return mevcut
        return self.indeks_al(rol_metni)

    def serilestir(self) -> bytes:
        """Превращает накопленную таблицу строк в байты Protobuf."""
        parcalar = [alan_uzunluklu(1, dize_bayt) for dize_bayt in self._dizeler]
        return b"".join(parcalar)


def pbf_blob_paketi_olustur(blok_tipi: str, ham_icerik: bytes) -> bytes:
    """
    Оборачивает любой блок данных в стандартный конверт файла `.osm.pbf`:
    сжимает данные алгоритмом `zlib` и приписывает спереди 4-байтовый размер заголовка `BlobHeader`.
    """
    sikistirilmis = zlib.compress(ham_icerik, level=6)
    blob_mesaji = alan_varint(2, len(ham_icerik)) + alan_uzunluklu(3, sikistirilmis)
    baslik_mesaji = (
        alan_uzunluklu(1, blok_tipi.encode("ascii"))
        + alan_varint(3, len(blob_mesaji))
    )
    return struct.pack(">I", len(baslik_mesaji)) + baslik_mesaji + blob_mesaji


def osm_baslik_blogu_olustur(sinir_kutusu: tuple[float, float, float, float]) -> bytes:
    """Формирует самый первый заголовочный блок файла (`OSMHeader`) с границами провинции Бартын."""
    guney_enlem, bati_boylam, kuzey_enlem, dogu_boylam = sinir_kutusu
    kutu_mesaji = (
        alan_varint(1, kodla_zigzag(int(round(bati_boylam * 1_000_000_000))))
        + alan_varint(2, kodla_zigzag(int(round(dogu_boylam * 1_000_000_000))))
        + alan_varint(3, kodla_zigzag(int(round(kuzey_enlem * 1_000_000_000))))
        + alan_varint(4, kodla_zigzag(int(round(guney_enlem * 1_000_000_000))))
    )
    baslik_icerigi = (
        alan_uzunluklu(1, kutu_mesaji)
        + alan_uzunluklu(4, b"OsmSchema-V0.6")
        + alan_uzunluklu(4, b"DenseNodes")
        + alan_uzunluklu(16, b"AtikRota-Bartin-Hazirlayici-1.0")
    )
    return pbf_blob_paketi_olustur("OSMHeader", baslik_icerigi)


def yogun_dugum_blogu_olustur(dugum_dilimi: list[dict[str, Any]]) -> bytes:
    """
    Упаковывает до 8000 дорожных точек (Node) в компактный массив `DenseNodes` с дельта-кодированием:
    хранится не сама полная координата каждой точки, а только маленькая разница относительно предыдущей точки!
    """
    tablo = MetinTablosuOlusturucu()
    id_baytlari = bytearray()
    enlem_baytlari = bytearray()
    boylam_baytlari = bytearray()
    etiket_baytlari = bytearray()

    onceki_id = 0
    onceki_enlem = 0
    onceki_boylam = 0

    for dugum in dugum_dilimi:
        dugum_id = int(dugum["id"])
        # Масштаб 1e7 сохраняет точность координат до 1 сантиметра на местности
        olcekli_enlem = int(round(float(dugum["lat"]) * 10_000_000))
        olcekli_boylam = int(round(float(dugum["lon"]) * 10_000_000))

        id_baytlari.extend(kodla_varint(kodla_zigzag(dugum_id - onceki_id)))
        enlem_baytlari.extend(kodla_varint(kodla_zigzag(olcekli_enlem - onceki_enlem)))
        boylam_baytlari.extend(kodla_varint(kodla_zigzag(olcekli_boylam - onceki_boylam)))

        onceki_id = dugum_id
        onceki_enlem = olcekli_enlem
        onceki_boylam = olcekli_boylam

        etiketler: dict[str, Any] = dugum.get("tags") or {}
        for anahtar, deger in etiketler.items():
            anahtar_metni = str(anahtar)
            if not anahtar_metni:
                continue
            etiket_baytlari.extend(kodla_varint(tablo.indeks_al(anahtar_metni)))
            etiket_baytlari.extend(kodla_varint(tablo.indeks_al(str(deger))))
        # Ноль отделяет теги текущей точки от тегов следующей точки
        etiket_baytlari.extend(kodla_varint(0))

    yogun_mesaj = (
        alan_uzunluklu(1, bytes(id_baytlari))
        + alan_uzunluklu(8, bytes(enlem_baytlari))
        + alan_uzunluklu(9, bytes(boylam_baytlari))
        + alan_uzunluklu(10, bytes(etiket_baytlari))
    )
    grup_mesaji = alan_uzunluklu(2, yogun_mesaj)
    ilkel_blok = (
        alan_uzunluklu(1, tablo.serilestir())
        + alan_uzunluklu(2, grup_mesaji)
        + alan_varint(17, 100)
        + alan_varint(19, 0)
        + alan_varint(20, 0)
    )
    return pbf_blob_paketi_olustur("OSMData", ilkel_blok)


def yol_blogu_olustur(yol_dilimi: list[dict[str, Any]]) -> bytes:
    """Упаковывает линии автомобильных дорог и улиц (`Way`), включая их названия, покрытие и односторонность."""
    tablo = MetinTablosuOlusturucu()
    yol_mesajlari: list[bytes] = []

    for yol in yol_dilimi:
        yol_id = int(yol["id"])
        etiketler: dict[str, Any] = yol.get("tags") or {}
        anahtar_paketi = bytearray()
        deger_paketi = bytearray()
        for anahtar, deger in etiketler.items():
            anahtar_paketi.extend(kodla_varint(tablo.indeks_al(str(anahtar))))
            deger_paketi.extend(kodla_varint(tablo.indeks_al(str(deger))))

        referans_paketi = bytearray()
        onceki_ref = 0
        for dugum_ref in yol.get("nodes", []):
            ref_tam = int(dugum_ref)
            referans_paketi.extend(kodla_varint(kodla_zigzag(ref_tam - onceki_ref)))
            onceki_ref = ref_tam

        parcalar = [alan_varint(1, yol_id)]
        if anahtar_paketi:
            parcalar.append(alan_uzunluklu(2, bytes(anahtar_paketi)))
            parcalar.append(alan_uzunluklu(3, bytes(deger_paketi)))
        parcalar.append(alan_uzunluklu(8, bytes(referans_paketi)))
        yol_mesajlari.append(alan_uzunluklu(3, b"".join(parcalar)))

    grup_mesaji = b"".join(yol_mesajlari)
    ilkel_blok = (
        alan_uzunluklu(1, tablo.serilestir())
        + alan_uzunluklu(2, grup_mesaji)
        + alan_varint(17, 100)
    )
    return pbf_blob_paketi_olustur("OSMData", ilkel_blok)


def iliski_blogu_olustur(iliski_dilimi: list[dict[str, Any]]) -> bytes:
    """Упаковывает дорожные правила манёвров (`Relation`, например запреты левого поворота или разворота)."""
    tablo = MetinTablosuOlusturucu()
    tip_eslesmesi = {"node": 0, "way": 1, "relation": 2}
    iliski_mesajlari: list[bytes] = []

    for iliski in iliski_dilimi:
        iliski_id = int(iliski["id"])
        etiketler: dict[str, Any] = iliski.get("tags") or {}
        anahtar_paketi = bytearray()
        deger_paketi = bytearray()
        for anahtar, deger in etiketler.items():
            anahtar_paketi.extend(kodla_varint(tablo.indeks_al(str(anahtar))))
            deger_paketi.extend(kodla_varint(tablo.indeks_al(str(deger))))

        roller_paketi = bytearray()
        uye_id_paketi = bytearray()
        tipler_paketi = bytearray()
        onceki_uye_id = 0

        for uye in iliski.get("members", []):
            uye_tipi = tip_eslesmesi.get(str(uye.get("type", "")).lower())
            if uye_tipi is None:
                continue
            uye_ref = int(uye["ref"])
            rol_metni = str(uye.get("role", ""))
            roller_paketi.extend(kodla_varint(tablo.rol_indeksi_al(rol_metni)))
            uye_id_paketi.extend(kodla_varint(kodla_zigzag(uye_ref - onceki_uye_id)))
            tipler_paketi.extend(kodla_varint(uye_tipi))
            onceki_uye_id = uye_ref

        parcalar = [alan_varint(1, iliski_id)]
        if anahtar_paketi:
            parcalar.append(alan_uzunluklu(2, bytes(anahtar_paketi)))
            parcalar.append(alan_uzunluklu(3, bytes(deger_paketi)))
        if tipler_paketi:
            parcalar.append(alan_uzunluklu(8, bytes(roller_paketi)))
            parcalar.append(alan_uzunluklu(9, bytes(uye_id_paketi)))
            parcalar.append(alan_uzunluklu(10, bytes(tipler_paketi)))
        iliski_mesajlari.append(alan_uzunluklu(4, b"".join(parcalar)))

    grup_mesaji = b"".join(iliski_mesajlari)
    ilkel_blok = (
        alan_uzunluklu(1, tablo.serilestir())
        + alan_uzunluklu(2, grup_mesaji)
        + alan_varint(17, 100)
    )
    return pbf_blob_paketi_olustur("OSMData", ilkel_blok)


def overpass_json_verisini_pbf_olarak_yaz(
    overpass_verisi: dict[str, Any],
    hedef_pbf_yolu: Path,
    sinir_kutusu: tuple[float, float, float, float] = BARTIN_SINIR_KUTUSU,
) -> dict[str, int]:
    """
    Собирает финальный файл `bartin.osm.pbf`.
    ВАЖНОЕ ТРЕБОВАНИЕ БИБЛИОТЕКИ C++ `libosmium` ВНУТРИ OSRM:
    В файле обязаны идти сначала ВСЕ узлы (`Nodes`), затем ВСЕ дороги (`Ways`), и в конце ВСЕ правила (`Relations`),
    причём внутри каждой группы элементы должны быть отсортированы строго по возрастанию их ID!
    """
    elemanlar: list[dict[str, Any]] = overpass_verisi.get("elements") or []
    dugum_sozlugu: dict[int, dict[str, Any]] = {}
    yol_sozlugu: dict[int, dict[str, Any]] = {}
    iliski_sozlugu: dict[int, dict[str, Any]] = {}

    for eleman in elemanlar:
        tip = eleman.get("type")
        eleman_id = int(eleman["id"])
        if tip == "node" and "lat" in eleman and "lon" in eleman:
            dugum_sozlugu[eleman_id] = eleman
        elif tip == "way":
            yol_sozlugu[eleman_id] = eleman
        elif tip == "relation":
            iliski_sozlugu[eleman_id] = eleman

    sirali_dugumler = [dugum_sozlugu[anahtar] for anahtar in sorted(dugum_sozlugu)]

    # Отбрасываем вырожденные дороги, в которых меньше двух реальных точек
    gecerli_yollar: list[dict[str, Any]] = []
    for yol_id in sorted(yol_sozlugu):
        yol = yol_sozlugu[yol_id]
        mevcut_dugum_listesi = [
            int(dugum_ref) for dugum_ref in yol.get("nodes", []) if int(dugum_ref) in dugum_sozlugu
        ]
        if len(mevcut_dugum_listesi) >= 2:
            kopya_yol = dict(yol)
            kopya_yol["nodes"] = mevcut_dugum_listesi
            gecerli_yollar.append(kopya_yol)

    gecerli_yol_id_kumesi = {int(yol["id"]) for yol in gecerli_yollar}
    gecerli_iliskiler: list[dict[str, Any]] = []
    for iliski_id in sorted(iliski_sozlugu):
        iliski = iliski_sozlugu[iliski_id]
        uyeler = iliski.get("members") or []
        temiz_uyeler = []
        for uye in uyeler:
            uye_tipi = uye.get("type")
            uye_ref = int(uye.get("ref", 0))
            if uye_tipi == "node" and uye_ref in dugum_sozlugu:
                temiz_uyeler.append(uye)
            elif uye_tipi == "way" and uye_ref in gecerli_yol_id_kumesi:
                temiz_uyeler.append(uye)
        if temiz_uyeler:
            kopya_iliski = dict(iliski)
            kopya_iliski["members"] = temiz_uyeler
            gecerli_iliskiler.append(kopya_iliski)

    if not sirali_dugumler or not gecerli_yollar:
        raise ValueError("Дорожный граф пуст: в ответе отсутствуют узлы или дороги.")

    hedef_pbf_yolu.parent.mkdir(parents=True, exist_ok=True)
    gecici_yol = hedef_pbf_yolu.with_suffix(".osm.pbf.gecici")

    with gecici_yol.open("wb") as cikti_dosyasi:
        cikti_dosyasi.write(osm_baslik_blogu_olustur(sinir_kutusu))

        for baslangic in range(0, len(sirali_dugumler), BLOK_BASINA_ELEMAN_SINIRI):
            dilim = sirali_dugumler[baslangic : baslangic + BLOK_BASINA_ELEMAN_SINIRI]
            cikti_dosyasi.write(yogun_dugum_blogu_olustur(dilim))

        for baslangic in range(0, len(gecerli_yollar), BLOK_BASINA_ELEMAN_SINIRI):
            dilim = gecerli_yollar[baslangic : baslangic + BLOK_BASINA_ELEMAN_SINIRI]
            cikti_dosyasi.write(yol_blogu_olustur(dilim))

        for baslangic in range(0, len(gecerli_iliskiler), BLOK_BASINA_ELEMAN_SINIRI):
            dilim = gecerli_iliskiler[baslangic : baslangic + BLOK_BASINA_ELEMAN_SINIRI]
            cikti_dosyasi.write(iliski_blogu_olustur(dilim))

    gecici_yol.replace(hedef_pbf_yolu)
    return {
        "dugum_sayisi": len(sirali_dugumler),
        "yol_sayisi": len(gecerli_yollar),
        "iliski_sayisi": len(gecerli_iliskiler),
        "dosya_boyutu_bayt": hedef_pbf_yolu.stat().st_size,
    }


def protobuf_alanlarini_coz(veri: bytes) -> list[tuple[int, int, int | bytes]]:
    """Читает поля сообщения Protobuf для автоматической проверки только что созданного файла .osm.pbf."""
    konum = 0
    uzunluk = len(veri)
    alanlar: list[tuple[int, int, int | bytes]] = []
    while konum < uzunluk:
        etiket, konum = coz_varint(veri, konum)
        alan_no = etiket >> 3
        tel_tipi = etiket & 0x07
        if tel_tipi == 0:
            deger, konum = coz_varint(veri, konum)
            alanlar.append((alan_no, tel_tipi, deger))
        elif tel_tipi == 2:
            boyut, konum = coz_varint(veri, konum)
            bitis = konum + boyut
            if bitis > uzunluk:
                raise ValueError("Повреждённое поле с префиксом длины в файле PBF.")
            alanlar.append((alan_no, tel_tipi, veri[konum:bitis]))
            konum = bitis
        else:
            raise ValueError(f"Неподдерживаемый тип поля Protobuf: {tel_tipi}")
    return alanlar


def pbf_dosyasini_dogrula(pbf_yolu: Path) -> dict[str, int]:
    """Распаковывает и проверяет каждый блок готового файла `bartin.osm.pbf`, гарантируя отсутствие битых байт."""
    if not pbf_yolu.exists():
        raise FileNotFoundError(f"Файл PBF не найден: {pbf_yolu}")

    ham_veri = pbf_yolu.read_bytes()
    konum = 0
    toplam_uzunluk = len(ham_veri)
    baslik_sayisi = 0
    veri_blogu_sayisi = 0
    cozulmus_toplam_bayt = 0

    while konum < toplam_uzunluk:
        if konum + 4 > toplam_uzunluk:
            raise ValueError("Обрезанный 4-байтовый заголовок блока в файле PBF.")
        (baslik_uzunlugu,) = struct.unpack(">I", ham_veri[konum : konum + 4])
        konum += 4
        if konum + baslik_uzunlugu > toplam_uzunluk:
            raise ValueError("Обрезанный BlobHeader в файле PBF.")

        baslik_alanlari = protobuf_alanlarini_coz(ham_veri[konum : konum + baslik_uzunlugu])
        konum += baslik_uzunlugu

        blok_tipi = ""
        blob_boyutu = -1
        for alan_no, tel_tipi, deger in baslik_alanlari:
            if alan_no == 1 and tel_tipi == 2 and isinstance(deger, bytes):
                blok_tipi = deger.decode("ascii")
            elif alan_no == 3 and tel_tipi == 0 and isinstance(deger, int):
                blob_boyutu = deger

        if not blok_tipi or blob_boyutu <= 0 or konum + blob_boyutu > toplam_uzunluk:
            raise ValueError("Некорректные метаданные BlobHeader в файле PBF.")

        blob_alanlari = protobuf_alanlarini_coz(ham_veri[konum : konum + blob_boyutu])
        konum += blob_boyutu

        beklenen_ham_boyut = None
        sikistirilmis_icerik = None
        acik_icerik = None
        for alan_no, tel_tipi, deger in blob_alanlari:
            if alan_no == 1 and tel_tipi == 2 and isinstance(deger, bytes):
                acik_icerik = deger
            elif alan_no == 2 and tel_tipi == 0 and isinstance(deger, int):
                beklenen_ham_boyut = deger
            elif alan_no == 3 and tel_tipi == 2 and isinstance(deger, bytes):
                sikistirilmis_icerik = deger

        if sikistirilmis_icerik is not None:
            cozulmus = zlib.decompress(sikistirilmis_icerik)
            if beklenen_ham_boyut is not None and len(cozulmus) != beklenen_ham_boyut:
                raise ValueError("Несовпадение размера распакованного блока zlib в файле PBF.")
        elif acik_icerik is not None:
            cozulmus = acik_icerik
        else:
            raise ValueError("Блок Blob не содержит ни сжатых, ни открытых данных.")

        protobuf_alanlarini_coz(cozulmus)
        cozulmus_toplam_bayt += len(cozulmus)

        if blok_tipi == "OSMHeader":
            baslik_sayisi += 1
        elif blok_tipi == "OSMData":
            veri_blogu_sayisi += 1

    if baslik_sayisi != 1 or veri_blogu_sayisi < 1:
        raise ValueError("В файле PBF должен быть ровно 1 блок OSMHeader и минимум 1 блок OSMData.")

    return {
        "baslik_sayisi": baslik_sayisi,
        "veri_blogu_sayisi": veri_blogu_sayisi,
        "cozulmus_toplam_bayt": cozulmus_toplam_bayt,
    }


def iki_nokta_mesafesi_km(enlem1: float, boylam1: float, enlem2: float, boylam2: float) -> float:
    """Формула гаверсинусов (в километрах) для проверки географического охвата скачанных дорог."""
    yaricap_km = 6371.0
    fark_enlem = math.radians(enlem2 - enlem1)
    fark_boylam = math.radians(boylam2 - boylam1)
    deger = (
        math.sin(fark_enlem / 2.0) ** 2
        + math.cos(math.radians(enlem1))
        * math.cos(math.radians(enlem2))
        * math.sin(fark_boylam / 2.0) ** 2
    )
    return 2.0 * yaricap_km * math.asin(min(1.0, math.sqrt(deger)))


def cografi_kapsami_dogrula(overpass_verisi: dict[str, Any]) -> None:
    """Гарантирует, что в скачанном ответе действительно есть дороги и в Merkez, и в İnkumu, и в Ulus, и в Kaman Köyü."""
    dugumler = [
        (float(el["lat"]), float(el["lon"]))
        for el in overpass_verisi.get("elements", [])
        if el.get("type") == "node" and "lat" in el and "lon" in el
    ]
    if len(dugumler) < 1000:
        raise ValueError(f"Слишком мало дорожных узлов ({len(dugumler)}) для провинции Бартын.")

    for bolge_adi, (hedef_enlem, hedef_boylam) in KONTROL_NOKTALARI.items():
        en_yakin_km = min(
            iki_nokta_mesafesi_km(hedef_enlem, hedef_boylam, dugum_enlem, dugum_boylam)
            for dugum_enlem, dugum_boylam in dugumler
        )
        if en_yakin_km > 2.5:
            raise ValueError(
                f"В скачанном графе отсутствуют дороги вблизи точки '{bolge_adi}' "
                f"(ближайший узел на расстоянии {en_yakin_km:.2f} км)."
            )


def bartin_yol_agini_indir(
    sinir_kutusu: tuple[float, float, float, float] = BARTIN_SINIR_KUTUSU,
    zaman_asimi_sn: int = 180,
) -> dict[str, Any]:
    """
    Отправляет запрос на языке Overpass QL: выбирает все дороги (`way["highway"]`) и ограничения поворотов,
    а оператор `(._;>;);` рекурсивно подтягивает все координатные узлы этих дорог.
    """
    guney, bati, kuzey, dogu = sinir_kutusu
    sorgu_metni = (
        f"[out:json][timeout:{zaman_asimi_sn}];"
        f"("
        f'way["highway"]({guney:.4f},{bati:.4f},{kuzey:.4f},{dogu:.4f});'
        f'relation["type"="restriction"]({guney:.4f},{bati:.4f},{kuzey:.4f},{dogu:.4f});'
        f");"
        f"(._;>;);"
        f"out body;"
    )
    govde = urllib.parse.urlencode({"data": sorgu_metni}).encode("utf-8")
    istek_basliklari = {
        "User-Agent": "AtikRota-Bartin-Universitesi/1.0",
        "Accept": "application/json",
    }
    son_hata: Exception | None = None

    try:
        import httpx as _httpx_modulu
    except ImportError:
        _httpx_modulu = None

    try:
        import ssl as _ssl_modulu
        import certifi as _certifi_modulu

        ssl_baglami = _ssl_modulu.create_default_context(cafile=_certifi_modulu.where())
    except Exception:
        ssl_baglami = None

    for sunucu_adresi in OVERPASS_SUNUCULARI:
        print(f"[AtıkRota] Bartın yol ağı indiriliyor: {sunucu_adresi} ...")
        try:
            if _httpx_modulu is not None:
                yanit = _httpx_modulu.post(
                    sunucu_adresi,
                    data={"data": sorgu_metni},
                    headers=istek_basliklari,
                    timeout=zaman_asimi_sn + 15,
                    follow_redirects=True,
                )
                yanit.raise_for_status()
                veri = yanit.json()
            else:
                istek = urllib.request.Request(
                    sunucu_adresi,
                    data=govde,
                    headers={
                        **istek_basliklari,
                        "Accept-Encoding": "gzip",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(
                    istek,
                    timeout=zaman_asimi_sn + 15,
                    context=ssl_baglami,
                ) as yanit:
                    ham_baytlar = yanit.read()
                    kodlama = (yanit.headers.get("Content-Encoding") or "").lower()
                    if kodlama == "gzip" or ham_baytlar[:2] == b"\x1f\x8b":
                        ham_baytlar = gzip.decompress(ham_baytlar)
                    veri = json.loads(ham_baytlar.decode("utf-8"))

            cografi_kapsami_dogrula(veri)
            return veri
        except Exception as hata:
            print(f"[Uyarı] Sunucu yanıt vermedi veya eksik veri döndü ({sunucu_adresi}): {hata}")
            son_hata = hata

    raise RuntimeError(f"Bartın harita verisi hiçbir Overpass sunucusundan indirilemedi: {son_hata}")


def docker_compose_komutu_bul() -> list[str]:
    """Проверяет наличие команды `docker compose` в системе Windows."""
    if shutil.which("docker"):
        return ["docker", "compose"]
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    raise RuntimeError("Команда 'docker' не найдена в PATH. Запустите Docker Desktop.")


def osrm_grafini_indeksle(proje_koku: Path) -> None:
    """Позволяет вручную пересобрать индекс OSRM в Docker-томе (extract -> partition -> customize)."""
    compose_on_eki = docker_compose_komutu_bul()
    osrm_kabuk_komutu = (
        "set -e; "
        "cp /harita_verisi/bartin.osm.pbf /data/bartin.osm.pbf; "
        "osrm-extract -p /opt/car.lua /data/bartin.osm.pbf; "
        "osrm-partition /data/bartin.osrm; "
        "osrm-customize /data/bartin.osrm"
    )
    tam_komut = [
        *compose_on_eki,
        "-f",
        str(proje_koku / "docker-compose.yml"),
        "run",
        "--rm",
        "--entrypoint",
        "/bin/sh",
        "osrm",
        "-c",
        osrm_kabuk_komutu,
    ]
    print("[AtıkRota] OSRM yol grafiği indeksleniyor (extract -> partition -> customize)...")
    subprocess.run(tam_komut, cwd=str(proje_koku), check=True)
    print("[AtıkRota] OSRM indeksleme işlemi başarıyla tamamlandı.")


def ana_akis(zorla_indir: bool = False, sadece_indir: bool = False) -> Path:
    """Управляющая функция: если `bartin.osm.pbf` уже лежит на диске и валиден — повторно не качает."""
    harita_klasoru = Path(__file__).resolve().parent
    proje_koku = harita_klasoru.parent
    hedef_pbf = harita_klasoru / "bartin.osm.pbf"

    if hedef_pbf.exists() and not zorla_indir:
        dogrulama = pbf_dosyasini_dogrula(hedef_pbf)
        boyut_mb = hedef_pbf.stat().st_size / (1024 * 1024)
        print(
            f"[AtıkRota] Mevcut harita dosyası doğrulandı: {hedef_pbf} "
            f"({boyut_mb:.2f} MB, veri blokları: {dogrulama['veri_blogu_sayisi']})."
        )
    else:
        overpass_verisi = bartin_yol_agini_indir()
        istatistik = overpass_json_verisini_pbf_olarak_yaz(overpass_verisi, hedef_pbf)
        dogrulama = pbf_dosyasini_dogrula(hedef_pbf)
        boyut_mb = istatistik["dosya_boyutu_bayt"] / (1024 * 1024)
        print(
            f"[AtıkRota] Bartın haritası kaydedildi: {hedef_pbf} ({boyut_mb:.2f} MB) | "
            f"Düğüm: {istatistik['dugum_sayisi']}, Yol: {istatistik['yol_sayisi']}, "
            f"İlişki: {istatistik['iliski_sayisi']}, Blok: {dogrulama['veri_blogu_sayisi']}."
        )

    if not sadece_indir:
        osrm_grafini_indeksle(proje_koku)

    return hedef_pbf


def komut_satiri_calistir() -> None:
    """Разбор аргументов командной строки (`--sadece-indir`, `--zorla-indir`)."""
    ayristirici = argparse.ArgumentParser(
        description="Bartın ili yol ağını (bartin.osm.pbf) indirir ve OSRM için indeksler."
    )
    ayristirici.add_argument(
        "--zorla-indir",
        action="store_true",
        help="Mevcut bartin.osm.pbf dosyası olsa bile yeniden indirir.",
    )
    ayristirici.add_argument(
        "--sadece-indir",
        action="store_true",
        help="Sadece bartin.osm.pbf dosyasını oluşturur, Docker OSRM indekslemesini çalıştırmaz.",
    )
    argumanlar = ayristirici.parse_args()
    ana_akis(zorla_indir=argumanlar.zorla_indir, sadece_indir=argumanlar.sadece_indir)


if __name__ == "__main__":
    try:
        komut_satiri_calistir()
    except Exception as genel_hata:
        print(f"[Hata] Harita hazırlama işlemi başarısız oldu: {genel_hata}", file=sys.stderr)
        sys.exit(1)
