# fcc-monitor

[![CI](https://github.com/xtrayssss/fcc-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/xtrayssss/fcc-monitor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](pyproject.toml)

[English](README.md) | Русский

Лёгкий мониторинг запросов **Free Claude Code (FCC)**: сколько шёл ответ, сколько токенов в
секунду, какая модель реально ответила и с какой попытки, почему были переходы на fallback.

Без зависимостей и только чтение: пакет разбирает то, что FCC и Claude Code уже пишут на диск.
Ничего в FCC не патчится, поэтому обновления FCC не ломают сбор данных.

```
22:14:03     21.6s  OK    1/1     769t    35.7t/s  samp/deepseek-v4.1-flash-1017
22:15:34     34.8s  OK    1/1      93t     2.7t/s  samp/deepseek-v4.1-flash-1017
22:15:41     44.2s  OK    2/6       -          -  100milionseek/deepseek-v4.1-flash-free
                                            1. polza/deepseek/deepseek-v4.1-flash-1017 -> 402 permission
```

| колонка | значение |
|---|---|
| `22:15:41` | время завершения запроса (локальное) |
| `44.2s` | полная длительность, включая провалившиеся попытки |
| `OK / ERR / CXL` | итог: успех / ошибка / отменён клиентом |
| `2/6` | сработала 2-я модель из 6 кандидатов fallback-цепочки |
| `769t 35.7t/s` | выходных токенов / скорость |
| `100milionseek/…` | модель, которая фактически ответила |
| `1. … -> 402 permission` | отказ предыдущей модели: HTTP-код и тип сбоя |

## Откуда данные

- `~/.fcc/logs/server.log` — FCC пишет `request.completed` (`duration_ms`, `model`, `provider_id`,
  `outcome`, `status_code`) и строку `Model fallback: … from= to= candidate=N/M failure_kind= status_code=`
  на каждый переход.
- `~/.claude/projects/**/*.jsonl` — транскрипты Claude Code. FCC отдаёт свой `request-id` в заголовке
  ответа, Claude Code сохраняет его как `requestId`, а в сообщении ассистента есть `usage.output_tokens`.

`-` в колонке токенов значит, что usage взять негде: служебные/фоновые запросы, отменённые
запросы и клиенты не из Claude Code (Telegram, codex и т.п.) не пишут assistant-сообщение
в транскрипт.

## Установка

```bash
git clone https://github.com/xtrayssss/fcc-monitor.git
cd fcc-monitor
pip install --user -e .    # исходники остаются в папке репозитория
# или: pip install .
```

После установки пакет доступен из любой папки:
- `python -m fcc_monitor` (или `py -m fcc_monitor` на Windows);
- консольная команда `fcc-monitor` (если каталог скриптов Python есть в `PATH`; иначе pip
  предупреждает, как добавить его в `PATH`).

FCC обновляет только свою папку `~/.fcc` и до репозитория не дотрагивается.

## Запуск

```bash
python -m fcc_monitor                 # последние 20 запросов
python -m fcc_monitor -n 50           # последние 50
python -m fcc_monitor --watch         # последние 20, затем следить за новыми
python -m fcc_monitor --selftest      # самопроверка парсера
python -m fcc_monitor --log path/to/server.log
```

## Statusline в Claude Code (последний запрос и средняя скорость модели)

Один раз добавьте в `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "python -m fcc_monitor --statusline"
}
```

В футере Claude Code появится строка последнего завершённого запроса:

```
22:15:41  44.2s  OK 2/6  93t  2.7t/s  avg 48.0t/s (12)  100milionseek/deepseek-v4.1-flash-free
```

- `2.7t/s` — скорость этого запроса (с учётом провалившихся попыток);
- `avg 48.0t/s (12)` — взвешенное среднее (`Σ токенов / Σ времени`) для **этой же модели**
  (`provider_id/model`) по последним 12 успешным ответам без fallback-хопов; в скобках размер
  выборки. Модели не смешиваются: если fallback переключился на другую модель, рядом сразу её
  среднее. При выборке меньше 2 ответов среднее не показывается.
- `--avg model` (по умолчанию) — среднее по модели последнего запроса, `--avg all` — по всем
  моделям, `--avg off` — без среднего; `-n 10` задаёт размер окна выборки (по умолчанию 20).

Токены берутся из транскрипта текущей сессии (`transcript_path` приходит в stdin статуслайна),
поэтому всё вызывается быстро (~0.1 с): читается только хвост лога (2 МБ) и транскрипта (4 МБ).
Ничего набирать в чат не нужно, и в контекст модели статуслайн не попадает.

Полная история с цепочками fallback доступна в отдельном терминале:
`python -m fcc_monitor --watch` (или разовый список `python -m fcc_monitor -n 50`).

## Как модуль

```python
from fcc_monitor import read_log, UsageMap, render, show

done, chain = read_log()          # request_id -> запись / цепочка fallback
usage = UsageMap()
usage.refresh()                   # request_id -> output_tokens

rec = list(done.values())[-1]
print(rec["model"], rec["duration_ms"], rec["outcome"])
print(*render(rec, chain, usage.out), sep="\n")   # готовые строки отчёта
show(rec, chain, usage.out)                       # то же, но печатает
```

Live-режим:

```python
from fcc_monitor import DEFAULT_LOG, UsageMap, follow, read_log

done, chain = read_log()
usage = UsageMap()
usage.refresh()
follow(DEFAULT_LOG, done, chain, usage)   # блокирующий цикл, опрос раз в секунду
```

## Ограничения

- Строка fallback парсится по человекочитаемому тексту (`Model fallback: …`), а не по стабильной
  схеме. Крупное обновление FCC может её изменить — тогда пропадёт только цепочка, время и модель
  продолжат работать.
- Скорость делится на полное время запроса, включая провалившиеся попытки и очередь, поэтому для
  fallback-запросов t/s занижен.
- Учитываются только выходные токены (`output_tokens`).
- Ретраи внутри одного провайдера (admission, `max_attempts`) в лог FCC не попадают.
- Среднее в статуслайне берёт токены из транскрипта текущей сессии Claude Code; запросы из других
  сессий и клиентов в среднее не попадают.

## Лицензия

[MIT](LICENSE)
