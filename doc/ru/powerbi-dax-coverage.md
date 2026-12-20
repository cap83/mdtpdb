# Покрытие DAX в Power BI DirectQuery

Это ручной отчёт о проверке DAX-запросов в локальном Analysis Services, который
запускает Power BI Desktop. Харнесс подключается к локальному инстансу, а не к
MDTPDB; его описание находится в [`tools/powerbi/README.md`](../../tools/powerbi/README.md).
Общая матрица инструментов: [Совместимость инструментов](tool-compatibility.md).

Проверка выполнена 2026-12-20 в Power BI Desktop 2.161.851.0 на модели
`bigdata`, таблица `public products_dim`, MDTPDB 0.5.1.

## Что говорит документация Microsoft

Единого актуального списка «какая DAX-функция поддерживается/сворачивается для
каждого коннектора» нет. Есть следующие документы:

- [DirectQuery in Power BI](https://learn.microsoft.com/en-us/power-bi/connect-data/desktop-directquery-about):
  ограничения DirectQuery, в том числе вычисляемые столбцы только из
  сворачиваемых row-level выражений, а некоторые текстовые фильтры, фильтры по
  мерам и Top N могут добавлять запросы или снижать производительность. В
  разделе PostgreSQL сказано избегать функций, которые ломают folding.
- [DirectQuery mode in tabular models](https://learn.microsoft.com/en-us/analysis-services/tabular-models/directquery-mode-ssas-tabular?view=sql-analysis-services-2025):
  все DAX-функции поддерживаются для DirectQuery-моделей, но не для всех типов
  формул; формулы, которые нельзя преобразовать в SQL, дают ошибки
  валидации. Меры поддерживаются.
- [DAX Formula Compatibility in DirectQuery Mode (SSAS 2016)](https://raw.githubusercontent.com/MicrosoftDocs/sql-docs/00c86bb4211d530b0a3b3f6ca18736e335cfe7cf/docs/analysis-services/tabular-models/dax-formula-compatibility-in-directquery-mode-ssas-2016.md):
  устаревшая страница с явными списками optimized/non-optimized функций. Это
  полезная база, но она не специфична для PostgreSQL-коннектора Power BI.

Вывод: реальную поддержку функции нужно проверять на конкретном коннекторе и
конкретной форме запроса.

## Как трактуются результаты

Харнесс отправляет `EVALUATE`-запросы в локальный SSAS и записывает:

- `PASS` — Power BI вернул результат;
- `CLIENT-FOLD` — Power BI не свёл выражение в SQL (`Expression.Error` /
  «couldn't fold»); запрос до MDTPDB не дошёл. Это ограничение Power BI, а не
  ошибка MDTPDB;
- `SERVER-FAIL` — запрос дошёл до MDTPDB и сервер вернул ошибку
  (`DataSource.Error` / PostgreSQL error);
- `KNOWN` — кейс заранее помечен как ожидаемая ошибка Power BI. В этом прогоне
  все такие ошибки оказались client-fold.

В текущем прогоне выполнено 69 кейсов: 59 PASS,
8 CLIENT-FOLD и
2 SERVER-FAIL.

Power BI не свернул следующие функции в этих формах запросов:

`DATEDIFF`, `CONTAINSSTRING`, `ROUNDDOWN`, `HOUR`, `MINUTE`, `SECOND`, `WEEKNUM`,
`DATEVALUE`.

Дошли до MDTPDB и упали там:

`ABS`, `ROUNDUP` — ошибка `table 'bigdata.public.products_dim' not found`
(планирование DataFusion). Это серверные ошибки, их нужно разбирать отдельно.
Оба сгенерированных SQL содержат алиас `"$Table"`; повтор того же SQL через
psycopg тоже падает, то есть это не проблема DAX folding.

## Покрытие по категориям

| Категория | PASS | CLIENT-FOLD | SERVER-FAIL | Other FAIL |
| --- | ---: | ---: | ---: | ---: |
| Aggregation | 10 | 0 | 0 | 0 |
| Date and time | 6 | 6 | 0 | 0 |
| Filter | 9 | 0 | 0 | 0 |
| Logical | 6 | 0 | 0 | 0 |
| Math and trigonometry | 8 | 1 | 2 | 0 |
| Statistical | 2 | 0 | 0 | 0 |
| Table manipulation | 5 | 0 | 0 | 0 |
| Text | 9 | 1 | 0 | 0 |
| Time intelligence | 4 | 0 | 0 | 0 |

## Проверенные кейсы

| Категория | Функция | Кейс | Результат |
| --- | --- | --- | --- |
| Aggregation | SUM | SUM | PASS |
| Aggregation | AVERAGE | AVERAGE | PASS |
| Aggregation | MIN | MIN | PASS |
| Aggregation | MAX | MAX | PASS |
| Aggregation | COUNTROWS | COUNTROWS | PASS |
| Aggregation | DISTINCTCOUNT | DISTINCTCOUNT | PASS |
| Aggregation | COUNT | COUNT | PASS |
| Aggregation | COUNTA | COUNTA | PASS |
| Aggregation | SUMX | SUMX | PASS |
| Aggregation | MAXX | MAXX | PASS |
| Math and trigonometry | DIVIDE | DIVIDE | PASS |
| Math and trigonometry | ROUND | ROUND | PASS |
| Date and time | YEAR | YEAR | PASS |
| Date and time | MONTH | MONTH | PASS |
| Date and time | QUARTER | QUARTER | PASS |
| Date and time | WEEKDAY | WEEKDAY | PASS |
| Date and time | DAY | DAY | PASS |
| Date and time | DATE | DATE | PASS |
| Time intelligence | DATEADD | DATEADD | PASS |
| Time intelligence | TOTALYTD | TOTALYTD | PASS |
| Time intelligence | SAMEPERIODLASTYEAR | SAMEPERIODLASTYEAR | PASS |
| Time intelligence | PARALLELPERIOD | PARALLELPERIOD | PASS |
| Filter | CALCULATE | CALCULATE_EQUALS | PASS |
| Filter | CALCULATE | CALCULATE_IN | PASS |
| Filter | FILTER | FILTER | PASS |
| Filter | ALL | ALL | PASS |
| Table manipulation | SUMMARIZE | SUMMARIZE | PASS |
| Table manipulation | SUMMARIZECOLUMNS | SUMMARIZECOLUMNS | PASS |
| Table manipulation | SELECTCOLUMNS | SELECTCOLUMNS | PASS |
| Table manipulation | ADDCOLUMNS | ADDCOLUMNS | PASS |
| Table manipulation | TOPN | TOPN | PASS |
| Text | UPPER | UPPER | PASS |
| Text | LEFT | LEFT | PASS |
| Text | LEN | LEN | PASS |
| Text | CONCATENATE | CONCATENATE | PASS |
| Logical | IF | IF | PASS |
| Date and time | DATEDIFF | DATEDIFF_known_unfoldable | CLIENT-FOLD |
| Text | CONTAINSSTRING | CONTAINSSTRING_known_unfoldable | CLIENT-FOLD |
| Math and trigonometry | POWER | POWER | PASS |
| Math and trigonometry | SQRT | SQRT | PASS |
| Math and trigonometry | INT | INT | PASS |
| Math and trigonometry | MOD | MOD | PASS |
| Math and trigonometry | TRUNC | TRUNC | PASS |
| Math and trigonometry | SIGN | SIGN | PASS |
| Math and trigonometry | ROUNDDOWN | ROUNDDOWN_known_unfoldable | CLIENT-FOLD |
| Math and trigonometry | ROUNDUP | ROUNDUP_server_failure | SERVER-FAIL |
| Math and trigonometry | ABS | ABS_server_failure | SERVER-FAIL |
| Text | EXACT | EXACT | PASS |
| Text | LOWER | LOWER | PASS |
| Text | MID | MID | PASS |
| Text | RIGHT | RIGHT | PASS |
| Text | TRIM | TRIM | PASS |
| Date and time | HOUR | HOUR_known_unfoldable | CLIENT-FOLD |
| Date and time | MINUTE | MINUTE_known_unfoldable | CLIENT-FOLD |
| Date and time | SECOND | SECOND_known_unfoldable | CLIENT-FOLD |
| Date and time | WEEKNUM | WEEKNUM_known_unfoldable | CLIENT-FOLD |
| Date and time | DATEVALUE | DATEVALUE_known_unfoldable | CLIENT-FOLD |
| Logical | AND | AND | PASS |
| Logical | OR | OR | PASS |
| Logical | NOT | NOT | PASS |
| Logical | SWITCH | SWITCH | PASS |
| Logical | ISBLANK | ISBLANK | PASS |
| Filter | ALLEXCEPT | ALLEXCEPT | PASS |
| Filter | KEEPFILTERS | KEEPFILTERS | PASS |
| Filter | VALUES | VALUES | PASS |
| Filter | DISTINCT | DISTINCT | PASS |
| Filter | ALLSELECTED | ALLSELECTED | PASS |
| Statistical | STDEV.P | STDEV.P | PASS |
| Statistical | VAR.P | VAR.P | PASS |

Это начальный рабочий набор, а не утверждение о полном покрытии всех DAX-функций.
Манифест стоит расширять функциями из DAX function reference по мере исправления
и документирования найденных проблем.
