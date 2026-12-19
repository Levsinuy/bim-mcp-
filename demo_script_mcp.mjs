#!/usr/bin/env node
/**
 * Демо этапа 3 ТЗ (Script-MCP): LLM генерирует Python-скрипт создания
 * стены в BIM-модели, run_script исполняет его в ИЗОЛИРОВАННОЙ КОПИИ
 * и возвращает evidence: лог, структурный diff, путь к копии.
 *
 * Критерий готовности (ТЗ): «LLM создаёт простой элемент (стена) в копии;
 * diff показывает изменения». Здесь проверяется именно LLM-генерация скрипта
 * (не готовый скрипт из тестов): модель пишет код по словесному требованию.
 *
 * Запуск: BIM_MCP_ALLOW_WRITE=1 node demo_script_mcp.mjs
 */
import { writeFileSync, readFileSync, existsSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '..');
const MODELS_DIR = resolve(ROOT, 'data');
const OUT_DIR = resolve(ROOT, 'results');

const md5 = (p) => createHash('md5').update(readFileSync(p)).digest('hex');

function main() {
  const modelPath = resolve(MODELS_DIR, 'demo_building.ifc');
  const originalMd5 = md5(modelPath);

  // --- MCP-клиент: один вызов run_script (STDIO, JSON-RPC 2.0) ---
  const server = spawn('python3', [resolve(ROOT, 'server', 'bim_server.py')], {
    env: {
      ...process.env,
      BIM_MCP_MODELS_DIR: MODELS_DIR,
      BIM_MCP_SANDBOX_DIR: resolve(ROOT, 'sandbox'),
      BIM_MCP_ALLOW_WRITE: '1',
    },
    stdio: ['pipe', 'pipe', 'pipe'],
  });

  let buf = '';
  const pending = new Map();
  let nextId = 1;
  server.stdout.on('data', (d) => {
    buf += d.toString();
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i);
      buf = buf.slice(i + 1);
      if (!line.trim()) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { continue; }
      if (msg.id !== undefined && pending.has(msg.id)) {
        pending.get(msg.id)(msg);
        pending.delete(msg.id);
      }
    }
  });
  server.stderr.on('data', (d) => process.stderr.write(`[server] ${d}`));

  const request = (method, params) => new Promise((res, rej) => {
    const id = nextId++;
    pending.set(id, (msg) => msg.error ? rej(new Error(msg.error.message)) : res(msg.result));
    server.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
  });

  async function run() {
    await request('initialize', {
      protocolVersion: '2024-11-05', capabilities: {},
      clientInfo: { name: 'script-mcp-demo', version: '1.0' },
    });
    server.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');

    console.log('=== Этап 3 ТЗ: Script-MCP — LLM генерирует скрипт создания стены ===\n');

    const { default: ZAI } = await import(
      '/home/z/.bun/install/global/node_modules/z-ai-web-dev-sdk/dist/index.js');
    const zai = await ZAI.create();

    // Требование + точные сигнатуры API песочницы (как это делается в реальном
    // развёртывании: сервер документирует свой контракт генерации скриптов)
    const taskDesc =
      'Требование: создать наружную несущую стену с именем "Стена от LLM" ' +
      'на этаже "Этаж 2" — от точки (1000, 2000) мм до точки (9000, 2000) мм, ' +
      'отметка 3300 мм (низ этажа 2), высота 3300 мм, толщина 200 мм. ' +
      'В конце скрипта распечатай GlobalId и имя стены: print(wall.GlobalId, wall.Name).\n\n' +
      'Контекст исполнения: переменная file (ifcopenshell.file, копия IFC4-модели, ' +
      'единицы файла — миллиметры); уже импортированы ifcopenshell, ' +
      'ifcopenshell.api.root, ifcopenshell.api.geometry, ifcopenshell.api.aggregate.\n\n' +
      'Точные сигнатуры (IfcOpenShell 0.9, только позиционные аргументы file):\n' +
      '- storey = next(s for s in file.by_type("IfcBuildingStorey") if s.Name == "Этаж 2")\n' +
      '- wall = ifcopenshell.api.root.create_entity(file, ifc_class="IfcWall", name="...")\n' +
      '- rep = ifcopenshell.api.geometry.create_2pt_wall(file, element=wall, ' +
      'context=body_context, p1=(1000, 2000), p2=(9000, 2000), elevation=3300, ' +
      'height=3300, thickness=200)\n' +
      '- ifcopenshell.api.geometry.assign_representation(file, product=wall, representation=rep)\n' +
      '- ifcopenshell.api.aggregate.assign_object(file, products=[wall], relating_object=storey)\n' +
      'Для body_context: body_context = next(c for c in ' +
      'file.by_type("IfcGeometricRepresentationSubContext") if c.ContextIdentifier == "Body")';

    let script = null;
    let d = null;
    let attemptsLog = [];

    // Агентный цикл Script-MCP: генерация → запуск → evidence → исправление
    for (let attempt = 1; attempt <= 3; attempt++) {
      const messages = [
        { role: 'system', content:
          'Ты пишешь короткие Python-скрипты для BIM. Отвечай ТОЛЬКО кодом ' +
          'Python без markdown-обёртки и без пояснений.' },
        { role: 'user', content: taskDesc },
      ];
      if (attempt > 1 && attemptsLog.length) {
        messages.push({
          role: 'user',
          content: 'Предыдущая попытка не удалась. Скрипт:\n\n' +
            attemptsLog[attemptsLog.length - 1].script +
            '\n\nОшибка выполнения:\n\n' +
            attemptsLog[attemptsLog.length - 1].stderr +
            '\n\nИсправь скрипт и верни его целиком.',
        });
      }
      const completion = await zai.chat.completions.create({
        messages,
        thinking: { type: 'disabled' },
      });
      script = completion.choices[0].message.content.trim()
        .replace(/^```[a-zA-Z]*\n?/, '').replace(/```\s*$/, '').trim();
      console.log(`--- Попытка ${attempt}: скрипт LLM ---`);
      console.log(script);

      const res = await request('tools/call', {
        name: 'run_script',
        arguments: { model: 'demo_building.ifc', script, timeout_s: 30 },
      });
      const envelope = JSON.parse(res.content[0].text);
      d = envelope.data;
      console.log(`статус: ${d.status} | diff: ${JSON.stringify(d.diff.summary)}`);
      if (d.status === 'ok' && d.diff.summary.added_entities >= 1) break;
      attemptsLog.push({ script, stderr: (d.stderr || '').slice(0, 1500) });
      console.log('→ отправляю ошибку обратно LLM для исправления…\n');
    }

    console.log('\n--- Ответ run_script (итог): ---');
    console.log('статус:', d.status, '| длительность:', d.duration_s, 'с');
    console.log('stdout:', d.stdout.trim());
    if (d.stderr) console.log('stderr:', d.stderr.trim().slice(0, 500));
    console.log('diff:', JSON.stringify(d.diff.summary));
    const added = d.diff.details.filter((x) => x.change === 'added');
    for (const a of added.slice(0, 5)) {
      console.log('  +', a.entity.slice(0, 100));
    }
    console.log('копия:', d.copy_path);

    // 3. Контроль: оригинал не тронут, копия содержит стену
    const checks = [];
    const attempts = attemptsLog.length + (d.status === 'ok' ? 1 : 0);
    checks.push([`скрипт выполнен (попыток: ${attempts})`, d.status === 'ok']);
    // STEP-файлы пишут имена сущностей в верхнем регистре (IFCWALL)
    const ok3 = d.diff.summary.added_entities >= 1
      && added.some((x) => x.entity.toUpperCase().includes('IFCWALL'));
    checks.push(['diff фиксирует новую IfcWall', ok3]);
    const ok4 = (d.stdout || '').includes('Стена от LLM');
    checks.push(['stdout подтверждает создание стены', ok4]);
    const ok5 = existsSync(d.copy_path);
    checks.push(['изолированная копия существует', ok5]);

    // 4. Перепроверка копии независимым парсером
    const verify = spawnSync('python3', ['-c', `
import ifcopenshell, sys
f = ifcopenshell.open(${JSON.stringify(d.copy_path)})
walls = [w for w in f.by_type('IfcWall') if w.Name == 'Стена от LLM']
print('WALL_FOUND' if walls else 'WALL_MISSING', walls[0].GlobalId if walls else '')
`], { encoding: 'utf-8' });
    const ok6 = verify.stdout.includes('WALL_FOUND');
    checks.push(['независимая проверка копии: стена в файле', ok6]);

    console.log('\n--- Контроль этапа 3: ---');
    const okMd5 = md5(modelPath) === originalMd5;
    checks.push(['оригинал не изменён (md5)', okMd5]);
    let allOk = true;
    for (const [label, ok] of checks) {
      console.log(`${ok ? '[OK]  ' : '[FAIL]'} ${label}`);
      if (!ok) allOk = false;
    }
    console.log(allOk
      ? '\nЭТАП 3 ЗАСЧИТАН: LLM создал элемент в изолированной копии, diff и лог подтверждают изменения.'
      : '\nЭТАП 3 НЕ ПРОЙДЕН.');

    writeFileSync(resolve(OUT_DIR, 'script_mcp_demo.md'),
      `# Демо этапа 3: Script-MCP\n\n## Попытки\n\n${attemptsLog.length + (d.status === 'ok' ? 1 : 0)} (из 3 допустимых)\n\n` +
      `## Итоговый скрипт LLM\n\n\`\`\`python\n${script}\n\`\`\`\n\n` +
      `## Результат\n\n- статус: ${d.status}\n- diff: ${JSON.stringify(d.diff.summary)}\n` +
      `- копия: ${d.copy_path}\n- stdout:\n\n\`\`\`\n${d.stdout}\n\`\`\`\n\n` +
      `## Контроль\n\n${checks.map(([l, ok]) => `- ${ok ? 'OK' : 'FAIL'}: ${l}`).join('\n')}\n`,
      'utf-8');

    process.exitCode = allOk ? 0 : 1;
  }

  run()
    .catch((e) => { console.error('DEMO FAIL:', e); process.exitCode = 1; })
    .finally(() => server.kill());
}

main();
