# BIM MCP Server — прототип агентного BIM-взаимодействия

Реализация ТЗ из документа «Техническое задание: прототип MCP-сервера для
агентного BIM-взаимодействия» (этапы 1–3).

Архитектура следует исправленной модели из ТЗ: **LLM не «передаёт управление»
серверу** — LLM-клиент вызывает инструменты MCP-сервера, сервер является
детерминированным слоем доступа к BIM-данным (IFC через IfcOpenShell), а
итоговый документ формирует LLM на основе структурированных JSON-ответов.

```
[Документ с требованием]
        │
        ▼
[LLM-клиент (Claude Desktop / Cursor / z-ai агент)]
        │  MCP (JSON-RPC 2.0, STDIO)
        ▼
[bim_server.py] ──► [backend.py: IfcOpenShellBackend] ──► [IFC-модель]
        │
        ▼
[Структурированный JSON-ответ: конверт + метаданные + units]
        │
        ▼
[LLM формирует итоговый документ]
```

## Состав пакета

```
bim-mcp/
├── CONTRACT.md            # контракт: инструменты + схема JSON-ответов
├── README.md              # этот файл
├── server/
│   ├── bim_server.py      # MCP-сервер (FastMCP, STDIO): 8 tools + 2 prompts
│   └── backend.py         # адаптер IfcOpenShell (контракт, без знания MCP)
├── data/
│   ├── make_demo_model.py # генератор демо-модели (IFC4, мм)
│   └── demo_building.ifc  # демо-модель: 3 этажа, 24 помещения, 27 стен
├── demo/
│   ├── test_mcp_server.py # интеграционные тесты MCP (22 проверки)
│   ├── e2e_agent.mjs      # сквозной сценарий этапа 2 (LLM-агент + tool-calls)
│   ├── verify_schedule.py # автосверка ведомости с эталоном IFC
│   ├── demo_script_mcp.mjs# демо этапа 3 (LLM генерирует скрипт, run_script)
│   └── requirement_floor3.txt  # входной документ с требованием
├── results/               # артефакты прогонов (см. ниже)
├── export/                # PNG-планы этажей (export_view)
└── sandbox/               # изолированные копии для run_script
```

## Зависимости

- Python 3.10+; пакеты: `ifcopenshell==0.9.*`, `mcp` (FastMCP), `matplotlib`
- Node.js (только для демо-агентов): доступ к `z-ai-web-dev-sdk`
- Демо-агенты используют SDK по пути
  `/home/z/.bun/install/global/node_modules/z-ai-web-dev-sdk` — при переносе
  замените путь импорта в `demo/*.mjs` на ваш.

```bash
pip install ifcopenshell mcp matplotlib
```

## Запуск MCP-сервера

Read-only (этапы 1–2):

```bash
cd bim-mcp
python3 server/bim_server.py
# или с явными путями:
BIM_MCP_MODELS_DIR=./data python3 server/bim_server.py
```

С разрешением Script-MCP (этап 3, write только в изолированную копию):

```bash
BIM_MCP_ALLOW_WRITE=1 python3 server/bim_server.py
```

Переменные окружения: `BIM_MCP_MODELS_DIR` (каталог моделей, по умолчанию
`../data`), `BIM_MCP_EXPORT_DIR` (`../export`), `BIM_MCP_SANDBOX_DIR`
(`../sandbox`), `BIM_MCP_ALLOW_WRITE` (0/1).

## Подключение к Claude Desktop

`claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`,
Windows: `%APPDATA%\Claude\`):

```json
{
  "mcpServers": {
    "bim-mcp": {
      "command": "python3",
      "args": ["/abs/path/to/bim-mcp/server/bim_server.py"],
      "env": {
        "BIM_MCP_MODELS_DIR": "/abs/path/to/bim-mcp/data",
        "BIM_MCP_EXPORT_DIR": "/abs/path/to/bim-mcp/export",
        "BIM_MCP_SANDBOX_DIR": "/abs/path/to/bim-mcp/sandbox",
        "BIM_MCP_ALLOW_WRITE": "0"
      }
    }
  }
}
```

После перезапуска Claude Desktop инструменты появятся в списке; проверьте:
«Какие BIM-модели доступны?» → `list_models`; «Сколько помещений на этаже 3?»
→ агент сам вызовет `get_model_info` → `calculate_quantities`.

Для Cursor: `.cursor/mcp.json` с тем же содержимым.

## Инструменты (кратко; полностью — CONTRACT.md)

| Инструмент | Тип | Назначение |
|---|---|---|
| `list_models` | Read | модели в каталоге |
| `get_model_info` | Read | схема, единицы, счётчики классов, этажи |
| `get_spatial_structure` | Read | дерево проект→здание→этаж→помещение |
| `query_elements` | Read | поиск по классу/имени/этажу/типу |
| `get_element_properties` | Read | Pset + Qto элемента |
| `calculate_quantities` | Read | суммы площадей/объёмов/длин из Qto |
| `export_view` | Read | план этажа в PNG |
| `run_script` | Write (изолированно) | Script-MCP: скрипт в копии + diff + лог |

Все ответы — единый JSON-конверт: `{tool, model, generated_at, schema, units,
params, data, count, notes}`; единицы нормализованы (м, м², м³), ключи несут
суффиксы единиц. Безопасность: read-only по умолчанию; `run_script` требует
`BIM_MCP_ALLOW_WRITE=1`, работает только в копии (`sandbox/<run_id>/`),
таймаут 20–60 с, оригинал не открывается на запись (проверено md5).

## Тесты и демо

```bash
# 1. Интеграционные тесты MCP-сервера (22 проверки, ~1 мин)
python3 demo/test_mcp_server.py

# 2. Сквозной сценарий этапа 2: требование → LLM-агент → ведомость
node demo/e2e_agent.mjs

# 3. Автосверка ведомости с эталоном из IFC
python3 demo/verify_schedule.py

# 4. Демо этапа 3: LLM генерирует скрипт создания стены
BIM_MCP_ALLOW_WRITE=1 node demo/demo_script_mcp.mjs
```

## Результаты прогонов (фиксация критериев ТЗ)

| Этап | Критерий готовности (ТЗ) | Результат |
|---|---|---|
| 1 | LLM отвечает «сколько помещений на этаже 3» без ручного вмешательства | ✅ e2e-агент: 4 вызова (list_models → get_model_info → get_spatial_structure → calculate_quantities), ответ 8 помещений |
| 2 | Документ сформирован на реальных данных, не галлюцинациях | ✅ ведомость этажа 3: 29/29 контрольных сверок с эталоном (площадь 214.88 м², объём 709.10 м³) |
| 3 | LLM создаёт элемент в копии; diff показывает изменения | ✅ LLM-скрипт создал «Стена от LLM» в изолированной копии; diff: +18 сущностей (IFCWALL в деталях); md5 оригинала не изменился |

Артефакты: `results/result_schedule.md` (ведомость LLM),
`results/tool_calls_log.json` (журнал вызовов), `results/verification.txt`
(сверка), `results/script_mcp_demo.md` (этап 3), `export/этаж_N_plan.png`
(планы). Логи полного прогона — `results/e2e_session_log.txt`.

## Что прототип доказывает и чего не доказывает

Доказывает: MCP-архитектура позволяет LLM получать достоверные BIM-данные
через стандартизированный интерфейс и формировать на их основе документы;
разделение «LLM-интерпретация / MCP-доступ к данным» работает и проверяется
автоматически (сверка с эталоном, изоляция записи, diff).

Не доказывает: автоматизацию проектирования, замену BIM-специалиста,
надёжную запись в промышленную модель. Write — только в изолированную копию
с evidence (лог, diff, путь к копии) и подтверждением.

## Известные ограничения

- `run_script` исполняет код LLM в subprocess без сетевой изоляции песочницы
  ОС (только изоляция копией + таймаут); для продакшена — контейнер/gVisor.
- Демо-модель синтетическая (генератор `data/make_demo_model.py`); двери и
  окна имеют размещение и количества, но не вырезают проёмы в стенах.
- IFC-бэкенд единственный; Revit-адаптер (этап 4) не реализован — по контракту
  `backend.py` это точка расширения.
