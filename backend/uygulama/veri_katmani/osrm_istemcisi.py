# -*- coding: utf-8 -*-
"""
HTTP-клиент к локальному дорожному маршрутизатору OSRM (osrm_istemcisi.py).

РОЛЬ ФАЙЛА В АРХИТЕКТУРЕ (СЛОЙ 3 — veri_katmani):
В реальном городе мусоровоз не летает по прямой линии («по воздуху»): в Бартыне есть река Bartın Çayı
с мостами, горный серпантин до Инкуму и трасса до Улуса, а также односторонние улицы.
Контейнер `atikrota_osrm` крутится в Docker на порту 5000 и хранит дорожный граф провинции Бартын.
Этот файл инкапсулирует все обращения к OSRM:
1. `/nearest/v1/driving/...` — примагничивает любую координату строго к ближайшей автомобильной дороге.
2. `/table/v1/driving/...` — за пару миллисекунд выдаёт квадратную матрицу реальных расстояний (в метрах)
   и времени проезда (в секундах) между всеми точками для оптимизатора PyVRP.
3. `/route/v1/driving/...` — строит точную извилистую линию по улицам для рисования на карте Leaflet
   и переводит манёвры поворотов на турецкий язык для навигатора водителя на планшете.
"""

from __future__ import annotations

import math
import urllib.parse
from typing import Any, Sequence

import httpx

from uygulama.ayarlar import AYARLAR


class OsrmHatasi(RuntimeError):
    """Базовое исключение для любых ошибок при работе с сервером OSRM."""


class OsrmBaglantiHatasi(OsrmHatasi):
    """Возникает, если сервер OSRM выключен или между точками нет автомобильного проезда (null в матрице)."""


# Входные точки можно передавать как кортежем `(enlem, boylam)`, так и словарём `{"enlem": ..., "boylam": ...}`
NoktaGirdisi = tuple[float, float] | dict[str, Any]


def koordinati_coz_ve_dogrula(nokta: NoktaGirdisi) -> tuple[float, float]:
    """
    Приводит точку к паре `(enlem, boylam)` — `(широта, долгота)` и проверяет,
    что числа не являются NaN/бесконечностью и лежат в реальных границах Земли.
    """
    if isinstance(nokta, dict):
        enlem = float(nokta["enlem"])
        boylam = float(nokta["boylam"])
    elif isinstance(nokta, (tuple, list)) and len(nokta) == 2:
        enlem = float(nokta[0])
        boylam = float(nokta[1])
    else:
        raise ValueError(f"Неподдерживаемый формат координаты: {nokta!r}")

    if not (math.isfinite(enlem) and math.isfinite(boylam)):
        raise ValueError(f"Координаты не могут быть NaN или бесконечностью: ({enlem}, {boylam})")
    if not (41.48 <= enlem <= 41.76 and 32.16 <= boylam <= 32.72):
        raise ValueError(f"Координаты выходят за допустимые пределы провинции Бартын: ({enlem}, {boylam})")
    return enlem, boylam


def osrm_koordinat_dizisi_olustur(noktalar: Sequence[NoktaGirdisi]) -> str:
    """
    ВАЖНЕЙШАЯ ДЕТАЛЬ OSRM (ЧАСТЫЙ ВОПРОС НА ЗАЩИТЕ):
    Люди, Google Maps и Leaflet привыкли к порядку `(широта, долгота)` — например, Бартын `(41.6344, 32.3375)`.
    Но стандарт GeoJSON и сервер OSRM требуют обратный математический порядок `(X, Y)` = `долгота,широта`!
    Если перепутать их местами, точка `32.33, 41.63` улетит из Турции в пустыню Ирака.
    Поэтому вся перестановка `boylam,enlem` изолирована строго внутри этой одной функции.
    """
    if not noktalar:
        raise ValueError("Список координат для запроса к OSRM не может быть пустым.")
    parcalar: list[str] = []
    for nokta in noktalar:
        enlem, boylam = koordinati_coz_ve_dogrula(nokta)
        parcalar.append(f"{boylam:.6f},{enlem:.6f}")
    return ";".join(parcalar)


def manevrayi_turkceye_cevir(adim: dict[str, Any]) -> str:
    """
    Переводит сухой технический объект манёвра из OSRM (`type="turn"`, `modifier="right"`)
    в живую голосовую/текстовую подсказку навигатора на турецком языке для планшета водителя.
    Пример результата: «Hükümet Caddesi yönüne sağa dönün (180 m)».
    """
    manevra: dict[str, Any] = adim.get("maneuver") or {}
    manevra_tipi = str(manevra.get("type") or "continue").lower()
    yon_eki = str(manevra.get("modifier") or "").lower()
    # Берём название улицы (name) или номер трассы (ref, например D-010 / D-755)
    ham_yol_adi = str(adim.get("name") or adim.get("ref") or "").strip()
    yol_adi = ham_yol_adi if ham_yol_adi else "mevcut yol"
    mesafe_m = int(round(float(adim.get("distance") or 0.0)))

    yon_sozlugu = {
        "right": "sağa dönün",
        "left": "sola dönün",
        "slight right": "hafif sağdan ilerleyin",
        "slight left": "hafif soldan ilerleyin",
        "sharp right": "keskin sağa dönün",
        "sharp left": "keskin sola dönün",
        "straight": "düz devam edin",
        "uturn": "U dönüşü yapın",
    }

    if manevra_tipi == "arrive":
        return "Hedef noktaya ulaştınız"

    if manevra_tipi == "depart":
        if ham_yol_adi:
            return f"{yol_adi} üzerinden hareket edin ({mesafe_m} m)"
        return f"Rotaya başlayın ({mesafe_m} m)"

    # Обработка круговых перекрёстков (кольцевого движения) с указанием номера съезда
    if manevra_tipi in {"roundabout", "rotary"}:
        cikis_no = manevra.get("exit")
        if cikis_no is not None and ham_yol_adi:
            return f"Kavşaktan {int(cikis_no)}. çıkıştan {yol_adi} yönüne çıkın ({mesafe_m} m)"
        if cikis_no is not None:
            return f"Kavşaktan {int(cikis_no)}. çıkıştan çıkın ({mesafe_m} m)"
        return f"Kavşağa girip {yol_adi} yönüne ilerleyin ({mesafe_m} m)"

    if yon_eki == "uturn":
        return f"{yol_adi} üzerinde U dönüşü yapın ({mesafe_m} m)"

    eylem = yon_sozlugu.get(yon_eki, "devam edin")
    if manevra_tipi in {"turn", "end of road", "fork", "on ramp", "off ramp", "merge"}:
        if ham_yol_adi:
            return f"{yol_adi} yönüne {eylem} ({mesafe_m} m)"
        return f"Kavşaktan {eylem} ({mesafe_m} m)"

    if ham_yol_adi:
        return f"{yol_adi} boyunca {eylem} ({mesafe_m} m)"
    return f"Yol boyunca {eylem} ({mesafe_m} m)"


class OsrmIstemcisi:
    """
    Клиент для отправки запросов в локальный контейнер OSRM (`http://127.0.0.1:5000`).
    Держит постоянное соединение HTTP Keep-Alive через `httpx.Client` для максимальной скорости.
    """

    def __init__(
        self,
        temel_adres: str | None = None,
        zaman_asimi_sn: float = 15.0,
    ) -> None:
        self.temel_adres: str = (temel_adres or AYARLAR.osrm_temel_adres).rstrip("/")
        self.zaman_asimi_sn: float = zaman_asimi_sn
        self._httpx_istemci: httpx.Client | None = httpx.Client(timeout=zaman_asimi_sn)

    def kapat(self) -> None:
        """Освобождает сетевые сокеты клиента."""
        if self._httpx_istemci is not None:
            self._httpx_istemci.close()
            self._httpx_istemci = None

    def __enter__(self) -> OsrmIstemcisi:
        return self

    def __exit__(self, *_: Any) -> None:
        self.kapat()

    def _json_istegi_gonder(
        self,
        alt_yol: str,
        sorgu_parametreleri: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Внутренний метод отправки HTTP GET запроса в OSRM и разбора JSON-ответа."""
        tam_adres = f"{self.temel_adres}{alt_yol}"
        if sorgu_parametreleri:
            # Символы `,` и `;` оставляем незакодированными (safe=",;"), так как их ждёт парсер OSRM
            sorgu_dizisi = urllib.parse.urlencode(sorgu_parametreleri, safe=",;")
            tam_adres = f"{tam_adres}?{sorgu_dizisi}"

        if self._httpx_istemci is None:
            self._httpx_istemci = httpx.Client(timeout=self.zaman_asimi_sn)

        try:
            yanit = self._httpx_istemci.get(tam_adres)
        except Exception as hata:
            raise OsrmBaglantiHatasi(
                f"OSRM sunucusuna bağlanılamadı ({self.temel_adres}): {hata}"
            ) from hata
        try:
            veri = yanit.json()
        except ValueError as hata:
            raise OsrmHatasi(
                f"OSRM geçersiz JSON yanıtı döndürdü (HTTP {yanit.status_code})."
            ) from hata
        if yanit.status_code >= 400:
            mesaj = veri.get("message") or veri.get("code") or f"HTTP {yanit.status_code}"
            raise OsrmHatasi(f"OSRM isteği başarısız oldu: {mesaj}")

        return veri

    def servis_hazir_mi(self) -> bool:
        """Быстрая проверка жизни OSRM: запрашиваем ближайшую улицу к центру Бартына."""
        try:
            sonuc = self.en_yakin_yol_noktasi(41.6344, 32.3375)
            return "enlem" in sonuc and "boylam" in sonuc
        except OsrmHatasi:
            return False

    def en_yakin_yol_adaylari(
        self,
        enlem: float,
        boylam: float,
        aday_sayisi: int = 1,
    ) -> list[dict[str, Any]]:
        """
        Находит `aday_sayisi` ближайших автомобильных дорог к заданной точке через `/nearest/v1/driving`.

        ЗАЧЕМ ИСКАТЬ НЕСКОЛЬКО КАНДИДАТОВ (`aday_sayisi=5`), А НЕ ТОЛЬКО ОДИН:
        У крупных объектов (например, полигон в Kaman Köyü или гараж депо) самая ближайшая дорожка на карте OSM
        иногда помечена как закрытая внутренняя территория за воротами, откуда нет сквозного выезда.
        Перебирая 5 ближайших рёбер, мы легко находим настоящую подъездную дорогу общего пользования!
        """
        temiz_enlem, temiz_boylam = koordinati_coz_ve_dogrula((enlem, boylam))
        istenen_adet = max(1, int(aday_sayisi))
        alt_yol = f"/nearest/v1/driving/{temiz_boylam:.6f},{temiz_enlem:.6f}"
        veri = self._json_istegi_gonder(alt_yol, {"number": str(istenen_adet)})

        if veri.get("code") != "Ok" or not veri.get("waypoints"):
            raise OsrmBaglantiHatasi(
                f"Координата ({temiz_enlem}, {temiz_boylam}) не смогла привязаться к дорожному графу OSRM."
            )

        adaylar: list[dict[str, Any]] = []
        for yol_noktasi in veri["waypoints"]:
            konum = yol_noktasi.get("location")
            # В ответе OSRM location тоже лежит в порядке [boylam, enlem] — разворачиваем обратно!
            baglanan_boylam = float(konum[0])
            baglanan_enlem = float(konum[1])
            sokak_adi = str(yol_noktasi.get("name") or "").strip()
            sapma_mesafesi_m = float(yol_noktasi.get("distance") or 0.0)
            adaylar.append(
                {
                    "enlem": round(baglanan_enlem, 6),
                    "boylam": round(baglanan_boylam, 6),
                    "sokak_adi": sokak_adi,
                    "sapma_mesafesi_m": round(sapma_mesafesi_m, 2),
                }
            )

        if not adaylar:
            raise OsrmHatasi("Некорректный формат поля location в ответе OSRM /nearest.")
        return adaylar

    def en_yakin_yol_noktasi(self, enlem: float, boylam: float) -> dict[str, Any]:
        """Удобная обёртка для получения одной самой ближайшей точки на асфальте и названия её улицы."""
        return self.en_yakin_yol_adaylari(enlem, boylam, aday_sayisi=1)[0]

    def mesafe_ve_sure_matrisi_hesapla(
        self,
        noktalar: Sequence[NoktaGirdisi],
        kaynak_indeksleri: Sequence[int] | None = None,
        hedef_indeksleri: Sequence[int] | None = None,
        null_kontrolu: bool = True,
    ) -> dict[str, Any]:
        """
        Строит квадратную (или прямоугольную) матрицу расстояний и времён проезда между узлами
        (запрашивает у OSRM Table API сразу расстояния в метрах `distance` и время в секундах `duration`).

        ЗАЧЕМ НУЖНА ПРОВЕРКА `null_kontrolu=True`:
        Если на карте есть «оторванный кусок дороги», куда физически нет проезда, OSRM вернёт в ячейке `null`.
        Если подать `null` в C++-оптимизатор PyVRP, солвер упадёт с ошибкой. Поэтому мы строго отлавливаем
        все несвязные пары `baglantisiz_ciftler` прямо здесь.
        """
        if not noktalar:
            raise ValueError("Для расчёта матрицы OSRM необходима хотя бы одна точка.")

        # noktalar = [(41.6382, 32.3465), (41.6348, 32.3372)]
        # tum_indeksler = [0, 1]
        tum_indeksler = list(range(len(noktalar)))
        # kaynak_listesi = [0, 1]  (или [0], если передали kaynak_indeksleri=[0])
        kaynak_listesi = (
            [int(indeks) for indeks in kaynak_indeksleri]
            if kaynak_indeksleri is not None
            else tum_indeksler
        )
        # hedef_listesi = [0, 1]
        hedef_listesi = (
            [int(indeks) for indeks in hedef_indeksleri]
            if hedef_indeksleri is not None
            else tum_indeksler
        )

        # koord_dizisi = "32.346500,41.638200;32.337200,41.634800"
        koord_dizisi = osrm_koordinat_dizisi_olustur(noktalar)
        # parametreler = {"annotations": "distance,duration"}  (+ "sources": "0", "destinations": "0;1")
        parametreler: dict[str, str] = {"annotations": "distance,duration"}
        if kaynak_indeksleri is not None:
            parametreler["sources"] = ";".join(str(int(indeks)) for indeks in kaynak_indeksleri)
        if hedef_indeksleri is not None:
            parametreler["destinations"] = ";".join(str(int(indeks)) for indeks in hedef_indeksleri)

        # veri = {"code": "Ok", "distances": [[0.0, 1250.4], [None, 0.0]], "durations": [[0.0, 140.2], [None, 0.0]]}
        veri = self._json_istegi_gonder(f"/table/v1/driving/{koord_dizisi}", parametreler)
        if veri.get("code") != "Ok":
            raise OsrmHatasi(f"Ошибка OSRM Table API: {veri.get('message') or veri.get('code')}")

        # ham_mesafeler = [[0.0, 1250.4], [None, 0.0]]
        # ham_sureler   = [[0.0, 140.2],  [None, 0.0]]
        ham_mesafeler = veri.get("distances") or []
        ham_sureler = veri.get("durations") or []

        if len(ham_mesafeler) != len(kaynak_listesi) or len(ham_sureler) != len(kaynak_listesi):
            raise OsrmHatasi("Размерность матрицы ответа OSRM не совпадает с числом исходных точек.")

        # temiz_mesafeler = [[0.0, 1250.4], [None, 0.0]]
        # temiz_sureler   = [[0.0, 140.2],  [None, 0.0]]
        # baglantisiz_ciftler = [(1, 0)]
        temiz_mesafeler: list[list[float | None]] = []
        temiz_sureler: list[list[float | None]] = []
        baglantisiz_ciftler: list[tuple[int, int]] = []

        # satir_no = 0, kaynak_gercek_indeks = 0  -> затем  satir_no = 1, kaynak_gercek_indeks = 1
        for satir_no, kaynak_gercek_indeks in enumerate(kaynak_listesi):
            if (
                len(ham_mesafeler[satir_no]) != len(hedef_listesi)
                or len(ham_sureler[satir_no]) != len(hedef_listesi)
            ):
                raise OsrmHatasi("Число столбцов матрицы ответа OSRM не совпадает с числом целевых точек.")
            # mesafe_satiri = [0.0, 1250.4]
            # sure_satiri   = [0.0, 140.2]
            mesafe_satiri: list[float | None] = []
            sure_satiri: list[float | None] = []
            # sutun_no = 0, hedef_gercek_indeks = 0  -> затем  sutun_no = 1, hedef_gercek_indeks = 1
            for sutun_no, hedef_gercek_indeks in enumerate(hedef_listesi):
                # для [0][1]: ham_m = 1250.4, ham_s = 140.2, gecerli_mi = True
                # для [1][0]: ham_m = None,   ham_s = None,  gecerli_mi = False -> (1, 0) в baglantisiz_ciftler
                ham_m = ham_mesafeler[satir_no][sutun_no]
                ham_s = ham_sureler[satir_no][sutun_no]
                gecerli_mi = (
                    ham_m is not None
                    and ham_s is not None
                    and math.isfinite(float(ham_m))
                    and math.isfinite(float(ham_s))
                    and float(ham_m) >= 0.0
                    and float(ham_s) >= 0.0
                )
                if not gecerli_mi:
                    baglantisiz_ciftler.append((kaynak_gercek_indeks, hedef_gercek_indeks))
                    mesafe_satiri.append(None)
                    sure_satiri.append(None)
                else:
                    mesafe_satiri.append(float(ham_m))
                    sure_satiri.append(float(ham_s))
            temiz_mesafeler.append(mesafe_satiri)
            temiz_sureler.append(sure_satiri)

        if null_kontrolu and baglantisiz_ciftler:
            # ornekler = "1->0"
            ornekler = ", ".join(f"{kaynak}->{hedef}" for kaynak, hedef in baglantisiz_ciftler[:10])
            raise OsrmBaglantiHatasi(
                f"В матрице OSRM обнаружены несвязные маршрутные пары (null): "
                f"всего {len(baglantisiz_ciftler)}, примеры: {ornekler}."
            )

        # return {
        #     "mesafeler_m": [[0.0, 1250.4], [None, 0.0]],
        #     "sureler_sn":  [[0.0, 140.2],  [None, 0.0]],
        #     "baglantisiz_ciftler": [(1, 0)],
        # }
        return {
            "mesafeler_m": temiz_mesafeler,
            "sureler_sn": temiz_sureler,
            "baglantisiz_ciftler": baglantisiz_ciftler,
        }

    def kopuk_indeksleri_bul(
        self,
        noktalar: Sequence[NoktaGirdisi],
        referans_indeks: int = 0,
    ) -> set[int]:
        """
        Быстро находит индексы точек, которые оторваны от основной дорожной сети относительно опорной точки.

        ПОЧЕМУ МЫ ПРОВЕРЯЕМ ОБА НАПРАВЛЕНИЯ (`gidis` ТУДА И `donus` ОБРАТНО):
        В городе бывают односторонние тупики: в точку можно заехать с трассы (`gidis != null`),
        но из неё нельзя выехать обратно (`donus == null`)! Мусоровоз обязан иметь возможность
        и подъехать к баку, и уехать от него на полигон Kaman Köyü.
        При этом вместо тяжёлой матрицы N x N делаются всего два лёгких запроса 1 x N и N x 1!
        """
        if len(noktalar) <= 1:
            return set()

        gidis = self.mesafe_ve_sure_matrisi_hesapla(
            noktalar,
            kaynak_indeksleri=[referans_indeks],
            hedef_indeksleri=list(range(len(noktalar))),
            null_kontrolu=False,
        )
        donus = self.mesafe_ve_sure_matrisi_hesapla(
            noktalar,
            kaynak_indeksleri=list(range(len(noktalar))),
            hedef_indeksleri=[referans_indeks],
            null_kontrolu=False,
        )

        kopuk_indeksler: set[int] = set()
        for kaynak, hedef in gidis["baglantisiz_ciftler"]:
            if kaynak == referans_indeks:
                kopuk_indeksler.add(hedef)
        for kaynak, hedef in donus["baglantisiz_ciftler"]:
            if hedef == referans_indeks:
                kopuk_indeksler.add(kaynak)
        return kopuk_indeksler

    def rota_geometrisi_ve_adimlari_hesapla(
        self,
        noktalar: Sequence[NoktaGirdisi],
    ) -> dict[str, Any]:
        """
        Запрашивает детальный автомобильный маршрут по упорядоченному списку остановок мусоровоза:
        - `overview=full` отключает огрубление линии (иначе на карте маршрут срезал бы углы сквозь дома и реку!);
        - `geometries=geojson` возвращает готовый массив точек для мгновенной отрисовки на карте Leaflet;
        - `steps=true` возвращает все повороты и кольца, которые мы переводим на турецкий язык для планшета.
        """
        if len(noktalar) < 2:
            raise ValueError("Для построения маршрута OSRM необходимо минимум 2 точки.")

        koord_dizisi = osrm_koordinat_dizisi_olustur(noktalar)
        veri = self._json_istegi_gonder(
            f"/route/v1/driving/{koord_dizisi}",
            {
                "overview": "full",
                "geometries": "geojson",
                "steps": "true",
            },
        )

        if veri.get("code") != "Ok" or not veri.get("routes"):
            raise OsrmBaglantiHatasi(
                f"Не удалось построить дорожный маршрут OSRM: {veri.get('message') or veri.get('code')}"
            )

        ana_rota = veri["routes"][0]
        geometri = ana_rota.get("geometry") or {"type": "LineString", "coordinates": []}
        # В терминологии OSRM маршрут между остановками делится на перегоны (`legs` / `ayaklar`):
        # например, Перегон 0: Депо -> Бак 1, Перегон 1: Бак 1 -> Бак 2, ..., Последний: Kaman Köyü -> Депо.
        #adim внутри ayak мелкие шаги
        ayaklar_cikti: list[dict[str, Any]] = []
        tum_adimlar: list[dict[str, Any]] = []

        for ayak_indeksi, ayak in enumerate(ana_rota.get("legs") or []):
            ayak_adimlari: list[dict[str, Any]] = []
            for ham_adim in ayak.get("steps") or []:
                manevra = ham_adim.get("maneuver") or {}
                konum = manevra.get("location") or [0.0, 0.0]
                islenmis_adim = {
                    "ayak_indeksi": ayak_indeksi,
                    "talimat_metni": manevrayi_turkceye_cevir(ham_adim),
                    "yol_adi": str(ham_adim.get("name") or "").strip(),
                    "mesafe_m": round(float(ham_adim.get("distance") or 0.0), 1),
                    "sure_sn": round(float(ham_adim.get("duration") or 0.0), 1),
                    "manevra_tipi": str(manevra.get("type") or "continue"),
                    "manevra_yonu": str(manevra.get("modifier") or ""),
                    "konum_enlem": float(konum[1]) if len(konum) >= 2 else 0.0,
                    "konum_boylam": float(konum[0]) if len(konum) >= 2 else 0.0,
                }
                ayak_adimlari.append(islenmis_adim)
                tum_adimlar.append(islenmis_adim)

            ayaklar_cikti.append(
                {
                    "ayak_indeksi": ayak_indeksi,
                    "mesafe_m": round(float(ayak.get("distance") or 0.0), 1),
                    "sure_sn": round(float(ayak.get("duration") or 0.0), 1),
                    "adimlar": ayak_adimlari,
                }
            )

        return {
            "toplam_mesafe_m": round(float(ana_rota.get("distance") or 0.0), 1),
            "toplam_sure_sn": round(float(ana_rota.get("duration") or 0.0), 1),
            "cizgi_geojson": geometri,
            "ayaklar": ayaklar_cikti,
            "adimlar": tum_adimlar,
        }
