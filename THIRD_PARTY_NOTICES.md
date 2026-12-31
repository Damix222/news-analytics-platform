# THIRD_PARTY_NOTICES

Сторонние компоненты, сервисы и данные, которые использует проект команды «Стальные алгоритмы»
для кейса «Новостная аналитика» Альфа-Хак 2026.

Таблицы пакетов составлены на основе lock-файлов и метаданных
установленных пакетов (`frontend/node_modules/*/package.json` после `npm ci`,
`importlib.metadata` в чистом venv Python 3.11). Лицензия указана так, как её заявляет сам пакет;
полные тексты лицензий лежат внутри дистрибутивов пакетов. Если пакет не заявляет лицензию,
в таблице стоит «не установлена».

Собственный код проекта не является сторонним компонентом и в этот файл не входит.

## 1. Frontend

### 1.1. Runtime-зависимости (`frontend/package-lock.json`)

Все пакеты lock-файла без флага `dev`. Пакеты `@types/*` попадают сюда как зависимости
`@xyflow/react`, но содержат только типы и в собранный бандл не входят.

<!-- BEGIN GENERATED: frontend-runtime -->
Пакетов без флага `dev` в `frontend/package-lock.json`: **31**.

| Пакет | Версия | Лицензия | Зависимость |
|---|---|---|---|
| `@fontsource-variable/inter` | 5.2.8 | OFL-1.1 | прямая |
| `@types/d3-color` | 3.1.3 | MIT | транзитивная |
| `@types/d3-drag` | 3.0.7 | MIT | транзитивная |
| `@types/d3-interpolate` | 3.0.4 | MIT | транзитивная |
| `@types/d3-selection` | 3.0.12 | MIT | транзитивная |
| `@types/d3-transition` | 3.0.9 | MIT | транзитивная |
| `@types/d3-zoom` | 3.0.9 | MIT | транзитивная |
| `@types/react` | 19.2.18 | MIT | транзитивная |
| `@types/react-dom` | 19.2.7 | MIT | транзитивная |
| `@xyflow/react` | 12.12.0 | MIT | прямая |
| `@xyflow/system` | 0.0.83 | MIT | транзитивная |
| `classcat` | 5.0.5 | MIT | транзитивная |
| `cookie` | 1.1.1 | MIT | транзитивная |
| `csstype` | 3.2.3 | MIT | транзитивная |
| `d3-color` | 3.1.0 | ISC | транзитивная |
| `d3-dispatch` | 3.0.1 | ISC | транзитивная |
| `d3-drag` | 3.0.0 | ISC | транзитивная |
| `d3-ease` | 3.0.1 | BSD-3-Clause | транзитивная |
| `d3-interpolate` | 3.0.1 | ISC | транзитивная |
| `d3-selection` | 3.0.0 | ISC | транзитивная |
| `d3-timer` | 3.0.1 | ISC | транзитивная |
| `d3-transition` | 3.0.1 | ISC | транзитивная |
| `d3-zoom` | 3.0.0 | ISC | транзитивная |
| `react` | 19.2.8 | MIT | прямая |
| `react-dom` | 19.2.8 | MIT | прямая |
| `react-router` | 7.18.4 | MIT | транзитивная |
| `react-router-dom` | 7.18.4 | MIT | прямая |
| `scheduler` | 0.27.0 | MIT | транзитивная |
| `set-cookie-parser` | 2.7.2 | MIT | транзитивная |
| `use-sync-external-store` | 1.7.0 | MIT | транзитивная |
| `zustand` | 4.5.7 | MIT | транзитивная |
<!-- END GENERATED: frontend-runtime -->

### 1.2. Инструменты разработки и тестов

<!-- BEGIN GENERATED: frontend-dev -->
Прямые `devDependencies` (11); всего dev-пакетов в lock-файле с транзитивными: **132**. В production-образ они не попадают.

| Пакет | Версия | Лицензия |
|---|---|---|
| `@testing-library/dom` | 10.4.1 | MIT |
| `@testing-library/jest-dom` | 6.9.1 | MIT |
| `@testing-library/react` | 16.3.0 | MIT |
| `@types/node` | 22.20.4 | MIT |
| `@types/react` | 19.2.18 | MIT |
| `@types/react-dom` | 19.2.7 | MIT |
| `@vitejs/plugin-react` | 6.1.1 | MIT |
| `jsdom` | 28.1.0 | MIT |
| `typescript` | 5.9.3 | Apache-2.0 |
| `vite` | 8.3.2 | MIT |
| `vitest` | 5.0.3 | MIT |
<!-- END GENERATED: frontend-dev -->

### 1.3. Шрифт Inter

- Пакет `@fontsource-variable/inter` 5.2.8, файлы `dist/assets/inter-*.woff2` в сборке frontend.
- Проект: https://github.com/rsms/inter
- Лицензия: SIL Open Font License 1.1. Полный текст с копирайтом приведён в
  [`frontend/THIRD_PARTY_NOTICES.md`](frontend/THIRD_PARTY_NOTICES.md); этот файл копируется
  в frontend-образ как `/usr/share/doc/alfa-frontend/THIRD_PARTY_NOTICES.md`.

## 2. Backend (`backend/requirements.lock`)

Lock-файл содержит и runtime-, и тестовые зависимости (pytest и др.); backend-образ ставит его
целиком. `colorama` ставится только на Windows.

<!-- BEGIN GENERATED: backend -->
Пакетов в `backend/requirements.lock`: **25**.

| Пакет | Версия | Лицензия | Примечание |
|---|---|---|---|
| `annotated-doc` | 0.0.4 | MIT |  |
| `annotated-types` | 0.7.0 | MIT License |  |
| `anyio` | 4.12.1 | MIT |  |
| `certifi` | 2026.1.4 | Mozilla Public License 2.0 (MPL 2.0) |  |
| `click` | 8.3.1 | BSD-3-Clause |  |
| `colorama` | 0.4.6 | BSD License | только `sys_platform == "win32"` |
| `fastapi` | 0.135.1 | MIT |  |
| `h11` | 0.16.0 | MIT License |  |
| `httpcore` | 1.0.9 | BSD-3-Clause |  |
| `httpx` | 0.28.1 | BSD License |  |
| `idna` | 3.11 | BSD-3-Clause |  |
| `iniconfig` | 2.3.0 | MIT |  |
| `packaging` | 26.0 | Apache-2.0 OR BSD-2-Clause |  |
| `pluggy` | 1.6.0 | MIT License |  |
| `pydantic` | 2.12.5 | MIT |  |
| `pydantic-core` | 2.41.5 | MIT |  |
| `Pygments` | 2.19.2 | BSD License |  |
| `pytest` | 9.0.2 | MIT |  |
| `setuptools` | 80.9.0 | MIT |  |
| `starlette` | 0.52.1 | BSD-3-Clause |  |
| `typing-extensions` | 4.15.0 | PSF-2.0 |  |
| `typing-inspection` | 0.4.2 | MIT |  |
| `tzdata` | 2025.2 | Apache-2.0 | База часовых поясов |
| `uvicorn` | 0.41.0 | BSD-3-Clause |  |
| `wheel` | 0.45.1 | MIT License |  |
<!-- END GENERATED: backend -->

Кроме пакетов, backend использует только стандартную библиотеку CPython 3.11
(в том числе `sqlite3` с FTS5 и `urllib` для RSS).

## 3. Docker-образы

Базовые образы закреплены по тегу и digest в Dockerfile. Каждый образ содержит пакеты
дистрибутива (Debian или Alpine) под их собственными лицензиями; их полный перечень здесь
не приводится, его можно получить из образа (раздел 9).

| Образ | Где | Digest | Основной проект и лицензия | Лицензия Dockerfile образа |
|---|---|---|---|---|
| `python:3.11.17-slim-bookworm` | `backend/Dockerfile` | `sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf` | CPython, [PSF License](https://docs.python.org/3/license.html); база Debian 12 bookworm | MIT, [docker-library/python](https://github.com/docker-library/python/blob/master/LICENSE) |
| `node:22.22.0-bookworm-slim` | `frontend/Dockerfile`, стадия сборки | `sha256:dd9d21971ec4395903fa6143c2b9267d048ae01ca6d3ea96f16cb30df6187d94` | Node.js, [MIT и лицензии зависимостей](https://github.com/nodejs/node/blob/main/LICENSE); база Debian 12 bookworm | MIT, [nodejs/docker-node](https://github.com/nodejs/docker-node/blob/main/LICENSE) |
| `nginxinc/nginx-unprivileged:1.30.6-alpine` | `frontend/Dockerfile`, runtime | `sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03` | nginx, [BSD-2-Clause](https://nginx.org/LICENSE); база Alpine Linux | Apache-2.0, [nginx/docker-nginx-unprivileged](https://github.com/nginx/docker-nginx-unprivileged/blob/main/LICENSE) |

Образ `node` используется только для сборки; в итоговый frontend-образ попадают nginx,
статическая сборка (`dist/`) и `frontend/THIRD_PARTY_NOTICES.md`.

## 4. Демонстрация

Локальный анализ работает по правилам. Внешние модели и загрузка RSS по умолчанию отключены.

## 5. Данные

Исходные выгрузки и документы организаторов не входят в эту версию. Все демонстрационные профили, связи и новости вымышлены.

## 6. Интерфейс в стилистике Альфа-Бизнеса

Интеграция с Альфа-Бизнесом смоделирована: frontend — демонстрационный прототип в стилистике
экранов Альфа-Бизнеса, переданных организаторами, а не продукт или кабинет банка
(дисклеймер выводится на каждом экране). Названия «Альфа-Банк» и «Альфа-Бизнес» принадлежат
их правообладателям.

Ассеты банка не используются: логотип заменён текстовой буквой «А», иконки нарисованы командой
(`frontend/src/components/Icon.tsx`), favicon — встроенный SVG-квадрат в `frontend/index.html`,
каталога `frontend/public/` нет. Из внешних ресурсов во frontend есть только шрифт Inter
(раздел 1.3), он поставляется вместе со сборкой, без загрузки со сторонних CDN.

