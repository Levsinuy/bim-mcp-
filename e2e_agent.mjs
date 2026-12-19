#!/usr/bin/env node
/**
 * Сквозной сценарий ТЗ (этап 2): документ с требованием → LLM-агент →
 * MCP-сервер → BIM-модель → итоговый документ.
 *
 * LLM-агент работает через z-ai-web-dev-sdk с нативным tool-calling:
 * сам выбирает инструменты MCP, вызывает их через MCP-клиент (STDIO,
 * JSON-RPC 2.0) и формирует итоговую ведомость. Скрипт только связывает
 * LLM с MCP-клиентом — последовательность вызовов решает модель.
 *
 * После завершения проверяет: все ли числа ведомости взяты из ответов
 * инструментов (сверка с эталонным подсчётом из IFC — в verify_schedule.py).
 *
 * Запуск: node e2e_agent.mjs [--requirement path] [--out dir]
 */
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '..');
const MODELS_DIR = resolve(ROOT, 'data');

// ---------------------------------------------------------------- args
const args = process.argv.slice(2);
function arg(name, def) {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : def;
}
const requirementPath = arg('requirement', resolve(HERE, 'requirement_floor3.txt'));
const outDir = resolve(arg('out', resolve(ROOT, 'results')));
mkdirSync(outDir, { recursive: true });

const requirement = readFileSync(requirementPath, 'utf-8');
const log = [];
function logLine(s = '') {
  console.log(s);
  log.push(s);
}

// ---------------------------------------------------------------- MCP client (minimal STDIO JSON-RPC)
class McpClient {
  constructor() {
    this.proc = null;
    this.buffer = '';
    this.nextId = 1;
    this.pending = new Map(); // id -> {resolve, reject}
  }

  start() {
    this.proc = spawn('python3', [resolve(ROOT, 'server', 'bim_server.py')], {
      env: {
        ...process.env,
        BIM_MCP_MODELS_DIR: MODELS_DIR,
        BIM_MCP_EXPORT_DIR: resolve(ROOT, 'export'),
        BIM_MCP_ALLOW_WRITE: '0', // read-only сценарий этапа 2
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    this.proc.stdout.on('data', (d) => this._onData(d));
    this.proc.stderr.on('data', (d) => process.stderr.write(`[server] ${d}`));
  }

  _onData(chunk) {
    this.buffer += chunk.toString('utf-8');
    let idx;
    while ((idx = this.buffer.indexOf('\n')) >= 0) {
      const line = this.buffer.slice(0, idx);
      this.buffer = this.buffer.slice(idx + 1);
      if (!line.trim()) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { continue; }
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      }
    }
  }

  request(method, params) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
      setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`Таймаут запроса ${method}`));
        }
      }, 120000);
    });
  }

  /** Уведомление (без id) — например responses для серверных пингов. */
  notify(method, params) {
    this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', method, params }) + '\n');
  }

  async init() {
    const res = await this.request('initialize', {
      protocolVersion: '2024-11-05',
      capabilities: {},
      clientInfo: { name: 'bim-e2e-agent', version: '1.0' },
    });
    this.notify('notifications/initialized', {});
    return res;
  }

  async listTools() {
    const res = await this.request('tools/list', {});
    return res.tools;
  }

  async callTool(name, args) {
    const res = await this.request('tools/call', { name, arguments: args });
    if (res.isError) throw new Error(res.content[0].text);
    return res.content[0].text;
  }

  stop() {
    if (this.proc) this.proc.kill();
  }
}

// ---------------------------------------------------------------- agent loop
const mcp = new McpClient();
mcp.start();

const toolCallLog = []; // {name, args, result}

async function main() {
  const init = await mcp.init();
  logLine(`=== Сквозной сценарий: документ с требованием → LLM → MCP → BIM ===`);
  logLine(`MCP-сервер: ${init.serverInfo.name} v${init.serverInfo.version}`);
  const tools = await mcp.listTools();
  logLine(`Инструментов доступно: ${tools.length}`);
  logLine();

  const { default: ZAI } = await import(
    '/home/z/.bun/install/global/node_modules/z-ai-web-dev-sdk/dist/index.js');
  const zai = await ZAI.create();

  // OpenAI-совместимые схемы инструментов MCP -> для LLM
  const llmTools = tools.map((t) => ({
    type: 'function',
    function: {
      name: t.name,
      description: t.description,
      parameters: t.inputSchema,
    },
  }));

  const system = `Ты — BIM-ассистент. Твоя задача — выполнить требование из
документа пользователя, используя ТОЛЬКО инструменты MCP-сервера bim-mcp
для получения данных BIM-модели. Правила:
1. Сначала выясни, какие модели доступны (list_models), затем получи
   метаданные (get_model_info).
2. Экономно выбирай инструменты: для ведомости помещений используй
   calculate_quantities (даёт сразу все площади/объёмы/высоты по этажу
   с разбивкой по элементам) и get_spatial_structure (даёт назначения
   помещений LongName). НЕ запрашивай свойства каждого помещения по
   отдельности через get_element_properties — это лишние вызовы.
3. Все числа (площади, высоты, объёмы, количества) бери ИСКЛЮЧИТЕЛЬНО из
   ответов инструментов. Никаких собственных вычислений или оценок.
4. Итоговый документ оформи на русском языке в Markdown: заголовок,
   таблица с данными, итоговая строка, источник и дата.
5. Когда данных достаточно — сформируй итоговый документ и заверши
   работу финальным текстом без вызова инструментов.`;

  const messages = [
    { role: 'system', content: system },
    { role: 'user', content: `Документ с требованием:\n\n${requirement}` },
  ];

  let finalText = null;
  let rounds = 0;
  while (rounds < 30) {
    rounds++;
    const completion = await zai.chat.completions.create({
      messages,
      tools: llmTools,
      tool_choice: 'auto',
      thinking: { type: 'disabled' },
    });
    const msg = completion.choices[0].message;
    messages.push(msg);

    if (msg.tool_calls && msg.tool_calls.length) {
      for (const tc of msg.tool_calls) {
        const fn = tc.function.name;
        let fnArgs = {};
        try { fnArgs = JSON.parse(tc.function.arguments || '{}'); } catch {}
        logLine(`→ LLM вызывает ${fn}(${JSON.stringify(fnArgs)})`);
        let result;
        try {
          result = await mcp.callTool(fn, fnArgs);
        } catch (e) {
          result = JSON.stringify({ error: String(e.message) });
        }
        logLine(`← ${String(result).slice(0, 120)}${String(result).length > 120 ? '…' : ''}`);
        toolCallLog.push({ name: fn, args: fnArgs, result });
        messages.push({ role: 'tool', tool_call_id: tc.id, content: result });
      }
      continue;
    }
    finalText = msg.content;
    break;
  }

  if (!finalText) {
    throw new Error('LLM не завершил формирование документа за 30 раундов');
  }

  logLine();
  logLine('=== ИТОГОВЫЙ ДОКУМЕНТ (артефакт LLM) ===');
  logLine(finalText);

  // Артефакты: журнал вызовов, ведомость, план этажа
  writeFileSync(resolve(outDir, 'tool_calls_log.json'),
    JSON.stringify(toolCallLog, null, 2), 'utf-8');
  writeFileSync(resolve(outDir, 'result_schedule.md'), finalText, 'utf-8');
  writeFileSync(resolve(outDir, 'e2e_session_log.txt'), log.join('\n'), 'utf-8');

  // Автосверка: числа ведомости против эталона из IFC
  const verify = spawnSync('python3', [resolve(HERE, 'verify_schedule.py')], {
    encoding: 'utf-8',
    env: { ...process.env, RESULTS_DIR: outDir },
  });
  const verdict = verify.stdout || verify.stderr;
  logLine();
  logLine('=== АВТОСВЕРКА С ЭТАЛОНОМ IFC ===');
  logLine(verdict.trim());
  writeFileSync(resolve(outDir, 'verification.txt'), verdict, 'utf-8');

  const ok = verify.status === 0;
  logLine(ok ? 'ВЕРДИКТ: ведомость подтверждена данными модели' : 'ВЕРДИКТ: расхождения с моделью!');
  process.exitCode = ok ? 0 : 1;
}

main()
  .catch((e) => { console.error('E2E FAIL:', e); process.exitCode = 1; })
  .finally(() => mcp.stop());
