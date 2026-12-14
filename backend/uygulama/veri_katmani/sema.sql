-- =========================================================================================
-- Схема базы данных проекта AtikRota для PostgreSQL 16 (строго без расширения PostGIS)
-- Все имена таблиц, столбцов, ограничений и индексов — турецкие слова в ASCII-латинице.
-- Все координаты хранятся в DOUBLE PRECISION, геометрия маршрутов — в JSONB.
-- =========================================================================================

-- 1. Операционные районы обслуживания провинции Бартын (MERKEZ, INKUMU, ULUS)
CREATE TABLE IF NOT EXISTS bolgeler (
    id SERIAL PRIMARY KEY,
    kod VARCHAR(20) NOT NULL UNIQUE CHECK (kod IN ('MERKEZ', 'INKUMU', 'ULUS')),
    ad VARCHAR(100) NOT NULL,
    merkez_enlem DOUBLE PRECISION NOT NULL CHECK (merkez_enlem BETWEEN -90.0 AND 90.0),
    merkez_boylam DOUBLE PRECISION NOT NULL CHECK (merkez_boylam BETWEEN -180.0 AND 180.0),
    nufus_yogunlugu_katsayisi DOUBLE PRECISION NOT NULL CHECK (nufus_yogunlugu_katsayisi > 0.0)
);

-- 2. Районные гаражи и базы стоянки мусоровозов (по одному депо на каждый район)
CREATE TABLE IF NOT EXISTS depolar (
    id SERIAL PRIMARY KEY,
    bolge_id INTEGER NOT NULL REFERENCES bolgeler(id) ON DELETE RESTRICT,
    ad VARCHAR(120) NOT NULL,
    enlem DOUBLE PRECISION NOT NULL CHECK (enlem BETWEEN -90.0 AND 90.0),
    boylam DOUBLE PRECISION NOT NULL CHECK (boylam BETWEEN -180.0 AND 180.0)
);

-- 3. Полигон захоронения твёрдых бытовых отходов (Kaman Köyü, длительность разгрузки 15 минут)
CREATE TABLE IF NOT EXISTS bertaraf_tesisleri (
    id SERIAL PRIMARY KEY,
    ad VARCHAR(120) NOT NULL UNIQUE,
    enlem DOUBLE PRECISION NOT NULL CHECK (enlem BETWEEN -90.0 AND 90.0),
    boylam DOUBLE PRECISION NOT NULL CHECK (boylam BETWEEN -180.0 AND 180.0),
    bosaltma_suresi_dk INTEGER NOT NULL DEFAULT 15 CHECK (bosaltma_suresi_dk > 0)
);

-- 4. Паспортные типы среднетоннажных мусоровозов (геометрический объём 13–15 м³ и коэффициент прессования)
CREATE TABLE IF NOT EXISTS kamyon_tipleri (
    id SERIAL PRIMARY KEY,
    ad VARCHAR(100) NOT NULL UNIQUE,
    kasa_hacmi_m3 DOUBLE PRECISION NOT NULL CHECK (kasa_hacmi_m3 > 0.0),
    sikistirma_katsayisi DOUBLE PRECISION NOT NULL CHECK (sikistirma_katsayisi >= 1.0),
    etkin_kapasite_m3 DOUBLE PRECISION NOT NULL CHECK (etkin_kapasite_m3 > 0.0)
);

-- 5. Парк мусоровозов с жёстким закреплением за районом и районным депо
CREATE TABLE IF NOT EXISTS cop_kamyonlari (
    id SERIAL PRIMARY KEY,
    plaka VARCHAR(20) NOT NULL UNIQUE,
    bolge_id INTEGER NOT NULL REFERENCES bolgeler(id) ON DELETE RESTRICT,
    depo_id INTEGER NOT NULL REFERENCES depolar(id) ON DELETE RESTRICT,
    kamyon_tipi_id INTEGER NOT NULL REFERENCES kamyon_tipleri(id) ON DELETE RESTRICT,
    enlem DOUBLE PRECISION NOT NULL CHECK (enlem BETWEEN -90.0 AND 90.0),
    boylam DOUBLE PRECISION NOT NULL CHECK (boylam BETWEEN -180.0 AND 180.0),
    mevcut_yuk_m3 DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (mevcut_yuk_m3 >= 0.0),
    cevrimici_mi BOOLEAN NOT NULL DEFAULT TRUE,
    durum VARCHAR(20) NOT NULL DEFAULT 'DEPODA' CHECK (
        durum IN ('DEPODA', 'SEFERDE', 'TOPLUYOR', 'BOSALTIMA_GIDIYOR', 'BOSALTIYOR', 'DONUSTE')
    ),
    sefer_sayisi INTEGER NOT NULL DEFAULT 0 CHECK (sefer_sayisi >= 0),
    yeniden_hesaplama_bekliyor_mu BOOLEAN NOT NULL DEFAULT FALSE
);

-- 6. Контейнеры для сбора отходов (250 точек по 1,1 м³, заполняемость doluluk_orani в процентах 0..100)
CREATE TABLE IF NOT EXISTS konteynerler (
    id SERIAL PRIMARY KEY,
    kod VARCHAR(30) NOT NULL UNIQUE,
    bolge_id INTEGER NOT NULL REFERENCES bolgeler(id) ON DELETE RESTRICT,
    sokak_adi VARCHAR(160) NOT NULL,
    enlem DOUBLE PRECISION NOT NULL CHECK (enlem BETWEEN -90.0 AND 90.0),
    boylam DOUBLE PRECISION NOT NULL CHECK (boylam BETWEEN -180.0 AND 180.0),
    hacim_m3 DOUBLE PRECISION NOT NULL DEFAULT 1.1 CHECK (hacim_m3 > 0.0),
    hizmet_edilen_nufus INTEGER NOT NULL CHECK (hizmet_edilen_nufus > 0),
    doluluk_orani DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (
        doluluk_orani >= 0.0 AND doluluk_orani <= 100.0
    ),
    dolu_baslangic_zamani TIMESTAMPTZ NULL,
    batarya_voltaji DOUBLE PRECISION NOT NULL DEFAULT 3.60 CHECK (
        batarya_voltaji >= 0.0 AND batarya_voltaji <= 5.0
    ),
    son_toplama_zamani TIMESTAMPTZ NULL,
    son_cerceve_sayaci BIGINT NOT NULL DEFAULT 0 CHECK (son_cerceve_sayaci >= 0),
    acil_tetik_gonderildi_mi BOOLEAN NOT NULL DEFAULT FALSE,
    manuel_tetik_mi BOOLEAN NOT NULL DEFAULT FALSE,
    aktif_engel_id INTEGER NULL,
    engel_bitis_zamani TIMESTAMPTZ NULL
);

-- 7. Архив принятых и расшифрованных 13-байтовых кадров телеметрии (единый ключ AES-128-CCM)
CREATE TABLE IF NOT EXISTS telemetri_kayitlari (
    id BIGSERIAL PRIMARY KEY,
    konteyner_id INTEGER NOT NULL REFERENCES konteynerler(id) ON DELETE CASCADE,
    ham_cerceve_hex VARCHAR(64) NOT NULL,
    cerceve_sayaci BIGINT NOT NULL CHECK (cerceve_sayaci >= 0),
    paket_tipi VARCHAR(20) NOT NULL,
    mudahale_bayragi BOOLEAN NOT NULL DEFAULT FALSE,
    doluluk_orani DOUBLE PRECISION NOT NULL CHECK (
        doluluk_orani >= 0.0 AND doluluk_orani <= 100.0
    ),
    batarya_seviyesi INTEGER NOT NULL CHECK (batarya_seviyesi BETWEEN 0 AND 255),
    kayit_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 8. Учётные записи водителей мусоровозов (мягкая деактивация через aktif_mi = FALSE)
CREATE TABLE IF NOT EXISTS surucu_hesaplari (
    id SERIAL PRIMARY KEY,
    kullanici_adi VARCHAR(60) NOT NULL UNIQUE,
    sifre_ozeti TEXT NOT NULL,
    ad_soyad VARCHAR(120) NOT NULL,
    atanan_kamyon_id INTEGER NULL REFERENCES cop_kamyonlari(id) ON DELETE SET NULL,
    aktif_mi BOOLEAN NOT NULL DEFAULT TRUE,
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 9. Учётные записи жителей Бартына (включая демо-профили для мгновенного входа через e-Devlet)
CREATE TABLE IF NOT EXISTS vatandas_hesaplari (
    id SERIAL PRIMARY KEY,
    eposta VARCHAR(150) NOT NULL UNIQUE,
    sifre_ozeti TEXT NOT NULL,
    ad_soyad VARCHAR(120) NOT NULL,
    varsayilan_bolge_id INTEGER NULL REFERENCES bolgeler(id) ON DELETE SET NULL,
    edevlet_demo_mu BOOLEAN NOT NULL DEFAULT FALSE,
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 10. Обращения и жалобы жителей с гражданского портала диспетчеру
CREATE TABLE IF NOT EXISTS vatandas_sikayetleri (
    id SERIAL PRIMARY KEY,
    vatandas_id INTEGER NOT NULL REFERENCES vatandas_hesaplari(id) ON DELETE CASCADE,
    konteyner_id INTEGER NOT NULL REFERENCES konteynerler(id) ON DELETE CASCADE,
    kategori VARCHAR(60) NOT NULL,
    aciklama TEXT NOT NULL DEFAULT '',
    durum VARCHAR(20) NOT NULL DEFAULT 'BEKLIYOR' CHECK (
        durum IN ('BEKLIYOR', 'TETIKLENDI', 'COZULDU', 'REDDEDILDI')
    ),
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. Отчёты водителей о дорожных препятствиях с обязательной фотографией и 3-часовым карантином
CREATE TABLE IF NOT EXISTS engel_bildirimleri (
    id SERIAL PRIMARY KEY,
    konteyner_id INTEGER NOT NULL REFERENCES konteynerler(id) ON DELETE CASCADE,
    kamyon_id INTEGER NOT NULL REFERENCES cop_kamyonlari(id) ON DELETE RESTRICT,
    surucu_id INTEGER NULL REFERENCES surucu_hesaplari(id) ON DELETE SET NULL,
    neden_kodu VARCHAR(50) NOT NULL,
    aciklama TEXT NOT NULL DEFAULT '',
    fotograf_yolu TEXT NOT NULL CHECK (length(btrim(fotograf_yolu)) > 0),
    bildirim_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    bitis_zamani TIMESTAMPTZ NOT NULL,
    aktif_mi BOOLEAN NOT NULL DEFAULT TRUE
);

-- Идемпотентное добавление перекрёстного внешнего ключа от контейнера к активному препятствию
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'fk_konteynerler_aktif_engel'
    ) THEN
        ALTER TABLE konteynerler
            ADD CONSTRAINT fk_konteynerler_aktif_engel
            FOREIGN KEY (aktif_engel_id)
            REFERENCES engel_bildirimleri(id)
            ON DELETE SET NULL;
    END IF;
END $$;

-- 12. Версионные планы маршрутов мусоровозов с геометрией улиц OSRM в формате JSONB
CREATE TABLE IF NOT EXISTS rota_planlari (
    id SERIAL PRIMARY KEY,
    kamyon_id INTEGER NOT NULL REFERENCES cop_kamyonlari(id) ON DELETE CASCADE,
    bolge_id INTEGER NOT NULL REFERENCES bolgeler(id) ON DELETE RESTRICT,
    plan_versiyonu INTEGER NOT NULL DEFAULT 1 CHECK (plan_versiyonu >= 1),
    tetik_nedeni VARCHAR(120) NOT NULL DEFAULT 'VARDIYA_BASLANGICI',
    durum VARCHAR(30) NOT NULL DEFAULT 'ONAY_BEKLIYOR' CHECK (
        durum IN ('ONAY_BEKLIYOR', 'AKTIF', 'ZAMAN_ASIMI_DEVREDILDI', 'IPTAL_EDILDI', 'TAMAMLANDI')
    ),
    onay_son_zamani TIMESTAMPTZ NULL,
    toplam_mesafe_m DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (toplam_mesafe_m >= 0.0),
    tahmini_sure_sn DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (tahmini_sure_sn >= 0.0),
    cizgi_geojson JSONB NOT NULL DEFAULT '{}'::jsonb,
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 13. Упорядоченные остановки маршрутного плана (депо, контейнеры, полигон Kaman Köyü, возврат в депо)
CREATE TABLE IF NOT EXISTS rota_duraklari (
    id SERIAL PRIMARY KEY,
    rota_plani_id INTEGER NOT NULL REFERENCES rota_planlari(id) ON DELETE CASCADE,
    sira_no INTEGER NOT NULL CHECK (sira_no >= 0),
    durak_tipi VARCHAR(25) NOT NULL CHECK (
        durak_tipi IN ('DEPO_CIKIS', 'KONTEYNER', 'BERTARAF_TESISI', 'DEPO_DONUS')
    ),
    konteyner_id INTEGER NULL REFERENCES konteynerler(id) ON DELETE SET NULL,
    sabitlendi_mi BOOLEAN NOT NULL DEFAULT FALSE,
    enlem DOUBLE PRECISION NOT NULL CHECK (enlem BETWEEN -90.0 AND 90.0),
    boylam DOUBLE PRECISION NOT NULL CHECK (boylam BETWEEN -180.0 AND 180.0),
    beklenen_yuk_m3 DOUBLE PRECISION NOT NULL DEFAULT 0.0 CHECK (beklenen_yuk_m3 >= 0.0),
    durum VARCHAR(20) NOT NULL DEFAULT 'BEKLIYOR' CHECK (
        durum IN ('BEKLIYOR', 'TAMAMLANDI', 'ENGEL_ATLANDI')
    ),
    tamamlanma_zamani TIMESTAMPTZ NULL,
    CONSTRAINT uq_rota_durak_sirasi UNIQUE (rota_plani_id, sira_no),
    CONSTRAINT chk_konteyner_durak_tutarliligi CHECK (
        (durak_tipi = 'KONTEYNER' AND konteyner_id IS NOT NULL)
        OR (durak_tipi <> 'KONTEYNER' AND konteyner_id IS NULL)
    )
);

-- 14. Системный журнал событий, триггеров и переназначений для панели диспетчера
CREATE TABLE IF NOT EXISTS sistem_olaylari (
    id BIGSERIAL PRIMARY KEY,
    bolge_id INTEGER NULL REFERENCES bolgeler(id) ON DELETE SET NULL,
    olay_tipi VARCHAR(50) NOT NULL,
    seviye VARCHAR(20) NOT NULL DEFAULT 'BILGI' CHECK (
        seviye IN ('BILGI', 'UYARI', 'KRITIK', 'HATA')
    ),
    mesaj TEXT NOT NULL,
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 15. Результаты серийных научных экспериментов (Batch-сравнение статики против динамики PyVRP)
CREATE TABLE IF NOT EXISTS simulasyon_deneyleri (
    id SERIAL PRIMARY KEY,
    senaryo_adi VARCHAR(120) NOT NULL,
    gun_sayisi INTEGER NOT NULL CHECK (gun_sayisi >= 1),
    atik_uretim_seviyesi VARCHAR(30) NOT NULL,
    yontem VARCHAR(20) NOT NULL CHECK (yontem IN ('STATIK', 'DINAMIK')),
    toplam_mesafe_km DOUBLE PRECISION NOT NULL CHECK (toplam_mesafe_km >= 0.0),
    sefer_sayisi INTEGER NOT NULL CHECK (sefer_sayisi >= 0),
    ortalama_kasa_doluluk_yuzdesi DOUBLE PRECISION NOT NULL CHECK (
        ortalama_kasa_doluluk_yuzdesi >= 0.0 AND ortalama_kasa_doluluk_yuzdesi <= 100.0
    ),
    toplam_sure_saat DOUBLE PRECISION NOT NULL CHECK (toplam_sure_saat >= 0.0),
    toplam_toplanan_hacim_m3 DOUBLE PRECISION NOT NULL CHECK (toplam_toplanan_hacim_m3 >= 0.0),
    olusturulma_zamani TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =========================================================================================
-- Индексы для быстрых выборок реального времени, фильтрации по районам и защиты целостности
-- =========================================================================================

-- В каждый момент времени к одному мусоровозу может быть привязан не более одного активного водителя
CREATE UNIQUE INDEX IF NOT EXISTS idx_aktif_surucu_kamyon
    ON surucu_hesaplari (atanan_kamyon_id)
    WHERE aktif_mi = TRUE AND atanan_kamyon_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_depolar_bolge_id ON depolar (bolge_id);
CREATE INDEX IF NOT EXISTS idx_cop_kamyonlari_bolge_id ON cop_kamyonlari (bolge_id);
CREATE INDEX IF NOT EXISTS idx_konteynerler_bolge_id ON konteynerler (bolge_id);
CREATE INDEX IF NOT EXISTS idx_konteynerler_doluluk ON konteynerler (bolge_id, doluluk_orani DESC);
CREATE INDEX IF NOT EXISTS idx_telemetri_konteyner_zaman ON telemetri_kayitlari (konteyner_id, kayit_zamani DESC);
CREATE INDEX IF NOT EXISTS idx_sikayetler_durum_zaman ON vatandas_sikayetleri (durum, olusturulma_zamani DESC);
CREATE INDEX IF NOT EXISTS idx_engeller_aktif_bitis ON engel_bildirimleri (aktif_mi, bitis_zamani);
CREATE INDEX IF NOT EXISTS idx_rota_planlari_kamyon_durum ON rota_planlari (kamyon_id, durum);
CREATE INDEX IF NOT EXISTS idx_rota_duraklari_plan_sira ON rota_duraklari (rota_plani_id, sira_no);
CREATE INDEX IF NOT EXISTS idx_sistem_olaylari_zaman ON sistem_olaylari (olusturulma_zamani DESC);
