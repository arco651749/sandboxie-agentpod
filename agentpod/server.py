"""
AgentPod Multi-Threaded HTTP JSON API Daemon + Live Multi-Agent Monitoring Dashboard.
Listens on 127.0.0.1:48380 by default. Each request targeting a different Pod runs concurrently
on its own worker thread with zero cross-Pod locking.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8")

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import signal
import urllib.parse

from .manager import PodManager
from .ws_stream import WebSocketStreamServer

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>AgentPod Multi-Agent Monitor Wall</title>
<style>
  :root { --bg: #0f1117; --card: #181c25; --border: #2a3142; --fg: #e6ebf5; --muted: #8b95ab; --accent: #4c8dff; --ok: #34d399; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--fg); }
  header { display: flex; align-items: center; justify-content: space-between; padding: 14px 20px; border-bottom: 1px solid var(--border); background: #131720; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: 0.3px; }
  .meta { font-size: 12px; color: var(--muted); display: flex; gap: 14px; align-items: center; }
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
  .empty { text-align: center; padding: 60px 20px; color: var(--muted); border: 1px dashed var(--border); border-radius: 10px; }
  button { background: #232b3b; color: var(--fg); border: 1px solid var(--border); border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
  button:hover { border-color: var(--accent); }
</style>
</head>
<body>
<header>
  <h1>AgentPod Multi-Agent Monitor Wall</h1>
  <div class="meta">
    <span id="pool-info" class="pill">Loading...</span>
    <label><input type="checkbox" id="auto-refresh" checked> Auto 1.5s</label>
    <button onclick="refreshAll()">Refresh</button>
  </div>
</header>
<main>
  <div id="grid" class="grid"></div>
</main>
<script>
async function refreshAll() {
  try {
    const [poolRes, podsRes] = await Promise.all([fetch('/pool'), fetch('/pods')]);
    const pool = await poolRes.json();
    const pods = await podsRes.json();
    document.getElementById('pool-info').textContent =
      `Pods: ${pods.length} | Free Boxes: ${pool.boxes_free.length}/${pool.boxes_total.length} | Slots: ${pool.slots.length}`;
    document.getElementById('pool-info').className = 'pill ok';
    const grid = document.getElementById('grid');
    if (!pods.length) {
      grid.innerHTML = '<div class="empty">No active AgentPods. Create one via CLI, HTTP API, or MCP.</div>';
      return;
    }
    const ts = Date.now();
    grid.innerHTML = pods.map(p => {
      const titles = (p.windows || []).map(w => w.title || w.class).slice(0, 3).join(' | ') || '(no visible window)';
      const r = p.slot.rect;
      return `
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">${p.pod_id} <span class="card-sub">(${p.box_name})</span></div>
              <div class="card-sub">${p.slot.slot_id} @ (${r[0]},${r[1]}) ${r[2]}x${r[3]}</div>
            </div>
            <span class="pill">${p.window_count} win</span>
          </div>
          <div class="thumb-wrap">
            <img src="/pods/${encodeURIComponent(p.pod_id)}/screenshot?raw=1&format=JPEG&max_width=720&t=${ts}" alt="${p.pod_id}">
          </div>
          <div class="card-foot">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${titles}</span>
            <span class="card-sub">cursor (${p.cursor[0]},${p.cursor[1]})</span>
          </div>
        </div>`;
    }).join('');
  } catch (e) {
    document.getElementById('pool-info').textContent = 'Daemon error: ' + e;
  }
}
refreshAll();
setInterval(() => { if (document.getElementById('auto-refresh').checked) refreshAll(); }, 1500);
</script>
</body>
</html>
"""


def make_handler(manager: PodManager, ws_port: int = 48381, dxgi_available: bool = False):
    class AgentPodHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            # Keep stdout clean; print compact access line
            sys.stdout.write(f"[AgentPod] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()

        def _send_json(self, data, status: int = 200):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _parse_path(self):
            parsed = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
            qs = urllib.parse.parse_qs(parsed.query)
            return parts, qs

        def do_GET(self):
            try:
                parts, qs = self._parse_path()
                if not parts or parts == ["dashboard"]:
                    self._send_bytes(DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if parts == ["health"]:
                    self._send_json({
                        "ok": True,
                        "service": "agentpod",
                        "ws_port": ws_port,
                        "dxgi": dxgi_available,
                    })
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
                        limit = int(qs.get("limit", ["200"])[0])
                        self._send_json(pod.list_files(filter_ext=ext, include_cache=inc_cache, limit=limit))
                        return
                    if sub == "screenshot":
                        fmt = (qs.get("format", ["PNG"])[0]).upper()
                        max_w = int(qs.get("max_width", ["0"])[0])
                        hwnd = qs.get("hwnd", [None])[0]
                        raw_mode = qs.get("raw", ["0"])[0] in ("1", "true", "yes")
                        out_path = qs.get("out_path", [None])[0]
                        res = pod.screenshot(out_path=out_path, hwnd=hwnd, max_width=max_w, as_base64=True, fmt=fmt)
                        if raw_mode:
                            img_bytes = base64.b64decode(res["base64"])
                            self._send_bytes(img_bytes, res["mime"])
                        else:
                            self._send_json(res)
                        return
                self._send_json({"ok": False, "error": f"Unknown endpoint: {self.path}"}, status=404)
            except KeyError as e:
                self._send_json({"ok": False, "error": str(e)}, status=404)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

        def do_DELETE(self):
            try:
                parts, qs = self._parse_path()
                clean = qs.get("clean", ["0"])[0] in ("1", "true", "yes")
                if parts == ["pods"]:
                    self._send_json(manager.destroy_all(clean_files=clean))
                    return
                if len(parts) == 2 and parts[0] == "pods":
                    self._send_json(manager.destroy_pod(parts[1], clean_files=clean))
                    return
                self._send_json({"ok": False, "error": f"Unknown endpoint: {self.path}"}, status=404)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

        def do_POST(self):
            try:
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
                    )
                    self._send_json(pod.info(), status=201)
                    return

                if len(parts) >= 3 and parts[0] == "pods":
                    pod = manager.get_pod(parts[1])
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
                            extra_args=body.get("args"),
                            wait_window_sec=float(body.get("wait_window_sec", 12.0)),
                        )
                    elif action == "focus":
                        res = pod.focus_window(body["hwnd"])
                    elif action == "close-window":
                        res = pod.close_window(body["hwnd"])
                    elif action == "click":
                        res = pod.click(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            double=bool(body.get("double", False)),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "mouse-down":
                        res = pod.mouse_down(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "mouse-up":
                        res = pod.mouse_up(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            button=body.get("button", "left"),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
                            source=body.get("source", "agent"),
                        )
                    elif action == "move":
                        res = pod.move(
                            u=float(body["u"]),
                            v=float(body["v"]),
                            hwnd=body.get("hwnd"),
                            coord_space=body.get("coord_space", "pod"),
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
                        )
                    elif action == "uia/act":
                        res = pod.uia_act(
                            ref=body["ref"],
                            button=body.get("button", "left"),
                            double=bool(body.get("double", False)),
                        )
                    elif action == "uia/fill":
                        res = pod.uia_fill(
                            ref=body["ref"],
                            text=body["text"],
                            clear_first=bool(body.get("clear_first", True)),
                            submit=bool(body.get("submit", False)),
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
                self._send_json({"ok": False, "error": f"Missing or unknown key: {e}"}, status=400)
            except ValueError as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            except RuntimeError as e:
                msg = str(e)
                if msg.startswith("PAUSED_BY_HUMAN"):
                    self._send_json({"ok": False, "code": "PAUSED_BY_HUMAN", "error": msg}, status=423)
                else:
                    self._send_json({"ok": False, "error": msg}, status=500)
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, status=500)

    return AgentPodHandler


def run_server(host: str = "127.0.0.1", port: int = 48380, auto_mount: int = 0, min_tile_w: int = 1280, min_tile_h: int = 720, ws_port: int = 0):
    manager = PodManager(min_tile_w=min_tile_w, min_tile_h=min_tile_h, auto_mount_monitors=auto_mount)
    actual_ws_port = ws_port if ws_port > 0 else (port + 1)
    ws_server = WebSocketStreamServer(manager, host=host, port=actual_ws_port)
    ws_server.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(manager, ws_port=actual_ws_port, dxgi_available=ws_server.dxgi.available))

    def _shutdown(_sig, _frame):
        print("\n[AgentPod] Shutting down and terminating active Pods...")
        ws_server.stop()
        manager.destroy_all(clean_files=False)
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    st = manager.pool_status()
    print(f"[AgentPod] Daemon listening on http://{host}:{port}")
    print(f"[AgentPod] Monitor Wall: http://{host}:{port}/dashboard")
    print(f"[AgentPod] Boxes: {st['boxes_total']} | Slots: {len(st['slots'])}")
    for s in st["slots"]:
        print(f"           - {s['slot_id']} ({s['monitor_name']}) rect={s['rect']}")
    httpd.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="AgentPod Multi-Agent HTTP Daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=48380)
    ap.add_argument("--mount", type=int, default=0, help="Auto-mount N virtual monitors on startup (0=keep current)")
    ap.add_argument("--min-tile-w", type=int, default=1280)
    ap.add_argument("--min-tile-h", type=int, default=720)
    args = ap.parse_args()
    run_server(args.host, args.port, args.mount, args.min_tile_w, args.min_tile_h)


if __name__ == "__main__":
    main()
