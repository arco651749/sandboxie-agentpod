/**
 * AgentPod Freeze-Frame Annotation & AI Discussion Module
 * Supports Pen, Rect, Arrow, 5 colors, 3 stroke widths, 20-step Undo,
 * Clipboard copy, and direct Antigravity conversation injection via window.sidecar.agent.sendMessage.
 */
window.initAgentPodAnnotator = function initAgentPodAnnotator(opts) {
  const { streamCanvas, annotCanvas, onModeChange, getPodContext, showToast } = opts;
  const ctx = annotCanvas.getContext('2d');

  let active = false;
  let tool = 'pen';
  let color = '#ef4444';
  let lineSize = 4;
  let drawing = false;
  let startX = 0;
  let startY = 0;
  let snapshotBeforeShape = null;
  const history = [];
  const MAX_HISTORY = 20;

  const btnToggle = document.getElementById('btnAnnotateToggle');
  const normalDock = document.getElementById('normalDock');
  const annotDock = document.getElementById('annotDock');
  const askPopover = document.getElementById('askPopover');
  const askInput = document.getElementById('askInput');

  function pushHistory() {
    if (!annotCanvas.width || !annotCanvas.height) return;
    history.push(ctx.getImageData(0, 0, annotCanvas.width, annotCanvas.height));
    if (history.length > MAX_HISTORY) history.shift();
  }

  function undo() {
    if (!history.length) return;
    const prev = history.pop();
    ctx.putImageData(prev, 0, 0);
  }

  function clearAll() {
    pushHistory();
    ctx.clearRect(0, 0, annotCanvas.width, annotCanvas.height);
  }

  function enter() {
    if (!streamCanvas.width || !streamCanvas.height) {
      showToast('目前沒有可標註的 Pod 畫面');
      return;
    }
    active = true;
    annotCanvas.width = streamCanvas.width;
    annotCanvas.height = streamCanvas.height;
    ctx.clearRect(0, 0, annotCanvas.width, annotCanvas.height);
    history.length = 0;
    annotCanvas.classList.remove('hidden');
    normalDock.classList.add('hidden');
    annotDock.classList.remove('hidden');
    btnToggle.classList.add('active');
    onModeChange(true);
  }

  function exit() {
    active = false;
    drawing = false;
    annotCanvas.classList.add('hidden');
    annotDock.classList.add('hidden');
    askPopover.classList.add('hidden');
    normalDock.classList.remove('hidden');
    btnToggle.classList.remove('active');
    onModeChange(false);
  }

  function toCanvasPoint(ev) {
    const rect = annotCanvas.getBoundingClientRect();
    const sx = annotCanvas.width / Math.max(1, rect.width);
    const sy = annotCanvas.height / Math.max(1, rect.height);
    return {
      x: (ev.clientX - rect.left) * sx,
      y: (ev.clientY - rect.top) * sy,
    };
  }

  function scaledWidth() {
    return lineSize * Math.max(1, annotCanvas.width / 800);
  }

  function drawArrow(x1, y1, x2, y2) {
    const w = scaledWidth();
    const headLen = Math.max(14, w * 4.5);
    const angle = Math.atan2(y2 - y1, x2 - x1);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - headLen * Math.cos(angle - Math.PI / 6), y2 - headLen * Math.sin(angle - Math.PI / 6));
    ctx.lineTo(x2 - headLen * Math.cos(angle + Math.PI / 6), y2 - headLen * Math.sin(angle + Math.PI / 6));
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  }

  annotCanvas.addEventListener('pointerdown', (ev) => {
    if (!active || ev.button !== 0) return;
    ev.preventDefault();
    annotCanvas.setPointerCapture(ev.pointerId);
    const pt = toCanvasPoint(ev);
    drawing = true;
    startX = pt.x;
    startY = pt.y;
    pushHistory();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = scaledWidth();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    if (tool === 'pen') {
      ctx.beginPath();
      ctx.moveTo(pt.x, pt.y);
    } else {
      snapshotBeforeShape = ctx.getImageData(0, 0, annotCanvas.width, annotCanvas.height);
    }
  });

  annotCanvas.addEventListener('pointermove', (ev) => {
    if (!active || !drawing) return;
    ev.preventDefault();
    const pt = toCanvasPoint(ev);
    if (tool === 'pen') {
      ctx.lineTo(pt.x, pt.y);
      ctx.stroke();
    } else if (snapshotBeforeShape) {
      ctx.putImageData(snapshotBeforeShape, 0, 0);
      ctx.strokeStyle = color;
      ctx.lineWidth = scaledWidth();
      if (tool === 'rect') {
        ctx.strokeRect(startX, startY, pt.x - startX, pt.y - startY);
      } else if (tool === 'arrow') {
        drawArrow(startX, startY, pt.x, pt.y);
      }
    }
  });

  function endDraw() {
    drawing = false;
    snapshotBeforeShape = null;
  }
  annotCanvas.addEventListener('pointerup', endDraw);
  annotCanvas.addEventListener('pointercancel', endDraw);

  function mergePngBase64() {
    const merged = document.createElement('canvas');
    merged.width = streamCanvas.width;
    merged.height = streamCanvas.height;
    const mctx = merged.getContext('2d');
    mctx.drawImage(streamCanvas, 0, 0);
    mctx.drawImage(annotCanvas, 0, 0);
    return merged.toDataURL('image/png');
  }

  async function saveAndCopy() {
    const podCtx = getPodContext();
    const base64 = mergePngBase64();
    const payload = {
      base64,
      podId: podCtx.podId || 'agentpod',
      title: podCtx.title || podCtx.podId || 'agentpod',
      workspaceUri: window.sidecar?.workspaceUri,
    };
    const res = await sidecarFetch('/api/copy-image-to-clipboard', payload);
    return res;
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

  // Wire toolbar buttons
  btnToggle.addEventListener('click', () => (active ? exit() : enter()));
  document.getElementById('btnAnnotExit').addEventListener('click', exit);
  document.getElementById('btnAnnotUndo').addEventListener('click', undo);
  document.getElementById('btnAnnotClear').addEventListener('click', clearAll);

  document.querySelectorAll('.annot-tool').forEach((b) => {
    b.addEventListener('click', () => {
      tool = b.dataset.tool;
      document.querySelectorAll('.annot-tool').forEach((x) => x.classList.toggle('active', x === b));
    });
  });
  document.querySelectorAll('.swatch').forEach((b) => {
    b.addEventListener('click', () => {
      color = b.dataset.color;
      document.querySelectorAll('.swatch').forEach((x) => x.classList.toggle('active', x === b));
    });
  });
  document.querySelectorAll('.annot-size').forEach((b) => {
    b.addEventListener('click', () => {
      lineSize = Number(b.dataset.size || 4);
      document.querySelectorAll('.annot-size').forEach((x) => x.classList.toggle('active', x === b));
    });
  });

  document.getElementById('btnAnnotCopy').addEventListener('click', async () => {
    try {
      const res = await saveAndCopy();
      if (res?.ok) showToast(`已複製標註截圖：${res.name}`);
      else showToast(`複製失敗：${res?.error || 'unknown'}`);
    } catch (e) {
      showToast(`複製錯誤：${e.message}`);
    }
  });

  document.getElementById('btnAnnotSend').addEventListener('click', () => {
    askPopover.classList.remove('hidden');
    askInput.focus();
  });
  document.getElementById('btnAskClose').addEventListener('click', () => askPopover.classList.add('hidden'));

  document.getElementById('btnAskSubmit').addEventListener('click', async () => {
    const note = askInput.value.trim();
    try {
      const res = await saveAndCopy();
      if (!res?.ok || !res.fullPath) {
        showToast(`儲存截圖失敗：${res?.error || 'unknown'}`);
        return;
      }
      const podCtx = getPodContext();
      const cleanPath = res.fullPath.replace(/\\/g, '/');
      const prompt = [
        `這是來自 **AgentPod**（\`${podCtx.podId || 'unknown'}\` / Box: \`${podCtx.boxName || ''}\`）的標註截圖：`,
        '',
        `![Annotated AgentPod](file:///${cleanPath})`,
        `[📁 開啟標註截圖原檔](file:///${cleanPath})`,
        podCtx.workDir ? `- **Pod 工作區路徑**：\`${podCtx.workDir}\`` : '',
        '',
        '**使用者說明 / 指令**：',
        note || '請參考這張標註截圖並協助處理。',
      ].filter((line) => line !== undefined).join('\n');

      if (window.sidecar?.agent?.sendMessage) {
        await window.sidecar.agent.sendMessage(prompt);
        askInput.value = '';
        exit();
        showToast('已送出標註截圖給 AI');
      } else {
        showToast(`已存檔並複製到剪貼簿（無側邊欄對話通道）：${res.fullPath}`);
      }
    } catch (e) {
      showToast(`送出失敗：${e.message}`);
    }
  });

  // Global Ctrl+Shift+A shortcut to enter/exit annotate mode
  window.addEventListener('keydown', (ev) => {
    if (ev.ctrlKey && ev.shiftKey && ev.key.toLowerCase() === 'a') {
      ev.preventDefault();
      if (active) exit();
      else enter();
    } else if (active && ev.ctrlKey && ev.key.toLowerCase() === 'z') {
      ev.preventDefault();
      undo();
    }
  });

  return { isAnnotating: () => active, enter, exit };
};
