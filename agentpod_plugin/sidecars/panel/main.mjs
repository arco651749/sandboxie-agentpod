import { readFileSync, existsSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';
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
const CANDIDATE_REPO = resolve(HERE, '..', '..', '..');
const REPO_PATH_FILE = resolve(HERE, '..', '..', 'repo_path.txt');
function resolveAgentPodRepo() {
  if (process.env.AGENTPOD_REPO) return process.env.AGENTPOD_REPO;
  if (existsSync(join(CANDIDATE_REPO, 'agentpod', 'server.py'))) return CANDIDATE_REPO;
  try {
    if (existsSync(REPO_PATH_FILE)) {
      const saved = readFileSync(REPO_PATH_FILE, 'utf8').trim();
      if (saved && existsSync(join(saved, 'agentpod', 'server.py'))) return saved;
    }
  } catch {}
  return 'D:\\AntiGravity\\sandboxie-plus';
}
const AGENTPOD_REPO = resolveAgentPodRepo();
const PYTHON_EXE = process.env.AGENTPOD_PYTHON || 'python.exe';

const ALLOWED_METHODS = new Set(['GET', 'POST', 'DELETE']);
const MAX_BASE64_LEN = 20 * 1024 * 1024; // 20 MiB cap for annotated PNG uploads
const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

let daemonProcess = null;
let daemonStarting = false;
let consecutiveFastExits = 0;
let lastSpawnAt = 0;
const MAX_FAST_EXIT_RETRIES = 5;

function readDaemonToken() {
  if (process.env.AGENTPOD_TOKEN) return process.env.AGENTPOD_TOKEN.trim();
  const base = process.env.LOCALAPPDATA || homedir();
  const tokPath = join(base, 'AgentPod', `daemon_${DAEMON_PORT}.token`);
  try {
    if (existsSync(tokPath)) return readFileSync(tokPath, 'utf8').trim();
  } catch {}
  return '';
}

async function isDaemonAlive() {
  try {
    const res = await fetch(`${DAEMON_URL}/health`, { signal: AbortSignal.timeout(800) });
    return res.ok;
  } catch {
    return false;
  }
}

async function startDaemon(isManual = false) {
  if (daemonStarting) return;
  daemonStarting = true;
  try {
    if (isManual) {
      consecutiveFastExits = 0;
      if (daemonProcess && !daemonProcess.killed) {
        try { daemonProcess.kill(); } catch {}
        daemonProcess = null;
        await new Promise((r) => setTimeout(r, 500));
      } else if (await isDaemonAlive()) {
        // An external daemon is already listening on DAEMON_PORT; avoid port collision crash
        console.log(`[AgentPod Sidecar] External Daemon already running at ${DAEMON_URL}; skipping duplicate spawn.`);
        return;
      }
    } else if (await isDaemonAlive()) {
      console.log(`[AgentPod Sidecar] Reuse already-running AgentPod Daemon at ${DAEMON_URL}`);
      return;
    }

    if (daemonProcess && !daemonProcess.killed) return;

    console.log(`[AgentPod Sidecar] Starting AgentPod Daemon on port ${DAEMON_PORT}...`);
    lastSpawnAt = Date.now();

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
  } finally {
    daemonStarting = false;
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
  app.api(`/${jsFile}`, () =>
    new Response(readFileSync(join(HERE, jsFile), 'utf8'), { contentType: 'application/javascript; charset=utf-8' }),
    'GET'
  );
}
app.api('/styles.css', () =>
  new Response(readFileSync(join(HERE, 'styles.css'), 'utf8'), { contentType: 'text/css; charset=utf-8' }),
  'GET'
);

app.api('/api/status', async () => ({
  ok: true,
  daemon_alive: await isDaemonAlive(),
  daemon_managed: daemonProcess !== null && !daemonProcess.killed,
  port: DAEMON_PORT,
}));

app.api('/api/ws-config', async () => {
  let wsPort = DAEMON_PORT + 1;
  let dxgi = false;
  try {
    const res = await fetch(`${DAEMON_URL}/health`, { signal: AbortSignal.timeout(1500) });
    if (res.ok) {
      const h = await res.json();
      if (h?.ws_port) wsPort = Number(h.ws_port);
      dxgi = Boolean(h?.dxgi);
    }
  } catch {}
  return {
    ok: true,
    ws_port: wsPort,
    dxgi,
    token: readDaemonToken(),
  };
});

app.api('/api/restart-daemon', async () => {
  await startDaemon(true);
  return { ok: true, message: 'AgentPod Daemon restarted' };
});

function validateDaemonTarget(rawPath) {
  if (typeof rawPath !== 'string') return null;
  const p = rawPath.trim();
  if (!p.startsWith('/') || p.startsWith('//') || p.includes('\\') || p.includes('@')) return null;
  try {
    const u = new URL(p, DAEMON_URL);
    if (u.origin !== DAEMON_URL) return null;
    return u.toString();
  } catch {
    return null;
  }
}

// Unified authenticated proxy to local AgentPod HTTP Daemon (SSRF-safe, same-origin locked)
app.api('/api/daemon', async (data) => {
  const method = String(data?.method || 'GET').toUpperCase();
  if (!ALLOWED_METHODS.has(method)) {
    return { ok: false, error: `Unsupported HTTP method: ${method}` };
  }
  const targetUrl = validateDaemonTarget(data?.path || '/health');
  if (!targetUrl) {
    return { ok: false, error: 'Invalid daemon path' };
  }
  const body = data?.body;
  try {
    const headers = {};
    const token = readDaemonToken();
    if (token) headers.Authorization = `Bearer ${token}`;

    const opts = { method, headers, signal: AbortSignal.timeout(30000) };
    if (body !== undefined && method !== 'GET' && method !== 'HEAD') {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(targetUrl, opts);
    const text = await res.text();
    if (text.length > 16 * 1024 * 1024) {
      return { ok: false, error: 'Daemon response exceeded size limit' };
    }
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
  // Never trust arbitrary client-supplied `data.root`; only validate local `file:///` workspaceUri
  if (typeof data?.workspaceUri === 'string' && data.workspaceUri.startsWith('file://')) {
    try {
      const u = new URL(data.workspaceUri);
      // Reject remote UNC hosts (file://attacker/share) to prevent SMB NTLM hash leaks
      if (u.protocol === 'file:' && (!u.hostname || u.hostname === 'localhost')) {
        let p = decodeURIComponent(u.pathname);
        if (process.platform === 'win32' && p.startsWith('/')) p = p.slice(1);
        if (!p.startsWith('\\\\') && !p.startsWith('//')) {
          const resolved = resolve(p);
          if (existsSync(resolved)) return resolved;
        }
      }
    } catch {}
  }
  if (existsSync(AGENTPOD_REPO)) return resolve(AGENTPOD_REPO);
  const cwd = resolve(process.cwd());
  const pluginDir = resolve(HERE, '..', '..');
  if (!cwd.toLowerCase().startsWith(pluginDir.toLowerCase())) return cwd;
  return homedir();
}

function saveAnnotatedPng(data) {
  const root = resolveWorkspaceRoot(data);
  if (typeof data?.base64 !== 'string' || !data.base64) {
    throw new Error('No image data provided');
  }
  if (data.base64.length > MAX_BASE64_LEN) {
    throw new Error('Annotated image payload too large');
  }
  const rawData = data.base64.replace(/^data:image\/png;base64,/, '');
  const buffer = Buffer.from(rawData, 'base64');
  if (buffer.length < 8 || !buffer.subarray(0, 8).equals(PNG_MAGIC)) {
    throw new Error('Invalid PNG payload');
  }

  const outDir = resolve(join(root, '.gemini', 'annotated'));
  if (!existsSync(outDir)) mkdirSync(outDir, { recursive: true });
  const rawTag = String(data.podId || data.title || 'agentpod');
  const tag = rawTag.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 48) || 'agentpod';
  const fileName = `annotated_${tag}_${Date.now()}.png`;
  const fullPath = resolve(join(outDir, fileName));
  if (!fullPath.startsWith(outDir + sep)) {
    throw new Error('Path traversal blocked');
  }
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
      'try { [System.Windows.Forms.Clipboard]::SetDataObject($img, $true, 5, 100) } finally { $img.Dispose() }';
    await execFileAsync(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-STA', '-ExecutionPolicy', 'Bypass', '-Command', psScript],
      { env: { ...process.env, AGENTPOD_IMG_PATH: fullPath }, windowsHide: true, timeout: 10000 }
    );
    return { ok: true, success: true, fullPath, name: fileName };
  } catch (err) {
    return { ok: false, error: String(err.message || err) };
  }
});

app.run();
