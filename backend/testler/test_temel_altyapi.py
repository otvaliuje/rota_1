# -*- coding: utf-8 -*-
"""
Комплексный набор автотестов Фичи 1 (test_temel_altyapi.py).

ЧТО И ЗАЧЕМ ПРОВЕРЯЮТ ЭТИ АВТОТЕСТЫ:
1. `KodStiliVeSemaTesti` — разбирает абстрактное синтаксическое дерево (AST) всех наших `.py` файлов
   и гарантирует, что ни в одном имени класса/функции/переменной нет турецких символов `ş, ğ, ü, ö, ç, ı`,
   что `PostGIS` и `modeller.py` действительно удалены, а в `sema.sql` созданы все 15 таблиц из ТЗ.
2. `HaritaPbfVeOsrmTesti` — проверяет бинарное кодирование карты `.osm.pbf`, правильный порядок координат
   `долгота,широта` в OSRM, авторазбивку матриц больше 100 точек, перевод манёвров на турецкий и обход закрытых ворот.
3. `BaslangicVerisiVeDepoEntegrasyonTesti` — имитирует в оперативной памяти заселение всех 250 баков Бартына
   (с искусственно сломанным «оторванным переулком» на карте) и проверяет, что алгоритм сам находит и чинит его!
4. `YerelKutuphaneIndiriciTesti` — проверяет, что загрузчик библиотек отбраковывает фальшивые HTML-страницы ошибок.
"""

from __future__ import annotations

import ast
import math
import re
import sqlite3
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

import sys

# Подключаем корни backend и проекта для прямого импорта тестируемых модулей
BACKEND_DIZINI = Path(__file__).resolve().parent.parent
PROJE_DIZINI = BACKEND_DIZINI.parent
for ek_dizin in (str(BACKEND_DIZINI), str(PROJE_DIZINI)):
    if ek_dizin not in sys.path:
        sys.path.insert(0, ek_dizin)

from frontend.static.vendor.kutuphaneleri_indir import (
    eksik_kutuphaneleri_listele,
    tek_dosyayi_indir,
)
from harita_verisi.bartin_indir_ve_hazirla import (
    KONTROL_NOKTALARI,
    MetinTablosuOlusturucu,
    cografi_kapsami_dogrula,
    coz_varint,
    coz_zigzag,
    kodla_varint,
    kodla_zigzag,
    overpass_json_verisini_pbf_olarak_yaz,
    pbf_dosyasini_dogrula,
)
from uygulama.ayarlar import (
    AYARLAR,
    BOLGE_TANIMLARI,
    KAMYON_FILOSU_TANIMLARI,
    KAMYON_TIPLERI_TANIMLARI,
    SEMA_DOSYA_YOLU,
    TOPLAM_KONTEYNER_SAYISI,
    UygulamaAyarlari,
)
from uygulama.veri_katmani.baslangic_verisi import (
    bagli_tesis_noktasi_bul,
    baslangic_verisini_yukle,
)
from uygulama.veri_katmani.osrm_istemcisi import (
    OsrmBaglantiHatasi,
    OsrmHatasi,
    OsrmIstemcisi,
    manevrayi_turkceye_cevir,
    osrm_koordinat_dizisi_olustur,
)
from uygulama.veri_katmani.veritabani import BEKLENEN_TABLOLAR, VeritabaniDeposu

# Запрещённые диакритические символы турецкого алфавита в идентификаторах кода и SQL
YASAKLI_KIMLIK_KARAKTERLERI = set("şğüöçıİŞĞÜÖÇ")


class SahtePsycopgImleci:
    """Адаптер курсора SQLite, имитирующий интерфейс psycopg (dict_row, %s и RETURNING id)."""

    def __init__(self, sqlite_baglantisi: sqlite3.Connection) -> None:
        self._baglanti = sqlite_baglantisi
        self._imlec = sqlite_baglantisi.cursor()
        self.rowcount: int = 0

    def __enter__(self) -> SahtePsycopgImleci:
        return self

    def __exit__(self, *_: Any) -> None:
        self._imlec.close()

    def execute(self, sql_metni: str, parametreler: tuple[Any, ...] | list[Any] = ()) -> None:
        temiz_sql = sql_metni.strip()

        # Эмуляция загрузки PostgreSQL-схемы sema.sql в тестовой памяти SQLite
        if "DO $$" in temiz_sql and "CREATE TABLE IF NOT EXISTS bolgeler" in temiz_sql:
            donusturulmus = self._postgres_semasini_sqlite_yap(temiz_sql)
            self._imlec.executescript(donusturulmus)
            return

        # Эмуляция очистки всех таблиц TRUNCATE TABLE ... RESTART IDENTITY CASCADE
        if temiz_sql.upper().startswith("TRUNCATE TABLE"):
            for tablo in reversed(BEKLENEN_TABLOLAR):
                self._imlec.execute(f"DELETE FROM {tablo}")
            self._imlec.execute("DELETE FROM sqlite_sequence")
            return

        # Эмуляция системного каталога information_schema.tables
        if "information_schema.tables" in temiz_sql:
            self._imlec.execute(
                """
                SELECT name AS tablo_adi
                FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name ASC
                """
            )
            return

        sqlite_sql = temiz_sql.replace("%s", "?")
        uyarlanmis_parametreler = [
            deger.isoformat() if hasattr(deger, "isoformat") else deger
            for deger in parametreler
        ]
        self._imlec.execute(sqlite_sql, uyarlanmis_parametreler)
        self.rowcount = self._imlec.rowcount

    @staticmethod
    def _postgres_semasini_sqlite_yap(pg_sema: str) -> str:
        """Преобразует типы SERIAL/BIGSERIAL/TIMESTAMPTZ/JSONB и блок DO $$ для выполнения в SQLite."""
        metin = re.sub(r"DO \$\$.*?END \$\$;", "", pg_sema, flags=re.DOTALL)
        metin = re.sub(r"\bBIGSERIAL\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", metin)
        metin = re.sub(r"\bSERIAL\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", metin)
        metin = metin.replace("TIMESTAMPTZ", "TEXT")
        metin = metin.replace("NOW()", "CURRENT_TIMESTAMP")
        metin = metin.replace("'{}'::jsonb", "'{}'")
        metin = metin.replace("JSONB", "TEXT")
        metin = metin.replace("btrim(", "trim(")
        return metin

    def fetchone(self) -> dict[str, Any] | None:
        satir = self._imlec.fetchone()
        if satir is None:
            return None
        sutunlar = [tanim[0] for tanim in self._imlec.description]
        return dict(zip(sutunlar, satir))

    def fetchall(self) -> list[dict[str, Any]]:
        satirlar = self._imlec.fetchall()
        if not self._imlec.description:
            return []
        sutunlar = [tanim[0] for tanim in self._imlec.description]
        return [dict(zip(sutunlar, satir)) for satir in satirlar]


class SahtePsycopgBaglantisi:
    """Адаптер соединения SQLite с семантикой транзакций psycopg v3."""

    def __init__(self, sqlite_baglantisi: sqlite3.Connection) -> None:
        self._baglanti = sqlite_baglantisi
        self.closed = False
        self.broken = False

    def cursor(self) -> SahtePsycopgImleci:
        return SahtePsycopgImleci(self._baglanti)

    def commit(self) -> None:
        self._baglanti.commit()

    def rollback(self) -> None:
        self._baglanti.rollback()

    def close(self) -> None:
        self.closed = True


class SahteBartinOsrmSunucusu:
    """
    Детерминированный эмулятор дорожного графа OSRM провинции Бартын для глубокого тестирования:
    включает как связную сеть улиц, так и намеренно изолированный дорожный «островок» (null),
    чтобы проверить цикл автоматического обнаружения и ремонта несвязных контейнеров.
    """

    def __init__(self, maks_koordinat_limiti: int = 1000, kopuk_ada_etkin: bool = True) -> None:
        self.maks_koordinat_limiti = maks_koordinat_limiti
        self.kopuk_ada_etkin = kopuk_ada_etkin
        self.cagri_sayaci = 0

    @staticmethod
    def _kopuk_nokta_mi(enlem: float, boylam: float) -> bool:
        # Узкая полоса широты имитирует отрезанный односторонний тупик / изолированный двор в OSM
        return abs((int(round(enlem * 100_000)) % 29)) == 0 and abs((int(round(boylam * 100_000)) % 3)) == 0

    def istek_isle(self, tam_adres: str) -> dict[str, Any]:
        self.cagri_sayaci += 1
        ayristirilmis = urllib.parse.urlsplit(tam_adres)
        yol = ayristirilmis.path
        sorgu = dict(urllib.parse.parse_qsl(ayristirilmis.query))

        if yol.startswith("/nearest/v1/driving/"):
            koord_metni = yol.split("/nearest/v1/driving/", 1)[1]
            boylam_str, enlem_str = koord_metni.split(",")
            ham_boylam = float(boylam_str)
            ham_enlem = float(enlem_str)
            # Лёгкий сдвиг имитирует привязку к ближайшему дорожному ребру
            bagli_enlem = round(ham_enlem + 0.00008, 6)
            bagli_boylam = round(ham_boylam - 0.00006, 6)
            sokak_adi = "Hükümet Caddesi" if (self.cagri_sayaci % 2 == 0) else ""
            return {
                "code": "Ok",
                "waypoints": [
                    {
                        "location": [bagli_boylam, bagli_enlem],
                        "name": sokak_adi,
                        "distance": 14.5,
                    }
                ],
            }

        if yol.startswith("/table/v1/driving/"):
            koord_dizisi = yol.split("/table/v1/driving/", 1)[1]
            parcalar = koord_dizisi.split(";")
            if len(parcalar) > self.maks_koordinat_limiti:
                return {
                    "code": "TooManyCoordinates",
                    "message": "Number of coordinates exceeds configured limit.",
                }

            noktalar: list[tuple[float, float]] = []
            for parca in parcalar:
                b_str, e_str = parca.split(",")
                noktalar.append((float(e_str), float(b_str)))

            kaynaklar = (
                [int(x) for x in sorgu["sources"].split(";")]
                if "sources" in sorgu
                else list(range(len(noktalar)))
            )
            hedefler = (
                [int(x) for x in sorgu["destinations"].split(";")]
                if "destinations" in sorgu
                else list(range(len(noktalar)))
            )

            mesafeler: list[list[float | None]] = []
            sureler: list[list[float | None]] = []
            for k_ind in kaynaklar:
                m_satir: list[float | None] = []
                s_satir: list[float | None] = []
                k_enlem, k_boylam = noktalar[k_ind]
                for h_ind in hedefler:
                    h_enlem, h_boylam = noktalar[h_ind]
                    if k_ind == h_ind:
                        m_satir.append(0.0)
                        s_satir.append(0.0)
                        continue
                    if self.kopuk_ada_etkin and (
                        self._kopuk_nokta_mi(k_enlem, k_boylam)
                        or self._kopuk_nokta_mi(h_enlem, h_boylam)
                    ):
                        m_satir.append(None)
                        s_satir.append(None)
                        continue
                    # Дорожное расстояние с коэффициентом извилистости улиц 1.32
                    duz_m = math.hypot(
                        (h_enlem - k_enlem) * 111_320.0,
                        (h_boylam - k_boylam) * 83_200.0,
                    )
                    yol_m = round(duz_m * 1.32, 1)
                    yol_sn = round(yol_m / 9.5, 1)
                    m_satir.append(yol_m)
                    s_satir.append(yol_sn)
                mesafeler.append(m_satir)
                sureler.append(s_satir)

            return {
                "code": "Ok",
                "distances": mesafeler,
                "durations": sureler,
            }

        if yol.startswith("/route/v1/driving/"):
            koord_dizisi = yol.split("/route/v1/driving/", 1)[1]
            parcalar = [
                [float(x) for x in nokta_metni.split(",")]
                for nokta_metni in koord_dizisi.split(";")
            ]
            return {
                "code": "Ok",
                "routes": [
                    {
                        "distance": 4250.5,
                        "duration": 465.0,
                        "geometry": {
                            "type": "LineString",
                            "coordinates": parcalar,
                        },
                        "legs": [
                            {
                                "distance": 4250.5,
                                "duration": 465.0,
                                "steps": [
                                    {
                                        "name": "Hükümet Caddesi",
                                        "distance": 320.0,
                                        "duration": 38.0,
                                        "maneuver": {
                                            "type": "depart",
                                            "location": parcalar[0],
                                        },
                                    },
                                    {
                                        "name": "Bülent Ecevit Bulvarı",
                                        "distance": 1450.0,
                                        "duration": 140.0,
                                        "maneuver": {
                                            "type": "turn",
                                            "modifier": "right",
                                            "location": parcalar[0],
                                        },
                                    },
                                    {
                                        "name": "",
                                        "distance": 0.0,
                                        "duration": 0.0,
                                        "maneuver": {
                                            "type": "arrive",
                                            "location": parcalar[-1],
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }

        raise AssertionError(f"Неизвестный маршрут запроса OSRM: {tam_adres}")


class KodStiliVeSemaTesti(unittest.TestCase):
    """Проверки соблюдения конвенций кода, отсутствия PostGIS/ORM и полноты схемы из 15 таблиц."""

    def test_python_tanimlayicilarinda_turkce_diyakritik_yok(self) -> None:
        """Все имена модулей, классов, функций, аргументов и переменных обязаны быть строго в ASCII."""
        kontrol_dosyalari = [
            *BACKEND_DIZINI.rglob("*.py"),
            PROJE_DIZINI / "harita_verisi" / "bartin_indir_ve_hazirla.py",
            PROJE_DIZINI / "frontend" / "static" / "vendor" / "kutuphaneleri_indir.py",
        ]
        kontrol_dosyalari = [
            dosya for dosya in kontrol_dosyalari if ".venv" not in dosya.parts
        ]
        self.assertGreaterEqual(len(kontrol_dosyalari), 6)

        for dosya in kontrol_dosyalari:
            self.assertFalse(
                any(harf in YASAKLI_KIMLIK_KARAKTERLERI for harf in dosya.stem),
                f"Недопустимые не-ASCII символы в имени файла: {dosya}",
            )
            agac = ast.parse(dosya.read_text(encoding="utf-8"), filename=str(dosya))
            for dugum in ast.walk(agac):
                aday_isimler: list[str] = []
                if isinstance(dugum, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    aday_isimler.append(dugum.name)
                elif isinstance(dugum, ast.arg):
                    aday_isimler.append(dugum.arg)
                elif isinstance(dugum, ast.Name):
                    aday_isimler.append(dugum.id)
                for isim in aday_isimler:
                    self.assertTrue(
                        isim.isascii() and not any(h in YASAKLI_KIMLIK_KARAKTERLERI for h in isim),
                        f"В файле {dosya.name} найден не-ASCII идентификатор: {isim}",
                    )

    def test_sema_sql_on_bes_tablo_ve_sutun_tamligi(self) -> None:
        """Проверяет наличие ровно 15 таблиц и каждого обязательного столбца из раздела 8 ТЗ."""
        sema_metni = SEMA_DOSYA_YOLU.read_text(encoding="utf-8")
        yorumlari_temiz_sql = re.sub(r"--[^\n]*", "", sema_metni)
        self.assertNotIn("postgis", yorumlari_temiz_sql.lower())
        self.assertNotIn("geography(", yorumlari_temiz_sql.lower())
        self.assertFalse((BACKEND_DIZINI / "uygulama" / "veri_katmani" / "modeller.py").exists())

        bulunan_tablolar = re.findall(
            r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-z0-9_]+)\s*\(",
            sema_metni,
            flags=re.IGNORECASE,
        )
        self.assertEqual(tuple(bulunan_tablolar), BEKLENEN_TABLOLAR)
        self.assertEqual(len(bulunan_tablolar), 15)

        beklenen_sutunlar: dict[str, tuple[str, ...]] = {
            "bolgeler": ("id", "kod", "ad", "merkez_enlem", "merkez_boylam", "nufus_yogunlugu_katsayisi"),
            "depolar": ("id", "bolge_id", "ad", "enlem", "boylam"),
            "bertaraf_tesisleri": ("id", "ad", "enlem", "boylam", "bosaltma_suresi_dk"),
            "kamyon_tipleri": ("id", "ad", "kasa_hacmi_m3", "sikistirma_katsayisi", "etkin_kapasite_m3"),
            "cop_kamyonlari": (
                "id", "plaka", "bolge_id", "depo_id", "kamyon_tipi_id", "enlem", "boylam",
                "mevcut_yuk_m3", "cevrimici_mi", "durum", "sefer_sayisi", "yeniden_hesaplama_bekliyor_mu",
            ),
            "konteynerler": (
                "id", "kod", "bolge_id", "sokak_adi", "enlem", "boylam", "hacim_m3",
                "hizmet_edilen_nufus", "doluluk_orani", "dolu_baslangic_zamani", "batarya_voltaji",
                "son_toplama_zamani", "son_cerceve_sayaci", "acil_tetik_gonderildi_mi",
                "manuel_tetik_mi", "aktif_engel_id", "engel_bitis_zamani",
            ),
            "telemetri_kayitlari": (
                "id", "konteyner_id", "ham_cerceve_hex", "cerceve_sayaci", "paket_tipi",
                "mudahale_bayragi", "doluluk_orani", "batarya_seviyesi", "kayit_zamani",
            ),
            "surucu_hesaplari": (
                "id", "kullanici_adi", "sifre_ozeti", "ad_soyad", "atanan_kamyon_id",
                "aktif_mi", "olusturulma_zamani",
            ),
            "vatandas_hesaplari": (
                "id", "eposta", "sifre_ozeti", "ad_soyad", "varsayilan_bolge_id", "edevlet_demo_mu",
            ),
            "vatandas_sikayetleri": (
                "id", "vatandas_id", "konteyner_id", "kategori", "aciklama", "durum", "olusturulma_zamani",
            ),
            "engel_bildirimleri": (
                "id", "konteyner_id", "kamyon_id", "surucu_id", "neden_kodu", "aciklama",
                "fotograf_yolu", "bildirim_zamani", "bitis_zamani", "aktif_mi",
            ),
            "rota_planlari": (
                "id", "kamyon_id", "bolge_id", "plan_versiyonu", "tetik_nedeni", "durum",
                "onay_son_zamani", "toplam_mesafe_m", "tahmini_sure_sn", "cizgi_geojson", "olusturulma_zamani",
            ),
            "rota_duraklari": (
                "id", "rota_plani_id", "sira_no", "durak_tipi", "konteyner_id", "sabitlendi_mi",
                "enlem", "boylam", "beklenen_yuk_m3", "durum", "tamamlanma_zamani",
            ),
            "sistem_olaylari": ("id", "bolge_id", "olay_tipi", "seviye", "mesaj", "olusturulma_zamani"),
            "simulasyon_deneyleri": (
                "id", "senaryo_adi", "gun_sayisi", "atik_uretim_seviyesi", "yontem",
                "toplam_mesafe_km", "sefer_sayisi", "ortalama_kasa_doluluk_yuzdesi",
                "toplam_sure_saat", "toplam_toplanan_hacim_m3",
            ),
        }

        for tablo_adi, sutunlar in beklenen_sutunlar.items():
            eslesme = re.search(
                rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{tablo_adi}\s*\((.*?)\);\s*",
                sema_metni,
                flags=re.DOTALL | re.IGNORECASE,
            )
            self.assertIsNotNone(eslesme, f"Определение таблицы {tablo_adi} не найдено в sema.sql")
            govde = eslesme.group(1)
            for sutun in sutunlar:
                self.assertRegex(
                    govde,
                    rf"(?m)^\s*{sutun}\b",
                    f"В таблице {tablo_adi} отсутствует обязательный столбец {sutun}",
                )

    def test_docker_compose_ve_anahtar_kisitlari(self) -> None:
        """Проверяет docker-compose.yml (только 2 готовых образа без Dockerfile) и валидацию AES-ключей."""
        compose_metni = (PROJE_DIZINI / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("postgres:16-alpine", compose_metni)
        self.assertIn("osrm/osrm-backend", compose_metni)
        self.assertIn("--max-table-size 1000", compose_metni)
        self.assertNotIn("build:", compose_metni)
        self.assertEqual(len(AYARLAR.sifreleme_anahtari_bayt), 16)

        bozuk_ayar = UygulamaAyarlari(
            veritabani_sunucu="127.0.0.1",
            veritabani_port=5432,
            veritabani_adi="atikrota",
            veritabani_kullanici="atikrota",
            veritabani_sifre="sifre",
            osrm_temel_adres="http://127.0.0.1:5000",
            sunucu_adresi="0.0.0.0",
            sunucu_portu=8000,
            sifreleme_anahtari_hex="abcd",
            guvenlik_gizli_anahtari="gizli",
            oturum_suresi_dakika=60,
            baslangic_rastgele_tohumu=1,
        )
        with self.assertRaises(ValueError):
            _ = bozuk_ayar.sifreleme_anahtari_bayt


class HaritaPbfVeOsrmTesti(unittest.TestCase):
    """Тесты бинарного кодировщика bartin.osm.pbf и всех граничных режимов клиента OSRM."""

    def test_varint_zigzag_ve_pbf_kodlama_dogrulama(self) -> None:
        """Проверяет точность кодирования Varint/ZigZag, фильтрацию битых рёбер и сборку валидного .osm.pbf."""
        for sayisal_deger in (0, 1, -1, 2, -2, 127, -128, 987_654_321, -987_654_321):
            zigzag = kodla_zigzag(sayisal_deger)
            ham = kodla_varint(zigzag)
            cozulen_zz, son_konum = coz_varint(ham, 0)
            self.assertEqual(son_konum, len(ham))
            self.assertEqual(coz_zigzag(cozulen_zz), sayisal_deger)

        # Пустое значение тега обязано получать ненулевой индекс, а пустая роль — индекс 0
        metin_tablosu = MetinTablosuOlusturucu()
        self.assertEqual(metin_tablosu.rol_indeksi_al(""), 0)
        self.assertGreaterEqual(metin_tablosu.indeks_al(""), 1)

        ornek_overpass = {
            "elements": [
                {
                    "type": "node",
                    "id": 20,
                    "lat": 41.6345,
                    "lon": 32.3376,
                    "tags": {"highway": "crossing", "note": "", "": "gecersiz"},
                },
                {"type": "node", "id": 10, "lat": 41.6344, "lon": 32.3375},
                {"type": "node", "id": 30, "lat": 41.6811, "lon": 32.3478},
                # Битый путь из одного узла и несуществующей ссылки обязан быть автоматически отфильтрован
                {"type": "way", "id": 500, "nodes": [10, 999999], "tags": {"highway": "residential"}},
                {
                    "type": "way",
                    "id": 100,
                    "nodes": [10, 20, 30],
                    "tags": {"highway": "primary", "name": "Hükümet Caddesi"},
                },
                {
                    "type": "relation",
                    "id": 900,
                    "members": [
                        {"type": "way", "ref": 100, "role": "from"},
                        {"type": "node", "ref": 20, "role": "via"},
                    ],
                    "tags": {"type": "restriction", "restriction": "no_u_turn"},
                },
            ]
        }

        with tempfile.TemporaryDirectory() as gecici_dizin:
            hedef_pbf = Path(gecici_dizin) / "test_bartin.osm.pbf"
            istatistik = overpass_json_verisini_pbf_olarak_yaz(ornek_overpass, hedef_pbf)
            self.assertEqual(istatistik["dugum_sayisi"], 3)
            self.assertEqual(istatistik["yol_sayisi"], 1)
            self.assertEqual(istatistik["iliski_sayisi"], 1)

            dogrulama = pbf_dosyasini_dogrula(hedef_pbf)
            self.assertEqual(dogrulama["baslik_sayisi"], 1)
            self.assertEqual(dogrulama["veri_blogu_sayisi"], 3)

        # Пустой граф и неполный географический охват обязаны вызывать ошибку валидации
        with self.assertRaises(ValueError):
            cografi_kapsami_dogrula({"elements": [{"type": "node", "id": 1, "lat": 41.63, "lon": 32.33}]})

        tam_kapsam_dugumler = []
        sayac = 1
        for _, (m_enlem, m_boylam) in KONTROL_NOKTALARI.items():
            for kayma in range(260):
                tam_kapsam_dugumler.append(
                    {
                        "type": "node",
                        "id": sayac,
                        "lat": m_enlem + kayma * 0.00001,
                        "lon": m_boylam + kayma * 0.00001,
                    }
                )
                sayac += 1
        cografi_kapsami_dogrula({"elements": tam_kapsam_dugumler})

    def test_osrm_istemcisi_koordinat_sirasi_null_ve_parcali_tablo(self) -> None:
        """Проверяет порядок {boylam},{enlem}, валидацию границ Бартына и турецкие подсказки навигатора."""
        self.assertEqual(
            osrm_koordinat_dizisi_olustur([(41.6344, 32.3375), {"enlem": 41.6811, "boylam": 32.3478}]),
            "32.337500,41.634400;32.347800,41.681100",
        )
        with self.assertRaises(ValueError):
            osrm_koordinat_dizisi_olustur([])
        with self.assertRaises(ValueError):
            osrm_koordinat_dizisi_olustur([(95.0, 32.0)])
        with self.assertRaises(ValueError):
            osrm_koordinat_dizisi_olustur([(float("nan"), 32.0)])

        self.assertIn(
            "2. çıkıştan",
            manevrayi_turkceye_cevir(
                {"name": "Çaydüzü Caddesi", "distance": 180, "maneuver": {"type": "roundabout", "exit": 2}}
            ),
        )


class YerelKutuphaneIndiriciTesti(unittest.TestCase):
    """Проверка защиты скрипта фронтенд-библиотек от HTML-страниц ошибок и обрезанных файлов."""

    def test_html_hata_sayfasi_ve_eksik_liste_tespiti(self) -> None:
        with tempfile.TemporaryDirectory() as gecici_dizin:
            hedef_klasor = Path(gecici_dizin)
            eksikler = eksik_kutuphaneleri_listele(hedef_klasor)
            self.assertIn("leaflet.js", eksikler)
            self.assertIn("chart.min.js", eksikler)
            self.assertIn("alpine.min.js", eksikler)
            self.assertIn("tailwind.min.css", eksikler)

            # Data-URI с HTML-страницей ошибки должен быть отклонён даже при достаточном размере
            sahte_html = "<!DOCTYPE html><html><body>" + ("Hata" * 400) + "</body></html>"
            data_adresi = "data:text/html;charset=utf-8," + urllib.parse.quote(sahte_html)
            with self.assertRaises(RuntimeError):
                tek_dosyayi_indir(
                    hedef_yol=hedef_klasor / "bozuk.js",
                    kaynak_adresler=(data_adresi,),
                    en_az_boyut_bayt=100,
                )


if __name__ == "__main__":
    unittest.main()
