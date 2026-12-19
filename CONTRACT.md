# Контракт MCP-сервера для агентного BIM-взаимодействия (прототип, этап 1–3)

Версия: 1.0 (реализована в коде, см. `server/`)

Этот документ фиксирует два артефакта, названных в ТЗ как «следующий шаг»:
1. Конкретный набор инструментов MCP.
2. Схему JSON-ответов (единый конверт + метаданные).

Архитектурный принцип (из ТЗ): MCP-интерфейс **отделён** от BIM-API через явный
контракт адаптера (`server/backend.py` → `class IfcOpenShellBackend`). MCP-слой
(`server/bim_server.py`) не знает о IfcOpenShell; адаптер не знает о MCP.
Это позволяет заменить IFC-бэкенд (Revit, Archicad) без изменения сервера.

---

## 1. Разделение ответственности (зафиксировано архитектурой)

| Слой | Файл | Ответственность | Запрещено |
|---|---|---|---|
| MCP-интерфейс | `server/bim_server.py` | Tools/Prompts, JSON Schema, STDIO-транспорт | Знать IfcOpenShell, вызывать LLM |
| Контракт адаптера | `server/backend.py` | Детерминированные операции над BIM-моделью | Бизнес-логика генерации документов |
| BIM-бэкенд | IfcOpenShell 0.9 | Чтение IFC, геометрия, количества | — |

Итоговый документ (ведомость, отчёт) формирует **LLM**, а не сервер. Сервер
гарантирует достоверность и структурированность исходных данных.

---

## 2. Набор инструментов (Tools)

Транспорт: STDIO. Реализация: FastMCP (Python). Все имена — snake_case.

### 2.1. Read-инструменты (этап 1–2 ТЗ)

| # | Инструмент | Назначение | Тип |
|---|---|---|---|
| 1 | `list_models` | Список доступных моделей в каталоге данных (имя, схема, размер) | Read |
| 2 | `get_model_info` | Метаданные модели: схема, единицы (длина/площадь/объём), дисциплины, количество элементов по классам | Read |
| 3 | `get_spatial_structure` | Иерархия «проект → участок → здание → этаж → пространство» с именами, LongName, отметками | Read |
| 4 | `query_elements` | Поиск элементов: по классу IFC, имени (подстрока, регистронезависимо), этажу, типу; лимит | Read |
| 5 | `get_element_properties` | Свойства и количества элемента по GlobalId или #id: все Pset/Qto + контейнер + предопределённый тип | Read |
| 6 | `calculate_quantities` | Подсчёт по фильтру (класс+этаж): количество, суммарная длина/площадь/объём из Qto-наборов | Read |
| 7 | `export_view` | План этажа (PNG): стены/двери/окна/помещения с подписями, возвращается артефакт-путь | Read |

### 2.2. Write-инструмент (этап 3 ТЗ, изолированно)

| # | Инструмент | Назначение | Тип |
|---|---|---|---|
| 8 | `run_script` | Выполнение Python-скрипта LLM в **изолированной копии** IFC; возвращает лог, diff и путь к копии | Write (изолированно) |

### 2.3. Prompts (для демонстрации полноты протокола)

| Prompt | Назначение |
|---|---|
| `bim-rooms-schedule` | Шаблон взаимодействия «запрос ведомости помещений по этажу»: последовательность вызовов и правила оформления |
| `bim-element-lookup` | Шаблон «найди элемент и покажи свойства» |

`Resources` в прототипе опущены (осознанное ограничение: контекст передаётся
через Tools; в продакшене — `ifc://model/<name>` для прямой выдачи фрагментов).

---

## 3. Схема JSON-ответов

### 3.1. Единый конверт (все инструменты возвращают его)

```json
{
  "tool": "query_elements",
  "model": "demo_building.ifc",
  "generated_at": "2026-12-19T09:41:00Z",
  "schema": "IFC4",
  "units": {"length": "MILLIMETRE", "area": "m2", "volume": "m3"},
  "params": {"ifc_class": "IfcSpace", "storey": "Этаж 3"},
  "data": { },
  "count": 5,
  "notes": ["значения площадей — из Qto_SpaceBaseQuantities, м²"]
}
```

- `data` — полезная нагрузка, своя для каждого инструмента (ниже).
- `params` — эхо фактически применённых параметров (воспроизводимость).
- `notes` — предупреждения о неполноте данных (например, «у 2 элементов нет Qto»).
- При ошибке: `{"tool": ..., "error": {"code": "...", "message": "..."}}`.

### 3.2. `data` по инструментам

**list_models** → `{"models": [{"name", "schema", "size_bytes", "modified"}]}`

**get_model_info** →
```json
{
  "project": {"name", "global_id"},
  "units": {"length": "MILLIMETRE", "length_factor_to_si_m": 0.001,
             "area": "m2", "volume": "m3"},
  "counts_by_class": {"IfcWall": 42, "IfcSpace": 33, "IfcDoor": 21, ...},
  "storeys": [{"name", "elevation_m"}],
  "disciplines": ["Architecture"]
}
```

**get_spatial_structure** →
```json
{
  "tree": [{
    "type": "IfcProject", "name": "...", "global_id": "...",
    "children": [{
      "type": "IfcSite", "name": "...", "children": [
        {"type": "IfcBuilding", "children": [
          {"type": "IfcBuildingStorey", "name": "Этаж 1",
           "elevation_m": 0.0, "global_id": "...",
           "children": [{"type": "IfcSpace", "name": "101", "long_name": "Офис",
                          "global_id": "..."}]}
        ]}
      ]
    }]
  }]
}
```

**query_elements** →
```json
{
  "elements": [{
    "global_id": "...", "id": 234, "ifc_class": "IfcSpace",
    "name": "301", "long_name": "Офис", "storey": "Этаж 3",
    "predefined_type": "OFFICE"
  }],
  "total_matched": 5, "returned": 5, "limit_applied": 50
}
```

**get_element_properties** →
```json
{
  "element": {"global_id", "id", "ifc_class", "name", "storey", "predefined_type"},
  "psets": {"Pset_SpaceCommon": {"IsExternal": true}},
  "qtos": {"Qto_SpaceBaseQuantities": {"NetFloorArea": 24.5, "Height": 3.3,
              "NetVolume": 80.85}}
}
```

**calculate_quantities** →
```json
{
  "filter": {"ifc_class": "IfcSpace", "storey": "Этаж 3"},
  "metrics": {
    "count": 7,
    "sum_net_floor_area_m2": 142.5,
    "sum_net_volume_m3": 470.25,
    "sum_height_m": null,
    "by_element": [{"global_id", "name", "net_floor_area_m2", "net_volume_m3"}]
  },
  "coverage": {"elements_with_qto": 7, "elements_total": 7}
}
```

**export_view** →
```json
{
  "image_path": ".../floor_3_plan.png",
  "storey": "Этаж 3", "format": "png",
  "elements_drawn": {"walls": 14, "doors": 6, "windows": 8, "spaces": 7},
  "bbox_m": {"x_min": 0, "y_min": 0, "x_max": 24, "y_max": 14}
}
```

**run_script** (этап 3, Script-MCP) →
```json
{
  "script_id": "run_20261219_094102_ab12",
  "original_model": "demo_building.ifc",
  "copy_path": ".../sandbox/demo_building.ifc",
  "status": "ok" | "error" | "timeout",
  "stdout": "...",
  "stderr": "...",
  "diff": {
    "summary": {"added_entities": 1, "removed_entities": 0, "modified_entities": 0},
    "details": [{"change": "added", "entity": "#123=IfcWall(...)", "reason": "new entity"}]
  },
  "duration_s": 1.42
}
```

### 3.3. Правила единиц

- Длина в IFC хранится в единицах файла (в нашем демо — миллиметры).
- Все ответы сервера нормализуются: **длины — метры, площади — м², объёмы — м³**;
  ключи несут суффикс единицы (`_m`, `_m2`, `_m3`), чтобы LLM не гадал.
- Qto-значения из файла конвертируются через `unit_scale` файла.

### 3.4. Ограничения протокола (честность прототипа)

- Сервер не вызывает LLM и не генерирует документы — только данные.
- `run_script` выполняется только в копии модели; оригинал открыт read-only
  (`file.open(path, should_load_in_memory=True)` на копии, оригинал не пишется).
- Read-only по умолчанию: `BIM_MCP_ALLOW_WRITE=1` обязателен для `run_script`.
- Таймаут скрипта — 20 с, рабочий каталог изолирован (`sandbox/`).

---

## 4. Критерии готовности (из ТЗ) и их проверка

| Этап | Критерий | Как проверяется в прототипе |
|---|---|---|
| 1 | LLM отвечает «сколько помещений на этаже 3» без ручного вмешательства | `demo/test_e2e.py`: агент z-ai сам вызывает `get_spatial_structure`/`query_elements`/`calculate_quantities` через MCP-клиент |
| 2 | Документ сформирован на основе реальных данных, не галлюцинаций | `demo/e2e_scenarios.py`: ведомость сверяется с эталонным подсчётом из IFC; все числа в ведомости берутся из JSON-ответов сервера |
| 3 | LLM создаёт элемент в копии; diff показывает изменения | `demo/test_run_script.py`: скрипт добавляет стену в копию, проверяется diff `added_entities ≥ 1`, оригинал не изменён (хэш) |
