/* AssetFoundry local dashboard: no CDN, no framework, no external calls. */
'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const i18n = window.AF_I18N;
  const t = (phrase, params) => i18n.translate(phrase, params);
  i18n.capture();
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const ICON = (id) => `<svg class="icon"><use href="#${id}"/></svg>`;
  const qs = new URLSearchParams(location.search);
  const token = qs.get('token') || sessionStorage.getItem('assetfoundry-token');
  if (qs.get('token')) {
    sessionStorage.setItem('assetfoundry-token', token);
    history.replaceState({}, '', '/');
  }
  if (!token) { document.body.innerHTML = '<div style="padding:3rem;color:#fff">'+t('Bitte AssetFoundry über Start.bat starten.')+'</div>'; return; }
  let page = 'dashboard', search = '', filter = 'all', currentPage = 0, state = null;
  let stateReceivedAt = 0;
  let loading = false, settingsDirty = false, settingsLoaded = false, workflowLoaded = false;
  let previewRel = '', previewUrl = '', workflowInfo = null, modalResolve = null;

  // Thumbnails are only fetched for visible table rows, never for the entire library.
  // Requests use the existing authenticated API; the session token is not put in URLs.
  const thumbCache = new Map(), thumbPending = new Map(), thumbFailures = new Set();
  const thumbQueue = [];
  const MAX_THUMB_CACHE = 200, MAX_THUMB_PARALLEL = 4;
  let thumbActive = 0, thumbObserver = null, thumbRoot = '';

  function clearThumbnailCache() {
    if (thumbObserver) thumbObserver.disconnect();
    for (const url of thumbCache.values()) URL.revokeObjectURL(url);
    thumbCache.clear();
    thumbFailures.clear();
  }
  function rememberThumbnail(key, url) {
    if (thumbCache.has(key)) URL.revokeObjectURL(thumbCache.get(key));
    thumbCache.set(key, url);
    while (thumbCache.size > MAX_THUMB_CACHE) {
      const stale = [...thumbCache.keys()].find(k =>
        ![...document.querySelectorAll('#assetRows [data-thumb-key]')].some(el => el.dataset.thumbKey === k));
      if (!stale) break;
      const oldURL = thumbCache.get(stale);
      thumbCache.delete(stale);
      URL.revokeObjectURL(oldURL);
    }
  }
  function pumpThumbnails() {
    while (thumbActive < MAX_THUMB_PARALLEL && thumbQueue.length) {
      const job = thumbQueue.shift();
      thumbActive++;
      (async () => {
        try {
          const response = await fetch('/api/thumbnail?rel=' + encodeURIComponent(job.rel), {
            headers: {'X-AssetFoundry-Token': token, 'Accept-Language': i18n.language}, cache: 'no-store'
          });
          if (!response.ok) throw new Error(t('Thumbnail nicht verfügbar'));
          const type = response.headers.get('Content-Type') || '';
          if (!type.startsWith('image/png')) throw new Error(t('Ungültiger Thumbnail-Typ'));
          const blob = await response.blob();
          if (blob.size > 2 * 1024 * 1024) throw new Error(t('Thumbnail zu gross'));
          const url = URL.createObjectURL(blob);
          rememberThumbnail(job.key, url);
          job.resolve(url);
        } catch (err) {
          thumbFailures.add(job.key);
          job.reject(err);
        } finally {
          thumbPending.delete(job.key);
          thumbActive--;
          pumpThumbnails();
        }
      })();
    }
  }
  function getThumbnail(key, rel) {
    if (thumbCache.has(key)) {
      const url = thumbCache.get(key);
      thumbCache.delete(key);
      thumbCache.set(key, url); // LRU: recent items stay warm.
      return Promise.resolve(url);
    }
    if (thumbFailures.has(key)) return Promise.reject(new Error(t('Vorschau nicht verfügbar')));
    if (!thumbPending.has(key)) {
      const promise = new Promise((resolve, reject) => {
        thumbQueue.push({key, rel, resolve, reject});
        pumpThumbnails();
      });
      thumbPending.set(key, promise);
    }
    return thumbPending.get(key);
  }
  function showThumbnail(image, url) {
    if (!image.isConnected) return;
    image.src = url;
    image.hidden = false;
    image.closest('.asset-thumb-frame')?.classList.add('has-image');
  }
  function revealThumbnail(image) {
    const {thumbKey: key, thumbRel: rel} = image.dataset;
    if (thumbCache.has(key)) { showThumbnail(image, thumbCache.get(key)); return; }
    if (thumbFailures.has(key)) {
      image.closest('.asset-thumb-frame')?.setAttribute('title', t('Miniaturansicht nicht verfügbar'));
      return;
    }
    getThumbnail(key, rel).then(url => showThumbnail(image, url)).catch(() => {
      if (image.isConnected) image.closest('.asset-thumb-frame')?.setAttribute('title', t('Miniaturansicht nicht verfügbar'));
    });
  }
  function connectVisibleThumbnails() {
    if (thumbObserver) thumbObserver.disconnect();
    const images = document.querySelectorAll('#assetRows [data-thumb-key]');
    if ('IntersectionObserver' in window) {
      if (!thumbObserver) {
        thumbObserver = new IntersectionObserver(entries => {
          entries.forEach(entry => {
            if (entry.isIntersecting) {
              thumbObserver.unobserve(entry.target);
              const image = entry.target.querySelector('[data-thumb-key]');
              if (image) revealThumbnail(image);
            }
          });
        }, {root: document.querySelector('.table-wrap'), rootMargin: '130px 0px'});
      }
      images.forEach(image => {
        if (thumbCache.has(image.dataset.thumbKey)) showThumbnail(image, thumbCache.get(image.dataset.thumbKey));
        else if (page === 'assets') thumbObserver.observe(image.closest('.asset-thumb-frame'));
      });
    } else if (page === 'assets') {
      images.forEach(revealThumbnail);
    }
  }

  async function request(path, obj) {
    const options = {headers: {'X-AssetFoundry-Token': token, 'Accept-Language': i18n.language}, cache: 'no-store'};
    if (obj !== undefined) { options.method = 'POST'; options.headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(obj); }
    const r = await fetch(path, options);
    if (!r.ok) {
      let e; try { e = await r.json(); } catch (_) { e = null; }
      throw new Error(t(e?.error || `HTTP ${r.status}`));
    }
    return r.headers.get('Content-Type')?.startsWith('application/json') ? r.json() : r;
  }
  function notify(message, error=false) {
    const n = document.createElement('div');
    n.className = 'toast' + (error ? ' error' : '');
    n.textContent = message;
    $('toastArea').prepend(n);
    setTimeout(() => n.remove(), 5000);
  }
  async function action(path, obj, message) {
    try { const r = await request(path, obj); if (message) notify(message); await loadState(); return r; }
    catch (e) { notify(e.message, true); throw e; }
  }
  const labels = { dashboard:'Übersicht', scenes:'Asset Studio · Zerlegung', decomposer:'Asset Studio · Zerlegung', assets:'Asset-Bibliothek', optimizer:'Blender Optimizer', workflow:'Workflow', system:'System & Leistung', logs:'Aktivitätsprotokoll' };
  const L = key => t(labels[key] || key);
  function navigate(next) {
    if (next === 'decomposer') next = 'scenes'; // Old bookmarks continue to work.
    page = next;
    document.querySelectorAll('.view').forEach(e => e.classList.toggle('active', e.id === 'page-'+next));
    document.querySelectorAll('.nav-item').forEach(e => e.classList.toggle('active', e.dataset.page === next));
    $('crumb').textContent = L(next);
    if (next === 'workflow') inspectWorkflow(true);
    if (next === 'scenes') {if (!sceneModelsLoaded) sceneFetchModels(); if(isUniversalScene())loadSceneStatus();else decLoadStatus();}
    if (next === 'optimizer') loadOptimizer();
    if (next === 'assets') setTimeout(() => $('assetSearch').focus(), 60);
    loadState();
    window.scrollTo({top:0, behavior:'smooth'});
  }
  document.addEventListener('click', e => {
    const nav = e.target.closest('[data-page]');
    if (nav) { navigate(nav.dataset.page); return; }
    if (e.target.closest('[data-command="start"]')) showStart();
    if (e.target.closest('[data-command="diagnostics"]')) exportDiagnostics();
  });
  const statusClass = (s) => s === 'vorhanden' || s === 'fertig' ? 'good' :
    ['fehler','ungültige GLB','gesperrt','unklar','bild-geändert','ausgabe-fehler','zeitlimit'].includes(s) ? 'bad' : 'pending';
  const fmtNum = n => Number(n || 0).toLocaleString(i18n.language==='de'?'de-CH':'en-US');
  const formatElapsed = seconds => {
    if (!Number.isFinite(seconds) || seconds < 0) return '—';
    const n = Math.floor(seconds), hours = Math.floor(n / 3600), min = Math.floor((n % 3600) / 60), sec = n % 60;
    return `${String(hours).padStart(2,'0')}:${String(min).padStart(2,'0')}:${String(sec).padStart(2,'0')}`;
  };
  function renderTimers() {
    if (!state) return;
    const batch = state.batch || {};
    const hasRun = !!batch.started_at;
    const now = Date.now()/1000;
    const end = batch.ended_at || (state.running ? now : batch.heartbeat_at);
    const duration = hasRun ? Math.max(0, end - batch.started_at) : -1;
    const liveAge = state.running ? Math.max(0, now - stateReceivedAt) : 0;
    setText('batchElapsed', formatElapsed(duration));
    setText('dashElapsed', formatElapsed(duration));
    const outcomeLabel = {paused:'Pausierter Batch', running:'Unterbrochener Batch', partial:'Batch mit Fehlern', failed:'Batch fehlgeschlagen', completed:'Letzter Batch'};
    setText('batchTimerLabel', t(state.running ? 'Batch läuft seit' : hasRun ? (outcomeLabel[batch.outcome] || 'Letzter Batch') : 'Noch kein Batch'));
    document.querySelector('.batch-timing-strip')?.classList.toggle('is-running', !!state.running);
    setText('jobElapsed', batch.current_rel ? formatElapsed((batch.current_active_seconds || 0) + liveAge) : '—');
    setText('jobElapsedName', batch.current_rel ? batch.current_rel.split('/').pop() : t(state.running ? 'Warte auf nächsten Job / Ressourcen' : 'Kein Auftrag aktiv'));
    const preview = (state.assets || []).find(x => x.rel === previewRel);
    setText('previewElapsed', preview ? formatElapsed((preview.job_active_seconds || 0) + (preview.job_live ? liveAge : 0)) : '—');
    document.querySelectorAll('[data-job-active]').forEach(el => {
      el.textContent = formatElapsed(Number(el.dataset.jobActive) + (el.dataset.jobLive === 'true' ? liveAge : 0));
    });
  }
  const fmtSize = bytes => bytes > 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : (bytes / 1024).toFixed(0) + ' KB';
  function setText(id, value) { $(id).textContent = String(value); }
  function conn(stateName) {
    const dictionary = {online: 'ComfyUI verbunden', offline:'Nicht erreichbar', checking:'Prüfe Verbindung …', unknown:'Nicht geprüft'};
    setText('sidebarConnection', t(dictionary[stateName] || 'Nicht geprüft'));
    $('sidebarDot').className = 'dot ' + (stateName === 'online' ? '' : stateName === 'offline' ? 'error' : 'muted');
  }
  function render(stateData) {
    state = stateData;
    stateReceivedAt = Date.now()/1000;
    if (!previewRel) setText('previewMeta', t('Wähle ein PNG aus, um Details anzuzeigen.'));
    if (!workflowInfo && !$('workflowPath').value.trim()) {
      setText('workflowSummary', t('Noch kein Workflow eingelesen.'));
      setText('workflowState', t('Noch nicht eingerichtet'));
    }
    const c = state.counts, s = state.settings;
    setText('navAssetCount', fmtNum(c.total)); setText('appVersion', state.version);
    ['mTotal','mExisting','mMissing','mSelected'].forEach((id, i) => setText(id, fmtNum([c.total,c.existing,c.missing,c.selected][i])));
    setText('selectedCount', fmtNum(c.selected)); setText('filteredCount', fmtNum(c.filtered));
    setText('scanState', state.scanning ? t('Scan läuft …') : `${c.total} ${t(c.total===1?'PNG gefunden':'PNGs gefunden')}`);
    setText('pipeRoot', s.root || t('Noch kein Ordner gewählt'));
    setText('pipeWorkflow', s.workflow_path ? s.workflow_path.split(/[/\\]/).pop() : t('API.json fehlt'));
    setText('pipeRun', t(state.running ? 'Verarbeitung läuft …' : c.batch_total ? 'Letzter Durchlauf' : 'Bereit zum Start'));
    $('pipeRootStatus').innerHTML = s.root ? ICON('i-check') : '–';
    $('pipeWorkflowStatus').innerHTML = s.workflow_path ? ICON('i-check') : '–';
    $('pipeRunStatus').innerHTML = state.running ? '●' : '–';
    ['pipeRootStatus','pipeWorkflowStatus','pipeRunStatus'].forEach((id, i) => $(id).classList.toggle('good', i === 0 ? !!s.root : i === 1 ? !!s.workflow_path : state.running));
    setText('batchProgressText', c.batch_done + ' / ' + c.batch_total);
    setText('batchProgressDetails', [
      `${t('Generiert')}: ${c.batch_generated || 0}`,
      `${t('Übersprungen')}: ${c.batch_skipped || 0}`,
      `${t('Fehler')}: ${c.batch_failed || 0}`,
      `${t('Offen')}: ${c.batch_pending || 0}`
    ].join(' · '));
    $('batchProgress').style.width = (c.batch_total ? Math.min(100, c.batch_done * 100 / c.batch_total) : 0) + '%';
    conn(state.connection);
    if (!settingsDirty) loadSettingsToForm(s);
    if (!workflowLoaded) {
      $('workflowPath').value = s.workflow_path || '';
      $('imageInput').value = s.image_input || 'image'; $('prefixInput').value = s.prefix_input || 'filename_prefix';
      workflowLoaded = true;
    }
    if (document.activeElement !== $('folderPath')) $('folderPath').value = s.root || '';
    renderMetrics(state.metrics);
    renderRecent(state.assets.slice(0, 5));
    renderAssets(state);
    renderLogs(state.logs);
    renderTimers();
    setText('sceneRootLabel',s.root||t('Kein Root gewählt'));
    const running = state.running || state.scanning;
    ['scanButton','browseFolder','chooseMissing','selectVisible','clearSelection','resetButton','saveWorkflow','saveSettings'].forEach(id => $(id).disabled = running);
    $('pauseButton').disabled = !state.running;
  }
  function renderRecent(assets) {
    const list = $('recentAssetList');
    if (!assets.length) { list.innerHTML = '<div class="log-empty">'+esc(t('Noch keine Assets. Wähle einen Ordner in der Asset-Bibliothek.'))+'</div>'; return; }
    list.innerHTML = assets.map(a => {
      const parts = a.rel.split('/'); const name = parts.pop(), folder = parts.join('/') || t('Hauptordner');
      return `<div class="recent-row"><div class="file-icon">${ICON('i-image')}</div><div class="recent-text"><div class="recent-name">${esc(name)}</div><div class="recent-path">${esc(folder)}</div></div><span class="status-pill ${statusClass(a.status)}">${esc(t(a.status))}</span></div>`;
    }).join('');
  }
  function renderAssets(s) {
    const rows = $('assetRows');
    const root = s.settings.root || '';
    if (root !== thumbRoot) { clearThumbnailCache(); thumbRoot = root; }
    if (!s.assets.length) {
      rows.innerHTML = `<tr><td colspan="6" style="padding:24px;color:#95a4c0">${t(s.scanning ? 'Scanner läuft …' : 'Keine passenden PNG-Dateien gefunden.')}</td></tr>`;
    } else {
      rows.innerHTML = s.assets.map(a => {
        const parts = a.rel.split('/'), name = parts.pop(), folder = parts.join('/') || t('Hauptordner');
        const key = JSON.stringify([root, a.rel, a.size, a.mtime_ns || '']);
        return `<tr class="${previewRel === a.rel ? 'focused' : ''}" data-rel="${esc(a.rel)}">
          <td><input aria-label="${esc(name)} ${esc(t('auswählen'))}" type="checkbox" data-check="1" ${a.selected?'checked':''} ${a.status === 'gesperrt' || s.running || s.scanning ? 'disabled':''}/></td>
          <td title="${esc(a.rel)}"><div class="asset-identity">
            <span class="asset-thumb-frame" title="${esc(t('PNG-Vorschau'))}"><span class="asset-thumb-placeholder" aria-hidden="true">${ICON('i-image')}</span><img class="asset-thumb" alt="" hidden loading="lazy" decoding="async" data-thumb-rel="${esc(a.rel)}" data-thumb-key="${esc(key)}"/></span>
            <span class="asset-file-details"><span class="asset-file-name">${esc(name)}</span><span class="file-subtitle">${esc(folder)}</span></span>
          </div></td>
          <td><span class="status-pill ${statusClass(a.status)}">${esc(t(a.status))}</span></td>
          <td>${esc(fmtSize(a.size))}</td><td class="time-cell mono-time" data-job-active="${Number(a.job_active_seconds)||0}" data-job-live="${Boolean(a.job_live)}">—</td><td>${ICON('i-chevron')}</td></tr>`;
      }).join('');
    }
    connectVisibleThumbnails();
    const from = s.counts.filtered ? s.page*s.page_size+1 : 0;
    const to = Math.min((s.page+1)*s.page_size,s.counts.filtered);
    setText('pageNumbers', `${from}–${to} ${t('von')} ${fmtNum(s.counts.filtered)}`);
    $('pageBack').disabled = currentPage <= 0;
    $('pageNext').disabled = (currentPage+1)*s.page_size >= s.counts.filtered;
  }
  $('assetRows').addEventListener('change', async e => {
    if (!e.target.matches('input[data-check]')) return;
    const tr = e.target.closest('tr');
    try { await action('/api/toggle', {rel:tr.dataset.rel,selected:e.target.checked}); }
    catch (_) { await loadState(); }
  });
  $('assetRows').addEventListener('click', e => {
    if (e.target.closest('input[type=checkbox]')) return;
    const tr = e.target.closest('tr[data-rel]'); if (tr) showPreview(tr.dataset.rel);
  });
  async function showPreview(rel) {
    previewRel = rel;
    const asset = state?.assets.find(a => a.rel === rel);
    setText('previewName', rel.split('/').pop());
    setText('previewMeta', t(asset?.has_glb?'GLB bereits vorhanden':'GLB fehlt') + ' · ' + rel);
    $('previewImage').hidden = true; $('previewPlaceholder').style.display = 'flex';
    await loadState();
    try {
      const response = await fetch('/api/preview?rel='+encodeURIComponent(rel), {headers:{'X-AssetFoundry-Token': token}});
      if (!response.ok) throw Error(t('Bildvorschau nicht verfügbar.'));
      const blob = await response.blob();
      if (previewRel !== rel) return;
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = URL.createObjectURL(blob);
      $('previewImage').src = previewUrl; $('previewImage').hidden = false;
      $('previewPlaceholder').style.display = 'none';
    } catch(e) { notify(e.message, true); }
  }
  function renderMetrics(m) {
    const keys = [['cpu','cpuVal','cpuBar'],['ram','ramVal','ramBar'],['gpu','gpuVal','gpuBar'],['vram','vramVal','vramBar']];
    for (const [key,label,bar] of keys) {
      const val = m[key];
      setText(label, val == null ? '–' : Math.round(val) + '%');
      $(bar).style.width = val == null ? '0%' : Math.min(100,Math.max(0,val)) + '%';
    }
    setText('vramExtra', m.vram_total_mib ? `${m.vram_used_mib} / ${m.vram_total_mib} MiB` : t('Videospeicher'));
    setText('gpuName', m.gpu_name ? m.gpu_name + (m.warning ? ' · ' + m.warning : '') : (m.warning || t('GPU-Metriken nicht verfügbar')));
  }
  function renderLogs(logs) {
    const target = $('logEntries');
    target.innerHTML = logs.length ? logs.slice().reverse().map(item => {
      const time = new Date(item.time*1000).toLocaleTimeString(i18n.language==='de'?'de-CH':'en-US',{hour12:false});
      return `<div class="log-row ${item.level === 'error' ? 'error' : ''}"><time>${esc(time)}</time><span>${esc(i18n.logMessage(item.message))}</span></div>`;
    }).join('') : '<div class="log-empty">'+esc(t('Noch keine Ereignisse.'))+'</div>';
  }
  async function loadState() {
    if (loading) return;
    loading = true;
    try {
      const data = await request('/api/state?' + new URLSearchParams({q: search, filter, page:String(currentPage),size:'75'}));
      if (data.settings?.language && data.settings.language!==i18n.language) await i18n.use(data.settings.language);
      render(data);
      $('crumb').textContent=L(page);
    } catch (e) { console.error(e); }
    finally { loading = false; }
  }
  async function selectMode(mode) {
    try { await action('/api/select', {mode, q:search, filter}, t('Asset-Auswahl aktualisiert.')); }
    catch (_) {}
  }
  $('chooseMissing').onclick = () => selectMode('missing');
  $('selectVisible').onclick = () => selectMode('visible');
  $('clearSelection').onclick = () => selectMode('none');
  $('assetSearch').addEventListener('input', e => {
    search = e.target.value;
    currentPage = 0;
    clearTimeout(window.assetSearchTimer);
    window.assetSearchTimer = setTimeout(loadState, 180);
  });
  $('assetFilter').onchange = e => { filter = e.target.value; currentPage = 0; loadState(); };
  $('pageBack').onclick = () => { currentPage=Math.max(0,currentPage-1);loadState(); };
  $('pageNext').onclick = () => { currentPage++;loadState(); };
  $('topRefresh').onclick = () => { notify(t('Ansicht aktualisiert.')); loadState(); };
  $('scanButton').onclick = async () => { try { await action('/api/scan', {root: $('folderPath').value.trim()}, t('Ordner wird rekursiv gescannt.')); } catch (_) {} };
  async function browse(which) {
    try {
      const data = await request(which === 'folder' ? '/api/choose-folder':'/api/choose-workflow', {});
      if (data.path) {
        if (which === 'folder') { $('folderPath').value=data.path; await action('/api/scan',{root:data.path},t('PNG-Scan gestartet.')); }
        else { $('workflowPath').value=data.path; await inspectWorkflow(); }
      }
    } catch(e) { notify(e.message,true); }
  }
  $('browseFolder').onclick = () => browse('folder');
  $('browseWorkflow').onclick = () => browse('workflow');
  $('sideConnect').onclick = async () => { navigate('system'); try { await action('/api/ping', {}, t('Verbindung wird geprüft …')); } catch(_) {} };
  $('testComfy').onclick = async () => { try { await saveSettings(false); await action('/api/ping',{}, t('Verbindung wird geprüft …')); } catch (_) {} };

  function confirmDialog(title, description, choices, buttonText) {
    $('modalTitle').textContent = title; $('modalDescription').textContent = description;
    const opts = $('modalOptions'); opts.replaceChildren();
    if (choices?.length) {
      opts.className='modal-options';
      choices.forEach((x, i) => {
        const label=document.createElement('label'); label.className='modal-choice';
        const input=document.createElement('input'); input.type='radio'; input.name='modalChoice'; input.value=x.value; input.checked = i === 0;
        label.appendChild(input);label.appendChild(document.createTextNode(x.label));opts.appendChild(label);
      });
    }
    $('modalConfirm').textContent=buttonText||t('Bestätigen');
    $('modalScrim').hidden=false;
    return new Promise(resolve=>{modalResolve=resolve;});
  }
  function closeModal(value) {
    if (modalResolve) { const f=modalResolve;modalResolve=null;$('modalScrim').hidden=true; f(value); }
  }
  $('modalCancel').onclick = () => closeModal(null);
  $('modalClose').onclick = () => closeModal(null);
  $('modalScrim').addEventListener('click', e=> { if(e.target===$('modalScrim'))closeModal(null); });
  $('modalConfirm').onclick = () => { closeModal(document.querySelector('input[name=modalChoice]:checked')?.value || 'confirm'); };
  window.addEventListener('keydown', e=> { if(e.key==='Escape')closeModal(null); });
  async function showStart() {
    if (!state || state.running || state.scene_running || state.optimizer_running || state.scanning) { notify(t('Ein Auftrag oder Scan ist bereits aktiv.'),true);return; }
    const c=state.counts;
    if(!c.selected){notify(t('Wähle zuerst mindestens ein Asset.'),true);navigate('assets');return;}
    const options = c.selected_existing ? [
      {value:'skip',label:`${t('Vorhandene GLB überspringen')} (${c.selected_existing}) – ${i18n.language==='de'?'empfohlen':'recommended'}`} ,
      {value:'replace',label:`${t('Ausgewählte GLB sicher überschreiben')} (${c.selected_existing}), ${t('Backup falls aktiviert')}`} 
    ] : [{value:'skip',label:`${c.selected} ${t('ausgewählte PNG(s) ohne vorhandene GLB generieren')}`}] ;
    const choice=await confirmDialog(t('Batch-Verarbeitung starten'),
      i18n.language==='de' ? `${c.selected} Assets ausgewählt, davon ${c.selected_missing} ohne und ${c.selected_existing} mit bestehender GLB. Die Auswahl gilt nur für diese Assets.` : `${c.selected} assets selected: ${c.selected_missing} without an existing GLB and ${c.selected_existing} with one. Only selected assets are affected.`,
      options,t('Generierung starten'));
    if(!choice) return;
    try { await action('/api/start',{replace:choice==='replace'},t('Batch-Generierung gestartet.'));navigate('assets'); }
    catch (_) { navigate('workflow'); }
  }
  $('pauseButton').onclick = async () => { try { await action('/api/pause',{},t('Pause nach dem aktuellen Auftrag angefordert.')); } catch(_){} };
  $('resetButton').onclick = async () => {
    if (!state?.counts.selected) { notify(t('Zuerst Assets auswählen.'),true);return; }
    const choice=await confirmDialog(t('Ausgewählte Jobs zurücksetzen?'),
      t('Gespeicherte ComfyUI-Auftrags-IDs werden entfernt. Vorhandene GLBs bleiben erhalten. Ein alter ComfyUI-Auftrag könnte trotzdem noch laufen – kontrolliere ihn vor einem erneuten Start.'),[], t('Ja, zurücksetzen'));
    if(choice) { try { await action('/api/reset',{},t('Ausgewählte Job-Zuordnungen zurückgesetzt.')); }catch(_){} }
  };
  $('quitApp').onclick = async()=>{
    const choice=await confirmDialog(t('3D Asset Generator Batch beenden?'),
      t('Der lokale Dashboard-Server wird geschlossen. Ein laufender Batch muss vorher pausiert und abgeschlossen werden.'),[], t('Beenden'));
    if(choice) { try { await request('/api/quit',{}); document.body.innerHTML='<div style="padding:4rem;color:white;font:18px Segoe UI">'+t('3D Asset Generator Batch wurde beendet. Dieses Fenster kann geschlossen werden.')+'</div>';  } catch(e) {notify(e.message,true);} }
  };

  async function inspectWorkflow(silent=false) {
    const path=$('workflowPath').value.trim();
    if(!path) return;
    try {
      const info=await request('/api/workflow?' + new URLSearchParams({path}));
      workflowInfo=info;
      setText('workflowSummary', `${info.nodes} ${t('Nodes erkannt')} · ${info.images.length} ${t('Bild-Eingänge')} · ${info.outputs.length} ${t('mögliche GLB-Exporte')}`);
      $('workflowSummary').className='workflow-summary good';
      setText('workflowState',t('Workflow analysiert'));
      const s=state?.settings || {};
      for(const [id,opts,saved] of [['imageNode',info.images,s.image_node],['outputNode',info.outputs,s.output_node]]){
        const select=$(id);const last=select.value;
        select.replaceChildren(new Option(t('Bitte auswählen'),''));
        opts.forEach(o => select.add(new Option(o.label,o.id)));
        const desired = last || saved || (opts.length === 1 ? opts[0].id : '');
        if ([...select.options].some(o=>o.value === desired)) select.value=desired;
      }
      if(!silent) notify(t('Workflow wurde analysiert.'));
    }catch(e){
      workflowInfo=null;
      setText('workflowSummary',t('Workflow nicht lesbar:')+' '+e.message);
      $('workflowSummary').className='workflow-summary';
      setText('workflowState',t('Workflow prüfen'));
      if(!silent)notify(e.message,true);
    }
  }
  $('inspectWorkflow').onclick=()=>inspectWorkflow(false);
  $('saveWorkflow').onclick=async()=>{
    const data={workflow_path:$('workflowPath').value.trim(),image_node:$('imageNode').value,
      output_node:$('outputNode').value,image_input:$('imageInput').value.trim(),prefix_input:$('prefixInput').value.trim()};
    try { await action('/api/workflow',data,t('Workflow-Zuordnung erfolgreich gespeichert.')); }
    catch (_) {}
  };

  const settingMap={comfy_url:'comfyUrl',cooldown_seconds:'cooldown',cpu_limit:'cpuLimit',ram_limit:'ramLimit',
    gpu_limit:'gpuLimit',vram_limit:'vramLimit',gpu_index:'gpuIndex',max_resource_wait_seconds:'resourceTimeout',
    max_job_seconds:'jobTimeout',poll_seconds:'pollInterval',gate_resources:'gateResources',backup_on_replace:'backupOnReplace'};
  const ints=['cpu_limit','ram_limit','gpu_limit','vram_limit','gpu_index','max_resource_wait_seconds','max_job_seconds'];
  const floats=['cooldown_seconds','poll_seconds'];
  function loadSettingsToForm(s){
    if (!settingsLoaded){Object.entries(settingMap).forEach(([k,id]) => {const e=$(id); if(k==='gate_resources'||k==='backup_on_replace')e.checked=!!s[k]; else e.value=s[k];});
      $('cooldownSlider').value=Math.min(60,Number(s.cooldown_seconds));settingsLoaded=true;}
  }
  function collectSettings(){
    const out={};Object.entries(settingMap).forEach(([k,id])=>{
      const e=$(id);if(e.type==='checkbox')out[k]=e.checked;
      else if(ints.includes(k))out[k]=Number(e.value);
      else if(floats.includes(k))out[k]=Number(e.value.replace(',','.'));
      else out[k]=e.value.trim();
    });return out;
  }
  document.querySelectorAll('#page-system input').forEach(el=>el.addEventListener('input',()=>settingsDirty=true));
  $('cooldownSlider').oninput=e=> { $('cooldown').value=e.target.value;settingsDirty=true; };
  $('cooldown').oninput=e=> { $('cooldownSlider').value=Math.min(60,Number(e.target.value)||0);settingsDirty=true; };
  async function saveSettings(showToast=true){
    const r=await action('/api/settings',collectSettings(),showToast?t('Leistungseinstellungen gespeichert.'):null);
    settingsDirty=false;settingsLoaded=false;
    return r;
  }
  $('saveSettings').onclick=async()=>{try{await saveSettings();}catch(_){}};
  async function exportDiagnostics() {
    const choice=await confirmDialog(t('Fehler- & Diagnose-Dump erstellen'),
      t('Enthält Jobstatus, Fehlermeldungen, Systemdaten und Logs – keine PNGs, GLBs oder Workflow-JSON. Dateinamen können in Fehlertexten stehen. Bitte ZIP vor dem Teilen prüfen.'),[
        {value:'safe', label:t('Absolute Ordnerpfade verdecken (empfohlen)')},
        {value:'full', label:t('Vollständige Dateipfade für die Fehlersuche einschliessen')}
      ], t('Diagnose-ZIP erstellen'));
    if (!choice) return;
    try {
      const response=await request('/api/diagnostics', {include_paths:choice==='full'});
      const blob=await response.blob();
      const file=URL.createObjectURL(blob);
      const link=document.createElement('a');
      const date=new Date();
      const stamp=[date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('')+'-'+[date.getHours(),date.getMinutes(),date.getSeconds()].map(x=>String(x).padStart(2,'0')).join('');
      link.href=file;link.download='3D-Asset-Generator-Batch-Diagnose-'+stamp+'.zip';
      document.body.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(file),6000);
      notify(t('Fehler- & Diagnose-Dump wird heruntergeladen.'));
    } catch(e) {notify(t('Diagnose-Dump fehlgeschlagen:')+' '+e.message,true);}
  }
  async function changeLanguage(next) {
    if (next===i18n.language) return;
    try {
      await request('/api/language', {language:next});
      await i18n.use(next);
      document.querySelectorAll('[data-language-picker]').forEach(e=>e.value=next);
      $('crumb').textContent=L(page);
      if (state) {state.settings.language=next; render(state);}
      if (page === 'scenes') {setStudioMode($('productionMode').value);if(isUniversalScene()){renderSceneDraft();loadSceneStatus();}else{decRenderDraft();decLoadStatus();}}
      if (workflowInfo) {
        setText('workflowSummary', `${workflowInfo.nodes} ${t('Nodes erkannt')} · ${workflowInfo.images.length} ${t('Bild-Eingänge')} · ${workflowInfo.outputs.length} ${t('mögliche GLB-Exporte')}`);
        setText('workflowState', t('Workflow analysiert'));
      }
    } catch (err) {
      document.querySelectorAll('[data-language-picker]').forEach(e=>e.value=i18n.language);
      notify(err.message, true);
    }
  }
  document.querySelectorAll('[data-language-picker]').forEach(e=>e.addEventListener('change',event=>changeLanguage(event.target.value)));
  $('copyLogs').onclick = async()=>{
    const lines=(state?.logs||[]).map(x => new Date(x.time*1000).toLocaleString(i18n.language==='de'?'de-CH':'en-US')+' ['+x.level+'] '+x.message).join('\n');
    try { await navigator.clipboard.writeText(lines);notify(t('Protokoll kopiert.')); }
    catch(e){notify(t('Kopieren nicht verfügbar:')+' '+e.message,true);}
  };

  // Scene Studio is independent of the 3D batch. Inventory review always precedes generation.
  const SCENE_CATEGORIES = ['Characters','Props','Architecture','Vegetation','Vehicles','Environment','Other'];
  let sceneDraft = [], sceneId = '', sceneCurrentName = '', sceneBusy = false, sceneRefreshing = false;
  let sceneModelsLoaded = false, scenePreviewObjectUrl = '';
  // Scene thumbnails reuse the authenticated, bounded PNG thumbnail API.
  // Never leak the session token into an image src URL or fetch full RGBA files
  // just to paint the overview. Cache blob URLs only for this project root.
  const sceneThumbCache = new Map(), sceneThumbPending = new Map(), sceneThumbErrors = new Set();
  let sceneThumbRoot = '', sceneThumbGeneration = 0, sceneTimerData = null;
  function clearSceneThumbnails() {
    sceneThumbGeneration++;
    for (const url of sceneThumbCache.values()) URL.revokeObjectURL(url);
    sceneThumbCache.clear(); sceneThumbPending.clear(); sceneThumbErrors.clear();
  }
  function sceneThumbKey(scene, item) {
    return JSON.stringify([sceneThumbRoot, scene.id, item.slug, item.output]);
  }
  function displaySceneThumbnail(img, scene, item) {
    const key = sceneThumbKey(scene, item);
    const current = sceneThumbCache.get(key);
    if (current) { img.src = current; img.hidden = false; return; }
    if (sceneThumbErrors.has(key)) return;
    if (!sceneThumbPending.has(key)) {
      const generation = sceneThumbGeneration;
      const url = '/api/scene/thumbnail?' + new URLSearchParams({id:scene.id, slug:item.slug});
      const task = (async () => {
        const response = await fetch(url, {
          headers:{'X-AssetFoundry-Token':token,'Accept-Language':i18n.language},cache:'no-store'
        });
        if (!response.ok || !(response.headers.get('Content-Type') || '').startsWith('image/png'))
          throw new Error(t('Miniaturansicht nicht verfügbar'));
        const blob = await response.blob();
        if (!blob.size || blob.size > 2 * 1024 * 1024) throw new Error(t('Thumbnail zu gross'));
        const result = URL.createObjectURL(blob);
        if (generation !== sceneThumbGeneration) { URL.revokeObjectURL(result); return ''; }
        sceneThumbCache.set(key, result);
        return result;
      })().catch(() => { if (generation === sceneThumbGeneration) sceneThumbErrors.add(key); return ''; })
        .finally(() => { if (generation === sceneThumbGeneration) sceneThumbPending.delete(key); });
      sceneThumbPending.set(key, task);
    }
    sceneThumbPending.get(key).then(url => {
      if (url && img.isConnected && sceneThumbCache.get(key) === url) {
        img.src = url; img.hidden = false;
      }
    });
  }
  function sceneTimeSnapshot(record, live, serverNow) {
    const known = Number.isFinite(record?.active_seconds) || Number.isFinite(record?.active_since);
    if (!known) return null; // Existing v1.3.2 runs had no duration metadata.
    const since = Number(record?.active_since) || 0;
    return {seconds:Math.max(0,Number(record?.active_seconds)||0) +
      (live && since > 0 ? Math.max(0,serverNow-since) : 0),live:live && since > 0};
  }
  function renderSceneTimes() {
    if (!sceneTimerData || page !== 'scenes' || !isUniversalScene()) return;
    const {total,last,itemTimes,at} = sceneTimerData;
    const liveAge = Math.max(0,(Date.now()-at)/1000);
    const stamp = timer => timer ? formatElapsed(timer.seconds + (timer.live ? liveAge : 0)) : '—';
    setText('sceneElapsed',stamp(total));
    setText('sceneLastElapsed',stamp(last));
    document.querySelectorAll('#sceneSavedItems [data-scene-timer]').forEach(node => {
      node.textContent = stamp(itemTimes.get(node.dataset.sceneTimer));
    });
  }

  const sceneT = (s) => t(s);
  const SCENE_STATUSES = {pending:'Ausstehend',running:'Läuft',done:'Fertig',error:'Fehler',uncertain:'Unklar',
    excluded:'Character – separate Rigging-Pipeline',
    prepared:'In Vorbereitung',paused:'Pausiert',partial:'Teilweise abgeschlossen',failed:'Fehlgeschlagen',interrupted:'Unterbrochen',completed:'Abgeschlossen'};

  function renderSceneDraft() {
    $('sceneDraftCount').textContent = sceneDraft.length + ' Assets';
    const host = $('sceneDraftList'); host.replaceChildren();
    if (!sceneDraft.length) {
      const p=document.createElement('p'); p.className='hint-text';
      p.textContent=sceneT('Keine Vorschläge. Asset manuell hinzufügen oder lokal erkennen lassen.');
      host.appendChild(p); return;
    }
    sceneDraft.forEach((item, index) => {
      const card=document.createElement('div'); card.className='scene-draft-item';
      const top=document.createElement('div'); top.className='scene-draft-top';
      function field(caption, type, value, onChange) {
        const label=document.createElement('label');label.textContent=sceneT(caption);
        const el=document.createElement(type); el.value=value||''; el.oninput=e=>onChange(e.target.value);
        if(type==='input'){el.maxLength=90;}
        if(type==='textarea'){el.maxLength=700;}
        label.appendChild(el);return label;
      }
      top.append(field('Name','input',item.name,val=>item.name=val));
      const label=document.createElement('label'); label.textContent=sceneT('Kategorie');
      const sel=document.createElement('select');SCENE_CATEGORIES.forEach(c=>sel.add(new Option(c,c)));
      sel.value=item.category;sel.onchange=e=>{item.category=e.target.value;renderSceneDraft();};label.appendChild(sel);top.append(label);
      const remove=document.createElement('button');remove.type='button';remove.textContent=sceneT('Entfernen');
      remove.onclick=()=>{sceneDraft.splice(index,1);renderSceneDraft();};top.append(remove);
      card.append(top,field('Beschreibung / Wiedererkennungsmerkmale','textarea',item.detail,val=>item.detail=val));
      if(item.category==='Characters'){
        const note=document.createElement('p');note.className='hint-text';
        note.textContent=sceneT('Character – erkannt, aber von 2D- und 3D-Generierung ausgeschlossen (Rigging separat).');
        card.append(note);
      }
      host.append(card);
    });
  }
  function sceneSetBusy(next){
    sceneBusy=next;
    ['sceneSuggest','scenePrepare','sceneRefreshModels','sceneAdd'].forEach(id=>$(id).disabled=next);
    $('sceneRunStatus').textContent=next?sceneT('Läuft'):sceneT('Bereit');
  }
  async function sceneFetchModels(){
    const field=$('sceneVisionMessage');
    const previous=$('sceneModel').value;
    try{
      const data=await request('/api/ollama/models');
      const select=$('sceneModel');select.replaceChildren();
      select.add(new Option(sceneT('Vision-Modell in Ollama wählen.'),''));
      data.models.forEach(m=>select.add(new Option(m.name + (m.vision_hint?' · Vision':''),m.name)));
      const known=data.models.map(m=>m.name);
      const suggested=known.find(x=>x===previous) || known.find(x=>x===data.selected) || data.models.find(x=>x.vision_hint)?.name || '';
      select.value=suggested;
      field.textContent=data.models.some(x=>x.vision_hint)?
        sceneT('Hinweis: Modellname allein garantiert keine Bildfähigkeit; verwende ein Vision-Modell.'):
        sceneT('Kein lokal installiertes Vision-Modell erkannt.');
      sceneModelsLoaded=true;
      if(!suggested) notify(sceneT('Kein lokal installiertes Vision-Modell erkannt.'),true);
    }catch(e){
      $('sceneModel').replaceChildren(new Option(sceneT('Ollama ist offline. Du kannst die Liste manuell pflegen.'),''));
      field.textContent=sceneT('Verbindung fehlgeschlagen:')+' '+e.message;
      sceneModelsLoaded=false;
    }
  }
  $('sceneRefreshModels').onclick=()=>sceneFetchModels();
  $('sceneModel').onchange=async e=>{
    if(!e.target.value) return;
    try {await request('/api/ollama/model',{model:e.target.value});}
    catch(error){notify(error.message,true);}
  };
  $('sceneGoAssets').onclick=()=>navigate('assets');
  $('sceneBrowse').onclick=async()=>{
    try{
      const data=await request('/api/choose-scene',{});
      if(data.path){
        $('sceneSource').value=data.path;
        if(!$('sceneName').value.trim())
          $('sceneName').value=data.path.split(/[\\/]/).pop().replace(/\.[^.]+$/,'').replace(/[-_]/g,' ').slice(0,90);
      }
    }catch(e){notify(e.message,true);}
  };
  $('sceneAdd').onclick=()=>{
    if(sceneDraft.length>=40){notify('Maximal 40 Assets pro Szene.',true);return;}
    sceneDraft.push({name:'',category:'Props',detail:''});renderSceneDraft();
    $('sceneDraftList').lastElementChild?.querySelector('input')?.focus();
  };
  $('sceneSuggest').onclick=async()=>{
    if (!isUniversalScene()) {
      decSetBusy(true);
      try {await decDetect();notify(decT('Bauteilvorschläge geladen.'));}
      catch(e){notify(e.message,true);}
      finally{decSetBusy(false);}return;
    }
    const source_path=$('sceneSource').value.trim(),model=$('sceneModel').value;
    if(!source_path){notify(sceneT('Bitte zuerst ein Szenenbild wählen.'),true);return;}
    if(!model){notify(sceneT('Vision-Modell in Ollama wählen.'),true);return;}
    sceneSetBusy(true);
    $('sceneVisionMessage').textContent=sceneT('Objekte werden lokal erkannt …');
    try{
      const data=await request('/api/scene/suggest',{source_path,model});
      // Keep the successful local model as the user's preference.
      try {await request('/api/ollama/model',{model});} catch (_) { /* generation proposal remains usable */ }
      sceneDraft=data.items.map(item=>({name:item.name,category:item.category,detail:item.detail}));
      renderSceneDraft();
      $('sceneVisionMessage').textContent=sceneT('Lokale Asset-Vorschläge geladen. Bitte vor dem Start prüfen.');
      notify(sceneT('Lokale Asset-Vorschläge geladen. Bitte vor dem Start prüfen.'));
    }catch(e){$('sceneVisionMessage').textContent=e.message;notify(e.message,true);}
    finally{sceneSetBusy(false);}
  };
  $('scenePrepare').onclick=async()=>{
    const source_path=$('sceneSource').value.trim(),name=$('sceneName').value.trim();
    if(!source_path){notify(sceneT('Bitte zuerst ein Szenenbild wählen.'),true);return;}
    if(!state?.settings.root){notify(sceneT('Bitte zuerst den Projekt-Root setzen.'),true);return;}
    if(!sceneDraft.length){notify(sceneT('Noch keine Assets vorhanden.'),true);return;}
    sceneSetBusy(true);
    try{
      const result=await request('/api/scene/prepare',{source_path,name,items:sceneDraft});
      sceneId=result.scene.id;
      clearSceneThumbnails();
      notify(sceneT('Szene wurde vorbereitet. Jetzt kannst du die 2D-Bilder erzeugen.'));
      await loadSceneStatus();
    }catch(e){notify(e.message,true);}
    finally{sceneSetBusy(false);}
  };
  async function loadSceneStatus(){
    if(sceneRefreshing||!state?.settings?.root)return;
    if (sceneThumbRoot !== state.settings.root) {
      clearSceneThumbnails();
      if (sceneThumbRoot) sceneId = ''; // A new project has different scene IDs.
      sceneThumbRoot = state.settings.root;
    }
    sceneRefreshing=true;
    try{
      const payload=await request('/api/scene/state'+(sceneId?'?'+new URLSearchParams({id:sceneId}):''));
      const select=$('sceneSaved');
      const entries=payload.scenes||[];
      if(!sceneId&&entries.length)sceneId=entries[entries.length-1].id;
      if(sceneId&&!payload.scene){
        const detail=await request('/api/scene/state?'+new URLSearchParams({id:sceneId}));
        payload.scene=detail.scene;
      }
      const signature=entries.map(x=>x.id).join('|');
      if(select.dataset.signature!==signature){
        select.replaceChildren(new Option(sceneT('Keine gespeicherte Szene'),''));
        entries.forEach(item=>select.add(new Option(item.name+' ('+item.done+'/'+item.items+')',item.id)));
        select.dataset.signature=signature;
      }
      select.value=sceneId;
      const scene=payload.scene;
      sceneCurrentName=scene?.name || '';
      const sceneError=payload.worker_error || (scene?.state==='interrupted' ? sceneT('Szenenlauf unterbrochen. Prüfe die ComfyUI-Queue und erstelle einen Diagnose-Dump.') : '');
      $('sceneErrorBanner').hidden=!sceneError;
      $('sceneErrorText').textContent=sceneError;
      $('sceneShowSource').disabled=!scene;
      const isActive=!!payload.running;
      $('sceneStart').disabled=isActive || !!state.running || !scene ||
        !scene.items.some(item=>item.category!=='Characters'&&['pending','running'].includes(item.status));
      $('scenePause').disabled=!isActive;
      $('sceneRunStatus').textContent=scene?sceneT(SCENE_STATUSES[scene.state]||scene.state):sceneT('Bereit');
      const rows=$('sceneSavedItems');rows.replaceChildren();
      if(!scene){
        sceneTimerData = null;
        $('sceneElapsed').textContent='—'; $('sceneLastElapsed').textContent='—';
        $('sceneLastName').textContent='—';
        $('sceneTimingHint').textContent=sceneT('Aktive Verarbeitungszeit, ohne Pausen');
        $('sceneProgressLabel').textContent=sceneT('Noch keine Szene');
        $('sceneProgressNumber').textContent='0 / 0';$('sceneProgressBar').style.width='0%';
        const p=document.createElement('p');p.className='hint-text';p.textContent=sceneT('Keine Szene gespeichert.');rows.append(p);return;
      }
      const activeItems=scene.items.filter(it=>it.category!=='Characters');
      const total=activeItems.length,done=activeItems.filter(it=>it.status==='done').length;
      const blocked=scene.items.filter(it=>['error','uncertain'].includes(it.status)).length;
      $('sceneProgressLabel').textContent=scene.name+' · '+sceneT(SCENE_STATUSES[scene.state]||scene.state)+(blocked?' · '+blocked+' '+sceneT('Fehler'):'');
      $('sceneProgressNumber').textContent=done+' / '+total;
      $('sceneProgressBar').style.width=total?(done/total*100)+'%':'0%';
      const runningHere = isActive && payload.active_scene === scene.id && scene.state === 'running';
      const serverNow = Number(payload.server_time) || Date.now()/1000;
      const itemTimes = new Map();
      scene.items.forEach(item => {
        itemTimes.set(item.slug,sceneTimeSnapshot(item,runningHere && item.status==='running',serverNow));
      });
      const current = runningHere ? scene.items.find(it=>it.category!=='Characters' && it.status==='running') : null;
      const mostRecent = [...scene.items].filter(it=>it.category!=='Characters' &&
        it.status !== 'pending' && it.status !== 'excluded')
        .sort((a,b)=>(Number(b.finished_at)||0)-(Number(a.finished_at)||0))[0];
      const lastItem = current || mostRecent;
      $('sceneLastName').textContent = lastItem?.name || '—';
      sceneTimerData = {total:sceneTimeSnapshot(scene,runningHere,serverNow),
        last:lastItem ? itemTimes.get(lastItem.slug) : null,itemTimes,at:Date.now()};
      $('sceneTimingHint').textContent = sceneTimerData.total ?
        sceneT('Aktive Verarbeitungszeit, ohne Pausen') :
        sceneT('Keine Zeitdaten für ältere Szenen verfügbar');
      scene.items.forEach(item=>{
        const el=document.createElement('div');el.className='scene-saved-item';
        const thumb=document.createElement('div');thumb.className='scene-thumb-frame';
        if(item.status==='done' && item.output && item.category!=='Characters') {
          const button=document.createElement('button');button.type='button';button.className='scene-thumb-button';
          button.title=sceneT('Bild vergrössern');
          button.setAttribute('aria-label',sceneT('Bild vergrössern:')+' '+item.name);
          const placeholder=document.createElement('span');placeholder.className='scene-thumb-placeholder';
          placeholder.innerHTML=ICON('i-image');
          const img=document.createElement('img');img.className='scene-thumb';img.alt=item.name;
          img.hidden=true;img.loading='lazy';
          button.append(placeholder,img);
          button.onclick=()=>openScenePreview(scene.id,item.slug,item.name,item.output);
          thumb.append(button);
          displaySceneThumbnail(img,scene,item);
        } else {
          thumb.classList.add('empty');
          const placeholder=document.createElement('span');placeholder.className='scene-thumb-placeholder';
          placeholder.innerHTML=ICON('i-image');thumb.append(placeholder);
        }
        const name=document.createElement('div');name.className='scene-item-details';
        const strong=document.createElement('strong');strong.textContent=item.name;
        const small=document.createElement('small');small.textContent=item.category;name.append(strong,small);
        const statusBox=document.createElement('div');statusBox.className='scene-item-progress';
        const status=document.createElement('div');status.className='scene-state '+(item.status==='done'?'done':item.status==='error'||item.status==='uncertain'?'failed':'');
        status.textContent=sceneT(SCENE_STATUSES[item.status]||item.status);
        const timeLabel=document.createElement('small');timeLabel.textContent=sceneT('Bearbeitungszeit');
        const elapsed=document.createElement('strong');elapsed.className='mono-time scene-item-time';
        elapsed.dataset.sceneTimer=item.slug;elapsed.textContent='—';
        statusBox.append(status,timeLabel,elapsed);
        const output=document.createElement('div');output.className='scene-item-output';
        const path=document.createElement('div');path.className='scene-output';
        path.textContent=item.output||item.error||(item.stage?item.stage+' · '+item.prompt_id:'–');
        output.append(path);
        if(['error','uncertain'].includes(item.status)) {
          const btn=document.createElement('button');btn.className='small-outline';btn.textContent=sceneT('Job zurücksetzen');
          btn.disabled=isActive;btn.onclick=()=>resetSceneItem(scene.id,item.slug);output.append(btn);
        }
        el.append(thumb,name,statusBox,output);rows.append(el);
      });
      renderSceneTimes();
    }catch(e){
      $('sceneRunStatus').textContent=sceneT('Fehler');
      $('sceneErrorBanner').hidden=false;
      $('sceneErrorText').textContent=e.message;
    }
    finally{sceneRefreshing=false;}
  }
  $('sceneSaved').onchange=e=>{sceneId=e.target.value;clearSceneThumbnails();loadSceneStatus();};
  $('sceneShowSource').onclick=()=>{if(sceneId)openScenePreview(sceneId,'',sceneCurrentName,'Szenenoriginal');};
  $('sceneRefresh').onclick=()=>{sceneThumbErrors.clear();loadSceneStatus();};
  $('sceneStart').onclick=async()=>{
    if(!sceneId)return;
    try{await request('/api/scene/start',{id:sceneId,kontext_path:$('sceneKontext').value.trim(),background_path:$('sceneBg').value.trim()});
      notify(sceneT('2D-Erzeugung gestartet.'));await loadSceneStatus();
    }catch(e){notify(e.message,true);}
  };
  $('scenePause').onclick=async()=>{
    try{await request('/api/scene/pause',{});notify(sceneT('Pause angefordert.'));await loadSceneStatus();}
    catch(e){notify(e.message,true);}
  };
  async function resetSceneItem(id,slug){
    const answer=await confirmDialog(sceneT('Job zurücksetzen'),sceneT('Vor dem Zurücksetzen Queue/History in ComfyUI kontrolliert? Ein alter Auftrag könnte noch laufen.'),[],sceneT('Ja, manuell zurücksetzen'));
    if(!answer)return;
    try{await request('/api/scene/reset',{id,slug,confirmed:true});await loadSceneStatus();}
    catch(e){notify(e.message,true);}
  }
  async function openScenePreview(id,slug,name,path){
    try{
      const response=await request('/api/scene/image?'+new URLSearchParams({id,slug}));
      const blob=await response.blob();
      if(scenePreviewObjectUrl)URL.revokeObjectURL(scenePreviewObjectUrl);
      scenePreviewObjectUrl=URL.createObjectURL(blob);
      $('scenePreviewImg').src=scenePreviewObjectUrl;
      $('scenePreviewTitle').textContent=name;
      $('scenePreviewPath').textContent=path;
      $('sceneImagePreview').hidden=false;
    }catch(e){notify(sceneT('Szenen-Vorschau konnte nicht geladen werden.')+' '+e.message,true);}
  }
  $('sceneClosePreview').onclick=()=>{
    $('sceneImagePreview').hidden=true;$('scenePreviewImg').removeAttribute('src');
    if(scenePreviewObjectUrl)URL.revokeObjectURL(scenePreviewObjectUrl);scenePreviewObjectUrl='';
  };
  // Poll scene progress independently without changing draft inputs during review.
  setInterval(()=>{if(page==='scenes' && isUniversalScene() && !sceneBusy)loadSceneStatus();},3000);


  // Runner 03: Blender optimizer. Its queue is intentionally independent of PNG/ComfyUI.
  let optFiles=[], optSelected=new Set(), optJobs={}, optRun={}, optBusy=false, optPathLoaded=false;
  async function loadOptimizer(){
    if(optBusy || !state?.settings?.root)return;
    optBusy=true;
    try{
      const result=await request('/api/optimizer/state');
      optFiles=result.files||[];optJobs=result.jobs||{};optRun=result.run||{};
      optSelected=new Set([...optSelected].filter(x=>optFiles.some(f=>f.rel===x && f.valid)));
      $('optCount').textContent=String(optFiles.length);
      if(!optPathLoaded){$('optBlenderPath').value=result.blender_path||'';optPathLoaded=true;}
      $('optRunStatus').textContent=t(optRun.state||'Bereit');
      const running=!!optRun.running;
      $('optStart').disabled=running || !!state.running || !!state.scene_running || !!state.scanning;
      $('optPause').disabled=!running;
      const selected=(optRun.selected||[]);
      const completed=selected.filter(rel=>['done','skipped','failed'].includes(optJobs[rel]?.status)).length;
      $('optProgress').textContent=completed+' / '+selected.length;
      $('optProgressBar').style.width=(selected.length?100*completed/selected.length:0)+'%';
      const container=$('optRows');container.replaceChildren();
      if(!optFiles.length){const p=document.createElement('p');p.className='hint-text';p.textContent=t('Noch keine High-Poly-GLBs gefunden.');container.append(p);}
      for(const file of optFiles){
        const job=optJobs[file.rel]||{};
        const row=document.createElement('div');row.className='optimizer-file';
        const check=document.createElement('input');check.type='checkbox';check.checked=optSelected.has(file.rel);
        check.disabled=!file.valid||running;
        check.setAttribute('aria-label',t('GLB auswählen:')+' '+file.rel);
        check.onchange=()=>{if(check.checked)optSelected.add(file.rel);else optSelected.delete(file.rel);updateOptSelection();};
        const details=document.createElement('div');details.className='optimizer-file-info';
        const title=document.createElement('strong');title.textContent=file.rel.split('/').pop();
        const path=document.createElement('small');path.textContent=file.rel;
        const info=document.createElement('small');info.textContent=(file.triangles!=null?fmtNum(file.triangles)+' '+t('Dreiecke'):'—')+' · '+(file.size/1024/1024).toFixed(1)+' MiB';
        details.append(title,path,info);
        const result=document.createElement('div');result.className='optimizer-file-result';
        const status=document.createElement('strong');status.className='optimizer-status'+(job.status==='failed'||job.status==='interrupted'?' is-error':job.status==='done'?' is-done':'');
        status.textContent=t(!file.valid?'Ungültige GLB':job.status|| (file.optimized?'Bereits optimiert':'Bereit'));
        const caption=document.createElement('small');caption.textContent=job.stage && job.status==='running'?t(job.stage):
          job.report?.triangles_after!=null ? fmtNum(job.report.triangles_before)+' → '+fmtNum(job.report.triangles_after)+' '+t('Dreiecke') :
          job.output||job.error||'';
        const runtime=document.createElement('small');runtime.className='mono-time';
        const active=job.status==='running'&&running;
        runtime.textContent=job.started_at ? formatElapsed(job.active_seconds||(Math.max(0,(active?Date.now()/1000:job.finished_at||Date.now()/1000)-job.started_at))) : '—';
        result.append(status,caption,runtime);
        row.append(check,details,result);container.append(row);
      }
      updateOptSelection();renderOptTimers();
    }catch(e){notify(e.message,true);$('optRunStatus').textContent=t('Fehler');}
    finally{optBusy=false;}
  }
  function updateOptSelection(){$('optSelectedCount').textContent=optSelected.size+' '+t('ausgewählt');}
  function renderOptTimers(){
    const now=Date.now()/1000;
    const start=Number(optRun.started_at||0),end=Number(optRun.finished_at||0);
    $('optElapsed').textContent=start?formatElapsed(Math.max(0,(end|| (optRun.running?now:optRun.server_time||start))-start)):'—';
    const rel=optRun.current||'';const job=optJobs[rel]||{};
    $('optCurrent').textContent=rel?rel.split('/').pop():'—';
    $('optCurrentElapsed').textContent=job.started_at?formatElapsed(Math.max(0,now-job.started_at)):'—';
  }
  $('optRefresh').onclick=()=>loadOptimizer();
  $('optSelectMissing').onclick=()=>{
    if(optRun.running)return;
    optSelected=new Set(optFiles.filter(f=>f.valid&&!f.optimized&&!['running','interrupted'].includes(optJobs[f.rel]?.status)).map(f=>f.rel));
    loadOptimizer();
  };
  $('optClear').onclick=()=>{if(!optRun.running){optSelected.clear();loadOptimizer();}};
  $('optDetect').onclick=async()=>{
    try{
      const info=await request('/api/optimizer/blender',{path:$('optBlenderPath').value.trim()});
      $('optBlenderPath').value=info.path;
      $('optBlenderVersion').textContent=info.version;
      notify(t('Blender erkannt:')+' '+info.version);
    }catch(e){notify(e.message,true);$('optBlenderVersion').textContent=t('Nicht erreichbar');}
  };
  $('optStart').onclick=async()=>{
    if(!optSelected.size){notify(t('Bitte mindestens eine GLB wählen.'),true);return;}
    const opts={mode:$('optMode').value,target_triangles:Number($('optTarget').value),
      texture_size:Number($('optTexture').value),bake_color:true,bake_normal:$('optBakeNormal').checked,
      weld_distance:$('optWeld').checked?0.00001:0,max_seconds:Number($('optTimeout').value),
      replace_existing:$('optReplace').checked};
    const rels=[...optSelected];
    const old=rels.some(rel=>['failed','interrupted','running'].includes(optJobs[rel]?.status));
    const confirmation=await confirmDialog(t('Blender Optimizer starten?'),
      t('Nur ausgewählte High-Poly-GLBs werden optimiert. Die Originale bleiben unverändert. Bei Quad-Retopologie müssen die Texturen nachher geprüft werden.')+
      (old?' '+t('Unterbrochene Jobs: bitte vorher sicherstellen, dass kein alter Blender-Prozess mehr läuft.'):'')+
      (opts.replace_existing?' '+t('Vorhandene optimierte GLBs werden mit Backup ersetzt.'):''),[],t('Optimierung starten'));
    if(!confirmation)return;
    try{await request('/api/optimizer/start',{rels,options:opts,confirm_retry:old});
      notify(t('Blender-Optimierung gestartet.'));await loadOptimizer();}
    catch(e){notify(e.message,true);}
  };
  $('optPause').onclick=async()=>{
    try{await request('/api/optimizer/pause',{});notify(t('Pause nach aktuellem GLB angefordert.'));await loadOptimizer();}
    catch(e){notify(e.message,true);}
  };
  setInterval(()=>{if(page==='optimizer'&&!optBusy)loadOptimizer();},3500);
  // v1.5 Asset Decomposer: 2D orchestration is real; 3D rigging remains a quality-gated future stage.
  let decRootValue='', decDraft=[], decId='', decBusy=false, decFetching=false, decThumbnailUrls=[], decTime=null;
  const decT = phrase => t(phrase);
  function decReadDraft(){
    return decDraft.map(part=>({name:part.name.trim(),role:part.role,detail:part.detail.trim(),anchor:part.anchor}));
  }
  function decRenderDraft(){
    const host=$('decDraft');host.replaceChildren();
    $('decDraftCount').textContent=decDraft.length+' '+decT('Teile');
    const roles=['core','attachment','structure','detail'];
    const anchors=['root','head','neck','chest','back','waist','left_shoulder','right_shoulder','left_hand','right_hand','left_leg','right_leg','roof','wall','front','rear','side','ground'];
    decDraft.forEach((part,index)=>{
      const row=document.createElement('div');row.className='scene-draft-item';
      const top=document.createElement('div');top.className='decomposer-draft-top';
      const name=document.createElement('input');name.value=part.name;name.placeholder=decT('Name');name.maxLength=90;
      name.oninput=e=>part.name=e.target.value;
      const role=document.createElement('select');roles.forEach(value=>role.add(new Option(value,value)));
      role.value=part.role;role.onchange=e=>part.role=e.target.value;
      const anchor=document.createElement('select');anchors.forEach(value=>anchor.add(new Option(value,value)));
      anchor.value=part.anchor;anchor.onchange=e=>part.anchor=e.target.value;
      const del=document.createElement('button');del.type='button';del.textContent='×';del.title=decT('Entfernen');
      del.onclick=()=>{decDraft.splice(index,1);decRenderDraft();};
      top.append(name,role,anchor,del);
      const detail=document.createElement('textarea');detail.value=part.detail;detail.placeholder=decT('Visuelle Merkmale');detail.rows=2;
      detail.oninput=e=>part.detail=e.target.value;
      row.append(top,detail);host.append(row);
    });
    if(!decDraft.length){const p=document.createElement('p');p.className='hint-text';p.textContent=decT('Noch keine Bauteile erkannt.');host.append(p);}
  }
  function decFields(){
    return {source_path:$('sceneSource').value.trim(),reference_path:$('decReference').value.trim(),
      name:$('sceneName').value.trim(),mode:$('productionMode').value,model:$('sceneModel').value,auto_3d:$('decAuto3d').checked};
  }
  function decSetBusy(value){
    decBusy=value;['sceneSuggest','decAuto','decPrepare','decAdd','sceneRefreshModels'].forEach(id=>$(id).disabled=value);
  }
  async function decLoadModels(){
    if(!sceneModelsLoaded)await sceneFetchModels();
  }
  async function decChoose(which){
    try{
      const result=await request('/api/choose-scene',{});
      if(result.path){$(which).value=result.path;
      }
    }catch(e){notify(e.message,true);}
  }
  $('decReferenceBrowse').onclick=()=>decChoose('decReference');
  $('decAdd').onclick=()=>{if(decDraft.length>=36)return notify(decT('Maximal 36 Bauteile.'),true);
    decDraft.push({name:'',role:'attachment',detail:'',anchor:'root'});decRenderDraft();};
  async function decDetect(){
    const data=decFields();if(!data.source_path||!data.model)throw new Error(decT('Bitte Bild und lokales Vision-Modell wählen.'));
    const result=await request('/api/decomposer/suggest',data);
    decDraft=result.parts;decRenderDraft();return result;
  }
  async function decPrepare(start){
    const payload={...decFields(),parts:decReadDraft()};
    const created=await request('/api/decomposer/prepare',payload);
    decId=created.project.id;
    if(start)await request('/api/decomposer/start',{id:decId});
    await decLoadStatus();return created;
  }
  $('decAuto').onclick=async()=>{decSetBusy(true);try{await decDetect();await decPrepare(true);notify(decT('Automatische 2D-Produktion gestartet.'));}catch(e){notify(e.message,true);}finally{decSetBusy(false);}};
  $('decPrepare').onclick=async()=>{decSetBusy(true);try{await decPrepare(true);notify(decT('2D-Produktion gestartet.'));}catch(e){notify(e.message,true);}finally{decSetBusy(false);}};
  $('decSaved').onchange=e=>{decId=e.target.value;decLoadStatus();};
  $('decRefresh').onclick=()=>decLoadStatus();
  $('decStartSaved').onclick=async()=>{try{await request('/api/decomposer/start',{id:decId});notify(decT('2D-Produktion gestartet.'));await decLoadStatus();}catch(e){notify(e.message,true);}};
  $('decPause').onclick=async()=>{try{await request('/api/decomposer/pause',{});await decLoadStatus();}catch(e){notify(e.message,true);}};
  async function decLoadImage(el,id,slug){
    try{
      const response=await request('/api/decomposer/thumbnail?'+new URLSearchParams({id,slug}));
      const blob=await response.blob();
      if(blob.type!=='image/png'||blob.size>3*1024*1024)throw new Error('image unavailable');
      const url=URL.createObjectURL(blob);decThumbnailUrls.push(url);
      if(el.isConnected){el.src=url;el.hidden=false;}
      else URL.revokeObjectURL(url);
    }catch(_){ /* Keep the row's text status; image is optional. */ }
  }
  async function decLoadStatus(){
    if(decFetching||!state?.settings?.root)return;
    decFetching=true;
    try{
      if(decRootValue!==state.settings.root){decRootValue=state.settings.root;decId='';}
      let data=await request('/api/decomposer/state'+(decId?'?'+new URLSearchParams({id:decId}):''));
      const selectedMode=$('productionMode').value;
      if (isUniversalScene()) return;
      const projects=(data.projects||[]).filter(project=>project.mode===selectedMode);
      if(decId&&!projects.some(project=>project.id===decId))decId='';
      if(!decId&&projects.length){decId=projects[projects.length-1].id;
        data=await request('/api/decomposer/state?'+new URLSearchParams({id:decId}));}
      if ($('productionMode').value!==selectedMode) return; // Ignore stale mode-switch responses.
      const select=$('decSaved');select.replaceChildren();select.add(new Option(decT('Projekt wählen'),''));
      projects.forEach(project=>select.add(new Option(project.name+' · '+project.done+'/'+project.parts,project.id)));
      select.value=decId;
      const m=data.project?.mode===selectedMode?data.project:null;
      $('decRunStatus').textContent=data.worker_error||(m?(m.state+' · GLB: '+(m['3d_state']||'manual')):decT('Bereit'));
      $('decStartSaved').disabled=!m||data.running||!m.items.some(x=>['pending','running'].includes(x.status));
      $('decPause').disabled=!data.running;
      $('decProgress').textContent=m?m.items.filter(i=>i.status==='done').length+' / '+m.items.length+' '+decT('Teile fertig'):'0 / 0';
      decTime=m?{snapshot:sceneTimeSnapshot(m, data.running && data.active_id===m.id, data.server_time),checked:Date.now()}:null;
      $('decCapabilities').textContent=m?.mode==='character'?
        decT('Anatomische Regionen als Metadaten; Basiskörper-PNG geschützt. Nahtlose Mesh-Retopologie, Rigging, Skinning und 3D-Montage noch nicht implementiert.'):
        decT('Bauteil-PNGs in Assets/Decomposed. Assembly enthält nur Anker-Namen, keine tatsächlichen 3D-Positionen.');
      decThumbnailUrls.forEach(u=>URL.revokeObjectURL(u));decThumbnailUrls=[];
      const host=$('decParts');host.replaceChildren();
      (m?.items||[]).forEach(p=>{
        const row=document.createElement('div');row.className='decomposer-part';
        const thumb=document.createElement('img');thumb.className='decomposer-preview';thumb.alt=p.name;thumb.hidden=true;
        const label=document.createElement('div');label.className='decomposer-part-info';
        const title=document.createElement('strong');title.textContent=p.name;
        const sub=document.createElement('small');sub.textContent=p.role+' · '+p.anchor+' · '+p.status;
        const info=document.createElement('small');info.textContent=p.output || p.error || p.next_stage;
        label.append(title,sub,info);row.append(thumb,label);
        if(['error','uncertain'].includes(p.status)){
          const retry=document.createElement('button');retry.className='outline-btn';retry.textContent=decT('Nach Queue-Prüfung zurücksetzen');
          retry.onclick=async()=>{
            const yes=await confirmDialog(decT('Job zurücksetzen'),decT('ComfyUI Queue und History geprüft? Alte Aufträge können noch aktiv sein.'),[],decT('Ja, zurücksetzen'));
            if(!yes)return;
            try{await request('/api/decomposer/reset',{id:m.id,slug:p.slug,confirmed:true});await decLoadStatus();}
            catch(e){notify(e.message,true);}
          };
          row.append(retry);
        }
        host.append(row);
        if(p.status==='done')decLoadImage(thumb,m.id,p.slug);
      });
    }catch(e){notify(e.message,true);}finally{decFetching=false;}
  }
  setInterval(()=>{if(page==='scenes'&&!isUniversalScene()&&!decBusy)decLoadStatus();},3500);
  setInterval(()=>{
    if(page!=='scenes'||isUniversalScene())return;
    const snapshot=decTime?.snapshot;
    $('decElapsed').textContent=snapshot?formatElapsed(snapshot.seconds+(snapshot.live?(Date.now()-decTime.checked)/1000:0)):'—';
  },1000);

  // Single universal studio: the selected profile changes the validation, draft and
  // production controller, not the navigation or the common source/model fields.
  // Legacy /api/scene and /api/decomposer manifests remain untouched and readable.
  function isUniversalScene(){return $('productionMode').value === 'scene';}
  const studioInputs=new Map(), studioDrafts=new Map(), studioJobs=new Map();
  let activeStudioMode=null;
  function setStudioMode(mode){
    const valid=['scene','character','architecture','prop','vehicle','machine'];
    const selected=valid.includes(mode)?mode:'scene';
    if(activeStudioMode && activeStudioMode!==selected){
      studioInputs.set(activeStudioMode,{name:$('sceneName').value,source:$('sceneSource').value,
        reference:$('decReference').value});
      if(activeStudioMode!=='scene'){
        studioDrafts.set(activeStudioMode,decDraft.map(part=>({...part})));
        studioJobs.set(activeStudioMode,decId);
      }
    }
    $('productionMode').value=selected;
    if(activeStudioMode!==selected){
      const saved=studioInputs.get(selected)||{};
      $('sceneName').value=saved.name||'';
      $('sceneSource').value=saved.source||'';
      $('decReference').value=saved.reference||'';
      if(selected!=='scene'){
        decDraft=(studioDrafts.get(selected)||[]).map(part=>({...part}));
        decId=studioJobs.get(selected)||'';
      }
      activeStudioMode=selected;
    }
    const simple=isUniversalScene();
    const visibility=(id,show)=>{$(id).hidden=!show;};
    ['universalReference','universalAuto3d','universalNotice','decDraftCount','decDraft',
      'decAdd','decPrepare','decAuto','decRefresh','universalDecomposerProgress'].forEach(id=>visibility(id,!simple));
    ['sceneDraftCount','sceneDraftList','sceneAdd','scenePrepare','sceneRefresh',
      'universalSceneProgress','sceneRunStatus'].forEach(id=>visibility(id,simple));
    if(!simple)$('sceneErrorBanner').hidden=true;
    $('universalNameLabel').textContent=simple?t('Name der Szene'):t('Asset-Name');
    $('universalSourceLabel').textContent=simple?t('Szenenbild (absoluter lokaler Pfad)'):
      $('productionMode').value==='character'?t('Character Sheet / Quellbild (absoluter lokaler Pfad)'):t('Objektbild (absoluter lokaler Pfad)');
    $('universalReviewHeading').textContent=simple?t('02 — Asset-Liste überprüfen'):t('02 — Bauteil-Hierarchie überprüfen');
    $('universalReviewHelp').textContent=simple?t('Entferne unnötige Vorschläge oder ergänze fehlende Objekte.'):
      t('Core, Attachments und Strukturteile prüfen; bei Characters bleibt der Basiskörper geschützt.');
    $('sceneSuggest').textContent=simple?t('Assets erkennen'):t('KI-Bauteile erkennen');
    $('sceneVisionMessage').textContent=simple?t('Szenenobjekte lokal erkennen und als PNG freistellen.'):
      t('Erkennung nach Asset-Typ; die KI schlägt Core und Zubehör bzw. Gebäudeteile vor.');
    $('sceneName').placeholder=simple?'Steampunk Arena':$('productionMode').value==='character'?'Giant Flesh Monster':'Steampunk House';
    $('sceneSource').placeholder=simple?'C:\\Szenen\\arena.png':'C:\\Bilder\\Asset.png';
    if(simple){renderSceneDraft();if(page==='scenes')loadSceneStatus();}
    else{decRenderDraft();if(page==='scenes')decLoadStatus();}
    try{localStorage.setItem('assetfoundry-studio-mode',$('productionMode').value);}catch(_){/* optional */}
  }
  $('productionMode').onchange=e=>setStudioMode(e.target.value);
  let savedStudioMode='scene';
  try{savedStudioMode=localStorage.getItem('assetfoundry-studio-mode')||'scene';}catch(_){/* optional */}
  setStudioMode(savedStudioMode);

  setInterval(()=>{if(page==='optimizer')renderOptTimers();},1000);

  loadState();
  setInterval(loadState, 2600);
  setInterval(renderTimers, 1000);
  setInterval(renderSceneTimes, 1000);
})();
