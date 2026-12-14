# -*- coding: utf-8 -*-
"""
Модуль прямого доступа к базе данных PostgreSQL 16 (veritabani.py).

РОЛЬ ФАЙЛА В АРХИТЕКТУРЕ (СЛОЙ 3 — veri_katmani):
Мы сознательно отказались от тяжёлого ORM SQLAlchemy (modeller.py) в пользу чистого SQL:
1. Таблицы создаются наглядным файлом `sema.sql`.
2. Все запросы выполняются напрямую через драйвер `psycopg` с параметрами `%s` (защита от SQL-инъекций).
3. Благодаря фабрике `dict_row` любая строка из PostgreSQL сразу приходит в виде обычного словаря Python
   (например: `{"id": 1, "kod": "MRK-001", "doluluk_orani": 82.4}`), который можно без лишней конвертации
   отправлять в JSON и по WebSocket на фронтенд и планшет водителя.

ЗАЧЕМ ЗДЕСЬ НУЖЕН ПУЛ СОЕДИНЕНИЙ (LifoQueue):
Открытие нового TCP-соединения с PostgreSQL с нуля занимает ~10–30 мс. Когда в симуляции каждую секунду
идут запросы телеметрии и клики диспетчера, открывать и закрывать базу каждый раз неэффективно.
Поэтому класс `VeritabaniDeposu` не закрывает здоровые соединения, а складывает их в потокобезопасную
очередь (`LifoQueue`) и мгновенно переиспользует для следующего запроса.
"""

from __future__ import annotations

import queue
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

import psycopg
from psycopg.rows import dict_row
#{'id': 1, 'bolge': 'Merkez', 'doluluk': 85}
#(1, 'Merkez', 85)
from psycopg.types.json import Jsonb
#psycopg видит обёртку Jsonb, сам превращает словарь в JSON-строку 
#{"container_id": 42, "fill_level": 87} и кодирует в байты, т.к. дикт(словарь)
#нуждается в том чтобы сказалаи как его упаковать перед отправкой

from uygulama.ayarlar import AYARLAR, SEMA_DOSYA_YOLU


class VeritabaniHatasi(RuntimeError): #наследование класса меритабаны от рантайм 
    """Специальное исключение для любых ошибок связи или запросов к PostgreSQL 16."""


# Строгий белый список всех 15 таблиц нашего проекта (в порядке от справочников к зависимым таблицам).
# Используется для проверки целостности схемы, подсчёта записей и полной очистки стенда (TRUNCATE).
BEKLENEN_TABLOLAR: tuple[str, ...] = (
    "bolgeler",
    "depolar",
    "bertaraf_tesisleri",
    "kamyon_tipleri",
    "cop_kamyonlari",
    "konteynerler",
    "telemetri_kayitlari",
    "surucu_hesaplari",
    "vatandas_hesaplari",
    "vatandas_sikayetleri",
    "engel_bildirimleri",
    "rota_planlari",
    "rota_duraklari",
    "sistem_olaylari",
    "simulasyon_deneyleri",
)


def jsonb_degere_sar(veri: Any) -> Any:
    """
    Упаковывает словарь или список Python (например, линию маршрута GeoJSON от OSRM)
    для сохранения в столбец типа JSONB в PostgreSQL.
    """
    return Jsonb(veri)
#сет и время если будут вери, то не упакуется

#конекшион пул
class VeritabaniDeposu:
    """
    Потокобезопасный менеджер подключений и SQL-запросов к базе данных PostgreSQL 16.
    Все слои выше (servis_katmani) общаются с базой данных исключительно через методы этого класса.
    """

    def __init__(
        self,
        baglanti_dizisi: str | None = None,
        #хост, порт, имя пользователя, пароль, ит.п.
        maks_havuz_boyutu: int = 8,
    ) -> None:
        # Строка подключения вида "host=127.0.0.1 port=5432 dbname=atikrota ..."
        self.baglanti_dizisi: str = baglanti_dizisi or AYARLAR.veritabani_baglanti_dizisi
        self.maks_havuz_boyutu: int = maks_havuz_boyutu
        # Стек свободных открытых подключений к БД (LIFO — берём самое свежее «тёплое» соединение)
        self._bosta_kuyrugu: queue.LifoQueue[Any] = queue.LifoQueue(maxsize=maks_havuz_boyutu)   
        self._kilit = threading.Lock()
#конструктор класса
    def _yeni_baglanti_ac(self) -> Any:
        """
        Физически открывает новое подключение к PostgreSQL.
        - `row_factory=dict_row` заставляет курсор возвращать словари `{"kod": ...}` вместо безликих кортежей `(1, ...)`.
        - `autocommit=False` включает режим транзакций: изменения применяются только после явного `commit()`.
        """
        try:
            return psycopg.connect(
                self.baglanti_dizisi,
                row_factory=dict_row,
                #селект когда дел буишь обозначаешь в каком формате запрос делать бушь
                autocommit=False,
                #conn.commit() эту строку в коде ждать будет, и изменения не увидят другие подключения сразу же
            )
        except Exception as hata: #словили ошибку и сохр как хата чтоб текст видеть
            raise VeritabaniHatasi(f"Не удалось подключиться к PostgreSQL 16: {hata}") from hata

    @staticmethod
    def _baglanti_saglikli_mi(baglanti: Any) -> bool:
        """Проверяет, не оборвалось ли соединение (например, если контейнер БД перезапускали)."""
        kapali = bool(getattr(baglanti, "closed", False))
        bozuk = bool(getattr(baglanti, "broken", False))
        #baglanti.closed=... или фолс если не найдено
        return (not kapali) and (not bozuk)

    @contextmanager
    def baglanti_al(self) -> Iterator[Any]:
        """
        Главный контекстный менеджер транзакции (`with VERITABANI.baglanti_al() as baglanti:`).

        КАК РАБОТАЕТ ЛОГИКА БЕЗОПАСНОСТИ ТРАНЗАКЦИЙ:
        1. Пытается достать уже открытое живое соединение из очереди `_bosta_kuyrugu`.
           Если очередь пуста — открывает новое через `_yeni_baglanti_ac()`.
        2. Отдаёт соединение вызывающему коду (`yield baglanti`).
        3. Если внутри блока `with` не произошло ошибок — делает `baglanti.commit()` (сохраняет данные на диск).
        4. Если произошла любая ошибка — делает `baglanti.rollback()` (отменяет незавершённые изменения,
           чтобы в базе не остались полузаписанные маршруты!).
        5. В блоке `finally` возвращает здоровое соединение обратно в пул для следующего запроса.
        """
        baglanti = None
        while True:
            try:
                #берет верхний элемент стека
                aday = self._bosta_kuyrugu.get_nowait()
            except queue.Empty:
                break
            if self._baglanti_saglikli_mi(aday):
                baglanti = aday
                break
            # Если соединение из очереди оказалось протухшим — закрываем его и ищем следующее
            try:
                aday.close()
            except Exception:
                pass

        if baglanti is None:
            baglanti = self._yeni_baglanti_ac()

        geri_alma_basarili = True
        try:
            yield baglanti
            baglanti.commit()
        except Exception:
            if self._baglanti_saglikli_mi(baglanti):
                try:
                    baglanti.rollback()
                except Exception:
                    geri_alma_basarili = False
            raise
        finally:
            if geri_alma_basarili and self._baglanti_saglikli_mi(baglanti):
                try:
                    self._bosta_kuyrugu.put_nowait(baglanti)
                except queue.Full:
                    baglanti.close()
            else:
                try:
                    baglanti.close()
                except Exception:
                    pass

    def havuzu_kapat(self) -> None:
        """Вызывается при выключении FastAPI: аккуратно закрывает все соединения из пула."""
        with self._kilit:
            while True:
                try:
                    baglanti = self._bosta_kuyrugu.get_nowait()
                except queue.Empty:
                    break
                try:
                    baglanti.close()
                except Exception:
                    pass

    def veritabani_hazir_mi(self) -> bool:
        """Отправляет простейший запрос `SELECT 1`, чтобы понять, запущен ли контейнер PostgreSQL."""
        try:
            satir = self.tek_satir_sorgula("SELECT 1 AS hazir")
            return bool(satir and satir.get("hazir") == 1)
        except Exception:
            return False

    # =====================================================================================
    # ТРИ БАЗОВЫХ ПРИМИТИВА ДЛЯ ВЫПОЛНЕНИЯ ЛЮБЫХ ПАРАМЕТРИЗОВАННЫХ SQL-ЗАПРОСОВ
    # Значения всегда передаются отдельно через кортеж `parametreler` (плейсхолдер `%s`),
    # поэтому драйвер psycopg сам экранирует любые кавычки и спецсимволы (защита от SQL Injection).
    # =====================================================================================

    def tek_satir_sorgula(
        self,
        sql_metni: str,
        parametreler: Sequence[Any] | None = None,
    ) -> dict[str, Any] | None:
        """Выполняет SELECT (или INSERT ... RETURNING) и возвращает одну строку-словарь либо None."""
        with self.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                imlec.execute(sql_metni, parametreler or ())
                satir = imlec.fetchone()
                return dict(satir) if satir is not None else None

    def coklu_satir_sorgula(
        self,
        sql_metni: str,
        parametreler: Sequence[Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Выполняет SELECT и возвращает список словарей (например, все 250 контейнеров)."""
        with self.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                imlec.execute(sql_metni, parametreler or ())
                satirlar = imlec.fetchall()
                return [dict(satir) for satir in satirlar]

    def komut_calistir(
        self,
        sql_metni: str,
        parametreler: Sequence[Any] | None = None,
    ) -> int:
        """Выполняет команду изменения данных (INSERT / UPDATE / DELETE) и возвращает число изменённых строк."""
        with self.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                imlec.execute(sql_metni, parametreler or ())
                return int(imlec.rowcount or 0)

    # =====================================================================================
    # СЛУЖЕБНЫЕ И ДОМЕННЫЕ МЕТОДЫ ВЫБОРКИ ДАННЫХ ПРОЕКТА
    # =====================================================================================

    def tablo_listesini_getir(self) -> list[str]:
        """Спрашивает у системного каталога PostgreSQL список всех созданных таблиц в схеме public."""
        satirlar = self.coklu_satir_sorgula(
            """
            SELECT table_name AS tablo_adi
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name ASC
            """
        )
        return [str(satir["tablo_adi"]) for satir in satirlar]

    def tablo_sayilarini_getir(self) -> dict[str, int]:
        """Считает `COUNT(*)` по всем 15 таблицам проекта для диагностического отчёта `/api/saglik`."""
        sayilar: dict[str, int] = {}
        with self.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                for tablo_adi in BEKLENEN_TABLOLAR:
                    # Безопасно, так как tablo_adi берётся строго из нашей константы BEKLENEN_TABLOLAR, а не от пользователя
                    imlec.execute(f"SELECT COUNT(*) AS adet FROM {tablo_adi}")
                    satir = imlec.fetchone()
                    sayilar[tablo_adi] = int(satir["adet"]) if satir else 0
        return sayilar

    def tum_verileri_temizle(self) -> None:
        """
        Полностью очищает все 15 таблиц и сбрасывает автоинкрементные счётчики ID обратно к 1 (`RESTART IDENTITY`).
        Вызывается только при принудительном сбросе симуляции (`--sifirla` или кнопка «Simülasyonu Sıfırla»).
        """
        tablo_dizisi = ", ".join(BEKLENEN_TABLOLAR)
        with self.baglanti_al() as baglanti:
            with baglanti.cursor() as imlec:
                imlec.execute(f"TRUNCATE TABLE {tablo_dizisi} RESTART IDENTITY CASCADE")

    def bolgeleri_listele(self) -> list[dict[str, Any]]:
        """Возвращает 3 операционных района провинции Бартын (MERKEZ, INKUMU, ULUS)."""
        return self.coklu_satir_sorgula(
            """
            SELECT id, kod, ad, merkez_enlem, merkez_boylam, nufus_yogunlugu_katsayisi
            FROM bolgeler
            ORDER BY id ASC
            """
        )

    def bolge_getir_kod_ile(self, bolge_kodu: str) -> dict[str, Any] | None:
        """Находит район по его строковому коду (например, 'MERKEZ')."""
        return self.tek_satir_sorgula(
            """
            SELECT id, kod, ad, merkez_enlem, merkez_boylam, nufus_yogunlugu_katsayisi
            FROM bolgeler
            WHERE kod = %s
            """,
            (bolge_kodu.strip().upper(),),
        )

    def depolari_listele(self, bolge_id: int | None = None) -> list[dict[str, Any]]:
        """Возвращает районные базы стоянки мусоровозов (все 3 или только базу конкретного района)."""
        if bolge_id is not None:
            return self.coklu_satir_sorgula(
                """
                SELECT d.id, d.bolge_id, b.kod AS bolge_kodu, d.ad, d.enlem, d.boylam
                FROM depolar d
                JOIN bolgeler b ON b.id = d.bolge_id
                WHERE d.bolge_id = %s
                ORDER BY d.id ASC
                """,
                (bolge_id,),
            )
        return self.coklu_satir_sorgula(
            """
            SELECT d.id, d.bolge_id, b.kod AS bolge_kodu, d.ad, d.enlem, d.boylam
            FROM depolar d
            JOIN bolgeler b ON b.id = d.bolge_id
            ORDER BY d.id ASC
            """
        )

    def bertaraf_tesisi_getir(self) -> dict[str, Any] | None:
        """Возвращает координаты и время разгрузки (15 мин) единого полигона ТБО в Kaman Köyü."""
        return self.tek_satir_sorgula(
            """
            SELECT id, ad, enlem, boylam, bosaltma_suresi_dk
            FROM bertaraf_tesisleri
            ORDER BY id ASC
            LIMIT 1
            """
        )

    def kamyon_tiplerini_listele(self) -> list[dict[str, Any]]:
        """Возвращает справочник 3 типов мусоровозов (13 м³, 14 м³, 15 м³ и их эффективную вместимость с прессом)."""
        return self.coklu_satir_sorgula(
            """
            SELECT id, ad, kasa_hacmi_m3, sikistirma_katsayisi, etkin_kapasite_m3
            FROM kamyon_tipleri
            ORDER BY kasa_hacmi_m3 ASC
            """
        )

    def kamyonlari_listele(self, bolge_id: int | None = None) -> list[dict[str, Any]]:
        """
        Возвращает полный список мусоровозов, сразу склеивая через SQL JOIN информацию о районе,
        приписанном депо и паспортной вместимости кузова (чтобы оптимизатор PyVRP получал всё за 1 запрос).
        """
        temel_sorgu = """
            SELECT
                k.id,
                k.plaka,
                k.bolge_id,
                b.kod AS bolge_kodu,
                b.ad AS bolge_adi,
                k.depo_id,
                d.ad AS depo_adi,
                k.kamyon_tipi_id,
                kt.ad AS tip_adi,
                kt.kasa_hacmi_m3,
                kt.sikistirma_katsayisi,
                kt.etkin_kapasite_m3,
                k.enlem,
                k.boylam,
                k.mevcut_yuk_m3,
                k.cevrimici_mi,
                k.durum,
                k.sefer_sayisi,
                k.yeniden_hesaplama_bekliyor_mu
            FROM cop_kamyonlari k
            JOIN bolgeler b ON b.id = k.bolge_id
            JOIN depolar d ON d.id = k.depo_id
            JOIN kamyon_tipleri kt ON kt.id = k.kamyon_tipi_id
        """
        if bolge_id is not None:
            return self.coklu_satir_sorgula(
                temel_sorgu + " WHERE k.bolge_id = %s ORDER BY k.id ASC",
                (bolge_id,),
            )
        return self.coklu_satir_sorgula(temel_sorgu + " ORDER BY k.id ASC")

    def konteynerleri_listele(self, bolge_id: int | None = None) -> list[dict[str, Any]]:
        """Возвращает все 250 контейнеров (или контейнеры одного выбранного района для расчёта PyVRP)."""
        temel_sorgu = """
            SELECT
                k.id,
                k.kod,
                k.bolge_id,
                b.kod AS bolge_kodu,
                k.sokak_adi,
                k.enlem,
                k.boylam,
                k.hacim_m3,
                k.hizmet_edilen_nufus,
                k.doluluk_orani,
                k.dolu_baslangic_zamani,
                k.batarya_voltaji,
                k.son_toplama_zamani,
                k.son_cerceve_sayaci,
                k.acil_tetik_gonderildi_mi,
                k.manuel_tetik_mi,
                k.aktif_engel_id,
                k.engel_bitis_zamani
            FROM konteynerler k
            JOIN bolgeler b ON b.id = k.bolge_id
        """
        if bolge_id is not None:
            return self.coklu_satir_sorgula(
                temel_sorgu + " WHERE k.bolge_id = %s ORDER BY k.id ASC",
                (bolge_id,),
            )
        return self.coklu_satir_sorgula(temel_sorgu + " ORDER BY k.id ASC")

    def konteyner_getir(self, konteyner_id: int) -> dict[str, Any] | None:
        """Возвращает карточку одного конкретного контейнера по его числовому ID."""
        return self.tek_satir_sorgula(
            """
            SELECT
                k.id,
                k.kod,
                k.bolge_id,
                b.kod AS bolge_kodu,
                k.sokak_adi,
                k.enlem,
                k.boylam,
                k.hacim_m3,
                k.hizmet_edilen_nufus,
                k.doluluk_orani,
                k.dolu_baslangic_zamani,
                k.batarya_voltaji,
                k.son_toplama_zamani,
                k.son_cerceve_sayaci,
                k.acil_tetik_gonderildi_mi,
                k.manuel_tetik_mi,
                k.aktif_engel_id,
                k.engel_bitis_zamani
            FROM konteynerler k
            JOIN bolgeler b ON b.id = k.bolge_id
            WHERE k.id = %s
            """,
            (konteyner_id,),
        )

    def surucu_hesaplarini_listele(self, sadece_aktif: bool = False) -> list[dict[str, Any]]:
        """
        Возвращает список аккаунтов водителей для панели диспетчера (/yonetim).
        Обратите внимание: поле `sifre_ozeti` (хеш пароля) намеренно НЕ выбирается в этом запросе,
        чтобы секретные хеши никогда не утекали в браузер диспетчера!
        """
        kosul = "WHERE s.aktif_mi = TRUE" if sadece_aktif else ""
        return self.coklu_satir_sorgula(
            f"""
            SELECT
                s.id,
                s.kullanici_adi,
                s.ad_soyad,
                s.atanan_kamyon_id,
                k.plaka AS kamyon_plaka,
                s.aktif_mi,
                s.olusturulma_zamani
            FROM surucu_hesaplari s
            LEFT JOIN cop_kamyonlari k ON k.id = s.atanan_kamyon_id
            {kosul}
            ORDER BY s.id ASC
            """
        )

    def surucu_getir_kullanici_adi_ile(self, kullanici_adi: str) -> dict[str, Any] | None:
        """Используется только при входе водителя с планшета: достаёт запись вместе с `sifre_ozeti` для сверки bcrypt."""
        return self.tek_satir_sorgula(
            """
            SELECT
                id,
                kullanici_adi,
                sifre_ozeti,
                ad_soyad,
                atanan_kamyon_id,
                aktif_mi,
                olusturulma_zamani
            FROM surucu_hesaplari
            WHERE kullanici_adi = %s
            """,
            (kullanici_adi.strip(),),
        )

    def vatandas_getir_eposta_ile(self, eposta: str) -> dict[str, Any] | None:
        """Ищет жителя по e-mail без учёта регистра букв (`lower(eposta)`)."""
        return self.tek_satir_sorgula(
            """
            SELECT id, eposta, sifre_ozeti, ad_soyad, varsayilan_bolge_id, edevlet_demo_mu
            FROM vatandas_hesaplari
            WHERE lower(eposta) = lower(%s)
            """,
            (eposta.strip(),),
        )

    def edevlet_demo_vatandas_getir(self) -> dict[str, Any] | None:
        """Возвращает готовый демо-аккаунт жителя для кнопки мгновенного входа «e-Devlet ile Giriş Yap»."""
        return self.tek_satir_sorgula(
            """
            SELECT id, eposta, ad_soyad, varsayilan_bolge_id, edevlet_demo_mu
            FROM vatandas_hesaplari
            WHERE edevlet_demo_mu = TRUE
            ORDER BY id ASC
            LIMIT 1
            """
        )

    def sistem_olayi_ekle(
        self,
        olay_tipi: str,
        mesaj: str,
        seviye: str = "BILGI",
        bolge_id: int | None = None,
    ) -> dict[str, Any]:
        """Добавляет запись в журнал событий диспетчера (триггеры, таймауты связи, переназначения маршрутов)."""
        kayit = self.tek_satir_sorgula(
            """
            INSERT INTO sistem_olaylari (bolge_id, olay_tipi, seviye, mesaj)
            VALUES (%s, %s, %s, %s)
            RETURNING id, bolge_id, olay_tipi, seviye, mesaj, olusturulma_zamani
            """,
            (bolge_id, olay_tipi, seviye, mesaj),
        )
        if kayit is None:
            raise VeritabaniHatasi("Не удалось записать системное событие в БД.")
        return kayit


# Единый экземпляр репозитория БД для всего серверного приложения
VERITABANI: VeritabaniDeposu = VeritabaniDeposu()
