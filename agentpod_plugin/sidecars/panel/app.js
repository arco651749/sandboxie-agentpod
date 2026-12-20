/**
 * AgentPod Sidecar Controller (Phase 2 Hardened: DXGI GPU 60 FPS + Authenticated WS + IME & UX Polish)
 * - Authenticated binary WebSocket (ws://127.0.0.1:<ws_port>/?token=...) with drop-oldest coalescing
 * - Zero dynamic innerHTML (XSS-proof), diff-updated Wall View (zero flicker), independent Toast banner
 * - Hardened CJK IME (preserves Ctrl+,/. full-width punctuation, blur reset, Esc cancel safety, post-IME Enter guard)
 * - Multi-button pointer Set + lostpointercapture/blur release (no stuck drag), WS backpressure drop
 * - Quality preset toggle (1080p/720p) & one-click Pod destroy
 */
(function () {
  const statusDot = document.getElementById('statusDot');
  const podSelect = document.getElementById('podSelect');
  const btnViewMode = document.getElementById('btnViewMode');
  const btnNewPod = document.getElementById('btnNewPod');
  const btnNewHost = document.getElementById('btnNewHost');
  const btnDestroyPod = document.getElementById('btnDestroyPod');
  const btnQuality = document.getElementById('btnQuality');
  const btnHumanLock = document.getElementById('btnHumanLock');
  const btnRefresh = document.getElementById('btnRefresh');
  const podMeta = document.getElementById('podMeta');
  const fpsBadge = document.getElementById('fpsBadge');
  const toastBanner = document.getElementById('toastBanner');
  const singleView = document.getElementById('singleView');
  const wallView = document.getElementById('wallView');
  const canvasStage = document.getElementById('canvasStage');
  const imeSink = document.getElementById('imeSink');
  const streamCanvas = document.getElementById('streamCanvas');
  const streamCtx = streamCanvas.getContext('2d');
  const annotCanvas = document.getElementById('annotationCanvas');
  const emptyHint = document.getElementById('emptyHint');
  const hostModeBanner = document.getElementById('hostModeBanner');
  const takeoverBanner = document.getElementById('takeoverBanner');
  const quickTextInput = document.getElementById('quickTextInput');
  const btnQuickPaste = document.getElementById('btnQuickPaste');
  const btnQuickEnter = document.getElementById('btnQuickEnter');
  const btnKeyCtrlL = document.getElementById('btnKeyCtrlL');
  const btnKeyEsc = document.getElementById('btnKeyEsc');
  const filesDrawer = document.getElementById('filesDrawer');

  let pods = [];
  let selectedPodId = '';
  let wallMode = false;
  let highQuality = true; // true = 1920 Q90 @ 60fps, false = 1280 Q80 @ 30fps

  // WebSocket State
  let ws = null;
  let wsPort = 48381;
  let wsToken = '';
  let wsConnected = false;
  let wsBackend = 'dxgi';
  let wsReconnectTimer = null;
  let wsReconnectDelay = 1500;
  let latestFrameBlob = null;
  let isDecodingFrame = false;
  let frameCount = 0;
  let lastFpsTs = performance.now();
  let lastFrameAt = 0;

  // Polling & concurrency guards
  let refreshInFlight = false;
  let fallbackInFlight = false;
  let lastSelectSignature = '';
  let wallRenderSeq = 0;
  let toastTimer = null;

  // Pointer & IME tracking
  const activeButtons = new Set();
  let lastMoveSentAt = 0;
  let imeComposing = false;
  let lastCompositionEndAt = 0;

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

  function wsSend(obj, checkBackpressure = false) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    if (checkBackpressure && ws.bufferedAmount > 8192) return true; // Drop high-freq move under backpressure
    ws.send(JSON.stringify(obj));
    return true;
  }

  function showToast(msg, durationMs = 2600) {
    if (!toastBanner) {
      podMeta.textContent = msg;
      return;
    }
    toastBanner.textContent = String(msg || '');
    toastBanner.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastBanner.classList.add('hidden'), durationMs);
  }

  function currentPod() {
    return pods.find((p) => p.pod_id === selectedPodId) || null;
  }

  function clearStreamCanvas() {
    if (streamCanvas.width && streamCanvas.height) {
      streamCtx.clearRect(0, 0, streamCanvas.width, streamCanvas.height);
    }
  }

  function syncWsSubscription() {
    if (!wsConnected) return;
    if (!selectedPodId || wallMode || annotator.isAnnotating() || document.hidden) {
      wsSend({ action: 'unsubscribe' });
    } else {
      lastFrameAt = 0;
      wsSend({
        action: 'subscribe',
        pod_id: selectedPodId,
        fps: highQuality ? 60 : 30,
        max_width: highQuality ? 1920 : 1280,
        quality: highQuality ? 90 : 80,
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
            const tag = wsConnected ? (wsBackend === 'dxgi' ? 'DXGI' : 'GDI') : 'HTTP';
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

  async function refreshWsConfig() {
    try {
      const cfg = await sidecarPost('/api/ws-config', {});
      if (cfg?.ws_port) wsPort = Number(cfg.ws_port);
      if (typeof cfg?.token === 'string') wsToken = cfg.token;
    } catch {}
  }

  function scheduleWsReconnect() {
    clearTimeout(wsReconnectTimer);
    if (document.hidden) return;
    const delay = wsReconnectDelay;
    wsReconnectDelay = Math.min(10000, Math.round(wsReconnectDelay * 1.5));
    wsReconnectTimer = setTimeout(connectWebSocket, delay);
  }

  async function connectWebSocket() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    if (document.hidden) return;
    await refreshWsConfig();
    try {
      const qs = wsToken ? `?token=${encodeURIComponent(wsToken)}` : '';
      const sock = new WebSocket(`ws://127.0.0.1:${wsPort}/${qs}`);
      sock.binaryType = 'arraybuffer';
      ws = sock;

      sock.onopen = () => {
        wsConnected = true;
        wsReconnectDelay = 1500;
        statusDot.className = 'dot online';
        fpsBadge.textContent = 'LIVE · WS';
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
              const p = pods.find((x) => x.pod_id === msg.data.pod_id);
              if (p) {
                p.human_locked = msg.data.human_locked;
                if (p.pod_id === selectedPodId) {
                  updateInfoStrip();
                  if (p.human_locked) {
                    focusImeSink();
                    showToast('🎮 已接管畫面（AI 已暫停，可自由點擊與輸入）', 2200);
                  } else {
                    showToast('👁 已結束接管，控制權交還給 AI（純觀看模式）', 2200);
                  }
                }
              }
            } else if (msg.event === 'pod_closed') {
              if (msg.pod_id === selectedPodId) {
                closeNativeMenu();
                clearStreamCanvas();
                showToast(`Pod ${msg.pod_id} 已關閉`);
                refreshPods();
              }
            } else if (msg.event === 'native_menu' && msg.data && msg.pod_id === selectedPodId) {
              showNativeMenu(msg.data);
            } else if (msg.event === 'error' && msg.error) {
              showToast(`操作失敗：${msg.error}`, 3500);
            }
          } catch {}
        }
      };

      sock.onclose = () => {
        if (ws === sock) {
          wsConnected = false;
          ws = null;
          fpsBadge.textContent = 'HTTP';
          scheduleWsReconnect();
        }
      };

      sock.onerror = () => {
        try { sock.close(); } catch {}
      };
    } catch {
      wsConnected = false;
      scheduleWsReconnect();
    }
  }

  const annotator = window.initAgentPodAnnotator({
    streamCanvas,
    annotCanvas,
    canEnter: () => !wallMode,
    onModeChange: (isAnnot) => {
      syncWsSubscription();
      if (isAnnot) showToast('標註模式：畫面已凍結，畫完可複製或點「💬 問 AI」（按 Esc 退出）', 3200);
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

  function isTakeoverActive() {
    const p = currentPod();
    return Boolean(p && p.human_locked);
  }

  function syncInteractiveControls(canControl) {
    streamCanvas.classList.toggle('takeover-active', canControl);
    for (const el of [quickTextInput, btnQuickPaste, btnQuickEnter, btnKeyCtrlL, btnKeyEsc]) {
      if (el) el.disabled = !canControl;
    }
    if (quickTextInput) {
      quickTextInput.placeholder = canControl
        ? '輸入中文／英文／網址按 Enter 即刻透過 Pod 獨立剪貼簿貼上...'
        : '👁 觀看模式中 — 請先點右上角「✋ 接管」再點擊畫面或輸入文字';
    }
  }

  function updateInfoStrip() {
    const p = currentPod();
    if (!p) {
      podMeta.textContent = pods.length ? '請選擇一個 Pod' : '尚無執行中的 Pod（點左上角 + Pod 建立）';
      hostModeBanner?.classList.add('hidden');
      streamCanvas.classList.remove('host-active');
      takeoverBanner.classList.add('hidden');
      btnHumanLock.classList.remove('locked');
      btnHumanLock.textContent = '✋ 接管';
      btnHumanLock.setAttribute('aria-pressed', 'false');
      syncInteractiveControls(false);
      return;
    }
    const isHost = p.mode === 'host';
    hostModeBanner?.classList.toggle('hidden', !isHost);
    streamCanvas.classList.toggle('host-active', isHost);
    const r = p.slot?.rect || [0, 0, 0, 0];
    const title = p.windows?.[0]?.title || '(尚無可見視窗)';
    const modeTag = p.human_locked ? '🎮 接管中' : '👁 觀看中';
    const scopeTag = isHost ? `⚠️ HOST(${p.host_target || 'primary'})` : p.box_name;
    podMeta.textContent = `${modeTag} | ${scopeTag} | ${p.slot?.slot_id} (${r[2]}x${r[3]}) | ${title}`;
    if (p.human_locked) {
      takeoverBanner.classList.remove('hidden');
      btnHumanLock.classList.add('locked');
      btnHumanLock.textContent = '🔒 接管中';
      btnHumanLock.setAttribute('aria-pressed', 'true');
      syncInteractiveControls(true);
    } else {
      takeoverBanner.classList.add('hidden');
      btnHumanLock.classList.remove('locked');
      btnHumanLock.textContent = '✋ 接管';
      btnHumanLock.setAttribute('aria-pressed', 'false');
      syncInteractiveControls(false);
    }
  }

  async function refreshPods() {
    if (refreshInFlight) return;
    refreshInFlight = true;
    try {
      const res = await daemonApi('GET', '/pods');
      if (Array.isArray(res)) {
        statusDot.className = 'dot online';
        const prevSelected = selectedPodId;
        pods = res;
        if (!pods.find((p) => p.pod_id === selectedPodId)) {
          selectedPodId = pods[0]?.pod_id || '';
          if (prevSelected && selectedPodId !== prevSelected) clearStreamCanvas();
        }
        const sig = pods.map((p) => `${p.pod_id}|${p.mode || 'pod'}|${p.box_name}|${p.window_count}`).join(';') + `::${selectedPodId}`;
        if (sig !== lastSelectSignature) {
          lastSelectSignature = sig;
          podSelect.replaceChildren();
          if (pods.length) {
            for (const p of pods) {
              const opt = document.createElement('option');
              opt.value = String(p.pod_id || '');
              opt.textContent = p.mode === 'host'
                ? `⚠️ [HOST] ${p.pod_id} (${p.host_target || 'primary'}) [${p.window_count}]`
                : `${p.pod_id} (${p.box_name}) [${p.window_count}]`;
              if (p.pod_id === selectedPodId) opt.selected = true;
              podSelect.appendChild(opt);
            }
          } else {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '(無執行中 Pod)';
            podSelect.appendChild(opt);
          }
        }
        emptyHint.classList.toggle('hidden', Boolean(selectedPodId));
        if (!annotator.isAnnotating()) updateInfoStrip();
        if (selectedPodId !== prevSelected) syncWsSubscription();
        if (wallMode) await renderWall();
      } else {
        statusDot.className = 'dot offline';
        podMeta.textContent = `Daemon 連線中或未啟動：${res?.error || ''}`;
      }
    } finally {
      refreshInFlight = false;
    }
  }

  async function pullFallbackFrame() {
    if (wsConnected || document.hidden || fallbackInFlight || wallMode || annotator.isAnnotating() || !selectedPodId) return;
    fallbackInFlight = true;
    try {
      const mw = highQuality ? 1920 : 1280;
      const q = highQuality ? 90 : 80;
      const res = await daemonApi(
        'GET',
        `/pods/${encodeURIComponent(selectedPodId)}/screenshot?format=JPEG&max_width=${mw}&quality=${q}`
      );
      if (res?.ok && typeof res.base64 === 'string' && !annotator.isAnnotating()) {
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

  // Diff-based Wall View update (zero DOM flicker, zero XSS via strict textContent)
  async function renderWall() {
    const seq = ++wallRenderSeq;
    if (!pods.length) {
      wallView.replaceChildren();
      const empty = document.createElement('div');
      empty.className = 'empty-hint';
      empty.style.position = 'static';
      empty.textContent = '尚無執行中的 Pod';
      wallView.appendChild(empty);
      return;
    }

    const shots = await Promise.all(
      pods.map(async (p) => {
        try {
          const res = await daemonApi('GET', `/pods/${encodeURIComponent(p.pod_id)}/screenshot?format=JPEG&max_width=480&quality=75`);
          if (res?.ok && typeof res.base64 === 'string' && /^[A-Za-z0-9+/=]+$/.test(res.base64)) {
            const safeMime = res.mime === 'image/png' ? 'image/png' : 'image/jpeg';
            return `data:${safeMime};base64,${res.base64}`;
          }
        } catch {}
        return '';
      })
    );
    if (seq !== wallRenderSeq || !wallMode) return;

    // Remove empty placeholder if present
    const emptyEl = wallView.querySelector('.empty-hint');
    if (emptyEl) emptyEl.remove();

    const activeIds = new Set(pods.map((p) => String(p.pod_id || '')));
    wallView.querySelectorAll('.wall-card').forEach((card) => {
      if (!activeIds.has(card.dataset.pod || '')) card.remove();
    });

    pods.forEach((p, idx) => {
      const pid = String(p.pod_id || '');
      const imgSrc = shots[idx];
      let card = Array.from(wallView.children).find((el) => el.dataset?.pod === pid);
      if (!card) {
        card = document.createElement('div');
        card.className = 'wall-card';
        card.dataset.pod = pid;

        const head = document.createElement('div');
        head.className = 'wall-card-head';
        const idSpan = document.createElement('span');
        const slotSpan = document.createElement('span');
        slotSpan.className = 'meta-text';
        head.append(idSpan, slotSpan);

        const img = document.createElement('img');
        img.alt = pid;

        const foot = document.createElement('div');
        foot.className = 'wall-card-foot';

        card.append(head, img, foot);
        card.addEventListener('click', () => {
          selectedPodId = pid;
          podSelect.value = selectedPodId;
          wallMode = false;
          singleView.classList.remove('hidden');
          wallView.classList.add('hidden');
          btnViewMode.classList.remove('active');
          btnViewMode.setAttribute('aria-pressed', 'false');
          clearStreamCanvas();
          updateInfoStrip();
          syncWsSubscription();
          pullFallbackFrame();
        });
        wallView.appendChild(card);
      }

      const [head, img, foot] = card.children;
      head.children[0].textContent = pid;
      head.children[1].textContent = String(p.slot?.slot_id || '');
      if (imgSrc) img.src = imgSrc;
      foot.textContent = String(p.windows?.[0]?.title || '(無視窗)');
    });
  }

  // --- Ultra-Low-Latency Direct Human Mouse & Keyboard Takeover ---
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

  function focusImeSink() {
    if (imeSink) imeSink.focus({ preventScroll: true });
    else canvasStage.focus();
  }

  const heldModifiers = { shift: false, ctrl: false, alt: false };

  function readModifiers(ev) {
    return { shift: !!ev.shiftKey, ctrl: !!ev.ctrlKey, alt: !!ev.altKey };
  }

  function syncModifiersState(mods, forceSend = false) {
    const changed =
      mods.shift !== heldModifiers.shift ||
      mods.ctrl !== heldModifiers.ctrl ||
      mods.alt !== heldModifiers.alt;
    if (!changed && !forceSend) return;
    heldModifiers.shift = mods.shift;
    heldModifiers.ctrl = mods.ctrl;
    heldModifiers.alt = mods.alt;
    if (!selectedPodId || !isTakeoverActive()) return;
    const payload = {
      action: 'modifiers',
      pod_id: selectedPodId,
      shift: heldModifiers.shift,
      ctrl: heldModifiers.ctrl,
      alt: heldModifiers.alt,
      source: 'human',
    };
    if (!wsSend(payload)) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/modifiers`, {
        shift: heldModifiers.shift,
        ctrl: heldModifiers.ctrl,
        alt: heldModifiers.alt,
        source: 'human',
      });
    }
  }

  function releaseAllModifiers() {
    syncModifiersState({ shift: false, ctrl: false, alt: false });
  }

  function releaseAllHeldButtons() {
    if (!activeButtons.size || !selectedPodId) {
      activeButtons.clear();
      return;
    }
    const btns = Array.from(activeButtons);
    activeButtons.clear();
    for (const btn of btns) {
      if (!wsSend({ action: 'mouse_up', pod_id: selectedPodId, u: 0.5, v: 0.5, button: btn, source: 'human' })) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/mouse-up`, {
          u: 0.5, v: 0.5, button: btn, source: 'human',
        });
      }
    }
  }

  // Clicking anywhere in canvasStage (even black letterbox) forwards focus to imeSink when in Takeover
  canvasStage.addEventListener('focus', () => { if (isTakeoverActive()) focusImeSink(); });
  canvasStage.addEventListener('pointerdown', (ev) => {
    if (ev.target === canvasStage && !annotator.isAnnotating() && selectedPodId && isTakeoverActive()) {
      focusImeSink();
    }
  });

  streamCanvas.addEventListener('contextmenu', (ev) => ev.preventDefault());
  // Prevent Chromium native middle-click autoscroll icon from hijacking middle-drag (CAD pan/orbit)
  streamCanvas.addEventListener('mousedown', (ev) => {
    if (ev.button === 1 && !annotator.isAnnotating() && selectedPodId && isTakeoverActive()) {
      ev.preventDefault();
    }
  });
  streamCanvas.addEventListener('auxclick', (ev) => {
    if (ev.button === 1 && !annotator.isAnnotating()) ev.preventDefault();
  });

  streamCanvas.addEventListener('pointerdown', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    ev.preventDefault();
    closeNativeMenu();
    if (!isTakeoverActive()) {
      showToast('👁 目前為觀看模式，請先點右上角「✋ 接管」再操作畫面', 2000);
      return;
    }
    focusImeSink();
    try { streamCanvas.setPointerCapture(ev.pointerId); } catch {}
    const { u, v } = eventToUV(ev);
    const btn = buttonName(ev.button);
    const modifiers = readModifiers(ev);
    heldModifiers.shift = modifiers.shift;
    heldModifiers.ctrl = modifiers.ctrl;
    heldModifiers.alt = modifiers.alt;
    activeButtons.add(btn);
    if (!wsSend({ action: 'mouse_down', pod_id: selectedPodId, u, v, button: btn, modifiers, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/mouse-down`, {
        u, v, button: btn, modifiers, source: 'human',
      }).then((res) => {
        if (res?.native_menu?.items?.length) showNativeMenu(res.native_menu);
      });
    }
  });

  streamCanvas.addEventListener('pointermove', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId || !isTakeoverActive()) return;
    const now = performance.now();
    const minInterval = wsConnected ? 16 : (activeButtons.size ? 35 : 999999);
    if (now - lastMoveSentAt < minInterval) return;
    lastMoveSentAt = now;
    const { u, v } = eventToUV(ev);
    const modifiers = readModifiers(ev);
    heldModifiers.shift = modifiers.shift;
    heldModifiers.ctrl = modifiers.ctrl;
    heldModifiers.alt = modifiers.alt;
    if (!wsSend({ action: 'mouse_move', pod_id: selectedPodId, u, v, modifiers, source: 'human' }, true)) {
      if (activeButtons.size) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/move`, {
          u, v, modifiers, source: 'human',
        });
      }
    }
  });

  function releasePointer(ev) {
    if (!selectedPodId) {
      activeButtons.clear();
      return;
    }
    const btn = buttonName(ev.button);
    if (!activeButtons.has(btn)) return;
    activeButtons.delete(btn);
    if (ev.pointerId !== undefined) {
      try { streamCanvas.releasePointerCapture(ev.pointerId); } catch {}
    }
    const { u, v } = eventToUV(ev);
    const modifiers = readModifiers(ev);
    heldModifiers.shift = modifiers.shift;
    heldModifiers.ctrl = modifiers.ctrl;
    heldModifiers.alt = modifiers.alt;
    if (!wsSend({ action: 'mouse_up', pod_id: selectedPodId, u, v, button: btn, modifiers, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/mouse-up`, {
        u, v, button: btn, modifiers, source: 'human',
      }).then(pullFallbackFrame);
    }
  }
  streamCanvas.addEventListener('pointerup', releasePointer);
  streamCanvas.addEventListener('pointercancel', releaseAllHeldButtons);
  streamCanvas.addEventListener('lostpointercapture', releaseAllHeldButtons);
  // ---- Win32 Native Menu Overlay (for HTMENU zero-focus-stealing bridge) ----
  let nativeMenuPopups = [];

  function closeNativeMenu(fromDepth = 0) {
    while (nativeMenuPopups.length > fromDepth) {
      const el = nativeMenuPopups.pop();
      try { el.remove(); } catch {}
    }
  }

  function invokeNativeMenuCommand(hwnd, commandId) {
    closeNativeMenu(0);
    if (!selectedPodId) return;
    if (!wsSend({
      action: 'menu_command',
      pod_id: selectedPodId,
      hwnd,
      command_id: commandId,
      source: 'human',
    })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/menu-command`, {
        hwnd,
        command_id: commandId,
        source: 'human',
      });
    }
    if (isTakeoverActive()) focusImeSink();
  }

  function renderNativeMenuLevel(hwnd, items, x, y, depth) {
    closeNativeMenu(depth);
    if (!items || !items.length) return;
    const popup = document.createElement('div');
    popup.className = 'native-menu-popup';
    popup.style.left = `${Math.round(x)}px`;
    popup.style.top = `${Math.round(y)}px`;
    popup.addEventListener('pointerdown', (e) => e.stopPropagation());

    for (const item of items) {
      if (item.type === 'separator') {
        const sep = document.createElement('div');
        sep.className = 'native-menu-sep';
        popup.appendChild(sep);
        continue;
      }
      const row = document.createElement('div');
      row.className = 'native-menu-item' + (item.enabled === false ? ' disabled' : '');

      const chk = document.createElement('span');
      chk.className = 'native-menu-check';
      chk.textContent = item.checked ? '✓' : '';
      row.appendChild(chk);

      const lbl = document.createElement('span');
      lbl.className = 'native-menu-label';
      lbl.textContent = item.label || '';
      row.appendChild(lbl);

      if (item.type === 'submenu') {
        const arr = document.createElement('span');
        arr.className = 'native-menu-arrow';
        arr.textContent = '▸';
        row.appendChild(arr);
        if (item.enabled !== false && item.items?.length) {
          row.addEventListener('mouseenter', () => {
            const r = row.getBoundingClientRect();
            renderNativeMenuLevel(hwnd, item.items, r.right - 2, r.top - 4, depth + 1);
          });
        }
      } else {
        if (item.shortcut) {
          const sc = document.createElement('span');
          sc.className = 'native-menu-shortcut';
          sc.textContent = item.shortcut;
          row.appendChild(sc);
        }
        row.addEventListener('mouseenter', () => closeNativeMenu(depth + 1));
        if (item.enabled !== false && item.id != null) {
          row.addEventListener('click', (e) => {
            e.stopPropagation();
            invokeNativeMenuCommand(hwnd, item.id);
          });
        }
      }
      popup.appendChild(row);
    }

    document.body.appendChild(popup);
    // Clamp inside viewport so it never clips off-screen
    const rect = popup.getBoundingClientRect();
    let left = x;
    let top = y;
    if (left + rect.width > window.innerWidth - 8) {
      left = depth > 0
        ? Math.max(8, x - rect.width - (nativeMenuPopups[depth - 1]?.getBoundingClientRect().width || 180) + 4)
        : Math.max(8, window.innerWidth - rect.width - 8);
    }
    if (top + rect.height > window.innerHeight - 8) {
      top = Math.max(8, window.innerHeight - rect.height - 8);
    }
    popup.style.left = `${Math.round(left)}px`;
    popup.style.top = `${Math.round(top)}px`;
    nativeMenuPopups.push(popup);
  }

  function showNativeMenu(menuData) {
    if (!menuData || !menuData.items || !menuData.items.length) return;
    const rect = streamCanvas.getBoundingClientRect();
    const x = rect.left + (menuData.anchor_u || 0) * rect.width;
    const y = rect.top + (menuData.anchor_v || 0) * rect.height;
    renderNativeMenuLevel(menuData.hwnd, menuData.items, x, y, 0);
  }

  window.addEventListener('pointerdown', (ev) => {
    if (nativeMenuPopups.length && !ev.target.closest?.('.native-menu-popup')) {
      closeNativeMenu(0);
    }
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && nativeMenuPopups.length) {
      ev.preventDefault();
      ev.stopPropagation();
      closeNativeMenu(0);
    }
  }, true);

  window.addEventListener('blur', () => {
    closeNativeMenu(0);
    releaseAllHeldButtons();
    releaseAllModifiers();
  });

  // Sync standalone Shift / Ctrl / Alt press & release (essential for Shift+MiddleDrag pan, Ctrl+Wheel zoom, etc.)
  function handleModifierKeyEvent(ev) {
    if (!['Shift', 'Control', 'Alt'].includes(ev.key)) return;
    if (annotator.isAnnotating() || !selectedPodId || !isTakeoverActive()) return;
    if (document.activeElement === quickTextInput) return;
    syncModifiersState(readModifiers(ev));
  }
  window.addEventListener('keydown', handleModifierKeyEvent);
  window.addEventListener('keyup', handleModifierKeyEvent);

  streamCanvas.addEventListener('wheel', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId || !isTakeoverActive()) return;
    if (ev.deltaY === 0) return; // Ignore pure horizontal wheel events
    ev.preventDefault();
    const { u, v } = eventToUV(ev);
    const modifiers = readModifiers(ev);
    heldModifiers.shift = modifiers.shift;
    heldModifiers.ctrl = modifiers.ctrl;
    heldModifiers.alt = modifiers.alt;
    const mag = Math.min(360, Math.max(60, Math.round(Math.abs(ev.deltaY) * 1.2)));
    const delta = ev.deltaY < 0 ? mag : -mag;
    if (!wsSend({ action: 'wheel', pod_id: selectedPodId, u, v, delta, modifiers, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/wheel`, {
        u, v, delta, modifiers, source: 'human',
      }).then(pullFallbackFrame);
    }
  }, { passive: false });

  const SPECIAL_KEY_MAP = {
    Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc',
    Delete: 'delete', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
    ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', ' ': 'space',
  };

  // Windows Bopomofo/CJK IME full-width punctuation hotkeys: let OS IME handle these!
  const IME_PUNCT_CODES = new Set(['Comma', 'Period', 'Semicolon', 'Quote', 'Slash', 'BracketLeft', 'BracketRight']);

  function codeToComboKey(ev) {
    if (/^Key([A-Z])$/.test(ev.code)) return ev.code.slice(3).toLowerCase();
    if (/^Digit([0-9])$/.test(ev.code)) return ev.code.slice(5);
    return ev.key.toLowerCase();
  }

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
    if (!isTakeoverActive()) return;
    // Allow OS Chinese/CJK IME (Bopomofo/Pinyin/Cangjie) to compose freely!
    if (ev.isComposing || imeComposing || ev.key === 'Process' || ev.keyCode === 229) return;
    if (['Control', 'Shift', 'Alt', 'Meta'].includes(ev.key)) return;
    // Let Windows CJK IME handle Ctrl+, / Ctrl+. / Ctrl+; full-width punctuation
    if (ev.ctrlKey && !ev.altKey && !ev.shiftKey && IME_PUNCT_CODES.has(ev.code)) return;
    // Guard against duplicate Enter immediately following IME compositionend commit
    if (ev.key === 'Enter' && (performance.now() - lastCompositionEndAt) < 55) {
      ev.preventDefault();
      return;
    }

    const mapped = SPECIAL_KEY_MAP[ev.key] || (/^F([1-9]|1[0-2])$/.test(ev.key) ? ev.key.toLowerCase() : null);
    if (ev.ctrlKey || ev.altKey || mapped) {
      ev.preventDefault();
      const parts = [];
      if (ev.ctrlKey) parts.push('ctrl');
      if (ev.altKey) parts.push('alt');
      if (ev.shiftKey) parts.push('shift');
      parts.push(mapped || codeToComboKey(ev));
      const combo = parts.join('+');
      if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo, source: 'human' })) {
        daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo, source: 'human' })
          .then(pullFallbackFrame);
      }
    } else if (ev.key.length === 1 && ev.key.charCodeAt(0) < 128) {
      ev.preventDefault();
      sendTextToPod(ev.key);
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
      lastCompositionEndAt = performance.now();
      // Only trust ev.data (empty on Esc cancel so unfinished Bopomofo never leaks into Pod!)
      const committed = typeof ev.data === 'string' ? ev.data : '';
      imeSink.value = '';
      if (committed && isTakeoverActive()) sendTextToPod(committed);
    });
    imeSink.addEventListener('input', () => {
      if (imeComposing) return;
      const val = imeSink.value;
      if (val) {
        imeSink.value = '';
        if (isTakeoverActive()) sendTextToPod(val);
      }
    });
    imeSink.addEventListener('blur', () => {
      imeComposing = false;
      imeSink.value = '';
    });
  }

  // --- Toolbar & Quick Controls ---
  podSelect.addEventListener('change', () => {
    if (annotator.isAnnotating()) annotator.exit();
    selectedPodId = podSelect.value;
    filesDrawer.classList.add('hidden');
    clearStreamCanvas();
    updateInfoStrip();
    syncWsSubscription();
    pullFallbackFrame();
  });

  btnViewMode.addEventListener('click', () => {
    if (annotator.isAnnotating()) annotator.exit();
    wallMode = !wallMode;
    btnViewMode.classList.toggle('active', wallMode);
    btnViewMode.setAttribute('aria-pressed', wallMode ? 'true' : 'false');
    singleView.classList.toggle('hidden', wallMode);
    wallView.classList.toggle('hidden', !wallMode);
    syncWsSubscription();
    if (wallMode) renderWall();
    else pullFallbackFrame();
  });

  btnQuality.addEventListener('click', () => {
    highQuality = !highQuality;
    btnQuality.textContent = highQuality ? '1080p' : '720p';
    syncWsSubscription();
    showToast(highQuality ? '已切換原生 1080p · 60 FPS 高畫質' : '已切換 720p · 30 FPS 節能串流');
  });

  btnNewPod.addEventListener('click', async () => {
    btnNewPod.disabled = true;
    showToast('正在建立新 AgentPod...');
    try {
      const res = await daemonApi('POST', '/pods', {});
      if (res?.pod_id) {
        selectedPodId = res.pod_id;
        clearStreamCanvas();
        await refreshPods();
        syncWsSubscription();
        showToast(`已建立 ${res.pod_id} (${res.box_name})`);
      } else {
        showToast(`建立失敗：${res?.error || 'unknown'}`);
      }
    } finally {
      btnNewPod.disabled = false;
    }
  });

  if (btnNewHost) {
    btnNewHost.addEventListener('click', async () => {
      if (!confirm('確定要開啟「Host Mode（本機實體桌面）」嗎？\n\n此模式不在沙盒內執行，適合安裝程式或無法沙盒化的軟體；AI 操作時將移動實體滑鼠（若你手動移動滑鼠會自動暫停 AI）。')) return;
      btnNewHost.disabled = true;
      showToast('正在開啟 Host Mode（本機實體桌面）...');
      try {
        let res = await daemonApi('POST', '/pods', { pod_id: 'host', mode: 'host', monitor: 'virtual' });
        if (!res?.pod_id) {
          res = await daemonApi('POST', '/pods', { pod_id: 'host', mode: 'host', monitor: 'primary' });
        }
        if (res?.pod_id) {
          selectedPodId = res.pod_id;
          clearStreamCanvas();
          await refreshPods();
          syncWsSubscription();
          showToast(`已開啟 ⚠️ Host Mode (${res.slot?.monitor_name || 'primary'})`);
        } else {
          showToast(`開啟 Host Mode 失敗：${res?.error || 'unknown'}`);
        }
      } finally {
        btnNewHost.disabled = false;
      }
    });
  }

  btnDestroyPod.addEventListener('click', async () => {
    const p = currentPod();
    if (!p) return;
    const promptMsg = p.mode === 'host'
      ? `確定要關閉 Host Mode 監控「${p.pod_id}」嗎？\n（只會結束監控 Session，不會關閉你本機桌面上的應用程式）`
      : `確定要終止並釋放 Pod「${p.pod_id}」（${p.box_name}）嗎？\n（沙盒內已設定的瀏覽器 Profile 檔案將保留）`;
    if (!confirm(promptMsg)) return;
    btnDestroyPod.disabled = true;
    try {
      const res = await daemonApi('DELETE', `/pods/${encodeURIComponent(p.pod_id)}`);
      if (res?.ok) {
        if (annotator.isAnnotating()) annotator.exit();
        clearStreamCanvas();
        showToast(`已關閉 Pod ${p.pod_id}`);
        await refreshPods();
      } else {
        showToast(`關閉失敗：${res?.error || 'unknown'}`);
      }
    } finally {
      btnDestroyPod.disabled = false;
    }
  });

  btnHumanLock.addEventListener('click', async () => {
    const p = currentPod();
    if (!p) return;
    const nextLock = !p.human_locked;
    if (!nextLock) {
      releaseAllHeldButtons();
      releaseAllModifiers();
    }
    if (!wsSend({ action: 'human_lock', pod_id: p.pod_id, locked: nextLock })) {
      const res = await daemonApi('POST', `/pods/${encodeURIComponent(p.pod_id)}/human-lock`, { locked: nextLock });
      if (res?.ok) {
        p.human_locked = res.human_locked;
        updateInfoStrip();
        if (p.human_locked) {
          focusImeSink();
          showToast('🎮 已接管畫面（AI 已暫停，可自由點擊與輸入）', 2200);
        } else {
          showToast('👁 已結束接管，控制權交還給 AI（純觀看模式）', 2200);
        }
      }
    }
  });

  btnRefresh.addEventListener('click', refreshPods);

  function sendQuickPaste() {
    if (!isTakeoverActive()) {
      showToast('👁 請先點右上角「✋ 接管」再輸入文字', 2000);
      return;
    }
    const txt = quickTextInput.value;
    if (!txt || !selectedPodId) return;
    quickTextInput.value = '';
    if (!wsSend({ action: 'paste', pod_id: selectedPodId, text: txt, source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/paste`, { text: txt, source: 'human' })
        .then(pullFallbackFrame);
    }
  }

  if (btnQuickPaste) btnQuickPaste.addEventListener('click', sendQuickPaste);
  quickTextInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing) {
      ev.preventDefault();
      sendQuickPaste();
    }
  });
  if (btnQuickEnter) btnQuickEnter.addEventListener('click', () => {
    if (!selectedPodId || !isTakeoverActive()) return;
    if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo: 'enter', source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'enter', source: 'human' });
    }
  });
  if (btnKeyCtrlL) btnKeyCtrlL.addEventListener('click', () => {
    if (!selectedPodId || !isTakeoverActive()) return;
    if (!wsSend({ action: 'hotkey', pod_id: selectedPodId, combo: 'ctrl+l', source: 'human' })) {
      daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'ctrl+l', source: 'human' });
    }
  });
  if (btnKeyEsc) btnKeyEsc.addEventListener('click', () => {
    if (!selectedPodId || !isTakeoverActive()) return;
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
      const combined = [...(res.work_files || []), ...(res.sandbox_files || [])];
      const shown = combined.slice(0, 20);
      filesDrawer.replaceChildren();

      const headerRow = document.createElement('div');
      headerRow.className = 'file-row';
      const lbl = document.createElement('span');
      lbl.textContent = '工作區直通目錄：';
      const dirSpan = document.createElement('span');
      dirSpan.className = 'file-path';
      dirSpan.textContent = String(res.work_dir || '');
      headerRow.append(lbl, dirSpan);
      filesDrawer.appendChild(headerRow);

      if (shown.length) {
        for (const f of shown) {
          const row = document.createElement('div');
          row.className = 'file-row';
          const fp = document.createElement('span');
          fp.className = 'file-path';
          fp.textContent = `[${f.source}] ${f.host_path}`;
          const sz = document.createElement('span');
          sz.textContent = `${f.size} B`;
          row.append(fp, sz);
          filesDrawer.appendChild(row);
        }
        if (combined.length > shown.length) {
          const more = document.createElement('div');
          more.className = 'file-row';
          more.textContent = `... 另有 ${combined.length - shown.length} 個檔案（請用 pod_files 查詢完整清單）`;
          filesDrawer.appendChild(more);
        }
      } else {
        const emptyRow = document.createElement('div');
        emptyRow.className = 'file-row';
        const sp = document.createElement('span');
        sp.textContent = '(尚無產出檔案)';
        emptyRow.appendChild(sp);
        filesDrawer.appendChild(emptyRow);
      }
      filesDrawer.classList.remove('hidden');
    } else {
      showToast(`讀取檔案清單失敗：${res?.error || 'unknown'}`);
    }
  });

  document.addEventListener('visibilitychange', () => {
    syncWsSubscription();
    if (document.hidden) {
      releaseAllHeldButtons();
      releaseAllModifiers();
    } else {
      refreshPods();
      if (!wsConnected) connectWebSocket();
    }
  });

  // Show IDLE badge only after at least 1 frame arrived and screen has stayed static >1.5s
  setInterval(() => {
    if (wsConnected && lastFrameAt > 0 && selectedPodId && !wallMode && !annotator.isAnnotating() && !document.hidden) {
      if (performance.now() - lastFrameAt > 1500) {
        fpsBadge.textContent = `IDLE · ${wsBackend.toUpperCase()}`;
        frameCount = 0;
        lastFpsTs = performance.now();
      }
    }
  }, 1000);

  async function bootstrap() {
    await refreshWsConfig();
    await refreshPods();
    connectWebSocket();
  }

  bootstrap();
  setInterval(() => { if (!document.hidden) refreshPods(); }, 2500);
  setInterval(pullFallbackFrame, 180);
})();
