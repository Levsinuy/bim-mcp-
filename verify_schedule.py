#!/usr/bin/env python3
"""Автосверка итоговой ведомости LLM с эталонным подсчётом из IFC.

Читает results/result_schedule.md (артефакт LLM) и сравнивает ключевые числа
с эталоном, вычисленным напрямую из IFC через IfcOpenShell (минуя MCP-сервер).
Если все контрольные значения найдены и совпали — этап 2 ТЗ засчитан:
«документ сформирован на основе реальных данных модели, а не галлюцинаций».

Запуск: python verify_schedule.py  (или с RESULTS_DIR=... в окружении)
"""
import os
import re
import sys

import ifcopenshell
import ifcopenshell.util.element as ue

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
RESULTS_DIR = os.environ.get('RESULTS_DIR',
                             os.path.join(ROOT, 'results'))
MODEL = os.path.join(ROOT, 'data', 'demo_building.ifc')
STOREY = 'Этаж 3'

# Эталон из генератора модели (data/make_demo_model.py), пересчитывается ниже
EXPECTED_ROOMS = {
    '301': ('Офис директора', 30.0, 3.3, 99.0),
    '302': ('Приёмная', 20.0, 3.3, 66.0),
    '303': ('Переговорная', 30.0, 3.3, 99.0),
    '304': ('Офис', 32.0, 3.3, 105.6),
    '305': ('Коридор', 56.64, 3.3, 186.912),
    '306': ('Архив', 17.0, 3.3, 56.1),
    '307': ('Санузел', 13.6, 3.3, 44.88),
    '308': ('Лестница', 15.64, 3.3, 51.612),
}
EXPECTED_COUNT = 8
EXPECTED_AREA = 214.88


def main() -> int:
    # --- Эталон: прямой пересчёт из IFC (независимо от MCP-слоя) ---
    file = ifcopenshell.open(MODEL)
    etalon = {}
    for sp in file.by_type('IfcSpace'):
        parent = ue.get_aggregate(sp)
        if parent is None or parent.Name != STOREY:
            continue
        q = ue.get_psets(sp, qtos_only=True).get('Qto_SpaceBaseQuantities', {})
        etalon[sp.Name] = {
            'long_name': sp.LongName,
            'area': float(q.get('NetFloorArea', 0)),
            'height': float(q.get('Height', 0)),
            'volume': float(q.get('NetVolume', 0)),
        }
    etalon_count = len(etalon)
    etalon_area = round(sum(v['area'] for v in etalon.values()), 2)
    etalon_volume = round(sum(v['volume'] for v in etalon.values()), 3)

    # Сверка эталона с константами генератора (самопроверка пайплайна)
    assert etalon_count == EXPECTED_COUNT, f'count {etalon_count}'
    assert abs(etalon_area - EXPECTED_AREA) < 0.01, f'area {etalon_area}'
    for num, (ln, a, h, v) in EXPECTED_ROOMS.items():
        e = etalon[num]
        assert e['long_name'] == ln, (num, e['long_name'], ln)
        assert abs(e['area'] - a) < 0.01 and abs(e['volume'] - v) < 0.01

    # --- Чтение ведомости LLM ---
    md_path = os.path.join(RESULTS_DIR, 'result_schedule.md')
    if not os.path.exists(md_path):
        print(f'FAIL: {md_path} не найден')
        return 1
    md = open(md_path, encoding='utf-8').read()

    # Все числа документа (для контроля сумм)
    numbers = [float(x.replace(',', '.')) for x in re.findall(
        r'\b\d[\d\s]*[.,]?\d*\b', md.replace(' ', ''))]
    numbers = [n for n in numbers if n < 10000]

    failures = []

    def check(label, cond, detail=''):
        print(('[OK]   ' if cond else '[FAIL] ') + label +
              (f' — {detail}' if detail and not cond else ''))
        if not cond:
            failures.append(label)

    # 1. Все 8 помещений упомянуты с номерами
    for num in etalon:
        check(f'помещение {num} в ведомости', num in md)

    # 2. Назначения помещений
    for num, v in etalon.items():
        check(f'{num}: назначение «{v["long_name"]}»',
              v['long_name'].lower() in md.lower())

    # 3. Площади помещений (с точностью 0.01)
    for num, v in etalon.items():
        pat = re.escape(f'{v["area"]:.2f}'.rstrip('0').rstrip('.'))
        alt = re.escape(f'{v["area"]:.2f}')
        found = re.search(pat, md) or re.search(alt, md)
        check(f'{num}: площадь {v["area"]}', bool(found))

    # 4. Высота 3.3 м
    check('высота помещений 3.3 м', bool(re.search(r'3[.,]3', md)))

    # 5. Итоговая сумма площади 214.88
    check(f'итоговая площадь {etalon_area}',
          bool(re.search(r'214[.,]88', md)))

    # 6. Количество помещений = 8
    check('количество помещений 8', bool(re.search(r'\b8\b', md)))

    # 7. Объём: либо сумма, либо по помещениям — проверяем сумму при наличии
    if re.search(r'\d{3}[.,]\d{1,3}', md):
        vol_ok = re.search(r'709[.,]10?', md) or re.search(r'709[.,]1', md)
        check(f'итоговый объём ~{etalon_volume}', bool(vol_ok))

    # 8. Источник данных указан
    check('указан источник (имя модели)', 'demo_building' in md)

    print()
    if failures:
        print(f'СВЕРКА ПРОВАЛЕНА: {len(failures)} расхождений: {failures}')
        return 1
    print('СВЕРКА ПРОЙДЕНА: все контрольные числа ведомости соответствуют '
          'данным IFC-модели (эталон пересчитан напрямую через IfcOpenShell).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
