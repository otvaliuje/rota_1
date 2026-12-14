# -*- coding: utf-8 -*-
"""
Генератор и загрузчик начальной цифровой модели провинции Бартын (baslangic_verisi.py).

РОЛЬ ФАЙЛА В АРХИТЕКТУРЕ (СЛОЙ 3 — veri_katmani):
При самом первом запуске база данных пуста. Этот скрипт строит реалистичный цифровой двойник
системы обращения с отходами провинции Бартын и сохраняет его в PostgreSQL:
1. Создаёт 3 изолированных района (`MERKEZ`, `INKUMU`, `ULUS`), их районные базы (`Depo`)
   и единый полигон захоронения отходов в деревне `Kaman Köyü`.
2. Создаёт 3 типа мусоровозов (13–15 м³ с прессованием) и 4 конкретные машины (`74 BLD 001..004`).
3. Расставляет ровно 250 контейнеров (по 1,1 м³) по реальным жилым кварталам Бартына:
   - притягивает каждый бак к настоящей улице через `OSRM /nearest`;
   - следит, чтобы баки не слипались в одну точку;
   - автоматически находит и переставляет баки, случайно попавшие на оторванные дорожные островки,
     пока вся матрица `254 x 254` в OSRM не станет на 100% связной без единого `null`!
4. Задаёт стартовое распределение мусора `15..85%` на 08:00 утра и создаёт аккаунты водителей и жителей.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
import sys
from datetime import datetime, timedelta
from typing import Any

from uygulama.ayarlar import (
    AYARLAR,
    BASLANGIC_BATARYA_ALT_VOLTAJ,
    BASLANGIC_BATARYA_UST_VOLTAJ,
    BASLANGIC_DOLULUK_ALT_SINIRI,
    BASLANGIC_DOLULUK_UST_SINIRI,
    BERTARAF_TESISI_TANIMI,
    BOLGE_TANIMLARI,
    KAMYON_FILOSU_TANIMLARI,
    KAMYON_TIPLERI_TANIMLARI,
    KONTEYNER_HACMI_M3,
    TOPLAM_KONTEYNER_SAYISI,
    TURKIYE_SAAT_DILIMI,
    VARDIYA_BASLANGIC_SAATI,
    VARSAYILAN_SURUCU_HESAPLARI,
    VARSAYILAN_VATANDAS_HESAPLARI,
    ZORUNLU_DOLULUK_ESIGI,
)
from uygulama.veri_katmani.osrm_istemcisi import OsrmBaglantiHatasi, OsrmIstemcisi
from uygulama.veri_katmani.veritabani import VERITABANI, VeritabaniDeposu

try:
    import bcrypt as _bcrypt_modulu
except ImportError:
    _bcrypt_modulu = None


def sifre_ozeti_uret(acik_sifre: str) -> str:
    """
    Безопасно хеширует открытый пароль в необратимую строку с солью через алгоритм `bcrypt` (12 раундов).
    В базе данных никогда не лежат реальные пароли — даже если кто-то скачает дамп таблицы `surucu_hesaplari`,
    восстановить пароль из bcrypt-хеша невозможно.
    """
    sifre_bayt = acik_sifre.encode("utf-8")
    if _bcrypt_modulu is not None:
        return _bcrypt_modulu.hashpw(sifre_bayt, _bcrypt_modulu.gensalt(rounds=12)).decode("utf-8")
    # Резервный стандартный алгоритм PBKDF2-SHA256 на случай прогона модульных тестов в голой среде без bcrypt
    tuz = b"atikrota-yerel-test-tuzu"
    ozet = hashlib.pbkdf2_hmac("sha256", sifre_bayt, tuz, 120_000).hex()
    return f"pbkdf2_sha256${ozet}"


def iki_koordinat_mesafesi_m(enlem1: float, boylam1: float, enlem2: float, boylam2: float) -> float:
    """
    Формула гаверсинусов (Haversine): считает расстояние по прямой на сфере Земли (в метрах)
    между двумя GPS-координатами. Нужна на этапе расстановки баков, чтобы не поставить два контейнера
    вплотную друг к другу на один и тот же метр улицы.
    """
    yaricap_m = 6_371_000.0
    fark_enlem = math.radians(enlem2 - enlem1)
    fark_boylam = math.radians(boylam2 - boylam1)
    deger = (
        math.sin(fark_enlem / 2.0) ** 2
        + math.cos(math.radians(enlem1))
        * math.cos(math.radians(enlem2))
        * math.sin(fark_boylam / 2.0) ** 2
    )
    return 2.0 * yaricap_m * math.asin(min(1.0, math.sqrt(deger)))


def koridor_konteyner_adetlerini_dagit(
    koridorlar: tuple[dict[str, Any], ...],
    hedef_adet: int,
) -> list[int]:
    """
    Делит общее число баков района (например, 140 баков MERKEZ) между его кварталами пропорционально весам `agirlik`.

    ЗАЧЕМ ЗДЕСЬ «МЕТОД НАИБОЛЬШЕГО ОСТАТКА» (Largest Remainder Method):
    При обычном округлении `round()` сумма по кварталам часто даёт 139 или 141 вместо строгих 140!
    Поэтому сначала мы берём целые части `math.floor()`, а недостающие единицы раздаём тем кварталам,
    у которых была самая большая дробная часть. Так сумма ВСЕГДА идеально равна `hedef_adet`.
    """
    toplam_agirlik = sum(float(koridor["agirlik"]) for koridor in koridorlar)
    ham_paylar = [
        (float(koridor["agirlik"]) / toplam_agirlik) * hedef_adet
        for koridor in koridorlar
    ]
    tam_adetler = [int(math.floor(pay)) for pay in ham_paylar]
    kalan = hedef_adet - sum(tam_adetler)

    artik_sirasi = sorted(
        range(len(koridorlar)),
        key=lambda indeks: (ham_paylar[indeks] - tam_adetler[indeks]),
        reverse=True,
    )
    for indeks in artik_sirasi[:kalan]:
        tam_adetler[indeks] += 1
    return tam_adetler


def katmanli_doluluk_listesi_uret(adet: int, rastgele: random.Random) -> list[float]:
    """
    Генерирует стартовый процент мусора в баках района на 08:00 утра в диапазоне `15%..85%`.

    ПОЧЕМУ НЕ ПРОСТО СЛУЧАЙНЫЙ `uniform(15, 85)`:
    При чистом рандоме в маленьком районе могло бы случайно оказаться 0 красных баков (`>= 80%`).
    Стратифицированная генерация гарантирует, что в каждом из 3 районов со старта есть все три группы:
    - ~14% обязательных баков (`80..85%`, красные — машина точно выедет на маршрут с первой секунды);
    - ~52% попутных опциональных баков (`40..79%`, жёлтые — для работы алгоритма Prize-Collecting в PyVRP);
    - ~34% полупустых баков (`15..39%`, зелёные — динамический алгоритм их пропустит и сэкономит пробег!).
    """
    zorunlu_adet = max(3, int(round(adet * 0.14)))
    dusuk_adet = max(5, int(round(adet * 0.34)))
    odullu_adet = max(0, adet - zorunlu_adet - dusuk_adet)

    degerler: list[float] = []
    for _ in range(dusuk_adet):
        degerler.append(round(rastgele.uniform(BASLANGIC_DOLULUK_ALT_SINIRI, 39.4), 1))
    for _ in range(odullu_adet):
        degerler.append(round(rastgele.uniform(40.0, 79.4), 1))
    for _ in range(zorunlu_adet):
        degerler.append(round(rastgele.uniform(ZORUNLU_DOLULUK_ESIGI, BASLANGIC_DOLULUK_UST_SINIRI), 1))

    while len(degerler) < adet:
        degerler.append(round(rastgele.uniform(BASLANGIC_DOLULUK_ALT_SINIRI, BASLANGIC_DOLULUK_UST_SINIRI), 1))

    degerler = degerler[:adet]
    rastgele.shuffle(degerler)
    return degerler


def koridordan_aday_nokta_uret(
    koridor: dict[str, Any],
    osrm_istemcisi: OsrmIstemcisi,
    mevcut_noktalar: list[tuple[float, float]],
    rastgele: random.Random,
    min_ayrim_m: float = 22.0,
    maks_deneme: int = 40,
) -> dict[str, Any]:
    """
    Выбирает случайную точку внутри круга жилого квартала, примагничивает её к реальной улице через OSRM
    и проверяет два физических условия:
    1. Точка не должна «упрыгать» при примагничивании дальше 350 м (например, если случайная точка попала
       в море у пляжа Инкуму и её перебросило далеко в сторону).
    2. До любого уже поставленного контейнера должно быть не менее 22 метров (чтобы маркеры на карте не слипались).
    """
    merkez_enlem = float(koridor["merkez_enlem"])
    merkez_boylam = float(koridor["merkez_boylam"])
    yaricap_derece = float(koridor["yaricap_derece"])
    mahalle_adi = str(koridor["mahalle"])
    yedek_sokaklar: tuple[str, ...] = tuple(koridor["sokaklar"])
    # На широте Бартына (41.6°) 1 градус долготы уже, чем 1 градус широты в cos(41.6°) ≈ 0.75 раза:
    # делим смещение долготы на cos(широты), чтобы круг на карте не превращался в сплюснутый овал!
    boylam_olcegi = max(0.5, math.cos(math.radians(merkez_enlem)))

    en_iyi_aday: dict[str, Any] | None = None

    for deneme_no in range(maks_deneme):
        # math.sqrt(random()) даёт равномерное распределение точек по площади круга (без сгущения в самом центре)
        daralma = 1.0 if deneme_no < 25 else 0.65
        uzaklik = yaricap_derece * daralma * math.sqrt(rastgele.random())
        aci = rastgele.uniform(0.0, 2.0 * math.pi)
        aday_enlem = merkez_enlem + uzaklik * math.sin(aci)
        aday_boylam = merkez_boylam + (uzaklik * math.cos(aci)) / boylam_olcegi

        bagli = osrm_istemcisi.en_yakin_yol_noktasi(aday_enlem, aday_boylam)
        enlem = float(bagli["enlem"])
        boylam = float(bagli["boylam"])
        sapma_m = float(bagli["sapma_mesafesi_m"])

        # Если у безымянного переулка в OpenStreetMap не заполнено имя улицы, берём реальную улицу квартала
        osrm_sokak = str(bagli["sokak_adi"]).strip()
        secilen_sokak = (
            osrm_sokak
            if osrm_sokak
            else f"{rastgele.choice(yedek_sokaklar)} ({mahalle_adi})"
        )
        aday_kayit = {
            "enlem": enlem,
            "boylam": boylam,
            "sokak_adi": secilen_sokak[:160],
            "sapma_mesafesi_m": sapma_m,
        }
        if en_iyi_aday is None or sapma_m < float(en_iyi_aday["sapma_mesafesi_m"]):
            en_iyi_aday = aday_kayit

        izinli_sapma = 350.0 if deneme_no < 25 else 650.0
        if sapma_m > izinli_sapma:
            continue

        etkin_min_ayrim = min_ayrim_m if deneme_no < 30 else 8.0
        cakisma_var_mi = any(
            iki_koordinat_mesafesi_m(enlem, boylam, m_enlem, m_boylam) < etkin_min_ayrim
            for m_enlem, m_boylam in mevcut_noktalar
        )
        if not cakisma_var_mi:
            return aday_kayit

    if en_iyi_aday is None:
        raise OsrmBaglantiHatasi(f"Не удалось подобрать дорожную точку для квартала '{mahalle_adi}'.")
    return en_iyi_aday


def bolge_konteynerlerini_uret_ve_dogrula(
    bolge_tanimi: dict[str, Any],
    depo_noktasi: tuple[float, float],
    bertaraf_noktasi: tuple[float, float],
    osrm_istemcisi: OsrmIstemcisi,
    rastgele: random.Random,
    vardiya_referans_zamani: datetime,
) -> list[dict[str, Any]]:
    """
    Строит полный набор контейнеров одного района (140 для MERKEZ, 50 для INKUMU, 60 для ULUS)
    и прогоняет алгоритм «автоматического ремонта несвязных дорог»:
    если хотя бы один бак попал в закрытый двор без выезда к депо или к полигону Kaman Köyü,
    он автоматически пересоздаётся до тех пор, пока вся матрица района не станет на 100% проезжей!
    """
    hedef_adet = int(bolge_tanimi["konteyner_sayisi"])
    on_ek = str(bolge_tanimi["konteyner_on_eki"])
    nufus_alt = int(bolge_tanimi["nufus_alt_siniri"])
    nufus_ust = int(bolge_tanimi["nufus_ust_siniri"])
    koridorlar: tuple[dict[str, Any], ...] = tuple(bolge_tanimi["mahalle_koridorlari"])

    koridor_adetleri = koridor_konteyner_adetlerini_dagit(koridorlar, hedef_adet)
    atanan_koridorlar: list[dict[str, Any]] = []
    for koridor, adet in zip(koridorlar, koridor_adetleri):
        atanan_koridorlar.extend([koridor] * adet)

    aday_listesi: list[dict[str, Any]] = []
    mevcut_koordinatlar: list[tuple[float, float]] = [depo_noktasi]

    for koridor in atanan_koridorlar:
        secilen = koridordan_aday_nokta_uret(
            koridor=koridor,
            osrm_istemcisi=osrm_istemcisi,
            mevcut_noktalar=mevcut_koordinatlar,
            rastgele=rastgele,
        )
        aday_listesi.append(secilen)
        mevcut_koordinatlar.append((float(secilen["enlem"]), float(secilen["boylam"])))

    # Цикл самолечения графа: проверяем двусторонний путь от каждого бака и до районного Депо, и до Kaman Köyü
    maks_onarim_turu = 12
    for onarim_turu in range(maks_onarim_turu):
        kontrol_noktalari: list[tuple[float, float]] = [
            depo_noktasi,
            bertaraf_noktasi,
            *[(float(kayit["enlem"]), float(kayit["boylam"])) for kayit in aday_listesi],
        ]
        kopuk_depo = osrm_istemcisi.kopuk_indeksleri_bul(kontrol_noktalari, referans_indeks=0)
        kopuk_bertaraf = osrm_istemcisi.kopuk_indeksleri_bul(kontrol_noktalari, referans_indeks=1)
        kopuk_konteyner_indeksleri = {
            indeks - 2 for indeks in (kopuk_depo | kopuk_bertaraf) if indeks >= 2
        }

        if not kopuk_konteyner_indeksleri:
            # Отлично: ни одного оторванного контейнера не осталось!
            break

        if onarim_turu == maks_onarim_turu - 1:
            raise OsrmBaglantiHatasi(
                f"Не удалось устранить изолированные дорожные сегменты в районе {bolge_tanimi['kod']}: "
                f"осталось {len(kopuk_konteyner_indeksleri)} несвязных точек."
            )

        # Перегенерируем только проблемные точки, не трогая уже проверенные хорошие баки
        diger_noktalar = [
            (float(aday_listesi[i]["enlem"]), float(aday_listesi[i]["boylam"]))
            for i in range(len(aday_listesi))
            if i not in kopuk_konteyner_indeksleri
        ]
        for bozuk_indeks in sorted(kopuk_konteyner_indeksleri):
            yeni_aday = koridordan_aday_nokta_uret(
                koridor=atanan_koridorlar[bozuk_indeks],
                osrm_istemcisi=osrm_istemcisi,
                mevcut_noktalar=[depo_noktasi, *diger_noktalar],
                rastgele=rastgele,
            )
            aday_listesi[bozuk_indeks] = yeni_aday
            diger_noktalar.append((float(yeni_aday["enlem"]), float(yeni_aday["boylam"])))

    # Финальная контрольная проверка всей квадратной матрицы района (все со всеми) без единого null
    tam_bolge_noktalari: list[tuple[float, float]] = [
        depo_noktasi,
        bertaraf_noktasi,
        *[(float(kayit["enlem"]), float(kayit["boylam"])) for kayit in aday_listesi],
    ]
    osrm_istemcisi.mesafe_ve_sure_matrisi_hesapla(tam_bolge_noktalari, null_kontrolu=True)

    doluluk_listesi = katmanli_doluluk_listesi_uret(hedef_adet, rastgele)
    konteyner_kayitlari: list[dict[str, Any]] = []

    for sira_indeksi, (konum_bilgisi, doluluk) in enumerate(zip(aday_listesi, doluluk_listesi), start=1):
        # Если на старте бак уже заполнен >= 80%, ставим отметку, что он наполнился недавно (45..240 мин назад),
        # чтобы от этой метки честно шёл отсчёт 12-часового санитарного таймера ИП-3 TÜBİTAK.
        dolu_baslangic = (
            vardiya_referans_zamani - timedelta(minutes=rastgele.randint(45, 240))
            if doluluk >= ZORUNLU_DOLULUK_ESIGI
            else None
        )
        son_toplama = vardiya_referans_zamani - timedelta(hours=rastgele.randint(16, 26))

        konteyner_kayitlari.append(
            {
                "kod": f"{on_ek}-{sira_indeksi:03d}",  # Например: MRK-001, INK-012, ULS-045
                "sokak_adi": str(konum_bilgisi["sokak_adi"]),
                "enlem": float(konum_bilgisi["enlem"]),
                "boylam": float(konum_bilgisi["boylam"]),
                "hacim_m3": KONTEYNER_HACMI_M3,
                "hizmet_edilen_nufus": rastgele.randint(nufus_alt, nufus_ust),
                "doluluk_orani": doluluk,
                "dolu_baslangic_zamani": dolu_baslangic,
                "batarya_voltaji": round(
                    rastgele.uniform(BASLANGIC_BATARYA_ALT_VOLTAJ, BASLANGIC_BATARYA_UST_VOLTAJ),
                    2,
                ),
                "son_toplama_zamani": son_toplama,
            }
        )

    return konteyner_kayitlari


def vardiya_sabah_zamani_olustur() -> datetime:
    """Формирует время старта утренней смены (сегодня в 08:00 утра по турецкому времени UTC+3)."""
    simdi = datetime.now(TURKIYE_SAAT_DILIMI)
    return simdi.replace(hour=VARDIYA_BASLANGIC_SAATI, minute=0, second=0, microsecond=0)


def bagli_tesis_noktasi_bul(
    hedef_enlem: float,
    hedef_boylam: float,
    ana_referans_noktasi: tuple[float, float],
    osrm_istemcisi: OsrmIstemcisi,
    tesis_adi: str,
) -> dict[str, Any]:
    """
    Привязывает важный инфраструктурный узел (гараж Депо или полигон Kaman Köyü) к дороге так,
    чтобы гарантировать наличие сквозного двустороннего проезда из центра Бартына.
    Если самая ближайшая точка оказалась за закрытым шлагбаумом, проверяет соседние точки по спирали (8 лучей).
    """
    arama_kaymalari: list[tuple[float, float]] = [(0.0, 0.0)]
    for yaricap_derece in (0.0012, 0.0028, 0.0050):
        for yon_indeksi in range(8):
            aci = yon_indeksi * (math.pi / 4.0)
            arama_kaymalari.append(
                (yaricap_derece * math.sin(aci), yaricap_derece * math.cos(aci))
            )

    for enlem_kayma, boylam_kayma in arama_kaymalari:
        adaylar = osrm_istemcisi.en_yakin_yol_adaylari(
            hedef_enlem + enlem_kayma,
            hedef_boylam + boylam_kayma,
            aday_sayisi=5,
        )
        for aday in adaylar:
            aday_koord = (float(aday["enlem"]), float(aday["boylam"]))
            kopuklar = osrm_istemcisi.kopuk_indeksleri_bul(
                [ana_referans_noktasi, aday_koord],
                referans_indeks=0,
            )
            if not kopuklar:
                return aday

    raise OsrmBaglantiHatasi(
        f"Объект '{tesis_adi}' ({hedef_enlem}, {hedef_boylam}) не имеет двусторонней дорожной связи "
        "с основной магистральной сетью провинции Бартын."
    )


def baslangic_verisini_yukle(
    veritabani: VeritabaniDeposu | None = None,
    osrm_istemcisi: OsrmIstemcisi | None = None,
    sifirla: bool = False,
    rastgele_tohumu: int | None = None,
) -> dict[str, Any]:
    """
    Главная функция инициализации цифровой модели города Бартын:
    1. Накатывает схему `sema.sql` (если таблиц ещё нет).
    2. Если в базе уже лежат все 250 контейнеров и флаг `sifirla=False` — мгновенно выходит, сохраняя ваши данные.
    3. Если база пуста (или передан `--sifirla`) — генерирует точки, проверяет матрицу 254 x 254 в OSRM,
       хеширует пароли через `bcrypt` и атомарно записывает всё в одной транзакции PostgreSQL.
    """
    depo_yoneticisi = veritabani or VERITABANI
    kendi_osrm_mi = osrm_istemcisi is None
    istemci = osrm_istemcisi or OsrmIstemcisi()

    try:
        mevcut_sayilar = depo_yoneticisi.tablo_sayilarini_getir()
        zaten_dolu_mu = (
            mevcut_sayilar.get("bolgeler") == len(BOLGE_TANIMLARI)
            and mevcut_sayilar.get("depolar") == len(BOLGE_TANIMLARI)
            and mevcut_sayilar.get("bertaraf_tesisleri") == 1
            and mevcut_sayilar.get("cop_kamyonlari") == len(KAMYON_FILOSU_TANIMLARI)
            and mevcut_sayilar.get("konteynerler") == TOPLAM_KONTEYNER_SAYISI
        )
        if zaten_dolu_mu and not sifirla:
            return {
                "durum": "MEVCUT_KORUNDU",
                "sayilar": mevcut_sayilar,
            }

        # Шаг 2. Убеждаемся, что контейнер OSRM с картой Бартына запущен
        if not istemci.servis_hazir_mi():
            raise OsrmBaglantiHatasi(
                f"Маршрутизатор OSRM недоступен по адресу {istemci.temel_adres}. "
                "Убедитесь, что контейнер 'osrm' запущен и карта bartin.osm.pbf проиндексирована."
            )

        rastgele = random.Random(
            rastgele_tohumu if rastgele_tohumu is not None else AYARLAR.baslangic_rastgele_tohumu
        )
        vardiya_zamani = vardiya_sabah_zamani_olustur()

        # Шаг 3. Привязываем полигон Kaman Köyü и 3 районных депо к дорожной сети
        merkez_ana_referans = istemci.en_yakin_yol_noktasi(41.6344, 32.3375)
        ana_referans_koord = (float(merkez_ana_referans["enlem"]), float(merkez_ana_referans["boylam"]))

        bagli_bertaraf = bagli_tesis_noktasi_bul(
            float(BERTARAF_TESISI_TANIMI["enlem"]),
            float(BERTARAF_TESISI_TANIMI["boylam"]),
            ana_referans_koord,
            istemci,
            str(BERTARAF_TESISI_TANIMI["ad"]),
        )
        bertaraf_noktasi = (float(bagli_bertaraf["enlem"]), float(bagli_bertaraf["boylam"]))

        bagli_depolar: dict[str, dict[str, Any]] = {}
        temel_merkez_noktalari: list[tuple[float, float]] = [bertaraf_noktasi]
        for bolge_tanimi in BOLGE_TANIMLARI:
            kod = str(bolge_tanimi["kod"])
            ham_depo = bolge_tanimi["depo"]
            bagli_depo = bagli_tesis_noktasi_bul(
                float(ham_depo["enlem"]),
                float(ham_depo["boylam"]),
                ana_referans_koord,
                istemci,
                str(ham_depo["ad"]),
            )
            bagli_depolar[kod] = {
                "ad": str(ham_depo["ad"]),
                "enlem": float(bagli_depo["enlem"]),
                "boylam": float(bagli_depo["boylam"]),
            }
            temel_merkez_noktalari.append((float(bagli_depo["enlem"]), float(bagli_depo["boylam"])))

        # Проверяем, что от каждого из 3 депо есть автомобильный маршрут до полигона Kaman Köyü и обратно
        istemci.mesafe_ve_sure_matrisi_hesapla(temel_merkez_noktalari, null_kontrolu=True)

        # Шаг 4. Генерируем 250 контейнеров (140 + 50 + 60) по трём районам
        bolge_konteyner_haritasi: dict[str, list[dict[str, Any]]] = {}
        tum_sistem_noktalari: list[tuple[float, float]] = list(temel_merkez_noktalari)

        for bolge_tanimi in BOLGE_TANIMLARI:
            kod = str(bolge_tanimi["kod"])
            depo_bilgisi = bagli_depolar[kod]
            depo_koord = (float(depo_bilgisi["enlem"]), float(depo_bilgisi["boylam"]))
            uretilen_konteynerler = bolge_konteynerlerini_uret_ve_dogrula(
                bolge_tanimi=bolge_tanimi,
                depo_noktasi=depo_koord,
                bertaraf_noktasi=bertaraf_noktasi,
                osrm_istemcisi=istemci,
                rastgele=rastgele,
                vardiya_referans_zamani=vardiya_zamani,
            )
            bolge_konteyner_haritasi[kod] = uretilen_konteynerler
            tum_sistem_noktalari.extend(
                (float(k["enlem"]), float(k["boylam"])) for k in uretilen_konteynerler
            )

        toplam_uretilen = sum(len(liste) for liste in bolge_konteyner_haritasi.values())
        if toplam_uretilen != TOPLAM_KONTEYNER_SAYISI:
            raise ValueError(
                f"Ожидалось ровно {TOPLAM_KONTEYNER_SAYISI} контейнеров, сгенерировано: {toplam_uretilen}."
            )

        # Контрольный выстрел: проверяем всю матрицу 254 x 254 целиком (полигон + 3 депо + 250 баков) без единого null!
        istemci.mesafe_ve_sure_matrisi_hesapla(tum_sistem_noktalari, null_kontrolu=True)

        # Хешируем пароли заранее ВНЕ транзакции БД (bcrypt занимает ~0.2 сек на пароль — не держим блокировку таблицы зря)
        hazir_suruculer = [
            {
                **hesap,
                "sifre_ozeti": sifre_ozeti_uret(str(hesap["acik_sifre"])),
            }
            for hesap in VARSAYILAN_SURUCU_HESAPLARI
        ]
        hazir_vatandaslar = [
            {
                **hesap,
                "sifre_ozeti": sifre_ozeti_uret(str(hesap["acik_sifre"])),
            }
            for hesap in VARSAYILAN_VATANDAS_HESAPLARI
        ]

        # Шаг 5. Записываем все справочники, машины, 250 баков и пользователей в PostgreSQL
        depo_yoneticisi.tum_verileri_temizle()

        with depo_yoneticisi.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                bolge_id_haritasi: dict[str, int] = {}
                depo_id_haritasi: dict[str, int] = {}

                for bolge_tanimi in BOLGE_TANIMLARI:
                    kod = str(bolge_tanimi["kod"])
                    imlec.execute(
                        """
                        INSERT INTO bolgeler (
                            kod, ad, merkez_enlem, merkez_boylam, nufus_yogunlugu_katsayisi
                        )
                        VALUES (%s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            kod,
                            str(bolge_tanimi["ad"]),
                            float(bolge_tanimi["merkez_enlem"]),
                            float(bolge_tanimi["merkez_boylam"]),
                            float(bolge_tanimi["nufus_yogunlugu_katsayisi"]),
                        ),
                    )
                    bolge_id = int(imlec.fetchone()["id"])
                    bolge_id_haritasi[kod] = bolge_id

                    depo_bilgisi = bagli_depolar[kod]
                    imlec.execute(
                        """
                        INSERT INTO depolar (bolge_id, ad, enlem, boylam)
                        VALUES (%s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            bolge_id,
                            str(depo_bilgisi["ad"]),
                            float(depo_bilgisi["enlem"]),
                            float(depo_bilgisi["boylam"]),
                        ),
                    )
                    depo_id_haritasi[kod] = int(imlec.fetchone()["id"])

                imlec.execute(
                    """
                    INSERT INTO bertaraf_tesisleri (ad, enlem, boylam, bosaltma_suresi_dk)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        str(BERTARAF_TESISI_TANIMI["ad"]),
                        bertaraf_noktasi[0],
                        bertaraf_noktasi[1],
                        int(BERTARAF_TESISI_TANIMI["bosaltma_suresi_dk"]),
                    ),
                )
                imlec.fetchone()

                tip_id_haritasi: dict[str, int] = {}
                for tip_tanimi in KAMYON_TIPLERI_TANIMLARI:
                    imlec.execute(
                        """
                        INSERT INTO kamyon_tipleri (
                            ad, kasa_hacmi_m3, sikistirma_katsayisi, etkin_kapasite_m3
                        )
                        VALUES (%s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            str(tip_tanimi["ad"]),
                            float(tip_tanimi["kasa_hacmi_m3"]),
                            float(tip_tanimi["sikistirma_katsayisi"]),
                            float(tip_tanimi["etkin_kapasite_m3"]),
                        ),
                    )
                    tip_id_haritasi[str(tip_tanimi["anahtar"])] = int(imlec.fetchone()["id"])

                # На старте смены все 4 мусоровоза стоят пустыми (`0.0 м³`) в своих районных депо со включённым интернетом
                kamyon_id_haritasi: dict[str, int] = {}
                for kamyon_tanimi in KAMYON_FILOSU_TANIMLARI:
                    plaka = str(kamyon_tanimi["plaka"])
                    bolge_kodu = str(kamyon_tanimi["bolge_kodu"])
                    tip_anahtari = str(kamyon_tanimi["tip_anahtari"])
                    depo_bilgisi = bagli_depolar[bolge_kodu]

                    imlec.execute(
                        """
                        INSERT INTO cop_kamyonlari (
                            plaka, bolge_id, depo_id, kamyon_tipi_id,
                            enlem, boylam, mevcut_yuk_m3, cevrimici_mi,
                            durum, sefer_sayisi, yeniden_hesaplama_bekliyor_mu
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, 0.0, TRUE, 'DEPODA', 0, FALSE)
                        RETURNING id
                        """,
                        (
                            plaka,
                            bolge_id_haritasi[bolge_kodu],
                            depo_id_haritasi[bolge_kodu],
                            tip_id_haritasi[tip_anahtari],
                            float(depo_bilgisi["enlem"]),
                            float(depo_bilgisi["boylam"]),
                        ),
                    )
                    kamyon_id_haritasi[plaka] = int(imlec.fetchone()["id"])

                for bolge_tanimi in BOLGE_TANIMLARI:
                    kod = str(bolge_tanimi["kod"])
                    bolge_id = bolge_id_haritasi[kod]
                    for konteyner in bolge_konteyner_haritasi[kod]:
                        imlec.execute(
                            """
                            INSERT INTO konteynerler (
                                kod, bolge_id, sokak_adi, enlem, boylam,
                                hacim_m3, hizmet_edilen_nufus, doluluk_orani,
                                dolu_baslangic_zamani, batarya_voltaji, son_toplama_zamani,
                                son_cerceve_sayaci, acil_tetik_gonderildi_mi, manuel_tetik_mi,
                                aktif_engel_id, engel_bitis_zamani
                            )
                            VALUES (
                                %s, %s, %s, %s, %s,
                                %s, %s, %s,
                                %s, %s, %s,
                                0, FALSE, FALSE,
                                NULL, NULL
                            )
                            """,
                            (
                                konteyner["kod"],
                                bolge_id,
                                konteyner["sokak_adi"],
                                konteyner["enlem"],
                                konteyner["boylam"],
                                konteyner["hacim_m3"],
                                konteyner["hizmet_edilen_nufus"],
                                konteyner["doluluk_orani"],
                                konteyner["dolu_baslangic_zamani"],
                                konteyner["batarya_voltaji"],
                                konteyner["son_toplama_zamani"],
                            ),
                        )

                for surucu in hazir_suruculer:
                    atanan_kamyon_id = kamyon_id_haritasi[str(surucu["kamyon_plaka"])]
                    imlec.execute(
                        """
                        INSERT INTO surucu_hesaplari (
                            kullanici_adi, sifre_ozeti, ad_soyad, atanan_kamyon_id, aktif_mi
                        )
                        VALUES (%s, %s, %s, %s, TRUE)
                        """,
                        (
                            str(surucu["kullanici_adi"]),
                            str(surucu["sifre_ozeti"]),
                            str(surucu["ad_soyad"]),
                            atanan_kamyon_id,
                        ),
                    )

                for vatandas in hazir_vatandaslar:
                    varsayilan_bolge_id = bolge_id_haritasi[str(vatandas["bolge_kodu"])]
                    imlec.execute(
                        """
                        INSERT INTO vatandas_hesaplari (
                            eposta, sifre_ozeti, ad_soyad, varsayilan_bolge_id, edevlet_demo_mu
                        )
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            str(vatandas["eposta"]),
                            str(vatandas["sifre_ozeti"]),
                            str(vatandas["ad_soyad"]),
                            varsayilan_bolge_id,
                            bool(vatandas["edevlet_demo_mu"]),
                        ),
                    )

                # Первая запись в системный журнал событий для экрана диспетчера (/yonetim)
                imlec.execute(
                    """
                    INSERT INTO sistem_olaylari (bolge_id, olay_tipi, seviye, mesaj)
                    VALUES (NULL, %s, %s, %s)
                    """,
                    (
                        "SISTEM_BASLANGIC_VERISI",
                        "BILGI",
                        "Bartın ili başlangıç verisi yüklendi: 3 bölge, 3 depo, Kaman Köyü bertaraf tesisi, "
                        "4 çöp kamyonu ve 250 konteyner OSRM yol ağına bağlandı.",
                    ),
                )

        guncel_sayilar = depo_yoneticisi.tablo_sayilarini_getir()
        return {
            "durum": "YENI_OLUSTURULDU",
            "sayilar": guncel_sayilar,
        }
    finally:
        if kendi_osrm_mi:
            istemci.kapat()


def komut_satiri_calistir() -> None:
    """Позволяет запускать заселение БД вручную из терминала: `python -m uygulama.veri_katmani.baslangic_verisi --sifirla`."""
    ayristirici = argparse.ArgumentParser(
        description="PostgreSQL şemasını (sema.sql) yükler ve Bartın ili 250 konteyner başlangıç verisini oluşturur."
    )
    ayristirici.add_argument(
        "--sifirla",
        action="store_true",
        help="Mevcut verileri temizleyip 250 konteyneri baştan oluşturur.",
    )
    argumanlar = ayristirici.parse_args()
    ozet = baslangic_verisini_yukle(sifirla=argumanlar.sifirla)
    print(f"[AtıkRota] Başlangıç verisi durumu: {ozet['durum']}")
    for tablo_adi, adet in ozet["sayilar"].items():
        print(f"  - {tablo_adi}: {adet}")


if __name__ == "__main__":
    try:
        komut_satiri_calistir()
    except Exception as genel_hata:
        print(f"[Hata] Başlangıç verisi yüklenemedi: {genel_hata}", file=sys.stderr)
        sys.exit(1)
