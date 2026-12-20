"""
Unified CLI for AgentPod Daemon (http://127.0.0.1:48380).
Usage: python.exe -X utf8 -m agentpod.cli <command> ...
"""
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import argparse
import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .auth import extract_port_from_url, load_token
from .doctor import format_report, run_doctor
from .server import run_server

DEFAULT_URL = os.environ.get("AGENTPOD_URL", "http://127.0.0.1:48380")


def api_request(base_url: str, method: str, path: str, payload: dict | None = None) -> dict | list:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    tok = load_token(extract_port_from_url(base_url, 48380))
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise SystemExit(f"HTTP {e.code}: {body}")
    except urllib.error.URLError as e:
        raise SystemExit(f"Cannot connect to AgentPod Daemon at {base_url} ({e.reason}). Start it with: python.exe -X utf8 -m agentpod.cli daemon")


def main():
    ap = argparse.ArgumentParser(description="AgentPod Multi-Agent Workspace CLI")
    ap.add_argument("--url", default=DEFAULT_URL, help="AgentPod Daemon URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_d = sub.add_parser("daemon", help="Start the AgentPod HTTP Daemon & Monitor Wall")
    p_d.add_argument("--host", default="127.0.0.1")
    p_d.add_argument("--port", type=int, default=48380)
    p_d.add_argument("--mount", type=int, default=0)

    p_doc = sub.add_parser("doctor", help="Diagnose all 4 layers of the AgentPod environment")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON")

    sub.add_parser("pool", help="Show available Sandboxie boxes and Virtual Monitor tile slots")
    p_m = sub.add_parser("mount", help="Mount exact count of virtual monitors (0..4)")
    p_m.add_argument("count", type=int)

    p_c = sub.add_parser("create", help="Allocate a new AgentPod (Pod Mode or Host Mode)")
    p_c.add_argument("pod_id", nargs="?", default=None)
    p_c.add_argument("--mode", choices=["pod", "host"], default="pod", help="pod (isolated sandbox) or host (unsandboxed host desktop)")
    p_c.add_argument("--monitor", default=None, help="Host Mode target monitor ('primary', 'virtual', or device name)")
    p_c.add_argument("--box", default=None)
    p_c.add_argument("--slot", default=None)
    p_c.add_argument("--show-taskbar", action="store_true")

    sub.add_parser("list", help="List all active AgentPods")

    p_del = sub.add_parser("destroy", help="Terminate and release an AgentPod (or --all)")
    p_del.add_argument("pod_id", nargs="?", default=None)
    p_del.add_argument("--all", action="store_true")
    p_del.add_argument("--clean", action="store_true", help="Also wipe sandboxed files on disk")

    p_l = sub.add_parser("launch", help="Launch an application inside a Pod")
    p_l.add_argument("pod_id")
    p_l.add_argument("exe")
    p_l.add_argument("-a", "--args", nargs="*", default=[])
    p_l.add_argument("--wait", type=float, default=3.0)

    p_ch = sub.add_parser("chrome", help="Launch an isolated Chrome browser inside a Pod")
    p_ch.add_argument("pod_id")
    p_ch.add_argument("target_url", nargs="?", default="about:blank")
    p_ch.add_argument("--profile", default="default")

    p_w = sub.add_parser("windows", help="List visible windows inside a Pod")
    p_w.add_argument("pod_id")

    p_f = sub.add_parser("focus", help="Focus a specific HWND inside a Pod (without stealing host focus)")
    p_f.add_argument("pod_id")
    p_f.add_argument("hwnd")

    p_cl = sub.add_parser("click", help="Virtual click inside a Pod")
    p_cl.add_argument("pod_id")
    p_cl.add_argument("u", type=float)
    p_cl.add_argument("v", type=float)
    p_cl.add_argument("-b", "--button", default="left", choices=["left", "right", "middle"])
    p_cl.add_argument("--double", action="store_true")
    p_cl.add_argument("--hwnd", default=None)

    p_dr = sub.add_parser("drag", help="Virtual drag inside a Pod")
    p_dr.add_argument("pod_id")
    p_dr.add_argument("u1", type=float)
    p_dr.add_argument("v1", type=float)
    p_dr.add_argument("u2", type=float)
    p_dr.add_argument("v2", type=float)
    p_dr.add_argument("-b", "--button", default="left", choices=["left", "right", "middle"])
    p_dr.add_argument("--steps", type=int, default=10)
    p_dr.add_argument("--duration", type=float, default=0.25)
    p_dr.add_argument("--hwnd", default=None)

    p_wh = sub.add_parser("wheel", help="Virtual mouse wheel inside a Pod")
    p_wh.add_argument("pod_id")
    p_wh.add_argument("u", type=float, nargs="?", default=0.5)
    p_wh.add_argument("v", type=float, nargs="?", default=0.5)
    p_wh.add_argument("-d", "--delta", type=int, default=-120)
    p_wh.add_argument("--hwnd", default=None)

    p_ty = sub.add_parser("type", help="Type text via WM_CHAR inside a Pod")
    p_ty.add_argument("pod_id")
    p_ty.add_argument("text")
    p_ty.add_argument("--hwnd", default=None)

    p_pa = sub.add_parser("paste", help="Instant Unicode paste via Pod-isolated clipboard + Ctrl+V")
    p_pa.add_argument("pod_id")
    p_pa.add_argument("text")
    p_pa.add_argument("--hwnd", default=None)

    p_hk = sub.add_parser("hotkey", help="Send virtual hotkey combo (e.g. ctrl+l, ctrl+shift+t, enter)")
    p_hk.add_argument("pod_id")
    p_hk.add_argument("combo")
    p_hk.add_argument("--hwnd", default=None)

    p_cg = sub.add_parser("clip-get", help="Read Pod's isolated clipboard")
    p_cg.add_argument("pod_id")

    p_cs = sub.add_parser("clip-set", help="Write Pod's isolated clipboard")
    p_cs.add_argument("pod_id")
    p_cs.add_argument("text")

    p_sc = sub.add_parser("screenshot", help="Capture Pod's Virtual Monitor / Tile screenshot")
    p_sc.add_argument("pod_id")
    p_sc.add_argument("-o", "--output", required=True)
    p_sc.add_argument("--hwnd", default=None)
    p_sc.add_argument("--max-width", type=int, default=0)

    p_u = sub.add_parser("uia", help="Take cross-sandbox UIA @Ref snapshot inside a Pod")
    p_u.add_argument("pod_id")
    p_u.add_argument("-f", "--filter", default=None)
    p_u.add_argument("--hwnd", default=None)

    p_ua = sub.add_parser("act", help="Click/activate a UIA @Ref element")
    p_ua.add_argument("pod_id")
    p_ua.add_argument("ref")
    p_ua.add_argument("-b", "--button", default="left")
    p_ua.add_argument("--double", action="store_true")

    p_uf = sub.add_parser("fill", help="Focus & fill a UIA @Ref input element via isolated clipboard")
    p_uf.add_argument("pod_id")
    p_uf.add_argument("ref")
    p_uf.add_argument("text")
    p_uf.add_argument("--submit", action="store_true")

    p_fi = sub.add_parser("files", help="List files produced in a Pod's work_dir and sandbox mirror")
    p_fi.add_argument("pod_id")
    p_fi.add_argument("--ext", default=None)
    p_fi.add_argument("--include-cache", action="store_true")

    p_ex = sub.add_parser("export", help="Export a file from Pod sandbox to host destination")
    p_ex.add_argument("pod_id")
    p_ex.add_argument("sandbox_path")
    p_ex.add_argument("host_dest")

    args = ap.parse_args()
    if args.cmd == "daemon":
        run_server(args.host, args.port, args.mount)
        return
    if args.cmd == "doctor":
        report = run_doctor(args.url)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_report(report))
        if not report["ok"]:
            raise SystemExit(1)
        return

    base = args.url
    if args.cmd == "pool":
        res = api_request(base, "GET", "/pool")
    elif args.cmd == "mount":
        res = api_request(base, "POST", "/pool/monitors", {"count": args.count})
    elif args.cmd == "create":
        res = api_request(base, "POST", "/pods", {
            "pod_id": args.pod_id,
            "mode": args.mode,
            "monitor": args.monitor,
            "box": args.box,
            "slot": args.slot,
            "hide_taskbar": not args.show_taskbar,
        })
    elif args.cmd == "list":
        res = api_request(base, "GET", "/pods")
    elif args.cmd == "destroy":
        q = "?clean=1" if args.clean else ""
        if args.all:
            res = api_request(base, "DELETE", f"/pods{q}")
        else:
            if not args.pod_id:
                raise SystemExit("Specify pod_id or --all")
            res = api_request(base, "DELETE", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}{q}")
    elif args.cmd == "launch":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/launch", {
            "exe": args.exe, "args": args.args, "wait_window_sec": args.wait
        })
    elif args.cmd == "chrome":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/launch-chrome", {
            "url": args.target_url, "profile": args.profile
        })
    elif args.cmd == "windows":
        res = api_request(base, "GET", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/windows")
    elif args.cmd == "focus":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/focus", {"hwnd": args.hwnd})
    elif args.cmd == "click":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/click", {
            "u": args.u, "v": args.v, "button": args.button, "double": args.double, "hwnd": args.hwnd
        })
    elif args.cmd == "drag":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/drag", {
            "u1": args.u1, "v1": args.v1, "u2": args.u2, "v2": args.v2,
            "button": args.button, "steps": args.steps, "duration": args.duration, "hwnd": args.hwnd
        })
    elif args.cmd == "wheel":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/wheel", {
            "u": args.u, "v": args.v, "delta": args.delta, "hwnd": args.hwnd
        })
    elif args.cmd == "type":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/type", {
            "text": args.text, "hwnd": args.hwnd
        })
    elif args.cmd == "paste":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/paste", {
            "text": args.text, "hwnd": args.hwnd
        })
    elif args.cmd == "hotkey":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/hotkey", {
            "combo": args.combo, "hwnd": args.hwnd
        })
    elif args.cmd == "clip-get":
        res = api_request(base, "GET", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/clipboard")
    elif args.cmd == "clip-set":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/clipboard", {"text": args.text})
    elif args.cmd == "screenshot":
        qs = urllib.parse.urlencode({k: v for k, v in [("max_width", args.max_width), ("hwnd", args.hwnd)] if v})
        res = api_request(base, "GET", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/screenshot?{qs}")
        img_bytes = base64.b64decode(res["base64"])
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "wb") as f:
            f.write(img_bytes)
        res = {"ok": True, "path": args.output, "width": res["width"], "height": res["height"]}
    elif args.cmd == "uia":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/uia", {
            "filter": args.filter, "hwnd": args.hwnd
        })
    elif args.cmd == "act":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/uia/act", {
            "ref": args.ref, "button": args.button, "double": args.double
        })
    elif args.cmd == "fill":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/uia/fill", {
            "ref": args.ref, "text": args.text, "submit": args.submit
        })
    elif args.cmd == "files":
        qs = urllib.parse.urlencode({
            k: v for k, v in [("ext", args.ext), ("include_cache", "1" if args.include_cache else None)] if v
        })
        res = api_request(base, "GET", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/files?{qs}")
    elif args.cmd == "export":
        res = api_request(base, "POST", f"/pods/{urllib.parse.quote(args.pod_id, safe='')}/export", {
            "sandbox_path": args.sandbox_path, "host_dest": args.host_dest
        })
    else:
        raise SystemExit(f"Unknown command: {args.cmd}")

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
