# fcc-monitor

Лёгкий мониторинг запросов **Free Claude Code (FCC)**: сколько шёл ответ, сколько токенов в секунду,
какая модель реально ответила и с какой попытки, почему были переходы на fallback.

Ничего в FCC не патчится — пакет только читает то, что FCC уже пишет.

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

`-` в колонке токенов значит, что usage взять негде: служебные/фоновые запросы Claude Code,
отменённые запросы и клиенты не из Claude Code (Telegram, codex) не пишут assistant-сообщение
в транскрипт.

## Установка

```bash
pip install --user -e .    # исходники остаются в папке репозитория
pip install .              # обычная установка
```

после перезагрузки ПК пакет остаётся доступным:
- из любой папки через `python -m fcc_monitor` (или `py -m fcc_monitor`);
- консольной командой `fcc-monitor` (если `%APPDATA%\Python\Python312\Scripts` есть в PATH;
  иначе pip предупреждает, как добавить её в PATH).

Если репозиторий отсутствует на диске — клонируйте заново, это приватный репозиторий:

```bash
gh repo clone xtrayssss/fcc-monitor
cd fcc-monitor
pip install --user -e .
```

FCC обновляет только свою папку `~/.fcc`, до репозитория он не дотрагивается.

## Запуск

```bash
python fcc_monitor.py              # последние 20 запросов
python fcc_monitor.py -n 50        # последние 50
python fcc_monitor.py --watch      # последние 20, затем следить за новыми
python fcc_monitor.py --selftest   # самопроверка парсера
python fcc_monitor.py --log path/to/server.log
```

Из любой папки после установки: `python -m fcc_monitor --watch`.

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

- Строка fallback парсится по человекочитаемому тексту (`Model fallback: …`), а не по стабильной схеме.
  Крупное обновление FCC может её изменить — тогда пропадёт только цепочка, время и модель продолжат работать.
- Скорость делится на полное время запроса, включая провалившиеся попытки и очередь, поэтому для
  fallback-запросов t/s занижен.
- Учитываются только выходные токены (`output_tokens`).
- Ретраи внутри одного провайдера (admission, `max_attempts`) в лог FCC не попадают.
