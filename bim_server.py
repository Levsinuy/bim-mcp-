#!/usr/bin/env python3
"""BIM MCP Server: read-only MCP-сервер поверх IFC (этапы 1–3 ТЗ).

MCP-интерфейс (этот файл) отделён от BIM-API через контракт адаптера
(server/backend.py). Сервер не содержит бизнес-логики генерации документов и
не вызывает LLM: он только возвращает структурированные данные в едином
JSON-конверте (см. CONTRACT.md).

Транспорт: STDIO (JSON-RPC 2.0 через FastMCP).
Запуск: python bim_server.py [--models-dir DIR] [--export-dir DIR]

Переменные окружения:
  BIM_MCP_MODELS_DIR   каталог с IFC-моделями (по умолчанию ../data)
  BIM_MCP_EXPORT_DIR   каталог для артефактов export_view (по умолчанию ../export)
  BIM_MCP_SANDBOX_DIR  каталог изолированных копий для run_script (по умолчанию ../sandbox)
  BIM_MCP_ALLOW_WRITE=1  разрешить run_script (по умолчанию read-only)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from mcp.server.fastmcp import FastMCP  # noqa: E402

from backend import BimBackendError, IfcOpenShellBackend  # noqa: E402

MODELS_DIR = os.environ.get('BIM_MCP_MODELS_DIR',
                            os.path.join(HERE, '..', 'data'))
EXPORT_DIR = os.environ.get('BIM_MCP_EXPORT_DIR',
                            os.path.join(HERE, '..', 'export'))
SANDBOX_DIR = os.environ.get('BIM_MCP_SANDBOX_DIR',
                             os.path.join(HERE, '..', 'sandbox'))
ALLOW_WRITE = os.environ.get('BIM_MCP_ALLOW_WRITE', '0') == '1'

backend = IfcOpenShellBackend(MODELS_DIR)
mcp = FastMCP(
    'bim-mcp',
    instructions=(
        'BIM MCP сервер (прототип): read-only доступ к IFC-моделям через '
        'IfcOpenShell. Все инструменты возвращают JSON-конверт с метаданными '
        '(units, schema, params). Значения нормализованы: длины в метрах, '
        'площади в м², объёмы в м³. Итоговые документы формирует LLM на '
        'основе этих данных.'))


# ---------------------------------------------------------------- конверт

def _envelope(tool: str, model: str | None, params: dict, data: dict,
              count=None, notes=None) -> str:
    """Единый конверт JSON-ответа (CONTRACT.md, раздел 3.1)."""
    env: dict = {
        'tool': tool,
        'model': os.path.basename(model) if model else None,
        'generated_at': _dt.datetime.now(_dt.timezone.utc)
                          .strftime('%Y-%m-%dT%H:%M:%SZ'),
        'params': params,
        'data': data,
    }
    if count is not None:
        env['count'] = count
    if notes:
        env['notes'] = notes
    # Схема и единицы добавляются, когда модель открыта
    try:
        if model:
            info = backend.get_model_info(model)
            env['schema'] = info['schema']
            env['units'] = info['units']
    except BimBackendError:
        pass
    return json.dumps(env, ensure_ascii=False, default=str)


def _error(tool: str, code: str, message: str) -> str:
    return json.dumps({'tool': tool,
                       'error': {'code': code, 'message': message}},
                      ensure_ascii=False)


# ---------------------------------------------------------------- tools

@mcp.tool()
def list_models() -> str:
    """Список доступных BIM-моделей (IFC) в каталоге сервера.

    Возвращает JSON: имя файла, размер, время изменения каждой модели.
    Используйте первым, чтобы узнать имя модели для других инструментов.
    """
    try:
        data = backend.list_models()
    except BimBackendError as e:
        return _error('list_models', e.code, e.message)
    return _envelope('list_models', None, {}, data,
                     count=len(data['models']))


@mcp.tool()
def get_model_info(model: str) -> str:
    """Метаданные BIM-модели: схема IFC, единицы измерения, количество
    элементов по классам, список этажей, дисциплины.

    Args:
        model: имя файла модели, например "demo_building.ifc" (см. list_models).
    """
    try:
        data = backend.get_model_info(model)
    except BimBackendError as e:
        return _error('get_model_info', e.code, e.message)
    return _envelope('get_model_info', model, {'model': model}, data)


@mcp.tool()
def get_spatial_structure(model: str) -> str:
    """Пространственная иерархия модели: проект → участок → здание → этаж →
    помещение. Возвращает дерево с именами, LongName помещений и отметками
    этажей (в метрах)."""
    try:
        data = backend.get_spatial_structure(model)
    except BimBackendError as e:
        return _error('get_spatial_structure', e.code, e.message)
    return _envelope('get_spatial_structure', model, {'model': model}, data)


@mcp.tool()
def query_elements(model: str, ifc_class: str = None,
                   name_contains: str = None, storey: str = None,
                   predefined_type: str = None, limit: int = 50) -> str:
    """Поиск элементов модели по фильтрам: класс IFC (например "IfcSpace",
    "IfcWall", "IfcDoor"), подстрока в имени, этаж, предопределённый тип.
    Возвращает список элементов с GlobalId, именем, этажом.

    Args:
        model: имя файла модели.
        ifc_class: класс IFC, напр. "IfcSpace" или "Space" (префикс Ifc добавится).
        name_contains: подстрока в имени (регистр не важен).
        storey: точное имя этажа, напр. "Этаж 3".
        predefined_type: фильтр по предопределённому типу.
        limit: максимум элементов в ответе (1..200).
    """
    params = {k: v for k, v in dict(model=model, ifc_class=ifc_class,
                                    name_contains=name_contains, storey=storey,
                                    predefined_type=predefined_type,
                                    limit=limit).items() if v is not None}
    try:
        data = backend.query_elements(model, ifc_class, name_contains,
                                      storey, predefined_type, limit)
    except BimBackendError as e:
        return _error('query_elements', e.code, e.message)
    return _envelope('query_elements', model, params, data,
                     count=data['total_matched'])


@mcp.tool()
def get_element_properties(model: str, global_id: str = None,
                           element_id: int = None) -> str:
    """Свойства конкретного элемента по GlobalId или #id: все наборы свойств
    (Pset) и количеств (Qto), контейнер (этаж), предопределённый тип.
    Значения нормализованы: длины в метрах, площади в м², объёмы в м³.

    Args:
        model: имя файла модели.
        global_id: GlobalId элемента (IfcGloballyUniqueId).
        element_id: числовой #id элемента в файле.
    """
    params = {k: v for k, v in dict(model=model, global_id=global_id,
                                    element_id=element_id).items()
              if v is not None}
    try:
        data = backend.get_element_properties(model, global_id, element_id)
    except BimBackendError as e:
        return _error('get_element_properties', e.code, e.message)
    return _envelope('get_element_properties', model, params, data)


@mcp.tool()
def calculate_quantities(model: str, ifc_class: str = 'IfcSpace',
                         storey: str = None) -> str:
    """Подсчёт количеств элементов по фильтру (класс + этаж): количество,
    суммарная площадь (м²), объём (м³), длина (м) из Qto-наборов, плюс
    разбивка по элементам. Площади и объёмы берутся только из Qto —
    достоверные данные модели, не оценка LLM.

    Args:
        model: имя файла модели.
        ifc_class: класс элементов, напр. "IfcSpace" (по умолчанию).
        storey: имя этажа для фильтра, напр. "Этаж 3".
    """
    params = {k: v for k, v in dict(model=model, ifc_class=ifc_class,
                                    storey=storey).items() if v is not None}
    try:
        data = backend.calculate_quantities(model, ifc_class, storey)
    except BimBackendError as e:
        return _error('calculate_quantities', e.code, e.message)
    return _envelope('calculate_quantities', model, params, data)


@mcp.tool()
def export_view(model: str, storey: str = None) -> str:
    """Экспорт плана этажа в PNG для визуальной проверки. Возвращает путь к
    изображению: стены (серые), двери (красные), окна (синие), помещения с
    номером, назначением и площадью.

    Args:
        model: имя файла модели.
        storey: имя этажа (по умолчанию первый этаж модели).
    """
    params = {k: v for k, v in dict(model=model, storey=storey).items()
              if v is not None}
    try:
        data = backend.export_view(model, storey, out_dir=EXPORT_DIR)
    except BimBackendError as e:
        return _error('export_view', e.code, e.message)
    return _envelope('export_view', model, params, data)


@mcp.tool()
def run_script(model: str, script: str, timeout_s: int = 20) -> str:
    """[Write, изолированно] Выполнить Python-скрипт в ИЗОЛИРОВАННОЙ КОПИИ
    модели (Script-MCP подход). Скрипту доступна переменная `file` — открытая
    копия IFC (IfcOpenShell). Изменения не затрагивают оригинал: сервер
    копирует модель в sandbox/, запускает скрипт subprocess'ом с таймаутом и
    возвращает stdout/stderr и структурный diff (добавлено/удалено/изменено).

    Требует BIM_MCP_ALLOW_WRITE=1 на сервере, иначе возвращает ошибку
    write_forbidden. Скрипт не должен обращаться к сети и файловой системе
    вне модели; используйте его для создания/редактирования элементов.

    Args:
        model: имя файла модели (оригинал остаётся нетронутым).
        script: исходный код Python; доступна переменная `file` (ifcopenshell.file).
        timeout_s: таймаут выполнения в секундах (по умолчанию 20).
    """
    tool = 'run_script'
    if not ALLOW_WRITE:
        return _error(tool, 'write_forbidden',
                      'Сервер запущен в read-only режиме. Перезапустите с '
                      'BIM_MCP_ALLOW_WRITE=1 для Script-MCP сценариев.')
    params = {'model': model, 'timeout_s': timeout_s}
    try:
        src_path = backend._model_path(model)  # оригинал остаётся нетронутым
    except BimBackendError as e:
        return _error(tool, e.code, e.message)

    run_id = time.strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:6]
    run_dir = os.path.join(SANDBOX_DIR, run_id)
    os.makedirs(run_dir, exist_ok=True)
    copy_path = os.path.join(run_dir, os.path.basename(src_path))
    shutil.copy2(src_path, copy_path)

    # Скрипт-обёртка: переменная file = открытая копия, автосохранение.
    # ifcopenshell.api требует явного импорта (0.9), поэтому даём скрипту
    # готовые импортированные модули.
    wrapper = os.path.join(run_dir, 'script_wrapper.py')
    with open(wrapper, 'w', encoding='utf-8') as fh:
        fh.write(
            'import ifcopenshell\n'
            'import ifcopenshell.api\n'
            'import ifcopenshell.api.root\n'
            'import ifcopenshell.api.geometry\n'
            'import ifcopenshell.api.pset\n'
            'import ifcopenshell.api.aggregate\n'
            'import ifcopenshell.api.spatial\n'
            f'file = ifcopenshell.open({copy_path!r})\n'
            'try:\n'
            + ''.join(f'    {line}\n' for line in script.splitlines())
            + '    file.write(' + repr(copy_path) + ')\n'
            'except SystemExit:\n'
            '    file.write(' + repr(copy_path) + ')\n'
            '    raise\n'
        )

    started = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, '-I', wrapper],
            capture_output=True, text=True, timeout=max(5, min(timeout_s, 60)),
            cwd=run_dir)
        status = 'ok' if proc.returncode == 0 else 'error'
        stdout, stderr = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        status = 'timeout'
        stdout = (e.stdout or b'').decode('utf-8', 'replace') if isinstance(
            e.stdout, bytes) else (e.stdout or '')
        stderr = 'Таймаут выполнения скрипта'
    duration = round(time.time() - started, 2)

    # Структурный diff: построчное сравнение STEP-файлов
    diff = _diff_step(src_path, copy_path)

    data = {
        'script_id': run_id,
        'original_model': os.path.basename(src_path),
        'copy_path': copy_path,
        'status': status,
        'stdout': stdout[-4000:],
        'stderr': stderr[-4000:],
        'diff': diff,
        'duration_s': duration,
    }
    notes = ['Оригинал модели не изменялся: скрипт выполнялся в копии '
             f'{copy_path}']
    return _envelope(tool, model, params, data, notes=notes)


def _diff_step(original: str, modified: str) -> dict:
    """Diff двух STEP-файлов: добавленные/удалённые/изменённые сущности."""
    def entities(path):
        out = {}
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                line = line.strip()
                if line.startswith('#') and '=' in line:
                    eid, _, rest = line.partition('=')
                    out[eid.strip()] = rest.strip()
        return out

    a, b = entities(original), entities(modified)
    added = [k for k in b if k not in a]
    removed = [k for k in a if k not in b]
    changed = [k for k in b if k in a and a[k] != b[k]]
    details = []
    for k in added[:50]:
        details.append({'change': 'added', 'entity': f'{k}={b[k]}'})
    for k in removed[:50]:
        details.append({'change': 'removed', 'entity': f'{k}={a[k]}'})
    for k in changed[:50]:
        details.append({'change': 'modified', 'entity': f'{k}={b[k]}',
                        'was': f'{k}={a[k]}'})
    return {
        'summary': {'added_entities': len(added),
                    'removed_entities': len(removed),
                    'modified_entities': len(changed)},
        'details': details,
    }


# ---------------------------------------------------------------- prompts

@mcp.prompt()
def bim_rooms_schedule(model: str, storey: str) -> str:
    """Шаблон «запрос ведомости помещений по этажу» (этап 2 ТЗ)."""
    return (
        f'Подготовь ведомость помещений для модели «{model}», этаж «{storey}».\n'
        'План действий:\n'
        '1. Вызови get_model_info — убедись, что модель и единицы известны.\n'
        '2. Вызови calculate_quantities(ifc_class="IfcSpace", storey=...) — '
        'получи площади и объёмы из Qto-наборов.\n'
        '3. Вызови get_spatial_structure — сверь состав помещений этажа.\n'
        '4. Оформи ведомость: колонки «№ помещения, назначение (LongName), '
        'площадь, м², высота, м, объём, м³» + итоговая строка.\n'
        'Все числа бери ТОЛЬКО из ответов инструментов; не вычисляй и не '
        'догадывайся сам. В конце укажи источник: имя модели и дату.')


@mcp.prompt()
def bim_element_lookup(model: str, name_contains: str) -> str:
    """Шаблон «найти элемент и показать его свойства»."""
    return (
        f'Найди в модели «{model}» элемент по имени «{name_contains}».\n'
        '1. query_elements(name_contains=...) — получи GlobalId.\n'
        '2. get_element_properties(global_id=...) — покажи Pset и Qto.\n'
        'Если элементов несколько, перечисли все кратко, подробно — первый.')


def main():
    parser = argparse.ArgumentParser(description='BIM MCP Server (read-only)')
    parser.add_argument('--models-dir', default=MODELS_DIR)
    parser.add_argument('--export-dir', default=EXPORT_DIR)
    args = parser.parse_args()

    global backend
    backend = IfcOpenShellBackend(args.models_dir)
    mcp.run(transport='stdio')


if __name__ == '__main__':
    main()
