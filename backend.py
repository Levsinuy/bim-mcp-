#!/usr/bin/env python3
"""Адаптер BIM-бэкенда: IfcOpenShell.

Контракт адаптера (см. CONTRACT.md): детерминированные операции чтения над IFC-
моделью. Слой MCP (bim_server.py) не знает о IfcOpenShell и общается только с
методами этого класса; сам класс не знает о MCP и не вызывает LLM.

Все длины нормализуются в метры (единицы файла, напр. мм, конвертируются через
unit_scale), площади — в м², объёмы — в м³. Ключи ответов несут суффиксы единиц.
"""
from __future__ import annotations

import math
import os
import time
from typing import Any, Optional

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element as ue
import ifcopenshell.util.unit as uu

# Классы, которые не считаются «элементами модели» при подсчёте статистики
_NON_PRODUCT_PREFIXES = ('IfcRelationship', 'IfcProperty', 'IfcQuantity')


class BimBackendError(Exception):
    """Ошибка адаптера: код + человекочитаемое сообщение."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class IfcOpenShellBackend:
    """Read-only доступ к одному каталогу IFC-моделей."""

    def __init__(self, models_dir: str):
        self.models_dir = os.path.abspath(models_dir)
        self._cache: dict[str, Any] = {}  # name -> (file, unit_scale)

    # ------------------------------------------------------------------ infra

    def _model_path(self, name: str) -> str:
        safe = os.path.basename(name)
        if not safe.lower().endswith('.ifc'):
            safe += '.ifc'
        path = os.path.join(self.models_dir, safe)
        if not os.path.exists(path):
            raise BimBackendError('model_not_found',
                                  f'Модель {safe!r} не найдена в {self.models_dir}')
        return path

    def _load(self, name: str):
        key = os.path.basename(name)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = self._model_path(name)
        file = ifcopenshell.open(path)
        scale = uu.calculate_unit_scale(file)  # множитель единиц файла к метрам
        self._cache[key] = (file, scale)
        return file, scale

    @staticmethod
    def _storey_of(element) -> Optional[str]:
        """Этаж элемента: IfcRelContainedInSpatialStructure либо агрегат."""
        container = ue.get_container(element)
        if container is not None and container.is_a('IfcSpatialStructureElement'):
            return container.Name
        parent = ue.get_aggregate(element)
        if parent is not None and parent.is_a('IfcSpatialStructureElement'):
            return parent.Name
        return None

    # ------------------------------------------------------------------ tools

    def list_models(self) -> dict:
        models = []
        for fn in sorted(os.listdir(self.models_dir)):
            if not fn.lower().endswith('.ifc'):
                continue
            p = os.path.join(self.models_dir, fn)
            models.append({
                'name': fn,
                'size_bytes': os.path.getsize(p),
                'modified': time.strftime('%Y-%m-%dT%H:%M:%S',
                                          time.gmtime(os.path.getmtime(p))),
            })
        return {'models': models}

    def get_model_info(self, name: str) -> dict:
        file, scale = self._load(name)
        project = file.by_type('IfcProject')
        project_name = project[0].Name if project else None

        # Единицы: множитель к СИ-метру + человекочитаемое имя длины
        length_unit = 'METRE'
        for u in file.by_type('IfcSIUnit') + file.by_type('IfcConversionBasedUnit'):
            try:
                if u.UnitType == 'LENGTHUNIT':
                    length_unit = getattr(u, 'Prefix', None) or 'METRE'
                    if u.is_a('IfcConversionBasedUnit'):
                        length_unit = u.Name
                    break
            except AttributeError:
                continue

        counts: dict[str, int] = {}
        for entity in file:
            if entity.is_a('IfcProduct'):
                cls = entity.is_a()
                counts[cls] = counts.get(cls, 0) + 1

        storeys = sorted(
            ({'name': s.Name, 'elevation_m': round((s.Elevation or 0) * scale, 3)}
             for s in file.by_type('IfcBuildingStorey')),
            key=lambda d: d['elevation_m'])

        disciplines = []
        if any(c.startswith('IfcWall') or c in ('IfcDoor', 'IfcWindow', 'IfcSpace')
               for c in counts):
            disciplines.append('Architecture')
        if any('IfcBeam' in c or 'IfcColumn' in c or 'IfcSlab' in c for c in counts):
            disciplines.append('Structural')

        return {
            'project': {'name': project_name},
            'schema': file.schema,
            'units': {
                'length': length_unit,
                'length_factor_to_si_m': scale,
                'area': 'm2', 'volume': 'm3',
            },
            'counts_by_class': dict(sorted(counts.items())),
            'storeys': storeys,
            'disciplines': disciplines,
        }

    def get_spatial_structure(self, name: str) -> dict:
        file, scale = self._load(name)

        def node(el) -> dict:
            out = {'type': el.is_a(), 'name': el.Name, 'global_id': el.GlobalId}
            if el.is_a('IfcSpace'):
                out['long_name'] = el.LongName
            if el.is_a('IfcBuildingStorey'):
                out['elevation_m'] = round((el.Elevation or 0) * scale, 3)
            children = sorted(
                ue.get_decomposition(el, is_recursive=False),
                key=lambda c: (getattr(c, 'Name', '') or ''))
            # пространства добавляются из декомпозиции этажа
            out['children'] = [node(c) for c in children
                               if c.is_a() in ('IfcSite', 'IfcBuilding',
                                               'IfcBuildingStorey', 'IfcSpace')]
            return out

        return {'tree': [node(p) for p in file.by_type('IfcProject')]}

    def query_elements(self, name: str, ifc_class: Optional[str] = None,
                       name_contains: Optional[str] = None,
                       storey: Optional[str] = None,
                       predefined_type: Optional[str] = None,
                       limit: int = 50) -> dict:
        file, _ = self._load(name)

        if ifc_class and not ifc_class.startswith('Ifc'):
            ifc_class = 'Ifc' + ifc_class.capitalize()
        cls_filter = ifc_class or 'IfcElement'

        matched = []
        for el in file.by_type(cls_filter if ifc_class else 'IfcElement'):
            if name_contains and name_contains.lower() not in (el.Name or '').lower():
                continue
            st = self._storey_of(el)
            if storey and (st or '').lower() != storey.lower():
                continue
            ptype = ue.get_predefined_type(el)
            if predefined_type and (ptype or '').upper() != predefined_type.upper():
                continue
            matched.append({
                'global_id': el.GlobalId,
                'id': el.id(),
                'ifc_class': el.is_a(),
                'name': el.Name,
                'long_name': getattr(el, 'LongName', None),
                'storey': st,
                'predefined_type': ptype,
            })

        matched.sort(key=lambda e: (e['storey'] or '', e['name'] or ''))
        limit = max(1, min(int(limit), 200))
        return {
            'elements': matched[:limit],
            'total_matched': len(matched),
            'returned': min(len(matched), limit),
            'limit_applied': limit,
        }

    def get_element_properties(self, name: str, global_id: Optional[str] = None,
                               element_id: Optional[int] = None) -> dict:
        file, _ = self._load(name)
        el = None
        if global_id:
            try:
                el = file.by_guid(global_id)
            except RuntimeError:
                raise BimBackendError('element_not_found',
                                      f'Элемент с GlobalId {global_id!r} не найден')
        elif element_id is not None:
            try:
                el = file.by_id(int(element_id))
            except (RuntimeError, ValueError):
                raise BimBackendError('element_not_found',
                                      f'Элемент с id #{element_id} не найден')
        else:
            raise BimBackendError('bad_params',
                                  'Нужен global_id или element_id')

        psets = ue.get_psets(el, psets_only=True)
        qtos = ue.get_psets(el, qtos_only=True)
        for bag in (psets, qtos):
            for k in list(bag):
                bag[k].pop('id', None)  # служебное поле ifcopenshell не отдаём

        return {
            'element': {
                'global_id': el.GlobalId,
                'id': el.id(),
                'ifc_class': el.is_a(),
                'name': el.Name,
                'long_name': getattr(el, 'LongName', None),
                'storey': self._storey_of(el),
                'predefined_type': ue.get_predefined_type(el),
            },
            'psets': psets,
            'qtos': qtos,
        }

    def calculate_quantities(self, name: str, ifc_class: str = 'IfcSpace',
                             storey: Optional[str] = None) -> dict:
        file, _ = self._load(name)
        if not ifc_class.startswith('Ifc'):
            ifc_class = 'Ifc' + ifc_class.capitalize()

        elements = []
        for el in file.by_type(ifc_class):
            st = self._storey_of(el)
            if storey and (st or '').lower() != storey.lower():
                continue
            qtos = ue.get_psets(el, qtos_only=True)
            elements.append({'el': el, 'storey': st, 'qtos': qtos})

        # Словарь синонимов количеств: ключ ответа -> возможные имена в Qto
        area_keys = ('NetFloorArea', 'GrossFloorArea', 'Area', 'NetArea')
        vol_keys = ('NetVolume', 'GrossVolume', 'Volume')
        len_keys = ('Length', 'NetLength')
        height_keys = ('Height', 'FinishCeilingHeight')

        def pick(qtos: dict, keys: tuple) -> Optional[float]:
            for q in qtos.values():
                for k in keys:
                    if k in q and isinstance(q[k], (int, float)):
                        return float(q[k])
            return None

        count = len(elements)
        sum_area = sum(pick(e['qtos'], area_keys) or 0 for e in elements) or None
        sum_vol = sum(pick(e['qtos'], vol_keys) or 0 for e in elements) or None
        sum_len = sum(pick(e['qtos'], len_keys) or 0 for e in elements) or None
        sum_height = sum(pick(e['qtos'], height_keys) or 0 for e in elements) or None
        with_qto = sum(1 for e in elements if e['qtos'])

        by_element = []
        for e in sorted(elements, key=lambda x: (x['storey'] or '',
                                                 x['el'].Name or '')):
            by_element.append({
                'global_id': e['el'].GlobalId,
                'name': e['el'].Name,
                'long_name': getattr(e['el'], 'LongName', None),
                'storey': e['storey'],
                'net_floor_area_m2': pick(e['qtos'], area_keys),
                'net_volume_m3': pick(e['qtos'], vol_keys),
                'height_m': pick(e['qtos'], height_keys),
            })

        metrics = {'count': count}
        if sum_area is not None:
            metrics['sum_net_floor_area_m2'] = round(sum_area, 3)
        if sum_vol is not None:
            metrics['sum_net_volume_m3'] = round(sum_vol, 3)
        if sum_len is not None:
            metrics['sum_length_m'] = round(sum_len, 3)
        if sum_height is not None and count:
            metrics['sum_height_m'] = round(sum_height, 3)
        metrics['by_element'] = by_element

        return {
            'filter': {'ifc_class': ifc_class, 'storey': storey},
            'metrics': metrics,
            'coverage': {'elements_with_qto': with_qto, 'elements_total': count},
        }

    def export_view(self, name: str, storey: Optional[str] = None,
                    out_dir: Optional[str] = None) -> dict:
        """План этажа в PNG: стены/двери/окна из геометрии, помещения — подписи."""
        file, scale = self._load(name)
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.font_manager as fm
        for font in ('/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
            if os.path.exists(font):
                fm.fontManager.addfont(font)
        import matplotlib.pyplot as plt
        plt.rcParams['font.sans-serif'] = ['Noto Sans SC', 'DejaVu Sans']
        plt.rcParams['axes.unicode_minus'] = False

        storeys = file.by_type('IfcBuildingStorey')
        if storey:
            target = next((s for s in storeys
                           if (s.Name or '').lower() == storey.lower()), None)
            if target is None:
                raise BimBackendError('storey_not_found',
                                      f'Этаж {storey!r} не найден')
        else:
            target = storeys[0] if storeys else None
        storey_name = target.Name if target is not None else '(весь проект)'

        s = ifcopenshell.geom.settings()
        s.set('use-world-coords', True)

        fig, ax = plt.subplots(figsize=(12, 8), constrained_layout=True)
        drawn = {'walls': 0, 'doors': 0, 'windows': 0}
        labels = []

        for el in file.by_type('IfcElement'):
            st = self._storey_of(el)
            if target is not None and st != target.Name:
                continue
            if el.Representation:
                try:
                    shape = ifcopenshell.geom.create_shape(s, el)
                except RuntimeError:
                    shape = None
                if shape is not None:
                    verts = shape.geometry.verts
                    faces = shape.geometry.faces
                    if verts and faces:
                        pts = [(verts[i] * scale, verts[i + 1] * scale)
                               for i in range(0, len(verts), 3)]
                        xs = [p[0] for p in pts]
                        ys = [p[1] for p in pts]
                        if el.is_a('IfcWall'):
                            ax.fill(xs, ys, color='#8d9aa8', linewidth=0.4,
                                    edgecolor='#4a5560')
                            drawn['walls'] += 1
                        elif el.is_a('IfcDoor'):
                            ax.fill(xs, ys, color='#c0392b', linewidth=0.3)
                            drawn['doors'] += 1
                        elif el.is_a('IfcWindow'):
                            ax.fill(xs, ys, color='#2980b9', linewidth=0.3)
                            drawn['windows'] += 1
                        continue
            # Нет геометрии — рисуем маркер по ObjectPlacement и габаритам
            if el.is_a() in ('IfcDoor', 'IfcWindow'):
                placement = getattr(el, 'ObjectPlacement', None)
                if placement is None:
                    continue
                loc = placement.RelativePlacement.Location.Coordinates
                x, y = loc[0] * scale, loc[1] * scale
                w = (getattr(el, 'OverallWidth', None) or 1000) * scale / 2
                h = 0.25  # полметра «толщины» маркера на плане
                if el.is_a('IfcDoor'):
                    ax.add_patch(plt.Rectangle((x - w, y - h / 2), 2 * w, h,
                                               facecolor='#c0392b', edgecolor='none'))
                    drawn['doors'] += 1
                else:
                    ax.add_patch(plt.Rectangle((x - w, y - h / 2), 2 * w, h,
                                               facecolor='#2980b9', edgecolor='none'))
                    drawn['windows'] += 1

        # Помещения: контур из геометрии + подпись с номером и площадью
        for sp in file.by_type('IfcSpace'):
            parent = ue.get_aggregate(sp)
            if target is not None and (parent is None or parent.Name != target.Name):
                continue
            if not sp.Representation:
                continue
            try:
                shape = ifcopenshell.geom.create_shape(s, sp)
            except RuntimeError:
                continue
            verts = shape.geometry.verts
            pts = [(verts[i] * scale, verts[i + 1] * scale)
                   for i in range(0, len(verts), 3)]
            if not pts:
                continue
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            q = ue.get_psets(sp, qtos_only=True).get('Qto_SpaceBaseQuantities', {})
            area = q.get('NetFloorArea')
            label = sp.Name or ''
            if getattr(sp, 'LongName', None):
                label += f'\n{sp.LongName}'
            if area is not None:
                label += f'\n{area:.1f} м²'
            labels.append((cx, cy, label))
            drawn.setdefault('spaces', 0)
            drawn['spaces'] = drawn.get('spaces', 0) + 1

        for cx, cy, text in labels:
            ax.text(cx, cy, text, ha='center', va='center', fontsize=6.5,
                    color='#1a1a2e')

        ax.set_title(f'План: {storey_name} — {name}', fontsize=11)
        ax.set_aspect('equal')
        ax.set_xlabel('X, м')
        ax.set_ylabel('Y, м')
        ax.grid(True, linestyle=':', alpha=0.4)

        out_dir = out_dir or os.path.join(os.path.dirname(self.models_dir), 'export')
        os.makedirs(out_dir, exist_ok=True)
        slug = (storey_name or 'plan').replace(' ', '_').lower()
        out_path = os.path.join(out_dir, f'{slug}_plan.png')
        fig.savefig(out_path, dpi=140)
        plt.close(fig)

        return {
            'image_path': out_path,
            'storey': storey_name,
            'format': 'png',
            'elements_drawn': drawn,
        }
