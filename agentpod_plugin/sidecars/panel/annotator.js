/**
 * AgentPod Freeze-Frame Vector Annotation & AI Discussion Module (Phase 2)
 * - Pure vector command stack (Pen, Rect, Arrow) -> < 50 KB RAM instead of 174 MB ImageData bitmaps!
 * - Zero GPU readbacks, crisp replay at full 1920x1080, complete cleanup on exit().
 * - Respects text inputs on Ctrl+Z, supports Esc & Ctrl+Enter, saves via /api/save-annotated-image
 *   without clobbering the user's host clipboard during Ask AI.
 */
window.initAgentPodAnnotator = function initAgentPodAnnotator(opts) {
  const { streamCanvas, annotCanvas, onModeChange, getPodContext, showToast, canEnter } = opts;
  const ctx = annotCanvas.getContext('2d');

  let active = false;
  let tool = 'pen';
  let color = '#ef4444';
  let lineSize = 4;
  let drawing = false;
  let activeCmd = null;
  let submitting = false;
  const commands = [];
  const MAX_HISTORY = 50;

  const btnToggle = document.getElementById('btnAnnotateToggle');
  const normalDock = document.getElementById('normalDock');
  const annotDock = document.getElementById('annotDock');
  const askPopover = document.getElementById('askPopover');
  const askInput = document.getElementById('askInput');
  const btnAskSubmit = document.getElementById('btnAskSubmit');

  function scaledWidth(baseSize) {
    return baseSize * Math.max(1, annotCanvas.width / 800);
  }

  function drawArrow(c, x1, y1, x2, y2, w, col) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len = Math.hypot(dx, dy);
    if (len < 6) return;
    const headLen = Math.min(len * 0.45, Math.max(14, w * 4.5));
    const angle = Math.atan2(dy, dx);
    // Stop shaft at triangle base so round lineCap never bleeds past arrow tip
    const shaftEndX = x2 - headLen * 0.72 * Math.cos(angle);
    const shaftEndY = y2 - headLen * 0.72 * Math.sin(angle);

    c.beginPath();
    c.moveTo(x1, y1);
    c.lineTo(shaftEndX, shaftEndY);
    c.stroke();

    c.beginPath();
    c.moveTo(x2, y2);
    c.lineTo(x2 - headLen * Math.cos(angle - Math.PI / 6), y2 - headLen * Math.sin(angle - Math.PI / 6));
    c.lineTo(x2 - headLen * Math.cos(angle + Math.PI / 6), y2 - headLen * Math.sin(angle + Math.PI / 6));
    c.closePath();
    c.fillStyle = col;
    c.fill();
  }

  function renderCommand(c, cmd) {
    const w = scaledWidth(cmd.size);
    c.strokeStyle = cmd.color;
    c.fillStyle = cmd.color;
    c.lineWidth = w;
    c.lineCap = 'round';
    c.lineJoin = 'round';

    if (cmd.tool === 'pen') {
      const pts = cmd.points;
      if (!pts || !pts.length) return;
      if (pts.length === 1) {
        c.beginPath();
        c.arc(pts[0].x, pts[0].y, w / 2, 0, Math.PI * 2);
        c.fill();
        return;
      }
      c.beginPath();
      c.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) c.lineTo(pts[i].x, pts[i].y);
      c.stroke();
    } else if (cmd.tool === 'rect') {
      if (Math.abs(cmd.x2 - cmd.x1) < 2 && Math.abs(cmd.y2 - cmd.y1) < 2) return;
      c.strokeRect(cmd.x1, cmd.y1, cmd.x2 - cmd.x1, cmd.y2 - cmd.y1);
    } else if (cmd.tool === 'arrow') {
      drawArrow(c, cmd.x1, cmd.y1, cmd.x2, cmd.y2, w, cmd.color);
    }
  }

  function drawCropOverlay(c, cmd) {
    const rx = Math.round(Math.min(cmd.x1, cmd.x2));
    const ry = Math.round(Math.min(cmd.y1, cmd.y2));
    const rw = Math.round(Math.abs(cmd.x2 - cmd.x1));
    const rh = Math.round(Math.abs(cmd.y2 - cmd.y1));
    const cw = annotCanvas.width;
    const ch = annotCanvas.height;

    c.save();
    // Dim outside the selected crop box using even-odd fill rule
    c.fillStyle = 'rgba(0, 0, 0, 0.48)';
    c.beginPath();
    c.rect(0, 0, cw, ch);
    c.rect(rx, ry, rw, rh);
    c.fill('evenodd');

    // Crisp dashed selection border
    const bw = Math.max(2, Math.round(cw / 900));
    const fits1to1 = Math.max(rw, rh) <= 1024;
    c.strokeStyle = fits1to1 ? '#34d399' : '#f59e0b';
    c.lineWidth = bw;
    c.setLineDash([bw * 4, bw * 2]);
    c.strokeRect(rx + bw / 2, ry + bw / 2, Math.max(0, rw - bw), Math.max(0, rh - bw));
    c.setLineDash([]);

    // Live pixel dimension pill so user knows if crop stays 1:1 (<=1024px) in chat
    if (rw >= 16 && rh >= 16) {
      const fontSize = Math.max(14, Math.round(cw / 75));
      c.font = `600 ${fontSize}px ui-monospace, Consolas, monospace`;
      const label = fits1to1 ? `${rw}×${rh} px (1:1 清晰)` : `${rw}×${rh} px (>1024)`;
      const padX = Math.round(fontSize * 0.55);
      const padY = Math.round(fontSize * 0.35);
      const tw = Math.ceil(c.measureText(label).width) + padX * 2;
      const th = fontSize + padY * 2;
      const lx = Math.max(4, Math.min(cw - tw - 4, rx));
      const ly = ry >= th + 8 ? ry - th - 6 : Math.min(ch - th - 4, ry + rh + 6);
      c.fillStyle = 'rgba(15, 17, 23, 0.9)';
      c.fillRect(lx, ly, tw, th);
      c.fillStyle = fits1to1 ? '#34d399' : '#fbbf24';
      c.textBaseline = 'top';
      c.fillText(label, lx + padX, ly + padY);
    }
    c.restore();
  }

  function redrawAll() {
    if (!annotCanvas.width || !annotCanvas.height) return;
    ctx.clearRect(0, 0, annotCanvas.width, annotCanvas.height);
    for (const cmd of commands) renderCommand(ctx, cmd);
    if (activeCmd) {
      if (activeCmd.tool === 'crop') drawCropOverlay(ctx, activeCmd);
      else renderCommand(ctx, activeCmd);
    }
  }

  function undo() {
    if (!commands.length) return;
    commands.pop();
    redrawAll();
  }

  function clearAll() {
    if (!commands.length && !activeCmd) return;
    commands.length = 0;
    activeCmd = null;
    redrawAll();
  }

  function enter() {
    if (typeof canEnter === 'function' && !canEnter()) {
      showToast('請先切回單一 Pod 畫面再進入標註模式');
      return;
    }
    if (!streamCanvas.width || !streamCanvas.height) {
      showToast('目前沒有可標註的 Pod 畫面');
      return;
    }
    active = true;
    commands.length = 0;
    activeCmd = null;
    annotCanvas.width = streamCanvas.width;
    annotCanvas.height = streamCanvas.height;
    ctx.clearRect(0, 0, annotCanvas.width, annotCanvas.height);
    annotCanvas.classList.remove('hidden');
    normalDock.classList.add('hidden');
    annotDock.classList.remove('hidden');
    btnToggle.classList.add('active');
    btnToggle.setAttribute('aria-pressed', 'true');
    onModeChange(true);
  }

  function exit() {
    if (!active) return;
    active = false;
    drawing = false;
    activeCmd = null;
    commands.length = 0;
    // Free backing GPU/CPU texture immediately
    annotCanvas.width = 0;
    annotCanvas.height = 0;
    annotCanvas.classList.add('hidden');
    annotDock.classList.add('hidden');
    askPopover.classList.add('hidden');
    normalDock.classList.remove('hidden');
    btnToggle.classList.remove('active');
    btnToggle.setAttribute('aria-pressed', 'false');
    onModeChange(false);
  }

  function toCanvasPoint(ev) {
    const rect = annotCanvas.getBoundingClientRect();
    const sx = annotCanvas.width / Math.max(1, rect.width);
    const sy = annotCanvas.height / Math.max(1, rect.height);
    return {
      x: Math.max(0, Math.min(annotCanvas.width, (ev.clientX - rect.left) * sx)),
      y: Math.max(0, Math.min(annotCanvas.height, (ev.clientY - rect.top) * sy)),
    };
  }

  annotCanvas.addEventListener('pointerdown', (ev) => {
    if (!active || ev.button !== 0) return;
    ev.preventDefault();
    try { annotCanvas.setPointerCapture(ev.pointerId); } catch {}
    const pt = toCanvasPoint(ev);
    drawing = true;
    if (tool === 'pen') {
      activeCmd = { tool: 'pen', color, size: lineSize, points: [pt] };
    } else {
      activeCmd = { tool, color, size: lineSize, x1: pt.x, y1: pt.y, x2: pt.x, y2: pt.y };
    }
    redrawAll();
  });

  annotCanvas.addEventListener('pointermove', (ev) => {
    if (!active || !drawing || !activeCmd) return;
    ev.preventDefault();
    const pt = toCanvasPoint(ev);
    if (activeCmd.tool === 'pen') {
      const last = activeCmd.points[activeCmd.points.length - 1];
      if (!last || Math.hypot(pt.x - last.x, pt.y - last.y) >= 1.5) {
        activeCmd.points.push(pt);
        redrawAll();
      }
    } else {
      activeCmd.x2 = pt.x;
      activeCmd.y2 = pt.y;
      redrawAll();
    }
  });

  function endDraw(ev) {
    if (!drawing) return;
    drawing = false;
    if (ev && ev.pointerId !== undefined) {
      try { annotCanvas.releasePointerCapture(ev.pointerId); } catch {}
    }
    if (activeCmd) {
      const finished = activeCmd;
      activeCmd = null;
      if (finished.tool === 'crop') {
        const rx = Math.max(0, Math.round(Math.min(finished.x1, finished.x2)));
        const ry = Math.max(0, Math.round(Math.min(finished.y1, finished.y2)));
        const rw = Math.min(annotCanvas.width - rx, Math.round(Math.abs(finished.x2 - finished.x1)));
        const rh = Math.min(annotCanvas.height - ry, Math.round(Math.abs(finished.y2 - finished.y1)));
        redrawAll();
        if (rw >= 16 && rh >= 16) {
          copyAnnotatedToClipboard({ x: rx, y: ry, w: rw, h: rh });
        } else {
          showToast('裁切範圍太小，請拖曳框選要放大的區域', 1800);
        }
        return;
      }
      const valid =
        finished.tool === 'pen'
          ? finished.points.length > 0
          : Math.hypot(finished.x2 - finished.x1, finished.y2 - finished.y1) >= 4;
      if (valid) {
        commands.push(finished);
        if (commands.length > MAX_HISTORY) commands.shift();
      }
      redrawAll();
    }
  }
  annotCanvas.addEventListener('pointerup', endDraw);
  annotCanvas.addEventListener('pointercancel', endDraw);

  function renderMergedCanvas(cropRect = null) {
    const full = document.createElement('canvas');
    full.width = streamCanvas.width;
    full.height = streamCanvas.height;
    const fctx = full.getContext('2d');
    fctx.drawImage(streamCanvas, 0, 0);
    for (const cmd of commands) renderCommand(fctx, cmd);
    if (!cropRect) return full;

    const cropped = document.createElement('canvas');
    cropped.width = cropRect.w;
    cropped.height = cropRect.h;
    const cctx = cropped.getContext('2d');
    cctx.drawImage(full, cropRect.x, cropRect.y, cropRect.w, cropRect.h, 0, 0, cropRect.w, cropRect.h);
    return cropped;
  }

  function canvasToPngBlob(canvas) {
    return new Promise((resolve, reject) => {
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('PNG 編碼失敗'))), 'image/png');
    });
  }

  function blobToDataUrl(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('讀取 PNG Blob 失敗'));
      reader.readAsDataURL(blob);
    });
  }

  function mergePngBase64() {
    return renderMergedCanvas().toDataURL('image/png');
  }

  async function sidecarFetch(path, body) {
    if (window.sidecar?.fetch) {
      const r = await window.sidecar.fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      return typeof r.json === 'function' ? await r.json() : r;
    }
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return await r.json();
  }

  async function saveImage(copyToClipboard, precomputedBase64 = null) {
    const podCtx = getPodContext();
    const base64 = precomputedBase64 || mergePngBase64();
    const payload = {
      base64,
      podId: podCtx.podId || 'agentpod',
      title: podCtx.title || podCtx.podId || 'agentpod',
      workspaceUri: window.sidecar?.workspaceUri,
    };
    const endpoint = copyToClipboard ? '/api/copy-image-to-clipboard' : '/api/save-annotated-image';
    return await sidecarFetch(endpoint, payload);
  }

  let copying = false;
  const btnAnnotCopy = document.getElementById('btnAnnotCopy');

  async function copyAnnotatedToClipboard(cropRect = null) {
    if (copying || !streamCanvas.width || !streamCanvas.height) return;
    copying = true;
    const origLabel = btnAnnotCopy ? btnAnnotCopy.textContent : '';
    if (btnAnnotCopy) {
      btnAnnotCopy.disabled = true;
      btnAnnotCopy.textContent = cropRect ? '⏳ 裁切中...' : '⏳ 複製中...';
    }
    try {
      const merged = renderMergedCanvas(cropRect);
      const blobPromise = canvasToPngBlob(merged);
      let copied = false;
      const doneMsg = cropRect
        ? `✂️ 已 1:1 裁切複製 (${cropRect.w}×${cropRect.h} px)，可直接 Ctrl+V 貼上`
        : '📋 已複製標註截圖，可直接 Ctrl+V 貼上';

      // Fast path: Chromium native Clipboard API (zero PowerShell spawn, ~30-80ms)
      if (navigator.clipboard && window.ClipboardItem) {
        try {
          const item = new ClipboardItem({ 'image/png': blobPromise });
          await navigator.clipboard.write([item]);
          copied = true;
          showToast(doneMsg);

          // Fire-and-forget background archive reusing the exact same PNG blob (no double encode)
          blobPromise
            .then(blobToDataUrl)
            .then((b64) => saveImage(false, b64))
            .catch(() => {});
        } catch (err) {
          console.warn('[AgentPod] Native clipboard.write failed, falling back to Sidecar PowerShell:', err);
        }
      }

      // Fallback path: Sidecar PowerShell clipboard API
      if (!copied) {
        const b64 = await blobPromise.then(blobToDataUrl);
        const res = await saveImage(true, b64);
        if (res?.ok) showToast(cropRect ? `✂️ 已裁切複製 (${cropRect.w}×${cropRect.h} px)` : `📋 已複製標註截圖：${res.name}`);
        else showToast(`複製失敗：${res?.error || 'unknown'}`);
      }
    } catch (e) {
      showToast(`複製錯誤：${e.message}`);
    } finally {
      copying = false;
      if (btnAnnotCopy) {
        btnAnnotCopy.disabled = false;
        btnAnnotCopy.textContent = origLabel || '📋 複製';
      }
    }
  }

  function encodeFileUriPath(winPath) {
    const fwd = String(winPath || '').replace(/\\/g, '/');
    return encodeURI(fwd).replace(/\(/g, '%28').replace(/\)/g, '%29').replace(/#/g, '%23');
  }

  // Wire toolbar buttons
  btnToggle.addEventListener('click', () => (active ? exit() : enter()));
  document.getElementById('btnAnnotExit').addEventListener('click', exit);
  document.getElementById('btnAnnotUndo').addEventListener('click', undo);
  document.getElementById('btnAnnotClear').addEventListener('click', clearAll);

  document.querySelectorAll('.annot-tool').forEach((b) => {
    b.addEventListener('click', () => {
      tool = b.dataset.tool;
      document.querySelectorAll('.annot-tool').forEach((x) => {
        x.classList.toggle('active', x === b);
        x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
      });
    });
  });
  document.querySelectorAll('.swatch').forEach((b) => {
    b.addEventListener('click', () => {
      color = b.dataset.color;
      document.querySelectorAll('.swatch').forEach((x) => {
        x.classList.toggle('active', x === b);
        x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
      });
    });
  });
  document.querySelectorAll('.annot-size').forEach((b) => {
    b.addEventListener('click', () => {
      lineSize = Number(b.dataset.size || 4);
      document.querySelectorAll('.annot-size').forEach((x) => {
        x.classList.toggle('active', x === b);
        x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
      });
    });
  });

  if (btnAnnotCopy) btnAnnotCopy.addEventListener('click', () => copyAnnotatedToClipboard(null));

  document.getElementById('btnAnnotSend').addEventListener('click', () => {
    askPopover.classList.remove('hidden');
    askInput.focus();
  });
  document.getElementById('btnAskClose').addEventListener('click', () => askPopover.classList.add('hidden'));

  async function submitAskAi() {
    if (submitting) return;
    submitting = true;
    btnAskSubmit.disabled = true;
    const note = askInput.value.trim();
    try {
      // Save without clobbering user's host clipboard or spawning PowerShell
      const res = await saveImage(false);
      if (!res?.ok || !res.fullPath) {
        showToast(`儲存截圖失敗：${res?.error || 'unknown'}`);
        return;
      }
      const podCtx = getPodContext();
      const encodedPath = encodeFileUriPath(res.fullPath);
      const lines = [
        `這是來自 **AgentPod**（\`${podCtx.podId || 'unknown'}\` / Box: \`${podCtx.boxName || ''}\`）的標註截圖：`,
        '',
        `![Annotated AgentPod](file:///${encodedPath})`,
        `[📁 開啟標註截圖原檔](file:///${encodedPath})`,
      ];
      if (podCtx.workDir) lines.push(`- **Pod 工作區路徑**：\`${podCtx.workDir}\``);
      lines.push('', '**使用者說明 / 指令**：', note || '請參考這張標註截圖並協助處理。');
      const prompt = lines.join('\n');

      if (window.sidecar?.agent?.sendMessage) {
        await window.sidecar.agent.sendMessage(prompt);
        askInput.value = '';
        exit();
        showToast('已送出標註截圖給 AI');
      } else {
        showToast(`已存檔（未偵測到 Antigravity Agent API）：${res.fullPath}`);
      }
    } catch (e) {
      showToast(`傳送失敗：${e.message}`);
    } finally {
      submitting = false;
      btnAskSubmit.disabled = false;
    }
  }

  btnAskSubmit.addEventListener('click', submitAskAi);
  askInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && ev.ctrlKey) {
      ev.preventDefault();
      submitAskAi();
    }
  });

  // Global keyboard shortcuts (respecting text inputs!)
  document.addEventListener('keydown', (ev) => {
    const el = document.activeElement;
    const inTextField = el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && el.id !== 'imeSink';

    if (ev.ctrlKey && ev.shiftKey && ev.key.toLowerCase() === 'a') {
      ev.preventDefault();
      if (active) exit();
      else enter();
      return;
    }
    if (active && ev.key === 'Escape') {
      ev.preventDefault();
      if (!askPopover.classList.contains('hidden')) askPopover.classList.add('hidden');
      else exit();
      return;
    }
    if (active && !inTextField && ev.ctrlKey && !ev.shiftKey && ev.key.toLowerCase() === 'z') {
      ev.preventDefault();
      undo();
      return;
    }
    if (active && !inTextField && ev.ctrlKey && !ev.shiftKey && ev.key.toLowerCase() === 'c') {
      ev.preventDefault();
      copyAnnotatedToClipboard();
    }
  });

  return {
    isAnnotating: () => active,
    enter,
    exit,
  };
};
