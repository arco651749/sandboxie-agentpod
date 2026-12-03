/**
 * AgentPod Sidecar Controller (DXGI GPU 60 FPS + Persistent WebSocket Binary Stream)
 * - Direct WebSocket (ws://127.0.0.1:48381) binary JPEG streaming with drop-oldest coalescing
 * - Zero-HTTP-overhead 60Hz hover/drag/click/wheel/keyboard input over persistent WebSocket
 * - Automatic graceful fallback to HTTP daemon API if WS is reconnecting
 * - Multi-Pod Wall View, Per-Pod Human Takeover Lock, Freeze-Frame Annotation & Ask AI
 */
(function () {
  const statusDot = document.getElementById('statusDot');
  const podSelect = document.getElementById('podSelect');
  const btnViewMode = document.getElementById('btnViewMode');
  const btnNewPod = document.getElementById('btnNewPod');
  const btnHumanLock = document.getElementById('btnHumanLock');
  const btnRefresh = document.getElementById('btnRefresh');
  const podMeta = document.getElementById('podMeta');
  const fpsBadge = document.getElementById('fpsBadge');
  const singleView = document.getElementById('singleView');
  const wallView = document.getElementById('wallView');
  const canvasStage = document.getElementById('canvasStage');
  const imeSink = document.getElementById('imeSink');
  const streamCanvas = document.getElementById('streamCanvas');
  const streamCtx = streamCanvas.getContext('2d');
  const annotCanvas = document.getElementById('annotationCanvas');
  const emptyHint = document.getElementById('emptyHint');
  const takeoverBanner = document.getElementById('takeoverBanner');
  const quickTextInput = document.getElementById('quickTextInput');
  const filesDrawer = document.getElementById('filesDrawer');

  let pods = [];
  let selectedPodId = '';
  let wallMode = false;

  // WebSocket 60 FPS DXGI Stream State
  let ws = null;
  let wsPort = 48381;
  let wsConnected = false;
  let wsBackend = 'dxgi';
  let wsReconnectTimer = null;
  let latestFrameBlob = null;
  let isDecodingFrame = false;
  let frameCount = 0;
  let lastFpsTs = performance.now();
  let lastFrameAt = 0;

  // HTTP fallback polling state (used only while WS is disconnected)
  let fallbackInFlight = false;

  // Pointer & IME tracking
  let pointerDownBtn = null;
  let lastMoveSentAt = 0;
  let imeComposing = false;

  async function sidecarPost(path, payload) {
    if (window.sidecar?.fetch) {
      const r = await window.sidecar.fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload || {}),
      });
      return typeof r.json === 'function' ? await r.json() : r;
    }
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
    return await r.json();
  }

  async function daemonApi(method, path, body) {
    return await sidecarPost('/api/daemon', { method, path, body });
  }

  function wsSend(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  function showToast(msg) {
    podMeta.textContent = msg;
  }

  function currentPod() {
    return pods.find((p) => p.pod_id === selectedPodId) || null;
  }

  function syncWsSubscription() {
    if (!wsConnected) return;
    if (!selectedPodId || wallMode || annotator.isAnnotating() || document.hidden) {
      wsSend({ action: 'unsubscribe' });
    } else {
      wsSend({
        action: 'subscribe',
        pod_id: selectedPodId,
        fps: 60,
        max_width: 1280,
        quality: 78,
      });
    }
  }

  async function drainLatestFrame() {
    if (isDecodingFrame) return;
    isDecodingFrame = true;
    try {
      while (latestFrameBlob) {
        const blob = latestFrameBlob;
        latestFrameBlob = null;
        try {
          const bmp = await createImageBitmap(blob);
          if (annotator.isAnnotating()) {
            bmp.close();
            continue;
          }
          if (streamCanvas.width !== bmp.width || streamCanvas.height !== bmp.height) {
            streamCanvas.width = bmp.width;
            streamCanvas.height = bmp.height;
          }
          streamCtx.drawImage(bmp, 0, 0);
          bmp.close();

          frameCount += 1;
          lastFrameAt = performance.now();
          const now = lastFrameAt;
          if (now - lastFpsTs >= 1000) {
            const fps = Math.round((frameCount * 1000) / (now - lastFpsTs));
            const tag = wsBackend === 'dxgi' ? 'DXGI' : 'GDI';
            fpsBadge.textContent = `${fps} FPS · ${tag}`;
            frameCount = 0;
            lastFpsTs = now;
          }
        } catch {
          // Drop malformed frame
        }
      }
    } finally {
      isDecodingFrame = false;
    }
  }

  function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      const sock = new WebSocket(`ws://127.0.0.1:${wsPort}`);
      sock.binaryType = 'arraybuffer';
      ws = sock;

      sock.onopen = () => {
        wsConnected = true;
        statusDot.className = 'dot online';
        fpsBadge.textContent = 'LIVE · DXGI';
        syncWsSubscription();
      };

      sock.onmessage = (evt) => {
        if (evt.data instanceof ArrayBuffer) {
          if (annotator.isAnnotating() || wallMode) return;
          latestFrameBlob = new Blob([evt.data], { type: 'image/jpeg' });
          drainLatestFrame();
          return;
        }
        if (typeof evt.data === 'string') {
          try {
            const msg = JSON.parse(evt.data);
            if (msg.event === 'subscribed') {
              wsBackend = msg.backend || 'dxgi';
              fpsBadge.textContent = `LIVE · ${wsBackend.toUpperCase()}`;
            } else if (msg.event === 'human_lock' && msg.data?.ok) {
              const p = currentPod();
              if (p && p.pod_id === msg.data.pod_id) {
                p.human_locked = msg.data.human_locked;
                updateInfoStrip();
              }
            }
          } catch {}
        }
      };

      sock.onclose = () => {
        if (ws === sock) {
          wsConnected = false;
          ws = null;
          fpsBadge.textContent = 'HTTP';
          clearTimeout(wsReconnectTimer);
          wsReconnectTimer = setTimeout(connectWebSocket, 1500);
        }
      };

      sock.onerror = () => {
        try { sock.close(); } catch {}
      };
    } catch {
      wsConnected = false;
      clearTimeout(wsReconnectTimer);
      wsReconnectTimer = setTimeout(connectWebSocket, 2000);
    }
  }

  const annotator = window.initAgentPodAnnotator({
    streamCanvas,
    annotCanvas,
    onModeChange: (isAnnot) => {
      syncWsSubscription();
      if (isAnnot) showToast('標註模式：畫面已凍結，畫完可複製或點「💬 問 AI」');
      else updateInfoStrip();
    },
    getPodContext: () => {
      const p = currentPod();
      return {
        podId: p?.pod_id || '',
        boxName: p?.box_name || '',
        workDir: p?.work_dir || '',
        title: p?.windows?.[0]?.title || p?.pod_id || 'agentpod',
      };
    },
    showToast,
  });

  function updateInfoStrip() {
    const p = currentPod();
    if (!p) {
      podMeta.textContent = pods.length ? '請選擇一個 Pod' : '尚無執行中的 Pod（點 + Pod 建立）';
      takeoverBanner.classList.add('hidden');
      btnHumanLock.classList.remove('locked');
      btnHumanLock.textContent = '✋ 接管';
      return;
    }
    const r = p.slot?.rect || [0, 0, 0, 0];
    const title = p.windows?.[0]?.title || '(尚無可見視窗)';
    podMeta.textContent = `${p.box_name} | ${p.slot?.slot_id} (${r[2]}x${r[3]}) | ${title}`;
    if (p.human_locked) {
      takeoverBanner.classList.remove('hidden');
      btnHumanLock.classList.add('locked');
      btnHumanLock.textContent = '🔒 接管中';
    } else {
      takeoverBanner.classList.add('hidden');
      btnHumanLock.classList.remove('locked');
      btnHumanLock.textContent = '✋ 接管';
    }
  }

  async function refreshPods() {
    const res = await daemonApi('GET', '/pods');
    if (Array.isArray(res)) {
      statusDot.className = 'dot online';
      const prevSelected = selectedPodId;
      pods = res;
      if (!pods.find((p) => p.pod_id === selectedPodId)) {
        selectedPodId = pods[0]?.pod_id || '';
      }
      podSelect.innerHTML = pods.length
        ? pods.map((p) => `<option value="${p.pod_id}" ${p.pod_id === selectedPodId ? 'selected' : ''}>${p.pod_id} (${p.box_name}) [${p.window_count}]</option>`).join('')
        : '<option value="">(無執行中 Pod)</option>';
      emptyHint.classList.toggle('hidden', Boolean(selectedPodId));
      if (!annotator.isAnnotating()) updateInfoStrip();
      if (selectedPodId !== prevSelected) syncWsSubscription();
      if (wallMode) await renderWall();
    } else {
      statusDot.className = 'dot offline';
      podMeta.textContent = `Daemon 連線中或未啟動：${res?.error || ''}`;
    }
  }

  async function pullFallbackFrame() {
    if (wsConnected || document.hidden || fallbackInFlight || wallMode || annotator.isAnnotating() || !selectedPodId) return;
    fallbackInFlight = true;
    try {
      const res = await daemonApi(
        'GET',
        `/pods/${encodeURIComponent(selectedPodId)}/screenshot?format=JPEG&max_width=1280`
      );
      if (res?.ok && res.base64 && !annotator.isAnnotating()) {
        const bin = atob(res.base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        latestFrameBlob = new Blob([bytes], { type: res.mime || 'image/jpeg' });
        drainLatestFrame();
      }
    } catch {
      // Ignore transient poll errors
    } finally {
      fallbackInFlight = false;
    }
  }

  async function renderWall() {
    if (!pods.length) {
      wallView.innerHTML = '<div class="empty-hint" style="position:static">尚無執行中的 Pod</div>';
      return;
    }
    const cards = await Promise.all(
      pods.map(async (p) => {
        let imgSrc = '';
        try {
          const res = await daemonApi('GET', `/pods/${encodeURIComponent(p.pod_id)}/screenshot?format=JPEG&max_width=480`);
          if (res?.ok && res.base64) imgSrc = `data:${res.mime || 'image/jpeg'};base64,${res.base64}`;
        } catch {}
        const title = p.windows?.[0]?.title || '(無視窗)';
        return `
          <div class="wall-card" data-pod="${p.pod_id}">
            <div class="wall-card-head">
              <span>${p.pod_id}</span>
              <span class="meta-text">${p.slot?.slot_id || ''}</span>
            </div>
            ${imgSrc ? `<img src="${imgSrc}" alt="${p.pod_id}" />` : '<div style="height:120px;background:#000"></div>'}
            <div class="wall-card-foot">${title}</div>
          </div>`;
      })
    );
    wallView.innerHTML = cards.join('');
    wallView.querySelectorAll('.wall-card').forEach((card) => {
      card.addEventListener('click', () => {
        selectedPodId = card.dataset.pod;
        podSelect.value = selectedPodId;
        wallMode = false;
        singleView.classList.remove('hidden');
        wallView.classList.add('hidden');
        btnViewMode.classList.remove('active');
        updateInfoStrip();
        syncWsSubscription();
        pullFallbackFrame();
      });
    });
  }

  // --- Ultra-Low-Latency Direct Human Mouse & Keyboard Takeover over WebSocket ---
  function eventToUV(ev) {
    const rect = streamCanvas.getBoundingClientRect();
    const u = Math.min(1, Math.max(0, (ev.clientX - rect.left) / Math.max(1, rect.width)));
    const v = Math.min(1, Math.max(0, (ev.clientY - rect.top) / Math.max(1, rect.height)));
    return { u, v };
  }

  function buttonName(btnCode) {
    if (btnCode === 1) return 'middle';
    if (btnCode === 2) return 'right';
    return 'left';
  }

  streamCanvas.addEventListener('contextmenu', (ev) => ev.preventDefault());

  streamCanvas.addEventListener('pointerdown', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    ev.preventDefault();
    if (imeSink) imeSink.focus({ preventScroll: true });
    else canvasStage.focus();
    streamCanvas.setPointerCapture(ev.pointerId);
    const { u, v } = eventToUV(ev);
    const btn = buttonName(ev.button);
    pointerDownBtn = btn;
    if (!wsSend({ action: 'mouse_down', pod_id: selectedPodId, u, v, button: btn, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/mouse-down`, {
        u, v, button: btn, source: 'human',
      });
    }
  });

  streamCanvas.addEventListener('pointermove', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    const now = performance.now();
    // 60Hz smooth hover & drag when WebSocket is connected; throttle hover over HTTP fallback
    const minInterval = wsConnected ? 16 : (pointerDownBtn ? 35 : 999999);
    if (now - lastMoveSentAt < minInterval) return;
    lastMoveSentAt = now;
    const { u, v } = eventToUV(ev);
    if (!wsSend({ action: 'mouse_move', pod_id: selectedPodId, u, v, source: 'human' })) {
      if (pointerDownBtn) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/move`, {
          u, v, source: 'human',
        });
      }
    }
  });

  function releasePointer(ev) {
    if (!pointerDownBtn || !selectedPodId) return;
    const btn = pointerDownBtn;
    pointerDownBtn = null;
    const { u, v } = eventToUV(ev);
    if (!wsSend({ action: 'mouse_up', pod_id: selectedPodId, u, v, button: btn, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/mouse-up`, {
        u, v, button: btn, source: 'human',
      }).then(pullFallbackFrame);
    }
  }
  streamCanvas.addEventListener('pointerup', releasePointer);
  streamCanvas.addEventListener('pointercancel', releasePointer);

  streamCanvas.addEventListener('wheel', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    ev.preventDefault();
    const { u, v } = eventToUV(ev);
    const delta = ev.deltaY < 0 ? 120 : -120;
    if (!wsSend({ action: 'wheel', pod_id: selectedPodId, u, v, delta, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/wheel`, {
        u, v, delta, source: 'human',
      }).then(pullFallbackFrame);
    }
  }, { passive: false });

  const SPECIAL_KEY_MAP = {
    Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc',
    Delete: 'delete', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
    ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', ' ': 'space',
  };

  function sendTextToPod(text) {
    if (!text || !selectedPodId) return;
    const isAsciiSingle = text.length === 1 && text.charCodeAt(0) < 128;
    if (isAsciiSingle) {
      if (!wsSend({ action: 'type', pod_id: selectedPodId, text, source: 'human' })) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/type`, { text, source: 'human' })
          .then(pullFallbackFrame);
      }
    } else {
      if (!wsSend({ action: 'paste', pod_id: selectedPodId, text, source: 'human' })) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/paste`, { text, source: 'human' })
          .then(pullFallbackFrame);
      }
    }
  }

  function handleCanvasKeydown(ev) {
    if (annotator.isAnnotating() || !selectedPodId) return;
    if (ev.ctrlKey && ev.shiftKey && ev.key.toLowerCase() === 'a') return;
    // Allow OS Chinese/CJK IME (Bopomofo/Pinyin/Cangjie) to compose freely!
    if (ev.isComposing || imeComposing || ev.key === 'Process' || ev.keyCode === 229) return;
    if (['Control', 'Shift', 'Alt', 'Meta'].includes(ev.key)) return;

    const mapped = SPECIAL_KEY_MAP[ev.key] || (/^F([1-9]|1[0-2])$/.test(ev.key) ? ev.key.toLowerCase() : null);
    if (ev.ctrlKey || ev.altKey || mapped) {
      ev.preventDefault();
      const parts = [];
      if (ev.ctrlKey) parts.push('ctrl');
      if (ev.altKey) parts.push('alt');
      if (ev.shiftKey) parts.push('shift');
      parts.push(mapped || ev.key.toLowerCase());
      const combo = parts.join('+');
      if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo, source: 'human' })) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo, source: 'human' })
          .then(pullFallbackFrame);
      }
    } else if (ev.key.length === 1) {
      // Let non-ASCII / IME pass to input/composition; handle pure ASCII directly for minimal latency
      if (ev.key.charCodeAt(0) < 128) {
        ev.preventDefault();
        sendTextToPod(ev.key);
      }
    }
  }

  const keyTarget = imeSink || canvasStage;
  keyTarget.addEventListener('keydown', handleCanvasKeydown);

  if (imeSink) {
    imeSink.addEventListener('compositionstart', () => {
      imeComposing = true;
    });
    imeSink.addEventListener('compositionend', (ev) => {
      imeComposing = false;
      const committed = ev.data || imeSink.value;
      imeSink.value = '';
      if (committed) sendTextToPod(committed);
    });
    imeSink.addEventListener('input', () => {
      if (imeComposing) return;
      const val = imeSink.value;
      if (val) {
        imeSink.value = '';
        sendTextToPod(val);
      }
    });
  }

  // --- Toolbar & Quick Controls ---
  podSelect.addEventListener('change', () => {
    selectedPodId = podSelect.value;
    filesDrawer.classList.add('hidden');
    updateInfoStrip();
    syncWsSubscription();
    pullFallbackFrame();
  });

  btnViewMode.addEventListener('click', () => {
    wallMode = !wallMode;
    btnViewMode.classList.toggle('active', wallMode);
    singleView.classList.toggle('hidden', wallMode);
    wallView.classList.toggle('hidden', !wallMode);
    syncWsSubscription();
    if (wallMode) renderWall();
    else pullFallbackFrame();
  });

  btnNewPod.addEventListener('click', async () => {
    showToast('正在建立新 AgentPod...');
    const res = await daemonApi('POST', '/pods', {});
    if (res?.pod_id) {
      selectedPodId = res.pod_id;
      await refreshPods();
      syncWsSubscription();
      showToast(`已建立 ${res.pod_id} (${res.box_name})`);
    } else {
      showToast(`建立失敗：${res?.error || 'unknown'}`);
    }
  });

  btnHumanLock.addEventListener('click', async () => {
    const p = currentPod();
    if (!p) return;
    const nextLock = !p.human_locked;
    if (!wsSend({ action: 'human_lock', pod_id: p.pod_id, locked: nextLock })) {
      const res = await daemonApi('POST', `/pods/${encodeURIComponent(p.pod_id)}/human-lock`, { locked: nextLock });
      if (res?.ok) {
        p.human_locked = res.human_locked;
        updateInfoStrip();
      }
    }
  });

  btnRefresh.addEventListener('click', refreshPods);

  function sendQuickPaste() {
    const txt = quickTextInput.value;
    if (!txt || !selectedPodId) return;
    quickTextInput.value = '';
    if (!wsSend({ action: 'paste', pod_id: selectedPodId, text: txt, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/paste`, { text: txt, source: 'human' })
        .then(pullFallbackFrame);
    }
  }

  document.getElementById('btnQuickPaste').addEventListener('click', sendQuickPaste);
  quickTextInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing) {
      ev.preventDefault();
      sendQuickPaste();
    }
  });
  document.getElementById('btnQuickEnter').addEventListener('click', () => {
    if (!selectedPodId) return;
    if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo: 'enter', source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'enter', source: 'human' });
    }
  });
  document.getElementById('btnKeyCtrlL').addEventListener('click', () => {
    if (!selectedPodId) return;
    if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo: 'ctrl+l', source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'ctrl+l', source: 'human' });
    }
  });
  document.getElementById('btnKeyEsc').addEventListener('click', () => {
    if (!selectedPodId) return;
    if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo: 'esc', source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'esc', source: 'human' });
    }
  });

  document.getElementById('btnShowFiles').addEventListener('click', async () => {
    if (!selectedPodId) return;
    if (!filesDrawer.classList.contains('hidden')) {
      filesDrawer.classList.add('hidden');
      return;
    }
    const res = await daemonApi('GET', `/pods/${encodeURIComponent(selectedPodId)}/files`);
    if (res?.ok) {
      const all = [...(res.work_files || []), ...(res.sandbox_files || [])].slice(0, 15);
      filesDrawer.innerHTML = [
        `<div class="file-row"><span>工作區直通目錄：</span><span class="file-path">${res.work_dir}</span></div>`,
        ...(all.length
          ? all.map((f) => `<div class="file-row"><span class="file-path">[${f.source}] ${f.host_path}</span><span>${f.size} B</span></div>`)
          : ['<div class="file-row"><span>(尚無產出檔案)</span></div>']),
      ].join('');
      filesDrawer.classList.remove('hidden');
    }
  });

  document.addEventListener('visibilitychange', () => {
    syncWsSubscription();
    if (!document.hidden) refreshPods();
  });

  // Update IDLE badge when DXGI is event-driven and screen hasn't changed for >1.5s
  setInterval(() => {
    if (wsConnected && selectedPodId && !wallMode && !annotator.isAnnotating() && !document.hidden) {
      if (performance.now() - lastFrameAt > 1500) {
        fpsBadge.textContent = `IDLE · ${wsBackend.toUpperCase()}`;
        frameCount = 0;
        lastFpsTs = performance.now();
      }
    }
  }, 1000);

  // Discover dynamic WS port from daemon /health, then open persistent WebSocket
  async function bootstrap() {
    try {
      const h = await daemonApi('GET', '/health');
      if (h?.ws_port) wsPort = Number(h.ws_port);
    } catch {}
    await refreshPods();
    connectWebSocket();
  }

  bootstrap();
  setInterval(() => { if (!document.hidden) refreshPods(); }, 2500);
  setInterval(pullFallbackFrame, 180);
})();
