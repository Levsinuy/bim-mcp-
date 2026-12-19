#!/usr/bin/env python3
"""Интеграционные тесты BIM MCP-сервера через настоящий MCP-протокол.

Поднимает сервер как subprocess (STDIO, JSON-RPC 2.0) и проверяет все
инструменты: initialize → tools/list → tools/call. Также проверяет run_script
(в режиме BIM_MCP_ALLOW_WRITE=1): создание стены в изолированной копии,
структурный diff, неизменность оригинала.

Запуск: python test_mcp_server.py [--models-dir DIR]
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, '..', 'server', 'bim_server.py')


def file_md5(path: str) -> str:
    with open(path, 'rb') as fh:
        return hashlib.md5(fh.read()).hexdigest()


async def call(session, name: str, args: dict) -> dict:
    """Вызов tools/call; возвращает распарсенный JSON-конверт."""
    result = await session.call_tool(name, args)
    text = result.content[0].text
    return json.loads(text)


async def run_tests(models_dir: str, export_dir: str, sandbox_dir: str,
                    allow_write: bool) -> int:
    env = dict(os.environ)
    env.update({
        'BIM_MCP_MODELS_DIR': models_dir,
        'BIM_MCP_EXPORT_DIR': export_dir,
        'BIM_MCP_SANDBOX_DIR': sandbox_dir,
        'BIM_MCP_ALLOW_WRITE': '1' if allow_write else '0',
    })
    params = StdioServerParameters(
        command=sys.executable, args=[os.path.abspath(SERVER)], env=env)

    failures = []

    def check(label: str, cond: bool, detail: str = ''):
        mark = 'OK  ' if cond else 'FAIL'
        print(f'[{mark}] {label}' + (f' — {detail}' if detail and not cond else ''))
        if not cond:
            failures.append(label)

    model_path = os.path.join(models_dir, 'demo_building.ifc')
    original_md5 = file_md5(model_path)

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f'Сервер: {init.serverInfo.name} '
                  f'v{init.serverInfo.version}, протокол MCP')
            check('initialize', init.serverInfo.name == 'bim-mcp')

            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            print('Инструменты:', ', '.join(names))
            expected = {'list_models', 'get_model_info', 'get_spatial_structure',
                        'query_elements', 'get_element_properties',
                        'calculate_quantities', 'export_view', 'run_script'}
            check('tools/list: все 8 инструментов',
                  expected.issubset(set(names)), f'нет: {expected - set(names)}')

            # --- 1. list_models ---
            r = await call(session, 'list_models', {})
            check('list_models: конверт + модель',
                  r['tool'] == 'list_models'
                  and any(m['name'] == 'demo_building.ifc'
                          for m in r['data']['models']),
                  json.dumps(r, ensure_ascii=False)[:200])

            # --- 2. get_model_info ---
            r = await call(session, 'get_model_info', {'model': 'demo_building.ifc'})
            check('get_model_info: schema=IFC4, units, 3 этажа',
                  r['schema'] == 'IFC4'
                  and r['units']['length_factor_to_si_m'] == 0.001
                  and len(r['data']['storeys']) == 3
                  and r['data']['counts_by_class'].get('IfcSpace') == 24,
                  json.dumps(r, ensure_ascii=False)[:300])

            # --- 3. get_spatial_structure ---
            r = await call(session, 'get_spatial_structure',
                           {'model': 'demo_building.ifc'})
            tree = r['data']['tree'][0]
            building = tree['children'][0]['children'][0]
            storeys = building['children']
            spaces_f3 = [c for c in storeys if c['name'] == 'Этаж 3'][0]['children']
            check('get_spatial_structure: 3 этажа, 8 помещений на Этаже 3',
                  len(storeys) == 3 and len(spaces_f3) == 8,
                  f'этажей={len(storeys)}, помещений={len(spaces_f3)}')
            has_longname = all(c.get('long_name') for c in spaces_f3)
            check('get_spatial_structure: LongName у помещений', has_longname)

            # --- 4. query_elements ---
            r = await call(session, 'query_elements', {
                'model': 'demo_building.ifc', 'ifc_class': 'IfcSpace',
                'storey': 'Этаж 3'})
            check('query_elements: 8 помещений Этажа 3',
                  r['data']['total_matched'] == 8
                  and r['count'] == 8
                  and r['params']['storey'] == 'Этаж 3')
            gid = r['data']['elements'][0]['global_id']

            r = await call(session, 'query_elements', {
                'model': 'demo_building.ifc', 'ifc_class': 'IfcWall',
                'name_contains': 'наружная'})
            check('query_elements: стены по подстроке (регистронезависимо)',
                  r['data']['total_matched'] == 12,  # 4 наружных x 3 этажа
                  f"total={r['data']['total_matched']}")

            r = await call(session, 'query_elements', {
                'model': 'demo_building.ifc', 'ifc_class': 'IfcSpace',
                'storey': 'Этаж 99'})
            check('query_elements: пустой результат по несуществующему этажу',
                  r['data']['total_matched'] == 0)

            # --- 5. get_element_properties ---
            r = await call(session, 'get_element_properties', {
                'model': 'demo_building.ifc', 'global_id': gid})
            el, qtos = r['data']['element'], r['data']['qtos']
            q = qtos.get('Qto_SpaceBaseQuantities', {})
            check('get_element_properties: Pset + Qto помещения',
                  el['storey'] == 'Этаж 3'
                  and 'NetFloorArea' in q and 'NetVolume' in q
                  and 'Pset_SpaceCommon' in r['data']['psets'],
                  json.dumps(r, ensure_ascii=False)[:300])

            r = await call(session, 'get_element_properties', {
                'model': 'demo_building.ifc', 'global_id': '0INVALID0GUID0XXX'})
            check('get_element_properties: ошибка для плохого GlobalId',
                  'error' in r and r['error']['code'] == 'element_not_found')

            # --- 6. calculate_quantities ---
            r = await call(session, 'calculate_quantities', {
                'model': 'demo_building.ifc', 'ifc_class': 'IfcSpace',
                'storey': 'Этаж 3'})
            m, cov = r['data']['metrics'], r['data']['coverage']
            check('calculate_quantities: count=8, площадь=214.88 м², объём=709.10 м³',
                  m['count'] == 8
                  and abs(m['sum_net_floor_area_m2'] - 214.88) < 0.01
                  and abs(m['sum_net_volume_m3'] - 709.104) < 0.01
                  and cov['elements_with_qto'] == 8,
                  json.dumps(m, ensure_ascii=False)[:300])
            by_el = m['by_element']
            check('calculate_quantities: разбивка по элементам',
                  len(by_el) == 8 and all(
                      e['net_floor_area_m2'] is not None for e in by_el))

            r = await call(session, 'calculate_quantities', {
                'model': 'demo_building.ifc', 'ifc_class': 'IfcWall',
                'storey': 'Этаж 1'})
            check('calculate_quantities: стены Этажа 1 (count=9)',
                  r['data']['metrics']['count'] == 9,
                  json.dumps(r['data']['metrics'], ensure_ascii=False)[:200])

            # --- 7. export_view ---
            r = await call(session, 'export_view', {
                'model': 'demo_building.ifc', 'storey': 'Этаж 3'})
            img = r['data']['image_path']
            ok_img = os.path.exists(img) and os.path.getsize(img) > 10000
            drawn = r['data']['elements_drawn']
            check('export_view: PNG существует, элементы отрисованы',
                  ok_img and drawn.get('walls', 0) >= 9
                  and drawn.get('spaces', 0) == 8
                  and drawn.get('doors', 0) + drawn.get('windows', 0) > 0,
                  json.dumps(r, ensure_ascii=False)[:300])
            from PIL import Image
            im = Image.open(img).convert('L')
            h = im.histogram()
            check('export_view: изображение не пустое',
                  1 - h[255] / sum(h) > 0.005)

            # --- 8. run_script (только если write разрешён) ---
            script_ok = False
            if allow_write:
                # Сначала read-only отказ должен быть НЕ виден: сервер уже с
                # ALLOW_WRITE=1, поэтому просто проверяем изоляцию.
                script = (
                    'wall = ifcopenshell.api.root.create_entity(\n'
                    '    file, ifc_class="IfcWall", name="Тестовая стена MCP")\n'
                    'print("created:", wall.Name, wall.GlobalId)\n')
                r = await call(session, 'run_script', {
                    'model': 'demo_building.ifc', 'script': script})
                d = r['data']
                check('run_script: статус ok',
                      d['status'] == 'ok', json.dumps(d, ensure_ascii=False)[:400])
                check('run_script: diff показывает добавленную сущность',
                      d['diff']['summary']['added_entities'] >= 1,
                      json.dumps(d['diff']['summary'], ensure_ascii=False))
                check('run_script: оригинал не изменён (md5)',
                      file_md5(model_path) == original_md5)
                check('run_script: stdout содержит созданную стену',
                      'Тестовая стена MCP' in d['stdout'])
                script_ok = True

                # Скрипт с ошибкой
                r = await call(session, 'run_script', {
                    'model': 'demo_building.ifc',
                    'script': 'raise ValueError("boom")'})
                check('run_script: ошибка скрипта перехвачена, статус error',
                      r['data']['status'] == 'error'
                      and 'boom' in r['data']['stderr'])
            else:
                r = await call(session, 'run_script', {
                    'model': 'demo_building.ifc', 'script': 'print(1)'})
                check('run_script: read-only сервер отвечает write_forbidden',
                      r.get('error', {}).get('code') == 'write_forbidden')

            # --- 9. prompts ---
            prompts = await session.list_prompts()
            pnames = sorted(p.name for p in prompts.prompts)
            print('Prompts:', ', '.join(pnames))
            check('prompts/list: 2 шаблона',
                  set(pnames) == {'bim_rooms_schedule', 'bim_element_lookup'})

    print()
    if failures:
        print(f'ПРОВАЛЕНО: {len(failures)} — {failures}')
        return 1
    print('ВСЕ ТЕСТЫ ПРОЙДЕНЫ')
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--models-dir',
                        default=os.path.join(HERE, '..', 'data'))
    parser.add_argument('--export-dir',
                        default=os.path.join(HERE, '..', 'export'))
    parser.add_argument('--sandbox-dir',
                        default=os.path.join(HERE, '..', 'sandbox'))
    parser.add_argument('--no-write', action='store_true')
    args = parser.parse_args()
    rc = asyncio.run(run_tests(os.path.abspath(args.models_dir),
                               os.path.abspath(args.export_dir),
                               os.path.abspath(args.sandbox_dir),
                               not args.no_write))
    sys.exit(rc)


if __name__ == '__main__':
    main()
