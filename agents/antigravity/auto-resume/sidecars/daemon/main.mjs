/**
 * Antigravity Auto-Resume Unified Sidecar (v1.2 — Zero-Spawn Resident Worker):
 *   1. Keeps ONE resident Python worker (`worker_service.py`) alive with auto-restart,
 *      eliminating thousands of daily process spawns and cutting UI latency to <5ms.
 *   2. Serves Native Sidecar Aux-Pane Web UI (`ui/dashboard.html`) with `/preload.js` injected
 *      so `window.sidecar.conversationId` automatically tracks whichever conversation is open.
 */
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { SidecarApp, Response } from 'sidecar_sdk';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = join(__dirname, '..', '..');
const DASHBOARD_HTML = join(PLUGIN_ROOT, 'ui', 'dashboard.html');
const WORKER_SERVICE_PY = join(__dirname, 'worker_service.py');
const PYTHON_EXE = process.env.AUTO_RESUME_PYTHON || 'python';

class ResidentWorkerClient {
  constructor() {
    this.child = null;
    this.seq = 1;
    this.pending = new Map();
    this.restarting = false;
    this.closed = false;
    this.spawnWorker();
  }

  spawnWorker() {
    if (this.closed) return;
    const child = spawn(PYTHON_EXE, ['-u', WORKER_SERVICE_PY], {
      stdio: ['pipe', 'pipe', 'ignore'],
      windowsHide: true,
      env: process.env,
    });
    this.child = child;

    const rl = createInterface({ input: child.stdout, crlfDelay: Infinity });
    rl.on('line', (line) => {
      if (!line.trim()) return;
      let msg;
      try {
        msg = JSON.parse(line);
      } catch (_) {
        return;
      }
      const id = msg && msg.id;
      if (id == null || !this.pending.has(id)) return;
      const entry = this.pending.get(id);
      this.pending.delete(id);
      clearTimeout(entry.timer);
      if (msg.ok) {
        entry.resolve(msg.data);
      } else {
        entry.reject(new Error(msg.error || 'Worker action failed'));
      }
    });

    const onDown = (reason) => {
      if (this.child === child) this.child = null;
      for (const [id, entry] of this.pending.entries()) {
        clearTimeout(entry.timer);
        entry.reject(new Error(`Worker exited (${reason})`));
        this.pending.delete(id);
      }
      if (!this.closed && !this.restarting) {
        this.restarting = true;
        setTimeout(() => {
          this.restarting = false;
          this.spawnWorker();
        }, 1500);
      }
    };

    child.on('error', (e) => onDown(e.message));
    child.on('close', (code) => onDown(`code=${code}`));
  }

  call(action, args = {}, timeoutMs = 15000) {
    return new Promise((resolve, reject) => {
      if (!this.child || !this.child.stdin || this.child.stdin.destroyed) {
        this.spawnWorker();
      }
      if (!this.child || !this.child.stdin || this.child.stdin.destroyed) {
        reject(new Error('Resident worker unavailable'));
        return;
      }
      const id = this.seq++;
      const timer = setTimeout(() => {
        if (!this.pending.has(id)) return;
        this.pending.delete(id);
        reject(new Error(`Worker timeout after ${timeoutMs}ms (${action})`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      try {
        this.child.stdin.write(JSON.stringify({ id, action, args }) + '\n');
      } catch (e) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(e);
      }
    });
  }

  shutdown() {
    this.closed = true;
    try {
      if (this.child) this.child.kill();
    } catch (_) {}
  }
}

const worker = new ResidentWorkerClient();
process.on('SIGINT', () => worker.shutdown());
process.on('SIGTERM', () => worker.shutdown());
process.on('exit', () => worker.shutdown());

const app = new SidecarApp();

app.page('/', () => {
  const html = readFileSync(DASHBOARD_HTML, 'utf-8');
  return html.replace('<head>', '<head>\n  <script src="/preload.js"></script>', 1);
});

app.api('/api/snapshot', async (data) => {
  const conv = (data && typeof data.conversationId === 'string' && data.conversationId.trim())
    ? data.conversationId.trim()
    : '__empty__';
  const includeHistory = Boolean(data && (data.includeHistory === 'true' || data.includeHistory === true));
  const forceSync = Boolean(data && (data.forceSync === 'true' || data.forceSync === true));
  try {
    return await worker.call('snapshot', {
      conversation_id: conv,
      include_history: includeHistory,
      force_sync: forceSync,
    });
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e.message || e) }), {
      status: 500,
      contentType: 'application/json',
    });
  }
}, 'GET');

app.api('/api/action', async (data) => {
  const action = (data && data.action) || 'snapshot';
  const args = (data && data.args && typeof data.args === 'object') ? { ...data.args } : {};
  if (!args.conversation_id) {
    args.conversation_id = (data && typeof data.conversationId === 'string' && data.conversationId.trim())
      ? data.conversationId.trim()
      : '__empty__';
  }
  try {
    return await worker.call(action, args);
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e.message || e) }), {
      status: 500,
      contentType: 'application/json',
    });
  }
}, 'POST');

app.run();
