import { readFileSync, existsSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn, execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { homedir } from 'node:os';
import { SidecarApp, Response } from 'sidecar_sdk';

const execFileAsync = promisify(execFile);
const HERE = dirname(fileURLToPath(import.meta.url));
const app = new SidecarApp();

const DAEMON_PORT = Number(process.env.AGENTPOD_PORT || 48380);
const DAEMON_URL = `http://127.0.0.1:${DAEMON_PORT}`;
const AGENTPOD_REPO = process.env.AGENTPOD_REPO || 'D:\\AntiGravity\\sandboxie-plus';
const PYTHON_EXE = process.env.AGENTPOD_PYTHON || 'python.exe';

let daemonProcess = null;
let consecutiveFastExits = 0;
let lastSpawnAt = 0;
const MAX_FAST_EXIT_RETRIES = 5;

async function isDaemonAlive() {
  try {
    const res = await fetch(`${DAEMON_URL}/health`, { signal: AbortSignal.timeout(800) });
    return res.ok;
  } catch {
    return false;
  }
}

async function startDaemon(isManual = false) {
  if (isManual) {
    consecutiveFastExits = 0;
    if (daemonProcess && !daemonProcess.killed) {
      try { daemonProcess.kill(); } catch {}
      daemonProcess = null;
      await new Promise((r) => setTimeout(r, 500));
    }
  } else if (await isDaemonAlive()) {
    console.log(`[AgentPod Sidecar] Reuse already-running AgentPod Daemon at ${DAEMON_URL}`);
    return;
  }

  if (daemonProcess && !daemonProcess.killed) return;

  console.log(`[AgentPod Sidecar] Starting AgentPod Daemon on port ${DAEMON_PORT}...`);
  lastSpawnAt = Date.now();

  try {
    const proc = spawn(
      PYTHON_EXE,
      ['-X', 'utf8', '-m', 'agentpod.server', '--port', String(DAEMON_PORT)],
      {
        cwd: AGENTPOD_REPO,
        env: { ...process.env, PYTHONPATH: AGENTPOD_REPO, PYTHONUTF8: '1' },
        stdio: ['ignore', 'inherit', 'inherit'],
        windowsHide: true,
        detached: false,
      }
    );
    daemonProcess = proc;

    proc.on('exit', (code, signal) => {
      console.log(`[AgentPod Sidecar] Daemon exited: code=${code}, signal=${signal}`);
      if (daemonProcess !== proc) return;
      daemonProcess = null;

      if (Date.now() - lastSpawnAt < 3000) consecutiveFastExits += 1;
      else consecutiveFastExits = 0;

      if (consecutiveFastExits > MAX_FAST_EXIT_RETRIES) {
        console.error('[AgentPod Sidecar] Daemon crashed repeatedly; stopping auto-restart.');
        return;
      }
      const backoff = Math.min(10000, 1000 * Math.pow(2, Math.max(0, consecutiveFastExits - 1)));
      setTimeout(() => { if (!daemonProcess) startDaemon(false); }, backoff);
    });

    proc.on('error', (err) => console.error('[AgentPod Sidecar] Spawn error:', err));
  } catch (err) {
    console.error('[AgentPod Sidecar] Failed to spawn daemon:', err);
  }
}

process.on('exit', () => {
  if (daemonProcess && !daemonProcess.killed) {
    try { daemonProcess.kill(); } catch {}
  }
});
process.on('SIGINT', () => process.exit());
process.on('SIGTERM', () => process.exit());

startDaemon(false);

// Static UI pages & assets
app.page('/', () => readFileSync(join(HERE, 'index.html'), 'utf8'));
for (const jsFile of ['app.js', 'annotator.js']) {
  app.page(`/${jsFile}`, () => readFileSync(join(HERE, jsFile), 'utf8'));
}
app.api('/styles.css', () =>
  new Response(readFileSync(join(HERE, 'styles.css'), 'utf8'), { contentType: 'text/css' }),
  'GET'
);

app.api('/api/status', async () => ({
  ok: true,
  daemon_alive: await isDaemonAlive(),
  daemon_managed: daemonProcess !== null && !daemonProcess.killed,
  port: DAEMON_PORT,
}));

app.api('/api/restart-daemon', async () => {
  await startDaemon(true);
  return { ok: true, message: 'AgentPod Daemon restarted' };
});

// Unified proxy to local AgentPod HTTP Daemon (keeps browser CSP completely clean)
app.api('/api/daemon', async (data) => {
  const method = (data?.method || 'GET').toUpperCase();
  const path = data?.path || '/health';
  const body = data?.body;
  try {
    const opts = { method, signal: AbortSignal.timeout(30000) };
    if (body !== undefined && method !== 'GET' && method !== 'HEAD') {
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(`${DAEMON_URL}${path}`, opts);
    const text = await res.text();
    try {
      return JSON.parse(text);
    } catch {
      return { ok: res.ok, status: res.status, text };
    }
  } catch (err) {
    return { ok: false, error: String(err.message || err) };
  }
});

function resolveWorkspaceRoot(data) {
  if (data?.root && existsSync(data.root)) return data.root;
  if (data?.workspaceUri) {
    try {
      const u = new URL(data.workspaceUri);
      let p = decodeURIComponent(u.pathname);
      if (process.platform === 'win32' && p.startsWith('/')) p = p.slice(1);
      if (existsSync(p)) return p;
    } catch {}
  }
  if (existsSync(AGENTPOD_REPO)) return AGENTPOD_REPO;
  const cwd = resolve(process.cwd());
  const pluginDir = resolve(HERE, '..', '..');
  if (!cwd.toLowerCase().startsWith(pluginDir.toLowerCase())) return cwd;
  return homedir();
}

function saveAnnotatedPng(data) {
  const root = resolveWorkspaceRoot(data);
  if (!data?.base64) throw new Error('No image data provided');
  const rawData = data.base64.replace(/^data:image\/\w+;base64,/, '');
  const buffer = Buffer.from(rawData, 'base64');
  const outDir = join(root, '.gemini', 'annotated');
  if (!existsSync(outDir)) mkdirSync(outDir, { recursive: true });
  const tag = (data.podId || data.title || 'agentpod').replace(/[^a-zA-Z0-9_\-\.]/g, '_');
  const fileName = `annotated_${tag}_${Date.now()}.png`;
  const fullPath = join(outDir, fileName);
  writeFileSync(fullPath, buffer);
  return { fullPath, fileName };
}

app.api('/api/save-annotated-image', (data) => {
  try {
    const { fullPath, fileName } = saveAnnotatedPng(data);
    return { ok: true, success: true, fullPath, name: fileName };
  } catch (err) {
    return { ok: false, error: String(err.message || err) };
  }
});

app.api('/api/copy-image-to-clipboard', async (data) => {
  try {
    const { fullPath, fileName } = saveAnnotatedPng(data);
    const psScript =
      'Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; ' +
      '$img = [System.Drawing.Image]::FromFile($env:AGENTPOD_IMG_PATH); ' +
      'try { [System.Windows.Forms.Clipboard]::SetImage($img) } finally { $img.Dispose() }';
    await execFileAsync(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-STA', '-ExecutionPolicy', 'Bypass', '-Command', psScript],
      { env: { ...process.env, AGENTPOD_IMG_PATH: fullPath }, windowsHide: true }
    );
    return { ok: true, success: true, fullPath, name: fileName };
  } catch (err) {
    return { ok: false, error: String(err.message || err) };
  }
});

app.run();
