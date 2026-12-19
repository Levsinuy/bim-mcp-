#!/usr/bin/env python3
"""Генератор тестовой IFC-модели для прототипа BIM MCP-сервера.

Создаёт административно-офисное здание (IFC4, единицы — мм):
  - 3 этажа (Этаж 1: 0.0 м, Этаж 2: 3.3 м, Этаж 3: 6.6 м)
  - помещения (IfcSpace) с Pset_SpaceCommon и Qto_SpaceBaseQuantities
  - стены (IfcWall) с Pset_WallCommon и Qto_WallBaseQuantities
  - двери (IfcDoor) и окна (IfcWindow) с базовыми количествами

Запуск: python make_demo_model.py [выходной.ifc]
"""
import sys
import os

import ifcopenshell
import ifcopenshell.api.project as api_project
import ifcopenshell.api.owner as api_owner
import ifcopenshell.api.context as api_context
import ifcopenshell.api.root as api_root
import ifcopenshell.api.unit as api_unit
import ifcopenshell.api.aggregate as api_aggregate
import ifcopenshell.api.spatial as api_spatial
import ifcopenshell.api.geometry as api_geometry
import ifcopenshell.api.pset as api_pset

HERE = os.path.dirname(os.path.abspath(__file__))

# --- Параметры здания (в метрах; в файл пишутся мм) ---
STOREY_H = 3.3           # высота этажа
WALL_T = 0.2             # толщина стены
FLOOR_Y = 12.0           # глубина здания
FLOOR_X = 24.0           # ширина здания

# Помещения по этажам: (номер, LongName, функциональный тип, x, y, w, h) — координаты в м.
# Функциональный тип пишется в Pset_SpaceCommon.OccupancyType (IfcSpaceTypeEnum в IFC4
# беднее — только SPACE/INTERNAL/EXTERNAL/...), поэтому PredefinedType=INTERNAL у всех,
# кроме наружных, а назначение помещения несёт OccupancyType.
SPACES = {
    1: [
        ("101", "Ресепшн",              "RECEPTION", 0.2,  0.2,  6.0, 5.0),
        ("102", "Переговорная",         "MEETING",   6.6,  0.2,  5.0, 5.0),
        ("103", "Офис",                 "OFFICE",   12.0,  0.2,  6.0, 5.0),
        ("104", "Столовая",             "CAFETERIA",18.4,  0.2,  5.4, 5.0),
        ("105", "Коридор",              "CIRCULATION", 0.2, 5.6, 23.6, 2.4),
        ("106", "Санузел",              "SANITARY",  0.2,  8.4,  4.0, 3.4),
        ("107", "Техническое помещение","TECHNICAL", 4.6,  8.4,  6.0, 3.4),
        ("108", "Лестница",             "STAIR",    19.2,  8.4,  4.6, 3.4),
    ],
    2: [
        ("201", "Офис",                 "OFFICE",    0.2,  0.2,  7.0, 5.0),
        ("202", "Офис открытого типа",  "OFFICE",    7.6,  0.2,  8.0, 5.0),
        ("203", "Переговорная",         "MEETING",  16.0,  0.2,  4.0, 5.0),
        ("204", "Коридор",              "CIRCULATION", 0.2, 5.6, 23.6, 2.4),
        ("205", "Серверная",            "TECHNICAL", 0.2,  8.4,  4.0, 3.4),
        ("206", "Офис",                 "OFFICE",    4.6,  8.4,  9.0, 3.4),
        ("207", "Санузел",              "SANITARY", 14.0,  8.4,  4.0, 3.4),
        ("208", "Лестница",             "STAIR",    19.2,  8.4,  4.6, 3.4),
    ],
    3: [
        ("301", "Офис директора",       "OFFICE",    0.2,  0.2,  6.0, 5.0),
        ("302", "Приёмная",             "RECEPTION", 6.6,  0.2,  4.0, 5.0),
        ("303", "Переговорная",         "MEETING",  11.0,  0.2,  6.0, 5.0),
        ("304", "Офис",                 "OFFICE",   17.4,  0.2,  6.4, 5.0),
        ("305", "Коридор",              "CIRCULATION", 0.2, 5.6, 23.6, 2.4),
        ("306", "Архив",                "STORAGE",   0.2,  8.4,  5.0, 3.4),
        ("307", "Санузел",              "SANITARY",  5.6,  8.4,  4.0, 3.4),
        ("308", "Лестница",             "STAIR",    19.2,  8.4,  4.6, 3.4),
    ],
}

# Стены по этажам: (имя, x1, y1, x2, y2, высота, наружная) — координаты в м
def walls_for_floor(floor_idx):
    z = (floor_idx - 1) * STOREY_H
    h = STOREY_H
    W = []
    # наружный контур
    W += [
        ("Наружная стена Ю",      0.0, 0.0, FLOOR_X, 0.0, True),
        ("Наружная стена С",      0.0, FLOOR_Y, FLOOR_X, FLOOR_Y, True),
        ("Наружная стена З",      0.0, 0.0, 0.0, FLOOR_Y, True),
        ("Наружная стена В",      FLOOR_X, 0.0, FLOOR_X, FLOOR_Y, True),
        # внутренние поперечные (по сетке помещений первого ряда)
        ("Внутренняя стена А",    6.4, 0.0, 6.4, 5.4, False),
        ("Внутренняя стена Б",   11.8, 0.0, 11.8, 5.4, False),
        ("Внутренняя стена В",   17.8, 0.0, 17.8, 5.4, False),
        # коридор
        ("Стена коридора Ю",      0.0, 5.4, FLOOR_X, 5.4, False),
        ("Стена коридора С",      0.0, 8.2, FLOOR_X, 8.2, False),
    ]
    return [(n, x1, y1, x2, y2, h, ext, z) for (n, x1, y1, x2, y2, ext) in W]

# Двери: (имя, x, y, ширина, этаж, помещение_ряд) — входные и межкомнатные
DOORS = [
    ("Дверь входная",   12.0, 0.0, 1.4, 1),
    ("Дверь 101",        3.0, 5.3, 1.0, 1),
    ("Дверь 102",        8.0, 5.3, 1.0, 1),
    ("Дверь 103",       14.0, 5.3, 1.0, 1),
    ("Дверь 104",       20.0, 5.3, 1.0, 1),
    ("Дверь 106",        2.0, 8.1, 0.9, 1),
    ("Дверь 107",        7.0, 8.1, 0.9, 1),
    ("Дверь 201",        3.0, 5.3, 1.0, 2),
    ("Дверь 202",       10.0, 5.3, 1.0, 2),
    ("Дверь 203",       17.0, 5.3, 1.0, 2),
    ("Дверь 205",        2.0, 8.1, 0.9, 2),
    ("Дверь 206",        8.0, 8.1, 0.9, 2),
    ("Дверь 301",        3.0, 5.3, 1.0, 3),
    ("Дверь 302",        8.0, 5.3, 1.0, 3),
    ("Дверь 303",       13.0, 5.3, 1.0, 3),
    ("Дверь 304",       20.0, 5.3, 1.0, 3),
    ("Дверь 306",        3.0, 8.1, 0.9, 3),
    ("Дверь 307",        7.0, 8.1, 0.9, 3),
]

# Окна: (имя, x, y, ширина, высота, этаж) — на южном фасаде
WINDOWS = [
    ("Окно Ю-1",  3.0, 0.0, 1.8, 1.8, 1), ("Окно Ю-2",  9.0, 0.0, 1.8, 1.8, 1),
    ("Окно Ю-3", 14.5, 0.0, 1.8, 1.8, 1), ("Окно Ю-4", 21.0, 0.0, 1.8, 1.8, 1),
    ("Окно Ю-5",  3.0, 12.0, 1.8, 1.8, 1), ("Окно Ю-6", 9.5, 12.0, 1.8, 1.8, 1),
    ("Окно Ю-7", 15.0, 12.0, 1.8, 1.8, 1), ("Окно Ю-8", 21.0, 12.0, 1.8, 1.8, 1),
    ("Окно Ю-9",  4.0, 0.0, 1.8, 1.8, 2), ("Окно Ю-10", 10.0, 0.0, 1.8, 1.8, 2),
    ("Окно Ю-11", 17.0, 0.0, 1.8, 1.8, 2), ("Окно Ю-12", 4.0, 12.0, 1.8, 1.8, 2),
    ("Окно Ю-13", 11.0, 12.0, 1.8, 1.8, 2), ("Окно Ю-14", 18.0, 12.0, 1.8, 1.8, 2),
    ("Окно Ю-15", 3.0, 0.0, 1.8, 1.8, 3), ("Окно Ю-16", 9.0, 0.0, 1.8, 1.8, 3),
    ("Окно Ю-17", 14.5, 0.0, 1.8, 1.8, 3), ("Окно Ю-18", 20.5, 0.0, 1.8, 1.8, 3),
    ("Окно Ю-19", 3.0, 12.0, 1.8, 1.8, 3), ("Окно Ю-20", 10.0, 12.0, 1.8, 1.8, 3),
    ("Окно Ю-21", 16.0, 12.0, 1.8, 1.8, 3),
]

MM = 1000.0  # м -> мм (единицы файла)


def main(out_path):
    f = api_project.create_file(version='ifc4')

    person = api_owner.add_person(f, identification='DI', family_name='Проектный', given_name='Институт')
    org = api_owner.add_organisation(f, identification='ORG-1', name='Проектный институт «Демо»')
    api_owner.add_person_and_organisation(f, person=person, organisation=org)
    api_owner.add_application(
        f, application_developer=org, version='1.0',
        application_full_name='BIM MCP Demo Generator', application_identifier='bim-mcp-demo')
    api_owner.create_owner_history(f)

    project = api_root.create_entity(f, ifc_class='IfcProject', name='Демонстрационное здание')
    ctx = api_context.add_context(f, context_type='Model')
    body = api_context.add_context(
        f, context_type='Model', context_identifier='Body', target_view='MODEL_VIEW', parent=ctx)

    # Единицы файла: мм / м2 / м3
    u_len = api_unit.add_si_unit(f, unit_type='LENGTHUNIT', prefix='MILLI')
    u_area = api_unit.add_si_unit(f, unit_type='AREAUNIT')
    u_vol = api_unit.add_si_unit(f, unit_type='VOLUMEUNIT')
    api_unit.assign_unit(f, units=[u_len, u_area, u_vol])

    site = api_root.create_entity(f, ifc_class='IfcSite', name='Участок Демо')
    building = api_root.create_entity(f, ifc_class='IfcBuilding', name='Демонстрационное здание')
    api_aggregate.assign_object(f, products=[site], relating_object=project)
    api_aggregate.assign_object(f, products=[building], relating_object=site)

    def add_psets(el, pset_name, props):
        ps = api_pset.add_pset(f, product=el, name=pset_name)
        api_pset.edit_pset(f, pset=ps, properties=props)

    def add_qtos(el, qto_name, props):
        q = api_pset.add_qto(f, product=el, name=qto_name)
        api_pset.edit_qto(f, qto=q, properties=props)

    def extruded_body(el, cx, cy, cz, w, d, h):
        """Тело выдавливанием (прямоугольник), координаты в метрах."""
        rect = f.createIfcRectangleProfileDef(
            'AREA', el.Name,
            f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0.0, 0.0))),
            w * MM, d * MM)
        placement = f.createIfcAxis2Placement3D(
            f.createIfcCartesianPoint((cx * MM, cy * MM, cz * MM)))
        solid = f.createIfcExtrudedAreaSolid(
            rect, placement, f.createIfcDirection((0.0, 0.0, 1.0)), h * MM)
        rep = f.createIfcShapeRepresentation(body, 'Body', 'SweptSolid', [solid])
        api_geometry.assign_representation(f, product=el, representation=rep)

    # --- Этажи, помещения, стены ---
    for floor_idx in (1, 2, 3):
        z = (floor_idx - 1) * STOREY_H
        storey = api_root.create_entity(
            f, ifc_class='IfcBuildingStorey', name=f'Этаж {floor_idx}')
        storey.Elevation = z * MM
        api_aggregate.assign_object(f, products=[storey], relating_object=building)

        for (num, lname, ptype, x, y, w, d) in SPACES[floor_idx]:
            space = api_root.create_entity(
                f, ifc_class='IfcSpace', name=num)
            space.LongName = lname
            # IfcSpaceTypeEnum в IFC4 не содержит функциональных типов — только
            # INTERNAL/EXTERNAL/...; поэтому PredefinedType отражает положение,
            # а назначение помещения несёт Pset_SpaceCommon.OccupancyType.
            is_external = (x <= 0.25 or y <= 0.25
                           or x + w >= FLOOR_X - 0.25 or y + d >= FLOOR_Y - 0.25)
            space.PredefinedType = 'EXTERNAL' if is_external else 'INTERNAL'
            extruded_body(space, x, y, z, w, d, STOREY_H)
            # IfcSpace агрегируется в этаж (IfcRelAggregates), а не содержится
            # в нём (IfcRelContainedInSpatialStructure) — так требует IFC4.
            api_aggregate.assign_object(f, products=[space], relating_object=storey)
            area = round(w * d, 2)
            add_psets(space, 'Pset_SpaceCommon', {
                'IsExternal': is_external,
                'OccupancyType': ptype,
            })
            add_qtos(space, 'Qto_SpaceBaseQuantities', {
                'NetFloorArea': area, 'Height': STOREY_H,
                'NetVolume': round(area * STOREY_H, 2),
            })

        for (wname, x1, y1, x2, y2, h, ext, wz) in walls_for_floor(floor_idx):
            wall = api_root.create_entity(f, ifc_class='IfcWall', name=wname)
            rep = api_geometry.create_2pt_wall(
                f, element=wall, context=body,
                p1=(x1 * MM, y1 * MM), p2=(x2 * MM, y2 * MM),
                elevation=wz * MM, height=h * MM, thickness=WALL_T * MM)
            api_geometry.assign_representation(f, product=wall, representation=rep)
            api_spatial.assign_container(f, products=[wall], relating_structure=storey)
            length = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
            add_psets(wall, 'Pset_WallCommon', {
                'LoadBearing': not ext, 'IsExternal': ext,
                'ThermalTransmittance': 0.35 if ext else 0.0,
            })
            add_qtos(wall, 'Qto_WallBaseQuantities', {
                'Height': h, 'Length': round(length, 2),
                'Width': WALL_T, 'NetVolume': round(length * h * WALL_T, 3),
            })

    # --- Двери и окна (без геометрии проёмов, но с корректным размещением,
    #     габаритами и количеством — план этажа рисуется по ObjectPlacement) ---
    storeys = {s.Name: s for s in f.by_type('IfcBuildingStorey')}

    def place(el, x, y, floor_idx):
        z = (floor_idx - 1) * STOREY_H
        matrix = [[1.0, 0.0, 0.0, x * MM],
                  [0.0, 1.0, 0.0, y * MM],
                  [0.0, 0.0, 1.0, z * MM],
                  [0.0, 0.0, 0.0, 1.0]]
        api_geometry.edit_object_placement(f, product=el, matrix=matrix)

    for (dname, x, y, width, floor_idx) in DOORS:
        door = api_root.create_entity(f, ifc_class='IfcDoor', name=dname)
        door.OverallHeight = 2.1 * MM
        door.OverallWidth = width * MM
        place(door, x, y, floor_idx)
        api_spatial.assign_container(
            f, products=[door], relating_structure=storeys[f'Этаж {floor_idx}'])
        add_psets(door, 'Pset_DoorCommon', {'IsExternal': floor_idx == 1 and y == 0.0})
        add_qtos(door, 'Qto_DoorBaseQuantities', {
            'Height': 2.1, 'Width': width, 'Area': round(2.1 * width, 3)})

    for (wname, x, y, width, height, floor_idx) in WINDOWS:
        win = api_root.create_entity(f, ifc_class='IfcWindow', name=wname)
        win.OverallHeight = height * MM
        win.OverallWidth = width * MM
        place(win, x, y, floor_idx)
        api_spatial.assign_container(
            f, products=[win], relating_structure=storeys[f'Этаж {floor_idx}'])
        add_psets(win, 'Pset_WindowCommon', {'IsExternal': True})
        add_qtos(win, 'Qto_WindowBaseQuantities', {
            'Height': height, 'Width': width, 'Area': round(width * height, 3)})

    f.write(out_path)
    print(f'OK: {out_path}')

    # Самопроверка: пересчитать контрольные суммы
    import ifcopenshell.util.element as ue
    check = ifcopenshell.open(out_path)
    spaces = check.by_type('IfcSpace')
    areas = {}
    for sp in spaces:
        # IfcSpace агрегируется в этаж (IfcRelAggregates)
        parent = ue.get_aggregate(sp)
        q = ue.get_psets(sp, qtos_only=True).get('Qto_SpaceBaseQuantities', {})
        areas.setdefault(parent.Name if parent is not None else '?', []).append(
            (sp.Name, q.get('NetFloorArea')))
    for st_name in sorted(areas):
        total = sum(a for _, a in areas[st_name] if a)
        print(f'  {st_name}: {len(areas[st_name])} помещений, сумма площадей {total:.2f} м2')
    print(f'  Элементов: стен={len(check.by_type("IfcWall"))}, '
          f'дверей={len(check.by_type("IfcDoor"))}, окон={len(check.by_type("IfcWindow"))}')


if __name__ == '__main__':
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, '..', 'data', 'demo_building.ifc')
    main(os.path.abspath(out))
