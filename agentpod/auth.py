"""
Localhost Authentication & Origin/Host Validation Helpers for AgentPod Daemon.
Prevents CSRF, DNS Rebinding, and Cross-Site WebSocket Hijacking (CSWSH) on 127.0.0.1.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import subprocess
import urllib.parse
from pathlib import Path

_LOCAL_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$", re.IGNORECASE)
_ALLOWED_ORIGIN_RE = re.compile(
    r"^(?:"
    r"null|"
    r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?|"
    r"https://[a-z0-9.-]+\.(?:vscode-cdn\.net|vscode-webview\.net|antigravity\.local)(?::\d{1,5})?|"
    r"(?:vscode-webview|vscode-file|sidecar|antigravity|antigravity-sidecar|antigravity-webview|file|app|chrome-extension|edge-extension|moz-extension)://[^\s]*"
    r")$",
    re.IGNORECASE,
)


def token_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "AgentPod"


def token_file_path(port: int = 48380) -> Path:
    return token_dir() / f"daemon_{int(port)}.token"


def generate_and_save_token(port: int = 48380) -> str:
    """
    Generate a fresh high-entropy bearer token for the Daemon (or use AGENTPOD_TOKEN if explicitly set)
    and persist it to %LOCALAPPDATA%\\AgentPod\\daemon_<port>.token with owner-only NTFS ACLs.
    """
    tok = os.environ.get("AGENTPOD_TOKEN", "").strip() or secrets.token_urlsafe(32)
    tdir = token_dir()
    tdir.mkdir(parents=True, exist_ok=True)
    tpath = token_file_path(port)
    tmp_path = tpath.with_suffix(".token.tmp")
    tmp_path.write_text(tok, encoding="utf-8")
    os.replace(tmp_path, tpath)

    # Best-effort harden NTFS DACL to current user (Modify = R/W/Delete for atomic replace) + SYSTEM only
    user = os.environ.get("USERNAME", "")
    if os.name == "nt" and user:
        try:
            subprocess.run(
                ["icacls", str(tpath), "/inheritance:r", "/grant:r", f"{user}:(M)", "SYSTEM:(F)"],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    return tok


def extract_port_from_url(url: str, default: int = 48380) -> int:
    try:
        parsed = urllib.parse.urlparse(url)
        return int(parsed.port or default)
    except Exception:
        return default


def load_token(port: int = 48380) -> str:
    env_tok = os.environ.get("AGENTPOD_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tpath = token_file_path(port)
    try:
        return tpath.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def verify_token(candidate: str | None, expected: str) -> bool:
    if not expected:
        return True
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def is_valid_localhost_host(host_header: str | None) -> bool:
    if not host_header:
        return False
    return bool(_LOCAL_HOST_RE.match(host_header.strip()))


def is_allowed_ws_origin(origin: str | None) -> bool:
    if origin is None or origin.strip() == "":
        return True
    return bool(_ALLOWED_ORIGIN_RE.match(origin.strip()))
