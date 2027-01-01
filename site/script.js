/* ModiTopDB project site — language switch and copy buttons. No dependencies. */
(function () {
  "use strict";

  var I18N = {
    en: {
      "meta.title": "ModiTopDB — OLAP DBMS on DuckDB with managed Parquet storage",
      "meta.description": "ModiTopDB is an open-source OLAP DBMS on the DuckDB engine with managed Parquet storage, PostgreSQL wire compatibility and Arrow Flight SQL.",
      "skip": "Skip to content",
      "nav.label": "Main navigation",
      "nav.features": "Features",
      "nav.quickstart": "Quick start",
      "nav.tools": "Tools",
      "nav.docs": "Docs",
      "lang.label": "Language",
      "hero.badge": "Open source · Apache-2.0 · Beta",
      "hero.title": "Analytical SQL on DuckDB, with managed Parquet storage.",
      "hero.lead": "ModiTopDB is a multi-database OLAP DBMS: DuckDB executes the queries, Parquet folders hold the data, and PostgreSQL wire plus Arrow Flight SQL connect the tools you already use.",
      "hero.cta.primary": "Quick start",
      "hero.cta.secondary": "View on GitHub",
      "hero.alt": "ModiTopDB mascot: elephants and ducks at a temple pond",
      "stats.duckdb": "Vectorized query engine",
      "stats.parquet": "Managed columnar storage",
      "stats.pg": "psql, DBeaver, JDBC, BI clients",
      "stats.flight": "Native columnar SQL",
      "features.title": "What you get",
      "features.lead": "A query engine, a storage layer and a compatibility layer working as one database.",
      "features.engine.title": "Fast OLAP on DuckDB",
      "features.engine.text": "DuckDB\u2019s vectorized, columnar engine handles scans, filters, joins and aggregations. Each session runs in its own process with temporary tables, limits and cancellation.",
      "features.storage.title": "Managed Parquet storage",
      "features.storage.text": "Table data lives in folders of Parquet files, not in one embedded database file. The catalog tracks databases, schemas, tables, views, grants and file manifests; compaction, retention and session policies work on top.",
      "features.wire.title": "PostgreSQL wire compatibility",
      "features.wire.text": "MDTP emulates the PostgreSQL catalog at the wire level, so psql, DBeaver, BI clients and PostgreSQL drivers connect the usual way.",
      "features.flight.title": "Arrow Flight and Flight SQL",
      "features.flight.text": "The Flight endpoint is the primary programmatic interface: standard Flight SQL for columnar queries and bulk ingest, a typed protobuf control API and mdp.* system views.",
      "features.sql.title": "SQL dialect",
      "features.sql.text": "SELECT follows DuckDB SQL. DML adds partition-aware and async semantics, and the permission model mirrors PostgreSQL: roles, GRANT/REVOKE, ownership and default privileges.",
      "features.types.title": "Full type system",
      "features.types.text": "Every built-in DuckDB type, including HUGEINT, BIGNUM/VARINT, TIMETZ, INTERVAL, BIT, UNION, GEOMETRY, VARIANT, arrays, STRUCT, MAP and named ENUM.",
      "features.integrations.title": "Data-loading integrations",
      "features.integrations.text": "Dedicated clients for Python, Apache Airflow, Apache Spark and Kafka Connect load through the Arrow Flight API.",
      "features.catalog.title": "Catalog, isolation and access control",
      "features.catalog.text": "Multiple databases and schemas over one managed data root, with users, roles, grants, default privileges, session lifecycle and per-session engine isolation.",
      "builton.label": "Built on mature components",
      "quick.title": "Run it in a minute",
      "quick.lead": "The published Docker image contains the server and all dependencies.",
      "quick.note": "The default database is main and the bootstrap user is a superuser. Create unprivileged users with CREATE USER and grant them only what they need.",
      "quick.more": "Full quick start guide",
      "copy.label": "Copy",
      "copy.done": "Copied",
      "copy.aria": "Copy code",
      "tools.title": "Works with your tools",
      "tools.lead": "PostgreSQL wire covers existing clients; Arrow Flight SQL is the native columnar path for queries and bulk loading.",
      "tools.more": "Verified compatibility list",
      "docs.title": "Documentation",
      "docs.lead": "Guides, reference and architecture notes live in the repository.",
      "docs.quickstart": "Quick start",
      "docs.usecases": "Use cases",
      "docs.arch": "Architecture",
      "docs.sqlref": "SQL reference",
      "docs.types": "Type system",
      "docs.partitioning": "Partitioning",
      "docs.dataload": "Data loading",
      "docs.deployment": "Deployment",
      "docs.admin": "Administrator guide",
      "docs.metrics": "Metrics",
      "docs.benchmark": "Benchmark",
      "docs.faq": "FAQ",
      "docs.russian": "Russian documentation",
      "beta.title": "Beta until 1.0",
      "beta.text": "All core functionality is implemented; the project is in final review, testing and documentation cleanup before 1.0. Feedback, bug reports and compatibility findings are welcome.",
      "beta.cta": "Open an issue",
      "footer.tagline": "Originally started as \u201cMade with Duct Tape and Prayers\u201d.",
      "footer.note": "ModiTopDB is the product name; mdtpdb is the identifier in the repository, packages, Docker image and MDTPDB_* environment variables.",
      "footer.releases": "Releases",
      "footer.issues": "Issues",
      "footer.changelog": "Changelog",
      "footer.license": "License",
      "footer.copy": "© ModiTopDB contributors · Apache-2.0",
      "footer.nav": "Project links"
    },
    ru: {
      "meta.title": "ModiTopDB — OLAP СУБД на DuckDB с управляемым Parquet-хранилищем",
      "meta.description": "ModiTopDB — OLAP СУБД с открытым кодом на движке DuckDB с управляемым Parquet-хранилищем, совместимостью с PostgreSQL по протоколу и Arrow Flight SQL.",
      "skip": "Перейти к содержанию",
      "nav.label": "Основная навигация",
      "nav.features": "Возможности",
      "nav.quickstart": "Быстрый старт",
      "nav.tools": "Инструменты",
      "nav.docs": "Документация",
      "lang.label": "Язык",
      "hero.badge": "Открытый код · Apache-2.0 · бета",
      "hero.title": "Аналитический SQL на DuckDB с управляемым Parquet-хранилищем.",
      "hero.lead": "ModiTopDB — многобазная OLAP СУБД: запросы выполняет DuckDB, данные лежат в папках Parquet, а подключиться можно по PostgreSQL-протоколу и Arrow Flight SQL из привычных инструментов.",
      "hero.cta.primary": "Быстрый старт",
      "hero.cta.secondary": "Открыть на GitHub",
      "hero.alt": "Маскот ModiTopDB: слоны и утки у пруда с храмом",
      "stats.duckdb": "Векторный движок запросов",
      "stats.parquet": "Управляемое колоночное хранилище",
      "stats.pg": "psql, DBeaver, JDBC, BI-клиенты",
      "stats.flight": "Нативный колоночный SQL",
      "features.title": "Что вы получаете",
      "features.lead": "Движок запросов, слой хранения и слой совместимости, которые работают как одна база данных.",
      "features.engine.title": "Быстрый OLAP на DuckDB",
      "features.engine.text": "Векторный колоночный движок DuckDB выполняет сканирования, фильтры, соединения и агрегации. Каждая сессия работает в своём процессе с временными таблицами, лимитами и отменой запросов.",
      "features.storage.title": "Управляемое Parquet-хранилище",
      "features.storage.text": "Данные таблиц лежат в папках файлов Parquet, а не в одном встроенном файле базы. Каталог ведёт базы, схемы, таблицы, представления, права и манифесты файлов; поверх него работают компактификация, хранение и политики сессий.",
      "features.wire.title": "Совместимость с PostgreSQL по протоколу",
      "features.wire.text": "MDTP эмулирует каталог PostgreSQL на уровне протокола, поэтому psql, DBeaver, BI-клиенты и драйверы PostgreSQL подключаются привычным образом.",
      "features.flight.title": "Arrow Flight и Flight SQL",
      "features.flight.text": "Flight-эндпоинт — основной программный интерфейс: стандартный Flight SQL для колоночных запросов и массовой загрузки, типизированный protobuf control API и системные представления mdp.*.",
      "features.sql.title": "Диалект SQL",
      "features.sql.text": "SELECT следует DuckDB SQL. DML добавляет партиционно-ориентированную и асинхронную семантику, а модель прав повторяет PostgreSQL: роли, GRANT/REVOKE, владение и права по умолчанию.",
      "features.types.title": "Полная система типов",
      "features.types.text": "Все встроенные типы DuckDB, включая HUGEINT, BIGNUM/VARINT, TIMETZ, INTERVAL, BIT, UNION, GEOMETRY, VARIANT, массивы, STRUCT, MAP и именованные ENUM.",
      "features.integrations.title": "Интеграции для загрузки данных",
      "features.integrations.text": "Отдельные клиенты для Python, Apache Airflow, Apache Spark и Kafka Connect загружают данные через Arrow Flight API.",
      "features.catalog.title": "Каталог, изоляция и доступ",
      "features.catalog.text": "Несколько баз и схем в одном управляемом корне данных: пользователи, роли, права, права по умолчанию, жизненный цикл сессий и изоляция движка по сессиям.",
      "builton.label": "Собрано из зрелых компонентов",
      "quick.title": "Запуск за минуту",
      "quick.lead": "Опубликованный Docker-образ содержит сервер и все зависимости.",
      "quick.note": "База по умолчанию — main, а bootstrap-пользователь является суперпользователем. Создавайте обычных пользователей через CREATE USER и выдавайте им только необходимые права.",
      "quick.more": "Полное руководство по быстрому старту",
      "copy.label": "Копировать",
      "copy.done": "Скопировано",
      "copy.aria": "Скопировать код",
      "tools.title": "Работает с привычными инструментами",
      "tools.lead": "PostgreSQL-протокол обеспечивает совместимость с существующими клиентами; Arrow Flight SQL — нативный колоночный путь для запросов и массовой загрузки.",
      "tools.more": "Проверенный список совместимости",
      "docs.title": "Документация",
      "docs.lead": "Руководства, справочники и заметки об архитектуре лежат в репозитории.",
      "docs.quickstart": "Быстрый старт",
      "docs.usecases": "Сценарии использования",
      "docs.arch": "Архитектура",
      "docs.sqlref": "Справочник по SQL",
      "docs.types": "Система типов",
      "docs.partitioning": "Партиционирование",
      "docs.dataload": "Загрузка данных",
      "docs.deployment": "Развёртывание",
      "docs.admin": "Руководство администратора",
      "docs.metrics": "Метрики",
      "docs.benchmark": "Бенчмарк",
      "docs.faq": "Вопросы и ответы",
      "docs.russian": "Документация на русском",
      "beta.title": "Бета до версии 1.0",
      "beta.text": "Вся основная функциональность реализована; проект проходит финальное ревью, тестирование и чистку документации перед 1.0. Отзывы, сообщения об ошибках и замечания по совместимости приветствуются.",
      "beta.cta": "Открыть issue",
      "footer.tagline": "Начинался как «Made with Duct Tape and Prayers».",
      "footer.note": "ModiTopDB — название продукта; mdtpdb — идентификатор в репозитории, пакетах, Docker-образе и переменных окружения MDTPDB_*.",
      "footer.releases": "Релизы",
      "footer.issues": "Issues",
      "footer.changelog": "Список изменений",
      "footer.license": "Лицензия",
      "footer.copy": "© Участники ModiTopDB · Apache-2.0",
      "footer.nav": "Ссылки проекта"
    }
  };

  var LANGS = ["en", "ru"];
  var STORAGE_KEY = "mdtp-lang";
  var current = "en";

  function t(key) {
    var lang = I18N[current] || I18N.en;
    return Object.prototype.hasOwnProperty.call(lang, key) ? lang[key] : I18N.en[key];
  }

  function applyLang(lang) {
    if (LANGS.indexOf(lang) === -1) lang = "en";
    current = lang;
    document.documentElement.lang = lang;
    document.documentElement.setAttribute("data-lang", lang);

    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      var key = el.getAttribute("data-i18n");
      var value = t(key);
      if (value === undefined) continue;
      var attr = el.getAttribute("data-i18n-attr");
      if (attr) {
        el.setAttribute(attr, value);
      } else {
        el.textContent = value;
      }
    }

    var buttons = document.querySelectorAll(".lang-btn");
    for (var j = 0; j < buttons.length; j++) {
      buttons[j].setAttribute("aria-pressed", String(buttons[j].getAttribute("data-lang") === lang));
    }

    var copyButtons = document.querySelectorAll(".copy-btn");
    for (var k = 0; k < copyButtons.length; k++) {
      copyButtons[k].setAttribute("aria-label", t("copy.aria"));
      if (!copyButtons[k].classList.contains("is-copied")) {
        copyButtons[k].textContent = t("copy.label");
      }
    }
  }

  function detectLang() {
    try {
      var param = new URLSearchParams(window.location.search).get("lang");
      if (param && LANGS.indexOf(param) !== -1) return param;
    } catch (e) {
      /* ignore */
    }
    try {
      var stored = window.localStorage.getItem(STORAGE_KEY);
      if (stored && LANGS.indexOf(stored) !== -1) return stored;
    } catch (e) {
      /* storage can be disabled */
    }
    var nav = (navigator.language || "").toLowerCase();
    return nav.indexOf("ru") === 0 ? "ru" : "en";
  }

  function rememberLang(lang) {
    try {
      window.localStorage.setItem(STORAGE_KEY, lang);
    } catch (e) {
      /* ignore */
    }
    try {
      var url = new URL(window.location.href);
      if (lang === "en") {
        url.searchParams.delete("lang");
      } else {
        url.searchParams.set("lang", lang);
      }
      url.hash = window.location.hash;
      window.history.replaceState(null, "", url.toString());
    } catch (e) {
      /* ignore */
    }
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      try {
        var area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.top = "-1000px";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        var ok = document.execCommand("copy");
        document.body.removeChild(area);
        if (ok) resolve();
        else reject(new Error("copy failed"));
      } catch (err) {
        reject(err);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var langButtons = document.querySelectorAll(".lang-btn");
    for (var i = 0; i < langButtons.length; i++) {
      langButtons[i].addEventListener("click", function () {
        var lang = this.getAttribute("data-lang");
        applyLang(lang);
        rememberLang(lang);
      });
    }

    var copyButtons = document.querySelectorAll(".copy-btn");
    for (var c = 0; c < copyButtons.length; c++) {
      (function (button) {
        button.addEventListener("click", function () {
          var card = button.closest(".code-card");
          var code = card ? card.querySelector("pre code") : null;
          if (!code) return;
          var text = code.textContent.replace(/\s+$/, "");
          copyText(text).then(
            function () {
              button.classList.add("is-copied");
              button.textContent = t("copy.done");
              window.clearTimeout(button.__reset);
              button.__reset = window.setTimeout(function () {
                button.classList.remove("is-copied");
                button.textContent = t("copy.label");
              }, 1600);
            },
            function () {
              /* Clipboard is unavailable: leave the label unchanged. */
            }
          );
        });
      })(copyButtons[c]);
    }

    applyLang(detectLang());
  });
})();
