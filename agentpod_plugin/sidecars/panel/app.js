/**
 * AgentPod Sidecar Controller
 * - Live Pod switching & Multi-Pod Wall View
 * - Direct Human Mouse (left/middle/right down/move/up/wheel) & Keyboard/IME input
 * - Per-Pod Human Takeover Lock (never pauses other Pods!)
 * - Freeze-frame Annotation & Ask AI integration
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
  let frameTimer = null;
  let frameInFlight = false;
  let frameCount = 0;
  let lastFpsTs = performance.now();
  let pointerDownBtn = null;
  let pointerDownAt = 0;
  let pointerChain = Promise.resolve();
  let lastMoveSentAt = 0;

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

  function showToast(msg) {
    podMeta.textContent = msg;
  }

  function currentPod() {
    return pods.find((p) => p.pod_id === selectedPodId) || null;
  }

  const annotator = window.initAgentPodAnnotator({
    streamCanvas,
    annotCanvas,
    onModeChange: (isAnnot) => {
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
      pods = res;
      if (!pods.find((p) => p.pod_id === selectedPodId)) {
        selectedPodId = pods[0]?.pod_id || '';
      }
      podSelect.innerHTML = pods.length
        ? pods.map((p) => `<option value="${p.pod_id}" ${p.pod_id === selectedPodId ? 'selected' : ''}>${p.pod_id} (${p.box_name}) [${p.window_count}]</option>`).join('')
        : '<option value="">(無執行中 Pod)</option>';
      emptyHint.classList.toggle('hidden', Boolean(selectedPodId));
      if (!annotator.isAnnotating()) updateInfoStrip();
      if (wallMode) await renderWall();
    } else {
      statusDot.className = 'dot offline';
      podMeta.textContent = `Daemon 連線中或未啟動：${res?.error || ''}`;
    }
  }

  async function pullSingleFrame() {
    if (frameInFlight || wallMode || annotator.isAnnotating() || !selectedPodId) return;
    frameInFlight = true;
    try {
      const res = await daemonApi(
        'GET',
        `/pods/${encodeURIComponent(selectedPodId)}/screenshot?format=JPEG&max_width=1280`
      );
      if (res?.ok && res.base64 && !annotator.isAnnotating()) {
        const bin = atob(res.base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const blob = new Blob([bytes], { type: res.mime || 'image/jpeg' });
        const bmp = await createImageBitmap(blob);
        if (streamCanvas.width !== bmp.width || streamCanvas.height !== bmp.height) {
          streamCanvas.width = bmp.width;
          streamCanvas.height = bmp.height;
        }
        streamCtx.drawImage(bmp, 0, 0);
        bmp.close();

        frameCount += 1;
        const now = performance.now();
        if (now - lastFpsTs >= 1000) {
          fpsBadge.textContent = `${Math.round((frameCount * 1000) / (now - lastFpsTs))} FPS`;
          frameCount = 0;
          lastFpsTs = now;
        }
      }
    } catch {
      // Ignore transient frame fetch errors
    } finally {
      frameInFlight = false;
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
        pullSingleFrame();
      });
    });
  }

  // --- Human Mouse & Keyboard Takeover directly on #streamCanvas ---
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
    canvasStage.focus();
    streamCanvas.setPointerCapture(ev.pointerId);
    const { u, v } = eventToUV(ev);
    const podId = selectedPodId;
    pointerDownBtn = buttonName(ev.button);
    pointerDownAt = performance.now();
    const btn = pointerDownBtn;
    pointerChain = pointerChain.then(() =>
      daemonApi('POST', `/pods/${encodeURIComponent(podId)}/mouse-down`, {
        u, v, button: btn, source: 'human',
      })
    );
  });

  streamCanvas.addEventListener('pointermove', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId || !pointerDownBtn) return;
    const now = performance.now();
    if (now - lastMoveSentAt < 35) return;
    lastMoveSentAt = now;
    const { u, v } = eventToUV(ev);
    const podId = selectedPodId;
    pointerChain = pointerChain.then(() =>
      daemonApi('POST', `/pods/${encodeURIComponent(podId)}/move`, {
        u, v, source: 'human',
      })
    );
  });

  function releasePointer(ev) {
    if (!pointerDownBtn || !selectedPodId) return;
    const btn = pointerDownBtn;
    const podId = selectedPodId;
    const elapsed = performance.now() - pointerDownAt;
    pointerDownBtn = null;
    const { u, v } = eventToUV(ev);
    pointerChain = pointerChain.then(async () => {
      if (elapsed < 25) await new Promise((r) => setTimeout(r, 25 - elapsed));
      await daemonApi('POST', `/pods/${encodeURIComponent(podId)}/mouse-up`, {
        u, v, button: btn, source: 'human',
      });
      setTimeout(pullSingleFrame, 80);
    });
  }
  streamCanvas.addEventListener('pointerup', releasePointer);
  streamCanvas.addEventListener('pointercancel', releasePointer);

  streamCanvas.addEventListener('wheel', (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    ev.preventDefault();
    const { u, v } = eventToUV(ev);
    const delta = ev.deltaY < 0 ? 120 : -120;
    daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/wheel`, {
      u, v, delta, source: 'human',
    }).then(() => setTimeout(pullSingleFrame, 80));
  }, { passive: false });

  const SPECIAL_KEY_MAP = {
    Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc',
    Delete: 'delete', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
    ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', ' ': 'space',
  };

  canvasStage.addEventListener('keydown', async (ev) => {
    if (annotator.isAnnotating() || !selectedPodId) return;
    if (ev.ctrlKey && ev.shiftKey && ev.key.toLowerCase() === 'a') return; // handled by annotator
    if (['Control', 'Shift', 'Alt', 'Meta'].includes(ev.key)) return;
    ev.preventDefault();

    const mapped = SPECIAL_KEY_MAP[ev.key] || (/^F([1-9]|1[0-2])$/.test(ev.key) ? ev.key.toLowerCase() : null);
    if (ev.ctrlKey || ev.altKey || mapped) {
      const parts = [];
      if (ev.ctrlKey) parts.push('ctrl');
      if (ev.altKey) parts.push('alt');
      if (ev.shiftKey) parts.push('shift');
      parts.push(mapped || ev.key.toLowerCase());
      await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, {
        combo: parts.join('+'), source: 'human',
      });
    } else if (ev.key.length === 1) {
      await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/type`, {
        text: ev.key, source: 'human',
      });
    }
    setTimeout(pullSingleFrame, 80);
  });

  // --- Toolbar & Quick Controls ---
  podSelect.addEventListener('change', () => {
    selectedPodId = podSelect.value;
    filesDrawer.classList.add('hidden');
    updateInfoStrip();
    pullSingleFrame();
  });

  btnViewMode.addEventListener('click', () => {
    wallMode = !wallMode;
    btnViewMode.classList.toggle('active', wallMode);
    singleView.classList.toggle('hidden', wallMode);
    wallView.classList.toggle('hidden', !wallMode);
    if (wallMode) renderWall();
    else pullSingleFrame();
  });

  btnNewPod.addEventListener('click', async () => {
    showToast('正在建立新 AgentPod...');
    const res = await daemonApi('POST', '/pods', {});
    if (res?.pod_id) {
      selectedPodId = res.pod_id;
      await refreshPods();
      showToast(`已建立 ${res.pod_id} (${res.box_name})`);
    } else {
      showToast(`建立失敗：${res?.error || 'unknown'}`);
    }
  });

  btnHumanLock.addEventListener('click', async () => {
    const p = currentPod();
    if (!p) return;
    const nextLock = !p.human_locked;
    const res = await daemonApi('POST', `/pods/${encodeURIComponent(p.pod_id)}/human-lock`, { locked: nextLock });
    if (res?.ok) {
      p.human_locked = res.human_locked;
      updateInfoStrip();
    }
  });

  btnRefresh.addEventListener('click', refreshPods);

  async function sendQuickPaste() {
    const txt = quickTextInput.value;
    if (!txt || !selectedPodId) return;
    await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/paste`, { text: txt, source: 'human' });
    quickTextInput.value = '';
    setTimeout(pullSingleFrame, 100);
  }

  document.getElementById('btnQuickPaste').addEventListener('click', sendQuickPaste);
  quickTextInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing) {
      ev.preventDefault();
      sendQuickPaste();
    }
  });
  document.getElementById('btnQuickEnter').addEventListener('click', async () => {
    if (!selectedPodId) return;
    await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'enter', source: 'human' });
    setTimeout(pullSingleFrame, 100);
  });
  document.getElementById('btnKeyCtrlL').addEventListener('click', async () => {
    if (!selectedPodId) return;
    await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'ctrl+l', source: 'human' });
  });
  document.getElementById('btnKeyEsc').addEventListener('click', async () => {
    if (!selectedPodId) return;
    await daemonApi('POST', `/pods/${encodeURIComponent(selectedPodId)}/hotkey`, { combo: 'esc', source: 'human' });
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

  // Main polling loops (lightweight, only fetches frames for selected Pod or Wall)
  refreshPods();
  setInterval(refreshPods, 2500);
  frameTimer = setInterval(pullSingleFrame, 160); // ~6 FPS crisp responsive control without taxing iGPU
})();
