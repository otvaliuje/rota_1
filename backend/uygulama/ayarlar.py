# -*- coding: utf-8 -*-
"""
Централизованный модуль конфигурации проекта AtikRota (ayarlar.py).

РОЛЬ ФАЙЛА В АРХИТЕКТУРЕ:
Это «единый источник правды» для всех слоёв монолита. Чтобы в коде не было «магических чисел»
(разбросанных по разным файлам процентов, координат или паролей), все правила из ТЗ собраны здесь:
1. Пути к папкам проекта на диске Windows (статические файлы, фото препятствий, SQL-схема, карта Бартына).
2. Настройки сетевых подключений (PostgreSQL 16 на порту 5432, локальный OSRM на порту 5000, FastAPI на 8000).
3. Секретные ключи криптографии (единый 16-байтовый ключ шифрования AES-128 для датчиков и секрет для JWT).
4. Доменные константы (объём бака 1,1 м³, пороги заполнения 40% / 80% / 90%, смена 8 ч, карантин 3 ч).
5. Географическая модель провинции Бартын: 3 изолированных района (MERKEZ, INKUMU, ULUS), их реальные
   жилые кварталы (mahalle), полигон ТБО в Kaman Köyü, 4 мусоровоза и стартовые аккаунты.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timezone, timedelta
from pathlib import Path
from typing import Any

# =========================================================================================
# 1. ПУТИ К ФАЙЛАМ И ПАПКАМ ПРОЕКТА НА ДИСКЕ WINDOWS
# =========================================================================================
# Path(__file__).resolve() автоматически находит точный адрес этого файла на любом компьютере,
# поэтому проект работает независимо от того, в какую папку его скопировали.
UYGULAMA_KLASORU: Path = Path(__file__).resolve().parent          # backend/uygulama/
BACKEND_KLASORU: Path = UYGULAMA_KLASORU.parent                   # backend/
PROJE_KOKU: Path = BACKEND_KLASORU.parent                         # корень проекта (rota/)
FRONTEND_KLASORU: Path = PROJE_KOKU / "frontend"                  # папка с HTML-порталами
STATIK_KLASORU: Path = FRONTEND_KLASORU / "static"                # локальные JS/CSS и vendor-библиотеки
ENGEL_MEDYA_KLASORU: Path = BACKEND_KLASORU / "media" / "engeller"# сюда сохраняются фото препятствий от водителей
SEMA_DOSYA_YOLU: Path = UYGULAMA_KLASORU / "veri_katmani" / "sema.sql"  # SQL-файл создания 15 таблиц
HARITA_PBF_YOLU: Path = PROJE_KOKU / "harita_verisi" / "bartin.osm.pbf" # вырезанная карта дорог Бартына

# В Турции действует постоянный часовой пояс UTC+3 круглый год (без зимнего/летнего перевода стрелок).
# Храним все даты с явной привязкой к часовому поясу (TIMESTAMPTZ), чтобы расписание смен не сбивалось.
TURKIYE_SAAT_DILIMI: timezone = timezone(timedelta(hours=3))


def ortam_dosyasini_yukle(dosya_yolu: Path | None = None) -> None:
    """
    Читает локальный файл .env в корне проекта (если пользователь его создал)
    и загружает строки вида КЛЮЧ=ЗНАЧЕНИЕ в переменные окружения os.environ.

    ЗАЧЕМ ЭТО НУЖНО:
    Позволяет менять пароль БД или порт сервера без редактирования исходного кода Python,
    причём мы написали лёгкий парсер на стандартном Python, чтобы не тянуть лишнюю библиотеку python-dotenv.
    """
    hedef = dosya_yolu or (PROJE_KOKU / ".env")
    if not hedef.exists():
        # Если файла .env нет — ничего страшного, ниже сработают безопасные локальные значения по умолчанию
        return

    for ham_satir in hedef.read_text(encoding="utf-8").splitlines():
        satir = ham_satir.strip()
        # Пропускаем пустые строки и комментарии, начинающиеся с символа '#'
        if not satir or satir.startswith("#") or "=" not in satir:
            continue
        anahtar, deger = satir.split("=", 1)
        temiz_anahtar = anahtar.strip()
        # Убираем случайные кавычки вокруг значения, если пользователь написал KEY="value"
        temiz_deger = deger.strip().strip('"').strip("'")
        # Не перезаписываем переменную, если она уже была явно задана в терминале перед запуском
        if temiz_anahtar and temiz_anahtar not in os.environ:
            os.environ[temiz_anahtar] = temiz_deger


# Сразу при импорте модуля подгружаем переменные из .env (если файл есть)
ortam_dosyasini_yukle()


@dataclass(frozen=True)
class UygulamaAyarlari:
    """
    Неизменяемая структура (frozen=True защищает настройки от случайной перезаписи во время работы),
    хранящая все параметры подключений и секретные ключи сервера.
    """

    veritabani_sunucu: str
    veritabani_port: int
    veritabani_adi: str
    veritabani_kullanici: str
    veritabani_sifre: str
    osrm_temel_adres: str
    sunucu_adresi: str
    sunucu_portu: int
    sifreleme_anahtari_hex: str
    guvenlik_gizli_anahtari: str
    oturum_suresi_dakika: int
    baslangic_rastgele_tohumu: int

    @property
    def veritabani_baglanti_dizisi(self) -> str:
        """
        Собирает строку подключения (DSN) в формате libpq, которую понимает драйвер psycopg
        для соединения с контейнером PostgreSQL 16.
        """
        return (
            f"host={self.veritabani_sunucu} "
            f"port={self.veritabani_port} "
            f"dbname={self.veritabani_adi} "
            f"user={self.veritabani_kullanici} "
            f"password={self.veritabani_sifre}"
        )

    @property
    def sifreleme_anahtari_bayt(self) -> bytes:
        """
        Преобразует шестнадцатеричную строку единого ключа шифрования в сырые 16 байт (128 бит).
        Строго соответствует тексту заявки TÜBİTAK 2209-A («şifreleme anahtarı»): этот один ключ AES-128
        (в режиме аутентифицированного шифрования AES-128-CCM без паддинга) одновременно шифрует
        3 байта телеметрии и создаёт 4-байтовый код целостности пакета (butunluk_kodu) без следов LoRaWAN.
        """
        anahtar = bytes.fromhex(self.sifreleme_anahtari_hex)
        if len(anahtar) != 16:
            raise ValueError("Ключ SIFRELEME_ANAHTARI_HEX обязан иметь длину ровно 16 байт (32 hex-символа).")
        return anahtar


def ayarlari_yukle() -> UygulamaAyarlari:
    """
    Читает настройки из переменных окружения, а если они не заданы — подставляет готовые
    рабочие параметры для локального запуска на ноутбуке с Docker Compose.
    """
    return UygulamaAyarlari(
        veritabani_sunucu=os.getenv("VERITABANI_SUNUCU", "127.0.0.1"),
        veritabani_port=int(os.getenv("VERITABANI_PORT", "5432")),
        veritabani_adi=os.getenv("VERITABANI_ADI", "atikrota"),
        veritabani_kullanici=os.getenv("VERITABANI_KULLANICI", "atikrota"),
        veritabani_sifre=os.getenv("VERITABANI_SIFRE", "atikrota123"),
        osrm_temel_adres=os.getenv("OSRM_TEMEL_ADRES", "http://127.0.0.1:5000").rstrip("/"),
        # 0.0.0.0 означает «слушать все сетевые интерфейсы ноутбука» — это обязательно,
        # чтобы реальный Android-планшет мог подключиться к ноутбуку по локальному Wi-Fi!
        sunucu_adresi=os.getenv("SUNUCU_ADRESI", "0.0.0.0"),
        sunucu_portu=int(os.getenv("SUNUCU_PORTU", "8000")),
        # Единый ключ шифрования датчиков: 32 шестнадцатеричных символа = 16 байт = 128 бит для AES-128
        sifreleme_anahtari_hex=os.getenv("SIFRELEME_ANAHTARI_HEX", "4174696b526f74615369667265313238"),
        guvenlik_gizli_anahtari=os.getenv(
            "GUVENLIK_GIZLI_ANAHTARI",
            "bartin-atikrota-yerel-jwt-anahtari-2026",
        ),
        oturum_suresi_dakika=int(os.getenv("OTURUM_SURESI_DAKIKA", "720")),  # 12 часов жизни JWT-токена
        # Фиксированное зерно (seed) гарантирует, что при сбросе стенда 250 контейнеров
        # появятся на тех же самых проверенных улицах Бартына
        baslangic_rastgele_tohumu=int(os.getenv("BASLANGIC_RASTGELE_TOHUMU", "2026074")),
    )


# Глобальный объект настроек, который импортируют остальные модули
AYARLAR: UygulamaAyarlari = ayarlari_yukle()

# =========================================================================================
# 2. ФИЗИЧЕСКИЕ И МАТЕМАТИЧЕСКИЕ КОНСТАНТЫ МОДЕЛИ (СТРОГО ОБЪЁМНАЯ МОДЕЛЬ БЕЗ МАССЫ И ТОПЛИВА)
# =========================================================================================
TOPLAM_KONTEYNER_SAYISI: int = 250
KONTEYNER_HACMI_M3: float = 1.1       # Стандартный евроконтейнер в Турции — 1,1 м³ (единая единица СИ по всей БД и системе)

# Границы уровня заполнения контейнера в процентах (0% — пустой, 100% — полный до краёв 1,1 м³)
DOLULUK_MIN_YUZDE: float = 0.0
DOLULUK_MAKS_YUZDE: float = 100.0
# При первом запуске симуляции в 08:00 утра баки заполняются в коридоре 15%..85%,
# чтобы на карте сразу были и полупустые, и готовые к вывозу контейнеры
BASLANGIC_DOLULUK_ALT_SINIRI: float = 15.0
BASLANGIC_DOLULUK_UST_SINIRI: float = 85.0

# Среднесуточная норма образования бытового мусора на 1 жителя в объёмном выражении:
# По статистике TÜİK ~1,09 кг/чел в сутки при насыпной плотности рыхлого ТБО ~110 кг/м³ даёт ~0,01 м³ (10 литров)
KISI_BASI_GUNLUK_ATIK_M3: float = 0.01

# Диапазон напряжения литиевой батареи датчика (3,6 В Li-SOCl2):
# Для упаковки в 1 байт (число 0..255) диапазон 2,50..3,65 В линейно переводится в 0..255
BATARYA_MIN_VOLTAJ: float = 2.50
BATARYA_MAKS_VOLTAJ: float = 3.65
BASLANGIC_BATARYA_ALT_VOLTAJ: float = 3.35
BASLANGIC_BATARYA_UST_VOLTAJ: float = 3.65

# =========================================================================================
# 3. ПРАВИЛА РАБОЧЕЙ СМЕНЫ, ОПТИМИЗАТОРА PyVRP И ДИНАМИЧЕСКИХ ТРИГГЕРОВ
# =========================================================================================
VARDIYA_BASLANGIC_SAATI: int = 8          # Мусоровозы выезжают на плановую смену в 08:00 утра
VARDIYA_SURESI_SAAT: int = 8              # Целевая длительность рабочей смены — 8 часов (в PyVRP переводится * 3600 с)

ZORUNLU_DOLULUK_ESIGI: float = 80.0       # Баки >= 80% обязательны к посещению (zorunlu)
ODULLU_ALT_DOLULUK_ESIGI: float = 40.0    # Баки 40%..79% опциональны с наградой за попутный сбор (prize-collecting)
ACIL_TETIK_DOLULUK_ESIGI: float = 90.0    # При достижении >= 90% датчик шлёт экстренный пакет и вызывает пересчёт
BEKLEME_ZORUNLU_SURE_SAAT: int = 12       # Правило ИП-3 TÜBİTAK: полный бак не может ждать вывоза дольше 12 часов
ENGEL_KARANTINA_SURESI_SAAT: int = 3      # Если проезд к баку перекрыт (фото от водителя) — пауза ровно на 3 часа
ONAY_ZAMANLAYICISI_SN: int = 30           # Время ожидания нажатия «Kabul Et» от водителя (проверка наличия интернета)

# Допустимые текстовые статусы (совпадают с ограничениями CHECK внутри sema.sql)
BOLGE_KODLARI: tuple[str, ...] = ("MERKEZ", "INKUMU", "ULUS")
KAMYON_DURUMLARI: tuple[str, ...] = (
    "DEPODA",             # Машина стоит в районном гараже (до начала смены или после завершения всех рейсов)
    "SEFERDE",            # Машина едет по маршруту к следующему контейнеру
    "TOPLUYOR",           # Машина остановилась у бака и загружает/прессует отходы
    "BOSALTIMA_GIDIYOR",  # Кузов полон или сбор окончен -> машина едет на полигон Kaman Köyü
    "BOSALTIYOR",         # Машина стоит на полигоне Kaman Köyü и выгружает мусор (15 модельных минут)
    "DONUSTE",            # Машина пустая возвращается с полигона обратно в своё районное депо
)
ROTA_PLAN_DURUMLARI: tuple[str, ...] = (
    "ONAY_BEKLIYOR",           # Маршрут пересчитан триггером и ждёт нажатия кнопки Kabul Et на планшете
    "AKTIF",                   # Маршрут подтверждён и выполняется машиной прямо сейчас
    "ZAMAN_ASIMI_DEVREDILDI",  # У водителя не было интернета (таймаут 30 с) -> задача передана другой машине
    "IPTAL_EDILDI",            # Заменён более свежей версией плана при каскадном триггере
    "TAMAMLANDI",              # Рейс полностью завершён, машина разгрузилась и вернулась в депо
)
ROTA_DURAK_TIPLERI: tuple[str, ...] = ("DEPO_CIKIS", "KONTEYNER", "BERTARAF_TESISI", "DEPO_DONUS")
ROTA_DURAK_DURUMLARI: tuple[str, ...] = ("BEKLIYOR", "TAMAMLANDI", "ENGEL_ATLANDI")
SIKAYET_DURUMLARI: tuple[str, ...] = ("BEKLIYOR", "TETIKLENDI", "COZULDU", "REDDEDILDI")
PAKET_TIPI_PLANLI: str = "PLANLI"
PAKET_TIPI_ACIL: str = "ACIL"

# =========================================================================================
# 4. ПОЛИГОН СБРОСА ОТХОДОВ, ТИПЫ МУСОРОВОЗОВ И ГЕОГРАФИЯ 3 РАЙОНОВ БАРТЫНА
# =========================================================================================

# Единый полигон захоронения ТБО провинции Бартын в деревне Kaman Köyü (к северу от центра Бартына).
# Сюда обязана заехать на разгрузку каждая машина перед возвратом в своё районное депо.
BERTARAF_TESISI_TANIMI: dict[str, Any] = {
    "ad": "Kaman Köyü Katı Atık Bertaraf Tesisi",
    "enlem": 41.6811,
    "boylam": 32.3478,
    "bosaltma_suresi_dk": 15,
}

# Три типа среднетоннажных мусоровозов (кузова 13–15 м³).
# ВАЖНАЯ ДЕТАЛЬ ДЛЯ ЗАЩИТЫ: мусоровоз оборудован гидравлическим прессом (sikistirma_katsayisi 3.5..4.0).
# Поэтому кузов геометрическим объёмом 13 м³ при уплотнении 3.5x вмещает 45,5 м³ рыхлого мусора из уличных баков
# (то есть около 41 полного контейнера по 1,1 м³ за один рейс до полигона Kaman Köyü).
KAMYON_TIPLERI_TANIMLARI: tuple[dict[str, Any], ...] = (
    {
        "anahtar": "STANDART_13",
        "ad": "13 m³ Standart Sıkıştırmalı",
        "kasa_hacmi_m3": 13.0,
        "sikistirma_katsayisi": 3.5,
        "etkin_kapasite_m3": 45.5,
    },
    {
        "anahtar": "ORTA_14",
        "ad": "14 m³ Orta Sıkıştırmalı",
        "kasa_hacmi_m3": 14.0,
        "sikistirma_katsayisi": 3.8,
        "etkin_kapasite_m3": 53.2,
    },
    {
        "anahtar": "YUKSEK_15",
        "ad": "15 m³ Yüksek Sıkıştırmalı",
        "kasa_hacmi_m3": 15.0,
        "sikistirma_katsayisi": 4.0,
        "etkin_kapasite_m3": 60.0,
    },
)

# Описание 3 строго изолированных районов Бартына (машины работают только внутри своего района!):
# - MERKEZ (140 баков, высокая плотность 75–135 жителей на бак, 2 машины);
# - INKUMU (50 баков, курортное побережье Чёрного моря, 45–95 жителей на бак, 1 машина);
# - ULUS (60 баков, малый районный центр на юго-востоке, низкая плотность 20–50 жителей на бак, 1 машина).
# Внутри каждого района заданы реальные жилые кварталы (mahalle_koridorlari) с радиусом разброса и улицами:
# это гарантирует, что генератор расставит 250 баков именно в жилых массивах, а не в море или лесу.
BOLGE_TANIMLARI: tuple[dict[str, Any], ...] = (
    {
        "kod": "MERKEZ",
        "ad": "Bartın Merkez",
        "konteyner_on_eki": "MRK",
        "merkez_enlem": 41.6344,
        "merkez_boylam": 32.3375,
        "nufus_yogunlugu_katsayisi": 1.35,
        "konteyner_sayisi": 140,
        "nufus_alt_siniri": 75,
        "nufus_ust_siniri": 135,
        "depo": {
            "ad": "Bartın Merkez Temizlik İşleri Şantiyesi",
            "enlem": 41.6382,
            "boylam": 32.3465,
        },
        "mahalle_koridorlari": (
            {
                "mahalle": "Kırtepe Mahallesi",
                "merkez_enlem": 41.6348,
                "merkez_boylam": 32.3372,
                "yaricap_derece": 0.0042,
                "agirlik": 22,
                "sokaklar": ("Hükümet Caddesi", "Şadırvan Caddesi", "Yukarı Çarşı Caddesi", "Asma Caddesi"),
            },
            {
                "mahalle": "Kemer Köprü Mahallesi",
                "merkez_enlem": 41.6315,
                "merkez_boylam": 32.3395,
                "yaricap_derece": 0.0045,
                "agirlik": 20,
                "sokaklar": ("Hendekyanı Caddesi", "Kemerköprü Caddesi", "Davut Fırıncıoğlu Caddesi", "İnönü Caddesi"),
            },
            {
                "mahalle": "Orduyeri Mahallesi",
                "merkez_enlem": 41.6395,
                "merkez_boylam": 32.3315,
                "yaricap_derece": 0.0048,
                "agirlik": 18,
                "sokaklar": ("Orduyeri Caddesi", "Kavlaklık Caddesi", "Fatih Sultan Mehmet Caddesi"),
            },
            {
                "mahalle": "Cumhuriyet Mahallesi",
                "merkez_enlem": 41.6285,
                "merkez_boylam": 32.3290,
                "yaricap_derece": 0.0052,
                "agirlik": 20,
                "sokaklar": ("Bülent Ecevit Bulvarı", "Cumhuriyet Caddesi", "Tuna Caddesi", "Lise Caddesi"),
            },
            {
                "mahalle": "Karaköy Mahallesi",
                "merkez_enlem": 41.6245,
                "merkez_boylam": 32.3445,
                "yaricap_derece": 0.0050,
                "agirlik": 16,
                "sokaklar": ("Aladağ Caddesi", "Karaköy Caddesi", "Çamlık Sokak"),
            },
            {
                "mahalle": "Gölbucağı Mahallesi",
                "merkez_enlem": 41.6365,
                "merkez_boylam": 32.3220,
                "yaricap_derece": 0.0048,
                "agirlik": 16,
                "sokaklar": ("Gölbucağı Caddesi", "Tersane Caddesi", "Demirciler Sokak"),
            },
            {
                "mahalle": "Çaydüzü Mahallesi",
                "merkez_enlem": 41.6475,
                "merkez_boylam": 32.3480,
                "yaricap_derece": 0.0055,
                "agirlik": 15,
                "sokaklar": ("Çaydüzü Caddesi", "Sanayi Caddesi", "Çatmaca Sokak"),
            },
            {
                "mahalle": "Ağdacı Mahallesi",
                "merkez_enlem": 41.6135,
                "merkez_boylam": 32.3310,
                "yaricap_derece": 0.0050,
                "agirlik": 13,
                "sokaklar": ("Ağdacı Caddesi", "Üniversite Caddesi", "Kampüs Yolu"),
            },
        ),
    },
    {
        "kod": "INKUMU",
        "ad": "İnkumu",
        "konteyner_on_eki": "INK",
        "merkez_enlem": 41.6603,
        "merkez_boylam": 32.2174,
        "nufus_yogunlugu_katsayisi": 0.95,
        "konteyner_sayisi": 50,
        "nufus_alt_siniri": 45,
        "nufus_ust_siniri": 95,
        "depo": {
            "ad": "İnkumu Sahil Hizmet İstasyonu",
            "enlem": 41.6585,
            "boylam": 32.2225,
        },
        "mahalle_koridorlari": (
            {
                "mahalle": "İnkumu Güney Sahil",
                "merkez_enlem": 41.6552,
                "merkez_boylam": 32.2165,
                "yaricap_derece": 0.0032,
                "agirlik": 12,
                "sokaklar": ("İnkumu Sahil Caddesi", "Yalı Sokak", "Liman Yolu"),
            },
            {
                "mahalle": "İnkumu Merkez Plaj",
                "merkez_enlem": 41.6608,
                "merkez_boylam": 32.2188,
                "yaricap_derece": 0.0035,
                "agirlik": 16,
                "sokaklar": ("İnkumu Plaj Bulvarı", "Pansiyonlar Sokak", "Çarşı Sokak"),
            },
            {
                "mahalle": "İnkumu Kuzey Siteler",
                "merkez_enlem": 41.6665,
                "merkez_boylam": 32.2232,
                "yaricap_derece": 0.0036,
                "agirlik": 12,
                "sokaklar": ("İnkumu Yeni Mahalle Caddesi", "Sahil Yürüyüş Yolu", "Meltem Sokak"),
            },
            {
                "mahalle": "İnkumu Yamaç ve Bağlantı Yolu",
                "merkez_enlem": 41.6572,
                "merkez_boylam": 32.2285,
                "yaricap_derece": 0.0040,
                "agirlik": 10,
                "sokaklar": ("Bartın İnkumu Yolu", "İnkumu Tepesi Sokak", "Çamlıbel Sokak"),
            },
        ),
    },
    {
        "kod": "ULUS",
        "ad": "Ulus",
        "konteyner_on_eki": "ULS",
        "merkez_enlem": 41.5837,
        "merkez_boylam": 32.6398,
        "nufus_yogunlugu_katsayisi": 0.55,
        "konteyner_sayisi": 60,
        "nufus_alt_siniri": 20,
        "nufus_ust_siniri": 50,
        "depo": {
            "ad": "Ulus Belediyesi Araç Parkı",
            "enlem": 41.5822,
            "boylam": 32.6362,
        },
        "mahalle_koridorlari": (
            {
                "mahalle": "Ulus Merkez Mahallesi",
                "merkez_enlem": 41.5838,
                "merkez_boylam": 32.6398,
                "yaricap_derece": 0.0040,
                "agirlik": 20,
                "sokaklar": ("Atatürk Caddesi", "Hürriyet Caddesi", "Cumhuriyet Meydanı", "Yenihan Caddesi"),
            },
            {
                "mahalle": "Kaldırım Mahallesi",
                "merkez_enlem": 41.5878,
                "merkez_boylam": 32.6350,
                "yaricap_derece": 0.0045,
                "agirlik": 16,
                "sokaklar": ("Kaldırım Caddesi", "Zübeyde Hanım Sokak", "Okul Sokak"),
            },
            {
                "mahalle": "Samat Mahallesi",
                "merkez_enlem": 41.5805,
                "merkez_boylam": 32.6435,
                "yaricap_derece": 0.0042,
                "agirlik": 12,
                "sokaklar": ("Samat Caddesi", "Derecik Sokak", "Çınar Sokak"),
            },
            {
                "mahalle": "Mezgeller Mahallesi",
                "merkez_enlem": 41.5772,
                "merkez_boylam": 32.6365,
                "yaricap_derece": 0.0045,
                "agirlik": 12,
                "sokaklar": ("Mezgeller Yolu", "Kavaklıkaldırım Sokak", "Ulupınar Caddesi"),
            },
        ),
    },
)

# Автопарк из 4 мусоровозов с автомобильным кодом провинции Бартын (74):
# В MERKEZ работают сразу 2 машины разного объёма (15 м³ и 13 м³): это позволяет демонстрировать на защите
# перехват маршрута второй машиной, когда у первой машины отключён интернет!
KAMYON_FILOSU_TANIMLARI: tuple[dict[str, str], ...] = (
    {"plaka": "74 BLD 001", "bolge_kodu": "MERKEZ", "tip_anahtari": "YUKSEK_15"},
    {"plaka": "74 BLD 002", "bolge_kodu": "MERKEZ", "tip_anahtari": "STANDART_13"},
    {"plaka": "74 BLD 003", "bolge_kodu": "INKUMU", "tip_anahtari": "STANDART_13"},
    {"plaka": "74 BLD 004", "bolge_kodu": "ULUS", "tip_anahtari": "ORTA_14"},
)

# Четыре предсозданных аккаунта водителей (по одному на каждый мусоровоз).
# В открытом виде пароль задан только здесь для первичного заселения; в БД попадает только bcrypt-хеш!
VARSAYILAN_SURUCU_SIFRESI: str = "Surucu74!"
VARSAYILAN_SURUCU_HESAPLARI: tuple[dict[str, str], ...] = (
    {
        "kullanici_adi": "merkez_surucu_1",
        "acik_sifre": VARSAYILAN_SURUCU_SIFRESI,
        "ad_soyad": "Mehmet Yılmaz",
        "kamyon_plaka": "74 BLD 001",
    },
    {
        "kullanici_adi": "merkez_surucu_2",
        "acik_sifre": VARSAYILAN_SURUCU_SIFRESI,
        "ad_soyad": "Mustafa Demir",
        "kamyon_plaka": "74 BLD 002",
    },
    {
        "kullanici_adi": "inkumu_surucu_1",
        "acik_sifre": VARSAYILAN_SURUCU_SIFRESI,
        "ad_soyad": "Ahmet Kaya",
        "kamyon_plaka": "74 BLD 003",
    },
    {
        "kullanici_adi": "ulus_surucu_1",
        "acik_sifre": VARSAYILAN_SURUCU_SIFRESI,
        "ad_soyad": "Ali Çelik",
        "kamyon_plaka": "74 BLD 004",
    },
)

# Стартовые профили жителей для Гражданского портала (/vatandas).
# Записи с флагом edevlet_demo_mu = True используются кнопкой «e-Devlet ile Giriş Yap» для мгновенного входа без ввода пароля.
VARSAYILAN_VATANDAS_SIFRESI: str = "Vatandas74!"
VARSAYILAN_VATANDAS_HESAPLARI: tuple[dict[str, Any], ...] = (
    {
        "eposta": "ayse.ozturk@edevlet.bartin.tr",
        "acik_sifre": VARSAYILAN_VATANDAS_SIFRESI,
        "ad_soyad": "Ayşe Öztürk",
        "bolge_kodu": "MERKEZ",
        "edevlet_demo_mu": True,
    },
    {
        "eposta": "zeynep.sahin@edevlet.bartin.tr",
        "acik_sifre": VARSAYILAN_VATANDAS_SIFRESI,
        "ad_soyad": "Zeynep Şahin",
        "bolge_kodu": "INKUMU",
        "edevlet_demo_mu": True,
    },
    {
        "eposta": "hasan.arslan@bartin.tr",
        "acik_sifre": VARSAYILAN_VATANDAS_SIFRESI,
        "ad_soyad": "Hasan Arslan",
        "bolge_kodu": "ULUS",
        "edevlet_demo_mu": False,
    },
)
