# Демо этапа 3: Script-MCP

## Попытки

1 (из 3 допустимых)

## Итоговый скрипт LLM

```python
storey = next(s for s in file.by_type("IfcBuildingStorey") if s.Name == "Этаж 2")
body_context = next(c for c in file.by_type("IfcGeometricRepresentationSubContext") if c.ContextIdentifier == "Body")
wall = ifcopenshell.api.root.create_entity(file, ifc_class="IfcWall", name="Стена от LLM")
rep = ifcopenshell.api.geometry.create_2pt_wall(file, element=wall, context=body_context, p1=(1000, 2000), p2=(9000, 2000), elevation=3300, height=3300, thickness=200)
ifcopenshell.api.geometry.assign_representation(file, product=wall, representation=rep)
ifcopenshell.api.aggregate.assign_object(file, products=[wall], relating_object=storey)
print(wall.GlobalId, wall.Name)
```

## Результат

- статус: ok
- diff: {"added_entities":18,"removed_entities":0,"modified_entities":2}
- копия: /home/z/my-project/bim-mcp/sandbox/20261219_094416_464f4b/demo_building.ifc
- stdout:

```
295vz4QMnCCAlM0r2pTEUU Стена от LLM

```

## Контроль

- OK: скрипт выполнен (попыток: 1)
- OK: diff фиксирует новую IfcWall
- OK: stdout подтверждает создание стены
- OK: изолированная копия существует
- OK: независимая проверка копии: стена в файле
- OK: оригинал не изменён (md5)
