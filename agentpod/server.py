"""
AgentPod Multi-Threaded HTTP JSON API Daemon + Live Multi-Agent Monitoring Dashboard.
Listens on 127.0.0.1:48380 by default with mandatory Localhost Bearer Token authentication,
strict Host / Content-Type validation, and zero wildcard CORS.
"""
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import signal
import threading
import urllib.parse

from .auth import generate_and_save_token, is_valid_localhost_host, verify_token
from .manager import PodManager
from .ws_stream import WebSocketStreamServer

MAX_BODY_BYTES = 4 * 1024 * 1024  # 4 MiB hard cap against OOM DoS

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>AgentPod Multi-Agent Monitor Wall</title>
<style>
  :root { --bg: #0f1117; --card: #181c25; --border: #2a3142; --fg: #e6ebf5; --muted: #8b95ab; --accent: #4c8dff; --ok: #34d399; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--fg); }
  header { display: flex; align-items: center; justify-content: space-between; padding: 14px 20px; border-bottom: 1px solid var(--border); background: #131720; gap: 10px; flex-wrap: wrap; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: 0.3px; }
  .meta { font-size: 12px; color: var(--muted); display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
  .pill { padding: 3px 9px; border-radius: 999px; background: #1e2636; border: 1px solid var(--border); color: var(--fg); font-size: 12px; }
  .pill.ok { border-color: #1f513f; color: var(--ok); }
  main { padding: 18px 20px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(460px, 1fr)); gap: 16px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }
  .card-head { padding: 10px 14px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); font-size: 13px; }
  .card-title { font-weight: 600; color: var(--fg); }
  .card-sub { font-size: 11px; color: var(--muted); font-family: ui-monospace, Consolas, monospace; }
  .thumb-wrap { background: #0a0c10; aspect-ratio: 16/9; display: flex; align-items: center; justify-content: center; overflow: hidden; }
  .thumb-wrap img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .card-foot { padding: 8px 14px; font-size: 12px; color: var(--muted); border-top: 1px solid var(--border); display: flex; justify-content: space-between; gap: 8px; }
  .foot-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .empty { text-align: center; padding: 60px 20px; color: var(--muted); border: 1px dashed var(--border); border-radius: 10px; }
  button, input[type=password] { background: #232b3b; color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 4px 10px; font-size: 12px; }
  button { cursor: pointer; }
  button:hover { border-color: var(--accent); }
</style>
</head>
<body>
<header>
  <h1>AgentPod Multi-Agent Monitor Wall</h1>
  <div class="meta">
    <span id="pool-info" class="pill">Loading...</span>
    <input type="password" id="token-input" placeholder="Daemon Bearer Token" size="22" />
    <label><input type="checkbox" id="auto-refresh" checked> Auto 1.5s</label>
    <button id="btn-refresh">Refresh</button>
  </div>
</header>
<main>
  <div id="grid" class="grid"></div>
</main>
<script>
(function () {
  const poolInfo = document.getElementById('pool-info');
  const grid = document.getElementById('grid');
  const tokenInput = document.getElementById('token-input');
  const autoRefresh = document.getElementById('auto-refresh');
  const btnRefresh = document.getElementById('btn-refresh');

  // Support passing token once via URL hash (#token=...) without leaking in HTTP logs
  const hashMatch = (location.hash || '').match(/token=([^&]+)/);
  if (hashMatch) {
    sessionStorage.setItem('agentpod_token', decodeURIComponent(hashMatch[1]));
    history.replaceState(null, '', location.pathname);
  }
  tokenInput.value = sessionStorage.getItem('agentpod_token') || '';
  tokenInput.addEventListener('change', () => {
    sessionStorage.setItem('agentpod_token', tokenInput.value.trim());
    refreshAll();
  });

  function authHeaders() {
    const t = (tokenInput.value || '').trim();
    return t ? { Authorization: 'Bearer ' + t } : {};
  }

  function renderEmpty(msg) {
    grid.replaceChildren();
    const div = document.createElement('div');
    div.className = 'empty';
    div.textContent = msg;
    grid.appendChild(div);
  }

  async function refreshAll() {
    try {
      const hdrs = authHeaders();
      const [poolRes, podsRes] = await Promise.all([
        fetch('/pool', { headers: hdrs }),
        fetch('/pods', { headers: hdrs }),
      ]);
      if (poolRes.status === 401 || podsRes.status === 401) {
        poolInfo.textContent = 'Auth required (paste token from %LOCALAPPDATA%\\AgentPod\\daemon_48380.token)';
        poolInfo.className = 'pill';
        renderEmpty('Authentication required. Enter Daemon Bearer Token above.');
        return;
      }
      const pool = await poolRes.json();
      const pods = await podsRes.json();
      poolInfo.textContent =
        `Pods: ${pods.length} | Free Boxes: ${pool.boxes_free.length}/${pool.boxes_total.length} | Slots: ${pool.slots.length}`;
      poolInfo.className = 'pill ok';
      if (!pods.length) {
        renderEmpty('No active AgentPods. Create one via CLI, HTTP API, or MCP.');
        return;
      }

      const cards = await Promise.all(pods.map(async (p) => {
        const card = document.createElement('div');
        card.className = 'card';

        const head = document.createElement('div');
        head.className = 'card-head';
        const left = document.createElement('div');
        const titleEl = document.createElement('div');
        titleEl.className = 'card-title';
        titleEl.textContent = `${p.pod_id} `;
        const boxSpan = document.createElement('span');
        boxSpan.className = 'card-sub';
        boxSpan.textContent = `(${p.box_name})`;
        titleEl.appendChild(boxSpan);

        const r = (p.slot && p.slot.rect) || [0, 0, 0, 0];
        const subEl = document.createElement('div');
        subEl.className = 'card-sub';
        subEl.textContent = `${p.slot?.slot_id || ''} @ (${r[0]},${r[1]}) ${r[2]}x${r[3]}`;
        left.append(titleEl, subEl);

        const pill = document.createElement('span');
        pill.className = 'pill';
        pill.textContent = `${p.window_count} win`;
        head.append(left, pill);

        const wrap = document.createElement('div');
        wrap.className = 'thumb-wrap';
        try {
          const sRes = await fetch(`/pods/${encodeURIComponent(p.pod_id)}/screenshot?format=JPEG&max_width=720`, { headers: hdrs });
          if (sRes.ok) {
            const sJson = await sRes.json();
            if (sJson.ok && typeof sJson.base64 === 'string' && /^[A-Za-z0-9+/=]+$/.test(sJson.base64)) {
              const img = document.createElement('img');
              img.src = `data:${sJson.mime === 'image/png' ? 'image/png' : 'image/jpeg'};base64,${sJson.base64}`;
              img.alt = String(p.pod_id || '');
              wrap.appendChild(img);
            }
          }
        } catch {}

        const foot = document.createElement('div');
        foot.className = 'card-foot';
        const titles = (p.windows || []).map(w => w.title || w.class).slice(0, 3).join(' | ') || '(no visible window)';
        const footTitle = document.createElement('span');
        footTitle.className = 'foot-title';
        footTitle.textContent = titles;
        const curEl = document.createElement('span');
        curEl.className = 'card-sub';
        curEl.textContent = `cursor (${p.cursor?.[0] ?? 0},${p.cursor?.[1] ?? 0})`;
        foot.append(footTitle, curEl);

        card.append(head, wrap, foot);
        return card;
      }));
      grid.replaceChildren(...cards);
    } catch (e) {
      poolInfo.textContent = 'Daemon error: ' + e;
      poolInfo.className = 'pill';
    }
  }

  btnRefresh.addEventListener('click', refreshAll);
  refreshAll();
  setInterval(() => { if (autoRefresh.checked) refreshAll(); }, 1500);
})();
</script>
</body>
</html>
"""


def make_handler(
    manager: PodManager,
    ws_port: int = 48381,
    dxgi_available: bool = False,
    auth_token: str = "",
):
    class AgentPodHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, fmt, *args):
            sys.stdout.write(f"[AgentPod] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()

        def _send_json(self, data, status: int = 200):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200, extra_headers: dict[str, str] | None = None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _check_host(self) -> bool:
            host_hdr = self.headers.get("Host")
            if not is_valid_localhost_host(host_hdr):
                self._send_json({"ok": False, "error": "Forbidden Host header"}, status=403)
                return False
            return True

        def _check_auth(self) -> bool:
            if not auth_token:
                return True
            hdr = self.headers.get("Authorization", "")
            candidate = hdr[7:].strip() if hdr.startswith("Bearer ") else None
            if not verify_token(candidate, auth_token):
                self._send_json({"ok": False, "error": "Unauthorized"}, status=401)
                return False
            return True

        def _read_json(self) -> dict:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                raise ValueError("Invalid Content-Length")
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError(f"Request body too large (max {MAX_BODY_BYTES} bytes)")
            if length == 0:
                return {}
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                # Drain small unread body so Windows loopback does not emit TCP RST (WinError 10053)
                if length <= 65536:
                    try:
                        self.rfile.read(length)
                    except Exception:
                        pass
                raise ValueError("Content-Type must be application/json")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def _parse_path(self):
            parsed = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
            qs = urllib.parse.parse_qs(parsed.query)
            return parts, qs

        def do_GET(self):
            try:
                if not self._check_host():
                    return
                parts, qs = self._parse_path()
                if not parts or parts == ["dashboard"]:
                    self._send_bytes(
                        DASHBOARD_HTML.encode("utf-8"),
                        "text/html; charset=utf-8",
                        extra_headers={
                            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'",
                        },
                    )
                    return
                if parts == ["health"]:
                    self._send_json({
                        "ok": True,
                        "service": "agentpod",
                        "ws_port": ws_port,
                        "dxgi": dxgi_available,
                        "auth_required": bool(auth_token),
                    })
                    return
                if not self._check_auth():
                    return
                if parts == ["pool"]:
                    self._send_json(manager.pool_status())
                    return
                if parts == ["pods"]:
                    self._send_json(manager.list_pods())
                    return
                if len(parts) >= 2 and parts[0] == "pods":
                    pod = manager.get_pod(parts[1])
                    if len(parts) == 2:
                        self._send_json(pod.info())
                        return
                    sub = parts[2]
                    if sub == "windows":
                        self._send_json(pod.list_windows())
                        return
                    if sub == "clipboard":
                        self._send_json({"ok": True, "text": pod.clipboard_get()})
                        return
                    if sub == "files":
                        ext = qs.get("ext", [None])[0]
                        inc_cache = qs.get("include_cache", ["0"])[0] in ("1", "true", "yes")
                        limit = max(1, min(1000, int(qs.get("limit", ["200"])[0])))
                        self._send_json(pod.list_files(filter_ext=ext, include_cache=inc_cache, limit=limit))
                        return
                    if sub == "screenshot":
                        fmt = (qs.get("format", ["PNG"])[0]).upper()
                        if fmt not in ("PNG", "JPEG"):
                            raise ValueError("format must be PNG or JPEG")
                        max_w = max(0, min(3840, int(qs.get("max_width", ["0"])[0])))
                        quality = max(30, min(98, int(qs.get("quality", ["90"])[0])))
                        hwnd = qs.get("hwnd", [None])[0]
                        raw_mode = qs.get("raw", ["0"])[0] in ("1", "true", "yes")
                        annotate_uia = qs.get("annotate_uia", ["0"])[0] in ("1", "true", "yes")
                        # Never accept out_path on GET to prevent arbitrary host disk writes via GET
                        res = pod.screenshot(
                            out_path=None,
                            hwnd=hwnd,
                            max_width=max_w,
                            as_base64=True,
                            fmt=fmt,
                            quality=quality,
                            annotate_uia=annotate_uia,
                        )
                        if raw_mode:
                            img_bytes = base64.b64decode(res["base64"])
                            self._send_bytes(img_bytes, res["mime"])
                        else:
                            self._send_json(res)
                        return
                self._send_json({"ok": False, "error": f"Unknown endpoint: {self.path}"}, status=404)
            except KeyError as e:
                self._send_json({"ok": False, "error": str(e)}, status=404)
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except PermissionError as e:
                self._send_json({"ok": False, "error": str(e)}, status=403)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

        def do_DELETE(self):
            try:
                if not self._check_host() or not self._check_auth():
                    return
                parts, qs = self._parse_path()
                clean = qs.get("clean", ["0"])[0] in ("1", "true", "yes")
                if parts == ["pods"]:
                    self._send_json(manager.destroy_all(clean_files=clean))
                    return
                if len(parts) == 2 and parts[0] == "pods":
                    res = manager.destroy_pod(parts[1], clean_files=clean)
                    self._send_json(res, status=200 if res.get("ok") else 404)
                    return
                self._send_json({"ok": False, "error": f"Unknown endpoint: {self.path}"}, status=404)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

        def do_POST(self):
            try:
                if not self._check_host() or not self._check_auth():
                    return
                parts, _qs = self._parse_path()
                body = self._read_json()

                if parts == ["pool", "monitors"]:
                    count = int(body.get("count", 2))
                    self._send_json(manager.mount_monitors(count))
                    return
                if parts == ["pods"]:
                    pod = manager.create_pod(
                        pod_id=body.get("pod_id"),
                        preferred_box=body.get("box"),
                        preferred_slot=body.get("slot"),
                        hide_taskbar=bool(body.get("hide_taskbar", True)),
                        mode=body.get("mode", "pod"),
                        monitor=body.get("monitor"),
                    )
                    self._send_json(pod.info(), status=201)
                    return

                if len(parts) >= 3 and parts[0] == "pods":
                    try:
                        pod = manager.get_pod(parts[1])
                    except KeyError as e:
                        self._send_json({"ok": False, "error": str(e)}, status=404)
                        return
                    action = "/".join(parts[2:])

                    if action == "launch":
                        res = pod.launch(
                            exe=body["exe"],
                            args=body.get("args"),
                            wait_window_sec=float(body.get("wait_window_sec", 3.0)),
                        )
                    elif action == "launch-chrome":
                        res = pod.launch_chrome(
                            url=body.get("url", "about:blank"),
                            profile_name=body.get("profile", "default"),
                            import_host_profile=bool(body.get("import_host_profile", False)),
                            host_profile=body.get("host_profile", "Default"),
                            force_reimport=bool(body.get("force_reimport", False)),
                            extra_args=body.get("args"),
                            wait_window_sec=float(body.get("wait_window_sec", 12.0)),
                        )
                    elif action == "launch-firefox":
                        res = pod.launch_firefox(
                            url=body.get("url", "about:blank"),
                            profile_name=body.get("profile", "default"),
                            import_host_profile=bool(body.get("import_host_profile", False)),
                            host_profile=body.get("host_profile", ""),
                            force_reimport=bool(body.get("force_reimport", False)),
                            wait_window_sec=float(body.get("wait_window_sec", 12.0)),
                        )
                    elif action == "focus":
                        res = pod.focus_window(body["hwnd"])
                    elif action == "dispatch-virtual":
                        if not hasattr(pod, "dispatch_to_virtual"):
                            raise ValueError("dispatch-virtual is only supported in Host Mode")
                        res = pod.dispatch_to_virtual(body["hwnd"])
                    elif action == "restore-primary":
                        if not hasattr(pod, "restore_to_primary"):
                            raise ValueError("restore-primary is only supported in Host Mode")
                        res = pod.restore_to_primary(body["hwnd"])
                    elif action == "close-window":
                        if getattr(pod, "mode", "pod") == "host":
                            res = pod.close_window(
                                body["hwnd"],
                                force=bool(body.get("force", False)),
                                timeout_ms=int(body.get("timeout_ms", 2500)),
                            )
                        else:
                            res = pod.close_window(body["hwnd"])
                    elif action == "menu-command":
                        res = pod.invoke_menu_command(
                            hwnd=body["hwnd"],
                            command_id=int(body["command_id"]),
                            source=body.get("source", "agent"),
                        )
                    elif action == "click":
                        res = pod.click(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            double=bool(body.get("double", False)),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            modifiers=body.get("modifiers"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "mouse-down":
                        res = pod.mouse_down(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            modifiers=body.get("modifiers"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "mouse-up":
                        res = pod.mouse_up(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            modifiers=body.get("modifiers"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "move":
                        res = pod.move(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            modifiers=body.get("modifiers"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "drag":
                        res = pod.drag(
                            u1=float(body["u1"]),
                            v1=float(body["v1"]),
                            u2=float(body["u2"]),
                            v2=float(body["v2"]),
                            button=body.get("button", "left"),
                            steps=int(body.get("steps", 10)),
                            duration=float(body.get("duration", 0.25)),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "wheel":
                        res = pod.wheel(
                            u=float(body.get("u", 0.5)),
                            v=float(body.get("v", 0.5)),
                            delta=int(body.get("delta", -120)),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            modifiers=body.get("modifiers"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "modifiers":
                        res = pod.set_modifiers(
                            shift=body.get("shift"),
                            ctrl=body.get("ctrl"),
                            alt=body.get("alt"),
                            hwnd=body.get("hwnd"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "type":
                        res = pod.type_text(
                            text=body["text"],
                            hwnd=body.get("hwnd"),
                            interval=float(body.get("interval", 0.004)),
                            source=body.get("source", "agent"),
                        )
                    elif action == "paste":
                        res = pod.paste_text(
                            text=body["text"],
                            hwnd=body.get("hwnd"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "hotkey":
                        res = pod.hotkey(
                            combo=body["combo"],
                            hwnd=body.get("hwnd"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "human-lock":
                        res = pod.set_human_lock(bool(body.get("locked", False)))
                    elif action == "clipboard":
                        res = pod.clipboard_set(body.get("text", ""))
                    elif action == "uia":
                        res = pod.uia_snapshot(
                            hwnd=body.get("hwnd"),
                            filter_text=body.get("filter"),
                            max_nodes=int(body.get("max_nodes", 200)),
                            include_text=bool(body.get("include_text", False)),
                        )
                    elif action == "uia/diff":
                        res = pod.uia_diff(
                            hwnd=body.get("hwnd"),
                            filter_text=body.get("filter"),
                            max_nodes=int(body.get("max_nodes", 200)),
                        )
                    elif action == "uia/act":
                        res = pod.uia_act(
                            ref=body["ref"],
                            button=body.get("button", "left"),
                            double=bool(body.get("double", False)),
                            mode=body.get("mode", "auto"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "uia/fill":
                        res = pod.uia_fill(
                            ref=body["ref"],
                            text=body["text"],
                            clear_first=bool(body.get("clear_first", True)),
                            submit=bool(body.get("submit", False)),
                            source=body.get("source", "agent"),
                        )
                    elif action == "export":
                        res = pod.export_file(
                            sandbox_path=body["sandbox_path"],
                            host_dest=body["host_dest"],
                        )
                    else:
                        self._send_json({"ok": False, "error": f"Unknown action: {action}"}, status=404)
                        return

                    self._send_json(res)
                    return

                self._send_json({"ok": False, "error": f"Unknown endpoint: {self.path}"}, status=404)
            except KeyError as e:
                self._send_json({"ok": False, "error": f"Missing required field: {e}"}, status=400)
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except PermissionError as e:
                self._send_json({"ok": False, "error": str(e)}, status=403)
            except FileNotFoundError as e:
                self._send_json({"ok": False, "error": str(e)}, status=404)
            except RuntimeError as e:
                msg = str(e)
                if msg.startswith("PAUSED_BY_HUMAN"):
                    self._send_json({"ok": False, "code": "PAUSED_BY_HUMAN", "error": msg}, status=423)
                else:
                    self._send_json({"ok": False, "error": msg}, status=500)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

    return AgentPodHandler


def run_server(
    host: str = "127.0.0.1",
    port: int = 48380,
    auto_mount: int = 0,
    min_tile_w: int = 1280,
    min_tile_h: int = 720,
    ws_port: int = 0,
):
    auth_token = generate_and_save_token(port)
    manager = PodManager(min_tile_w=min_tile_w, min_tile_h=min_tile_h, auto_mount_monitors=auto_mount)
    actual_ws_port = ws_port if ws_port > 0 else (port + 1)
    ws_server = WebSocketStreamServer(manager, host=host, port=actual_ws_port, auth_token=auth_token)
    ws_server.start()
    httpd = ThreadingHTTPServer(
        (host, port),
        make_handler(
            manager,
            ws_port=actual_ws_port,
            dxgi_available=ws_server.dxgi.available,
            auth_token=auth_token,
        ),
    )

    shutdown_started = threading.Event()

    def _request_shutdown(_sig, _frame):
        # Signal-safe: never acquire locks or perform I/O inside a signal handler
        if not shutdown_started.is_set():
            shutdown_started.set()
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _request_shutdown)
    signal.signal(signal.SIGTERM, _request_shutdown)

    st = manager.pool_status()
    print(f"[AgentPod] Daemon listening on http://{host}:{port} (Bearer token auth enabled)")
    print(f"[AgentPod] Monitor Wall: http://{host}:{port}/dashboard")
    print(f"[AgentPod] Boxes: {st['boxes_total']} | Slots: {len(st['slots'])}")
    for s in st["slots"]:
        print(f"           - {s['slot_id']} ({s['monitor_name']}) rect={s['rect']}")
    try:
        httpd.serve_forever()
    finally:
        print("\n[AgentPod] Shutting down and terminating active Pods...")
        ws_server.stop()
        manager.destroy_all(clean_files=False)
        httpd.server_close()


def main():
    ap = argparse.ArgumentParser(description="AgentPod Multi-Agent HTTP Daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=48380)
    ap.add_argument("--ws-port", type=int, default=0)
    ap.add_argument("--mount", type=int, default=0, help="Auto-mount N virtual monitors on startup (0=keep current)")
    ap.add_argument("--min-tile-w", type=int, default=1280)
    ap.add_argument("--min-tile-h", type=int, default=720)
    args = ap.parse_args()
    run_server(args.host, args.port, args.mount, args.min_tile_w, args.min_tile_h, args.ws_port)


if __name__ == "__main__":
    main()
