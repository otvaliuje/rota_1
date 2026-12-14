# План реализации проекта «AtıkRota» (Локальный запуск на Windows)

Базовая спецификация: [TZ.md](./TZ.md)

> **Архитектура и среда запуска:**
> - **Архитектурный паттерн:** клиент-серверная система, серверное ядро (`backend/`) — **Модульный слоистый монолит (`Layered Modular Monolith`)** со строгим разделением на 3 слоя (`sunum_katmani` -> `servis_katmani` -> `veri_katmani`) и событийной шиной реального времени (`WebSockets`).
> - **Без ORM (`modeller.py` убран):** все 15 таблиц создаются напрямую чистым файлом `sema.sql` в `PostgreSQL 16`, а запросы из Python выполняются через лёгкий драйвер `psycopg` (`dict_row` — возврат обычных словарей Python).
> - **Локальный запуск на Windows:** в `docker-compose.yml` работают только два готовых образа (`PostgreSQL 16` и `OSRM`), а наш `backend/` запускается напрямую в Windows через локальное окружение `.venv`.

---

## 1. Архитектура системы (Слоистый монолит + локальное окружение)

```mermaid
flowchart TD
    subgraph Clients["Клиенты (Браузер на ноутбуке + Android-планшет по Wi-Fi)"]
        WEB1["/simulasyon\n(Стенд симуляции + Batch)"]
        WEB2["/yonetim\n(Панель диспетчера)"]
        WEB3["/vatandas\n(Гражданский портал WCAG 2.1)"]
        APK["Android Планшет (.apk)\nCapacitor + Leaflet + IndexedDB"]
    end

    subgraph WinVenv["Ноутбук Windows — backend/.venv (Слоистый монолит FastAPI)"]
        subgraph L1["1. Слой представления (sunum_katmani)"]
            API["REST API роутеры\n+ раздача frontend/ и media/"]
            WS["Менеджер WebSockets"]
        end
        subgraph L2["2. Слой бизнес-логики (servis_katmani)"]
            SIM["simulasyon_motoru.py\n(SimulasyonSaati + 4 машины)"]
            VRP["rota_motoru.py\n(PyVRP + Kaman Köyü)"]
            EMU["atik_simulatoru.py + sifreleme.py\n(3B Bitwise + AES-128-CTR)"]
            BATCH["deney.py\n(ProcessPoolExecutor, 7 суток)"]
        end
        subgraph L3["3. Слой данных и интеграций (veri_katmani)"]
            SQL_DB["sema.sql + veritabani.py\n(чистый SQL / psycopg dict_row)"]
            OSRM_C["osrm_istemcisi.py\n(HTTP-клиент к OSRM)"]
        end
        API --> SIM
        API --> BATCH
        WS <--> SIM
        EMU -->|"13-байтовый кадр"| SIM
        SIM --> VRP
        BATCH --> VRP
        SIM --> SQL_DB
        VRP --> OSRM_C
    end

    subgraph DockerBg["Docker Compose (только 2 готовых образа без Dockerfile)"]
        DB[("PostgreSQL 16\n(15 таблиц из sema.sql)")]
        OSRM["Движок OSRM\n(bartin.osm.pbf ~5 МБ)"]
    end

    Clients <-->|"WS + HTTP (порт 8000)"| L1
    SQL_DB <-->|"порт 5432"| DB
    OSRM_C <-->|"порт 5000"| OSRM
```

---

## 2. Целевая файловая структура репозитория

```text
c:\MyProjects\rota\
├── TZ.md                             # Техническое задание
├── PLAN.md                           # Пошаговый план разработки
├── docker-compose.yml                # Только 2 готовых образа: veritabani (Postgres 16) и osrm
├── baslat.ps1                        # PowerShell-скрипт запуска на Windows (поднятие БД/OSRM и старт .venv)
├── .env.example                      # Настройки локального подключения и мастер-ключи
├── harita_verisi/                    # Граф дорог провинции Бартын для движка OSRM
│   ├── bartin_indir_ve_hazirla.py    # Python-скрипт скачивания bartin.osm.pbf и первичной индексации OSRM
│   └── bartin.osm.pbf
├── backend/                          # Серверная часть в локальном окружении Windows (.venv)
│   ├── requirements.txt              # fastapi, uvicorn, psycopg[binary], pyvrp>=0.13.0, cryptography, pyjwt, bcrypt, httpx
│   ├── media/engeller/               # Локальная папка на диске Windows для хранения фото препятствий
│   └── uygulama/
│       ├── ana_uygulama.py           # Точка входа FastAPI (uvicorn --workers 1 --host 0.0.0.0 --port 8000)
│       ├── ayarlar.py                # Константы районов, смен, порогов и ключей
│       ├── sunum_katmani/            # СЛОЙ 1: Представление и транспорт (REST API + WebSockets)
│       │   ├── ws_yoneticisi.py      # Рассылка состояний и разделение GPS / сотового канала планшета
│       │   ├── simulasyon_api.py
│       │   ├── yonetim_api.py
│       │   ├── surucu_api.py
│       │   └── vatandas_api.py
│       ├── servis_katmani/           # СЛОЙ 2: Бизнес-логика и математические движки
│       │   ├── sifreleme.py          # JWT, bcrypt и шифрование телеметрии AES-128-CCM единым ключом sifreleme_anahtari
│       │   ├── atik_simulatoru.py    # 3-байтовая упаковка, 24ч профиль мусора по населению, перенос остатка
│       │   ├── rota_motoru.py        # PyVRP (изоляция районов, Kaman Köyü, буферный горизонт, 3ч карантин)
│       │   ├── simulasyon_motoru.py  # Часы симуляции, движение машин, триггеры, таймер ACK, Online/Offline
│       │   └── deney.py              # Пакетное сравнение Статика vs Динамика + выгрузка CSV
│       └── veri_katmani/             # СЛОЙ 3: Данные и внешние интеграции (чистый SQL + OSRM)
│           ├── sema.sql              # Чистый SQL создания всех 15 таблиц и индексов в PostgreSQL 16
│           ├── veritabani.py         # Подключение и SQL-запросы через psycopg (возврат словарей dict_row)
│           ├── baslangic_verisi.py   # Генерация 250 баков (OSRM nearest), 3 депо, Kaman Köyü, 4 машин, аккаунтов
│           └── osrm_istemcisi.py     # Запросы к OSRM (Table API, Route API с overview=full + турецкие steps)
├── frontend/                         # Автономные веб-интерфейсы (без сборщиков и внешних CDN)
│   ├── static/
│   │   ├── vendor/                   # Локальные копии: leaflet, chart.js, alpine.js, tailwind.min.css
│   │   ├── css/                      # Стили интерфейсов и темы высокой контрастности WCAG 2.1
│   │   └── js/                       # Модули экранов (русские комментарии, турецкие идентификаторы)
│   ├── simulasyon.html               # Режим 1: Стенд симуляции и научный Batch-режим
│   ├── yonetim.html                  # Режим 2: Рабочее место диспетчера
│   └── vatandas.html                 # Режим 4: Гражданский портал (WCAG 2.1 AA + e-Devlet)
└── surucu_uygulamasi/                # Режим 3: Capacitor-проект для сборки Android .apk водителя
    ├── package.json
    ├── capacitor.config.json
    ├── www/                          # Мобильный экран водителя (вход + IP ноутбука, навигатор, Kabul Et, Engel Bildir + фото)
    └── android/                      # Android-проект (usesCleartextTraffic="true", разрешения камеры)
```

---

## 3. Продвижение по фичам (Вертикальные рабочие этапы)

### Фича 1. Фундамент, карта Бартына в `OSRM`, схема `sema.sql` и заселение 250 баков
1. Поднять `docker-compose.yml` (`postgres:16-alpine` и `osrm/osrm-backend`), скачать и проиндексировать дорожный граф провинции Бартын (`bartin_indir_ve_hazirla.py` -> `bartin.osm.pbf`).
2. Создать `backend/.venv`, скачать локальные библиотеки фронтенда в `frontend/static/vendor/`.
3. Написать `veri_katmani/sema.sql` (15 таблиц), `veritabani.py` (`psycopg` без ORM), `osrm_istemcisi.py` и `baslangic_verisi.py` (3 района, 3 депо, полигон `Kaman Köyü`, 4 мусоровоза `13–15 м³`, 250 баков вдоль улиц со стартовым мусором `15–85%`, аккаунты водителей и жителей).
* **Живой результат:** БД заполнена реальными координатами Бартына, матрица `OSRM` работает за миллисекунды.

### Фича 2. Шифрование 3 байт (`sifreleme.py`), симулятор мусора (`atik_simulatoru.py`) и оптимизатор `PyVRP` (`rota_motoru.py`)
1. Реализовать 3-байтовую побитовую упаковку, аутентифицированное шифрование `AES-128-CCM` единым ключом `sifreleme_anahtari` (13-байтовый кадр), 24-часовой профиль мусора по плотности населения и перенос остатка на следующий день.
2. Реализовать `rota_motoru.py` (*Prize-Collecting CVRP* изолированно по каждому району, обязательный заезд на разгрузку в `Kaman Köyü` перед возвратом в депо, буферный горизонт и 3-часовой карантин препятствий).
* **Живой результат:** автотесты шифрования зелёные, `PyVRP` за `< 1 сек` строит маршруты по улицам всех трёх районов Бартына.

### Фича 3. Движок живого времени, триггеры, Batch-эксперименты (`deney.py`) и Стенд `/simulasyon`
1. Реализовать `simulasyon_motoru.py`, `deney.py`, `ws_yoneticisi.py`, `simulasyon_api.py` и страницу `frontend/simulasyon.html`.
2. Подключить управление часами (`0.5x..10x`), движение 4 машин по карте, клик переполнения баков, тумблеры интернета `Çevrimiçi / Çevrimdışı` (с перехватом маршрута в `Merkez`) и вкладку 7-дневного сравнения *Статика vs Динамика* с графиками `Chart.js` и выгрузкой CSV.
* **Живой результат:** открываем в браузере `/simulasyon` и управляем живым городом Бартын.

### Фича 4. Панель диспетчера `/yonetim` и Гражданский портал `/vatandas` (WCAG 2.1 + `e-Devlet`)
1. Реализовать `yonetim_api.py` + `frontend/yonetim.html` (вход без пароля, карта без ускорения времени, уведомления о триггерах, ручной триггер по жалобе жителя `Tetikleyici Oluştur`, карточки препятствий с фото и 3-часовым таймером, добавление/деактивация водителей).
2. Реализовать `vatandas_api.py` + `frontend/vatandas.html` (регистрация/вход + кнопка `e-Devlet ile Giriş Yap`, стандарт WCAG 2.1 AA, просмотр причин задержки без фото и отправка жалоб диспетчеру).
* **Живой результат:** сквозная связка «житель вошёл через `e-Devlet` и отправил жалобу -> диспетчер нажал триггер -> машина поехала к баку».

### Фича 5. Мобильное Android-приложение водителя (`Capacitor` -> `.apk`) и финальная проверка
1. Создать `surucu_api.py` и мобильный экран в `surucu_uygulamasi/www/` (вход + IP ноутбука, навигатор с маркером машины из симуляции, окно триггера **только с кнопкой `Kabul Et`**, кнопка `Toplandı`, форма `Engel Bildir` с **обязательным фото**, офлайн-кэш `IndexedDB`).
2. Собрать `atikrota-surucu.apk` через `@capacitor/android`, добавить скрипт быстрого старта `baslat.ps1` и проверить все сценарии защиты с планшетом по Wi-Fi.
