(() => {
  'use strict';

  const MAX_BYTES = 64 * 1024 * 1024;
  const MAX_DURATION = 600;
  const POLL_INTERVAL = 1200;
  const JOB_ID_PATTERN = /^[0-9a-f]{32}$/i;
  const EXTENSIONS = new Set(['mp3', 'wav', 'flac', 'ogg', 'm4a', 'aac']);
  const $ = (id) => document.getElementById(id);
  const ui = {
    input: $('file-input'), choose: $('choose-file'), drop: $('drop-zone'), demo: $('demo-button'),
    clear: $('clear-file'), selected: $('selected-file'), fileName: $('file-name'), fileMeta: $('file-meta'),
    fileHint: $('file-hint'), demoNotice: $('demo-notice'), sourceBadge: $('source-badge'),
    analyze: $('analyze-button'), status: $('task-state'), message: $('task-message'),
    progress: $('task-progress'), percent: $('progress-value'), resume: $('resume-poll'),
    audio: $('audio-player'), playbackMessage: $('playback-message'), playbackTime: $('playback-time'),
    canvas: $('waveform'), waveEmpty: $('waveform-empty'), waveMiddle: $('waveform-middle'), waveEnd: $('waveform-end'),
    metricsEmpty: $('metrics-empty'), metricsContent: $('metrics-content'), metrics: $('metrics-grid'),
    localSummary: $('local-summary'), warningsSection: $('warnings-section'), warnings: $('warnings-list'),
    segmentsEmpty: $('segments-empty'), segmentsContent: $('segments-content'), segmentsCount: $('segments-count'),
    timeline: $('segment-timeline'), segmentList: $('segment-list'),
    insightGrid: $('segment-insight-grid'), comparisons: $('segment-comparisons'), comparisonList: $('segment-comparison-list'),
    pager: $('segment-pager'), pagePrev: $('segment-prev'), pageNext: $('segment-next'),
    pageStatus: $('segment-page-status'), detailHint: $('segment-detail-hint'),
    config: $('cloud-config'), provider: $('provider'), key: $('api-key'), model: $('model'),
    baseField: $('base-url-field'), base: $('base-url'), consent: $('consent'), review: $('review-button'),
    qwenHelp: $('qwen-help'), reviewProvenance: $('review-provenance'),
    saveProfile: $('save-profile'), restoreProfile: $('restore-profile'), forgetProfile: $('forget-profile'), profileStatus: $('profile-status'),
    reviewRequirements: $('review-requirements'), reviewError: $('review-error'),
    reviewEmpty: $('review-empty'), reviewContent: $('review-content'), reviewSummary: $('review-summary'),
    coverage: $('coverage-list'), dimensions: $('review-dimensions'), moments: $('review-moments'),
    limitations: $('review-limitations'), exportHTML: $('export-html'), exportText: $('export-text'), exportJSON: $('export-json'),
    exportStatus: $('export-status'), overview: $('completion-overview'), stopService: $('stop-service'),
    track: $('audio-track'), separationStatus: $('separation-status'), separationDetails: $('separation-details'),
    separationMethod: $('separation-method'), separationLimitations: $('separation-limitations'),
    stopPreview: $('stop-preview'), loopPreview: $('loop-preview'), previewStatus: $('preview-status'),
    energyChart: $('energy-chart'), pitchChart: $('pitch-chart'),
    tagsStatus: $('tags-status'), tagsMessage: $('tags-message'), tagsLabels: $('tags-labels'),
    tagsDetails: $('tags-details'), tagsProvenance: $('tags-provenance'), tagsSegments: $('tags-segments'), tagsLimitations: $('tags-limitations'),
    samplingSummary: $('sampling-summary'), samplingRanges: $('sampling-ranges'),
    sourcePicker: $('source-picker'), playerFilename: $('player-filename'),
    songOverview: $('song-overview'), overviewSource: $('overview-source'),
    studyEmpty: $('study-empty'), studyTopic: $('study-topic-content'),
    lessonSelect: $('lesson-select'), lessonSource: $('lesson-source'), lessonNote: $('lesson-note'), lessonContent: $('lesson-content'),
    autoReview: $('auto-review'), autoReviewStatus: $('auto-review-status')
  };
  const state = {
    version: 0, file: null, isDemo: false, objectURL: null, duration: null,
    jobId: null, result: null, busy: false, operation: null, progress: 0,
    reviewRevision: 0, reviewAttempt: null, autoReviewPending: null, autoReviewNotice: '',
    controller: null, pollTimer: null, probeCancel: null, pollFailures: 0,
    pollPaused: false, submissionUncertain: false, pendingSeek: null,
    serverAudio: null, activeEvidence: null, frame: null, segmentPage: 1,
    track: 'mix', sourceStems: [], lab: null, sourceVersion: 0, preview: null, previewTimer: null, previewLoadTimer: null,
    listened: new Set(), charts: [], stopped: false, view: 'overview', topic: 'melody', lessonIndex: 0
  };
  const cloudProfile = { saved: null, available: false, busy: false, message: '' };
  let evidenceElements = new Map();
  let evidencePages = new Map();
  const SEGMENT_PAGE_SIZE = 4;
  const downloadURLs = new Set();
  const number = (value) => typeof value === 'number' && Number.isFinite(value) ? value : null;
  const text = (value, fallback = '') => typeof value === 'string' ? value : fallback;
  const array = (value) => Array.isArray(value) ? value : [];
  const strings = (value) => array(value).filter((item) => typeof item === 'string');
  const object = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const evidenceId = (value) => typeof value === 'string' || number(value) !== null ? String(value) : '未标注';
  const current = (version) => state.version === version;

  function el(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }

  function formatTime(value) {
    if (number(value) === null || value < 0) return '--:--';
    const seconds = Math.floor(value);
    return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
  }

  function formatNumber(value, decimals = 1) {
    return number(value) === null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: decimals, minimumFractionDigits: decimals });
  }

  function rangeText(start, end) {
    return `${formatTime(start)} – ${formatTime(end)}`;
  }

  function duration() {
    return state.result?.duration ?? state.duration ?? 0;
  }

  function showMessage(message, tone = 'neutral', progress = null) {
    ui.message.textContent = message;
    ui.status.dataset.tone = tone;
    ui.status.setAttribute('aria-busy', String(state.busy && !state.pollPaused));
    ui.progress.hidden = !state.busy;
    ui.percent.hidden = !state.busy;
    if (number(progress) !== null) {
      state.progress = clamp(progress, 0, 100);
      ui.progress.value = state.progress;
      ui.percent.textContent = `${Math.round(state.progress)}%`;
    } else if (state.busy) {
      ui.progress.removeAttribute('value');
      ui.percent.textContent = '处理中';
    }
    ui.resume.hidden = !state.pollPaused;
  }

  function setReviewError(message = '') {
    ui.reviewError.textContent = message;
    ui.reviewError.hidden = !message;
  }

  function usesCompatibleAPI() {
    return ['qwen', 'openai'].includes(ui.provider.value);
  }

  function validBaseURL() {
    if (!usesCompatibleAPI()) return true;
    try {
      const url = new URL(ui.base.value.trim());
      return url.protocol === 'https:' && !url.username && !url.password && !url.hash && !url.search &&
        !/\/chat\/completions(?:\/|$)/i.test(decodeURIComponent(url.pathname));
    } catch {
      return false;
    }
  }

  function matchesSavedProfile() {
    const saved = cloudProfile.saved;
    return saved && saved.provider === ui.provider.value && (!usesCompatibleAPI() ||
      saved.base_url.trim().replace(/\/+$/, '') === ui.base.value.trim().replace(/\/+$/, ''));
  }

  function autoReviewProfile() {
    const saved = cloudProfile.saved;
    return ui.autoReview.checked && !state.isDemo && !cloudProfile.busy && matchesSavedProfile() &&
      saved.model === ui.model.value.trim() && !ui.key.value.trim() && validBaseURL() ? saved : null;
  }

  function cancelAutomaticReview() {
    if (state.autoReviewPending) state.autoReviewNotice = '本次待提交的自动云评已取消，不会因重新开启开关或恢复配置而补发。';
    state.autoReviewPending = null;
  }

  function syncAutoReview() {
    ui.autoReview.disabled = state.stopped;
    ui.autoReviewStatus.textContent = !ui.autoReview.checked ? '已关闭自动云评；仍可在云端配置中手动提交。'
      : state.isDemo ? '合成演示只做本地分析，不自动调用云端。'
        : state.autoReviewNotice || (state.autoReviewPending ? '本地分析完成后将自动评价采样片段；现在关闭可取消尚未提交的云评。'
          : state.result ? '已有结果不会自动补发；自动云评仅在新一首歌曲的基础分析完成后触发。'
            : autoReviewProfile() ? `已就绪 · 使用已保存的 ${cloudProfile.saved.provider} / ${cloudProfile.saved.model}，每首最多一次自动请求。`
              : '尚无匹配的已保存配置。本次只做本地分析；请在“可选云端听辨”中保存配置后再分析新歌。');
  }

  function syncControls() {
    const hasResult = Boolean(state.result);
    const blocked = state.busy || state.submissionUncertain || cloudProfile.busy;
    syncAutoReview();
    state.lab?.sync();
    if (state.stopped) {
      for (const control of [ui.choose, ui.demo, ui.analyze, ui.review, ui.exportHTML, ui.exportText, ui.exportJSON, ui.saveProfile, ui.restoreProfile, ui.forgetProfile, ui.track, ui.key, ui.model, ui.base, ui.provider, ui.consent]) {
        control.disabled = true;
      }
      ui.stopService.disabled = true;
      ui.stopService.textContent = '服务已停止';
      return;
    }
    ui.analyze.disabled = !state.file || blocked || hasResult;
    ui.analyze.textContent = state.busy && state.operation === 'analysis' ? '正在基础分析…' : hasResult ? '基础分析已完成' : autoReviewProfile() ? '开始分析并云评' : '开始基础分析';
    ui.demo.disabled = state.busy;
    ui.demo.textContent = state.operation === 'demo' ? '正在获取演示音频…' : '试用合成演示音频 ↗';
    const hasKey = Boolean(ui.key.value.trim() || matchesSavedProfile());
    const reviewConfigured = hasKey && ui.model.value.trim() && ui.consent.checked && validBaseURL();
    ui.review.disabled = !hasResult || !state.jobId || blocked || !reviewConfigured;
    ui.review.textContent = state.busy && state.operation === 'review' ? '正在评价采样片段…' : state.result?.review ? '重新评价采样片段 ↗' : '评价采样片段 ↗';
    for (const control of [ui.provider, ui.key, ui.model, ui.base, ui.consent]) {
      control.disabled = cloudProfile.busy || (state.busy && state.operation === 'review');
    }
    ui.saveProfile.disabled = blocked || !cloudProfile.available || !ui.key.value.trim() || !ui.model.value.trim() || !validBaseURL();
    ui.restoreProfile.hidden = !cloudProfile.saved;
    ui.forgetProfile.hidden = !cloudProfile.available;
    ui.restoreProfile.disabled = blocked;
    ui.forgetProfile.disabled = blocked;
    ui.key.placeholder = matchesSavedProfile() ? '已保存；留空即可使用，输入新值则仅用于本次' : '输入你的 API Key';
    ui.profileStatus.textContent = cloudProfile.message || (cloudProfile.saved
      ? matchesSavedProfile() ? '已保存到 Windows；密钥不会回填页面，可直接用于当前服务。' : '已有保存配置，但与当前服务或地址不同；不会自动转用密钥。'
      : cloudProfile.available ? '尚未保存。点击保存后可跨页面、跨重启使用；只保留一组配置，再次保存会替换。' : '此系统无法使用 Windows 保存功能，仍可填写单次密钥。');
    ui.baseField.hidden = !usesCompatibleAPI();
    ui.base.required = usesCompatibleAPI();
    ui.qwenHelp.hidden = ui.provider.value !== 'qwen';
    ui.exportHTML.disabled = !hasResult;
    ui.exportText.disabled = !hasResult;
    ui.exportJSON.disabled = !hasResult;
    if (state.submissionUncertain) {
      ui.reviewRequirements.textContent = state.jobId && state.operation === 'review'
        ? '云端提交状态未确认。请恢复查询已有任务，不要重复提交。'
        : '提交状态未确认。为避免重复任务，请勿再次提交；可重新选择文件开始。';
    } else if (state.busy) {
      ui.reviewRequirements.textContent = state.pollPaused ? '状态查询已暂停。请恢复查询，勿重新提交任务。' : '请等待当前任务结束；基础分析与云端评价不会重复提交。';
    } else if (!hasResult) {
      ui.reviewRequirements.textContent = '先完成基础分析。自动云评使用已保存配置；手动提交需单独勾选本次授权。';
    } else if (!reviewConfigured) {
      ui.reviewRequirements.textContent = usesCompatibleAPI() && !validBaseURL()
        ? '请从订阅平台复制合法的公网 HTTPS Base URL，不含 /chat/completions、账号、密码、查询参数或锚点，并确认工作空间 ID 与区域匹配。'
        : '展开配置，填写 API Key 与模型，并勾选本次音频发送同意。';
    } else {
      ui.reviewRequirements.textContent = '手动评价已就绪。点击上方按钮会发起一次付费请求；自动模式仅用于新歌曲的分析流程。';
    }
    ui.loopPreview.disabled = !hasResult;
    ui.track.disabled = !state.file;
    syncWorkflow();
  }

  function syncWorkflow() {
    const result = state.result;
    const reviewing = state.busy && state.operation === 'review';
    const analyzing = state.busy && state.operation === 'analysis';
    ui.playerFilename.textContent = result?.filename || state.file?.name || '尚未选择音频';
    if (result) {
      const stems = result.separation?.status === 'ready' ? result.separation.stems.filter((stem) => safeAudioURL(stem.audio_url, stem.id)).length : 0;
      const tags = result.music_tags?.status === 'ready' ? '模型标签已返回（非确认事实）' : '模型标签不可用';
      ui.overview.textContent = `${reviewing ? '云端听辨中，请勿重复提交' : '本地分析完成'} · ${result.segments.length} 条时间证据 · ${stems} 条成分音轨 · ${tags}。${result.review ? '听辨练习室已引用现有云评，仅限采样片段。' : '听辨练习室提供本地回听练习，云评可跳过。'}`;
    } else {
      ui.overview.textContent = analyzing ? state.autoReviewPending ? '正在建立本地证据；完成后将按已开启的自动模式评价采样片段。' : '正在建立本地证据；本次未安排自动云评。' : state.file ? '音频已选择。开始基础分析，也可先在回听台试听。' : '选择一个文件，先建立可回听的证据。';
    }
  }

  // A generation token protects every asynchronous boundary, including metadata and fetch.
  // Aborting here stops this page's work; the API offers no server-side cancellation endpoint.
  function resetSession() {
    state.version += 1;
    stopPreview('', { resetLoop: true, restoreFocus: false });
    state.sourceVersion += 1;
    state.track = 'mix';
    state.sourceStems = [];
    for (const option of [...(ui.track.options || [])]) if (['vocals', 'drums', 'bass', 'other'].includes(option.value)) option.remove();
    ui.track.value = 'mix';
    state.listened.clear();
    for (const details of [ui.tagsDetails, ui.separationDetails]) details.open = false;
    state.controller?.abort();
    state.controller = null;
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
    state.probeCancel?.();
    state.probeCancel = null;
    state.file = null;
    state.result = null;
    state.jobId = null;
    state.reviewRevision = 0;
    state.reviewAttempt = null;
    state.autoReviewPending = null;
    state.autoReviewNotice = '';
    state.isDemo = false;
    state.duration = null;
    state.busy = false;
    state.operation = null;
    state.progress = 0;
    state.pollFailures = 0;
    state.pollPaused = false;
    state.submissionUncertain = false;
    state.pendingSeek = null;
    state.serverAudio = null;
    state.activeEvidence = null;
    state.lessonIndex = 0;
    ui.sourcePicker.open = true;
    switchView('overview');
    ui.audio.pause();
    ui.audio.removeAttribute('src');
    ui.audio.load();
    if (state.objectURL) URL.revokeObjectURL(state.objectURL);
    state.objectURL = null;
    ui.input.value = '';
    ui.consent.checked = false;
    ui.selected.hidden = true;
    ui.fileHint.hidden = true;
    ui.demoNotice.hidden = true;
    ui.sourceBadge.textContent = '等待音频';
    ui.playbackMessage.textContent = '选择文件后可播放；部分格式需等待后端提供可播放音频。';
    ui.exportStatus.textContent = '';
    state.lab?.reset();
    setReviewError();
    renderResults();
    syncControls();
    return state.version;
  }

  function validateFile(file) {
    if (!file || file.size === 0) return '文件为空，请选择包含音频内容的文件。';
    const extension = file.name.split('.').pop().toLowerCase();
    if (!EXTENSIONS.has(extension)) return '不支持此文件格式。请选择 MP3、WAV、FLAC、OGG、M4A 或 AAC 文件。';
    if (file.size > MAX_BYTES) return '文件超过 64 MiB，请选择更小的音频文件。';
    return '';
  }

  function probeDuration(url) {
    return new Promise((resolve) => {
      const probe = new Audio();
      let completed = false;
      let timer;
      const finish = (value) => {
        if (completed) return;
        completed = true;
        clearTimeout(timer);
        probe.removeEventListener('loadedmetadata', onMetadata);
        probe.removeEventListener('error', onError);
        probe.removeAttribute('src');
        probe.load();
        if (state.probeCancel === cancel) state.probeCancel = null;
        resolve(value);
      };
      const onMetadata = () => finish(number(probe.duration));
      const onError = () => finish(null);
      const cancel = () => finish(null);
      state.probeCancel = cancel;
      probe.preload = 'metadata';
      probe.addEventListener('loadedmetadata', onMetadata);
      probe.addEventListener('error', onError);
      timer = setTimeout(() => finish(null), 6000);
      probe.src = url;
    });
  }

  async function selectFile(file, isDemo = false) {
    if (state.lab && !state.lab.canLeave()) return false;
    const version = resetSession();
    forgetJobInURL();
    const problem = validateFile(file);
    if (problem) {
      showMessage(problem, 'error');
      return false;
    }
    state.file = file;
    state.isDemo = isDemo;
    state.busy = true;
    state.operation = 'metadata';
    try {
      state.objectURL = URL.createObjectURL(file);
      ui.selected.hidden = false;
      ui.fileName.textContent = file.name;
      ui.fileMeta.textContent = `${formatNumber(file.size / (1024 * 1024), 2)} MiB · 正在读取时长`;
      ui.demoNotice.hidden = !isDemo;
      ui.sourceBadge.textContent = isDemo ? '合成测试音频' : '已选择文件';
      showMessage('正在读取音频信息…', 'busy');
      syncControls();
      const seconds = await probeDuration(state.objectURL);
      if (!current(version)) return false;
      if (seconds !== null && (seconds <= 0 || seconds > MAX_DURATION)) {
        resetSession();
        showMessage(seconds > MAX_DURATION ? '音频超过 10 分钟，请截取较短片段后再试。' : '音频时长无效，请选择其他文件。', 'error');
        return false;
      }
      state.duration = seconds;
      state.busy = false;
      state.operation = null;
      ui.fileMeta.textContent = `${formatNumber(file.size / (1024 * 1024), 2)} MiB · ${seconds === null ? '时长待服务端校验' : formatTime(seconds)}`;
      ui.fileHint.hidden = seconds !== null;
      ui.fileHint.textContent = '浏览器未能读取此格式的时长。可提交给后端解码；后端仍须校验最长 10 分钟的限制。';
      setAudioSource(state.objectURL, '音频已就绪，可在回听台播放。');
      showMessage(isDemo ? '合成测试音频已就绪，正在进入基础分析。' : '音频已就绪。可以先回听，或开始基础分析。');
      syncControls();
      updatePlayback();
      return true;
    } catch {
      if (!current(version)) return false;
      resetSession();
      showMessage('浏览器无法读取这个文件，请重新选择。', 'error');
      return false;
    }
  }

  class RequestError extends Error {
    constructor(message, kind, status = 0) {
      super(message);
      this.name = 'RequestError';
      this.kind = kind;
      this.status = status;
    }
  }

  function detailMessage(payload) {
    if (typeof payload?.detail === 'string') return payload.detail;
    if (Array.isArray(payload?.detail)) return payload.detail.map((item) => text(item?.msg)).filter(Boolean).join('；');
    return '';
  }

  async function request(path, options, version, asBlob = false, secret = '') {
    const controller = new AbortController();
    state.controller = controller;
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, options.method === 'POST' ? 90000 : 30000);
    try {
      const response = await fetch(path, { ...options, signal: controller.signal, credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
      if (!response.ok) {
        let payload = null;
        try { payload = await response.json(); } catch { /* A proxy can return non-JSON errors. */ }
        let message = detailMessage(payload) || `请求失败（HTTP ${response.status}），请稍后重试。`;
        if (secret) message = message.split(secret).join('[密钥已隐藏]');
        throw new RequestError(message, 'http', response.status);
      }
      if (asBlob) return await response.blob();
      try { return await response.json(); } catch { throw new RequestError('服务返回了无法读取的数据，请检查后端接口。', 'protocol'); }
    } catch (error) {
      if (!current(version)) throw error;
      if (error instanceof RequestError) throw error;
      throw new RequestError(timedOut ? '请求超时，请检查服务状态。' : '无法连接服务，请检查网络与后端是否可用。', timedOut ? 'timeout' : 'network');
    } finally {
      clearTimeout(timer);
      if (state.controller === controller) state.controller = null;
    }
  }

  async function loadDemo() {
    if (state.busy || (state.lab && !state.lab.canLeave())) return;
    const version = resetSession();
    state.busy = true;
    state.operation = 'demo';
    syncControls();
    showMessage('正在从本应用获取合成测试音频…', 'busy');
    try {
      const blob = await request('/api/demo', { method: 'GET' }, version, true);
      if (!current(version)) return;
      const file = new File([blob], 'songscope-demo.wav', { type: 'audio/wav' });
      const selected = await selectFile(file, true);
      if (selected) await startAnalysis();
    } catch (error) {
      if (!current(version)) return;
      state.busy = false;
      state.operation = null;
      showMessage(`演示音频获取失败：${error.message}`, 'error');
      syncControls();
    }
  }

  function jobIdFrom(payload) {
    const id = payload?.job_id;
    if ((typeof id !== 'string' && number(id) === null) || !String(id).trim()) {
      throw new RequestError('服务未返回有效的 job_id，无法确认任务状态。', 'protocol');
    }
    return String(id);
  }

  function rememberJobInURL(jobId) {
    const url = new URL(window.location.href);
    url.searchParams.set('job', jobId);
    history.replaceState(null, '', url.href);
  }

  function forgetJobInURL() {
    const url = new URL(window.location.href);
    url.searchParams.delete('job');
    history.replaceState(null, '', url.href);
  }

  function submissionFailed(error, operation) {
    state.busy = false;
    state.operation = null;
    if (operation === 'analysis') cancelAutomaticReview();
    // Do not automatically retry a POST: a timeout or 5xx may follow an accepted job.
    state.submissionUncertain = error.kind !== 'http' || error.status >= 500;
    if (operation === 'review' && state.submissionUncertain && state.jobId) {
      state.busy = true;
      state.operation = 'review';
      setReviewError('云端提交响应未确认，本地结果仍然保留；查询已有任务不会再次扣费。');
      pausePolling(error.message);
      return;
    }
    const suffix = state.submissionUncertain ? ' 提交状态未确认，已锁定再次提交以避免重复任务；如需重新开始，请重新选择文件。' : '';
    showMessage(`${operation === 'review' ? '云端请求失败' : '分析提交失败'}：${error.message}${suffix}`, 'error');
    if (operation === 'review') setReviewError(`云端评价未完成，本地结果仍然保留。${error.message}`);
    syncControls();
  }

  async function recoverFromQuery() {
    const jobId = new URLSearchParams(window.location.search).get('job');
    if (!jobId || !JOB_ID_PATTERN.test(jobId)) return;
    const version = state.version;
    state.busy = true;
    state.operation = 'recovery';
    state.jobId = jobId;
    syncControls();
    showMessage('正在恢复之前完成的分析…', 'busy');
    try {
      const job = await request(`/api/jobs/${encodeURIComponent(jobId)}`, { method: 'GET' }, version);
      if (!current(version)) return;
      if (!object(job) || String(job.id) !== jobId) {
        throw new RequestError('任务响应格式或任务 ID 不匹配。', 'protocol');
      }
      if (job.status === 'failed') {
        throw new RequestError(text(job.error, '该任务未完成。'), 'http', 409);
      }
      if (job.status !== 'ready' || !object(job.result)) {
        throw new RequestError('该任务尚未完成，暂时不能恢复；请等待分析结束后重试。', 'http', 409);
      }
      const result = normalizeResult(job.result);
      state.result = result;
      state.duration = result.duration;
      state.file = { name: result.filename, size: 0 };
      state.isDemo = result.filename === 'songscope-demo.wav';
      state.reviewRevision = number(job.review_revision) || 0;
      state.busy = false;
      state.operation = null;
      ui.selected.hidden = false;
      ui.fileName.textContent = result.filename;
      ui.fileMeta.textContent = `${formatTime(result.duration)} · ${formatNumber(result.sample_rate, 0)} Hz`;
      ui.demoNotice.hidden = !state.isDemo;
      ui.fileHint.hidden = true;
      ui.sourceBadge.textContent = state.isDemo ? '合成测试 · 已分析' : '分析完成';
      renderResults();
      useServerAudio(result.audio_url);
      if (text(job.review_error)) setReviewError(`云端评价未完成，本地结果仍然保留。${job.review_error}`);
      showMessage('已恢复一个完成的分析，可直接查看或导出；云端评价只覆盖实际采样区间。', 'success', 100);
      syncControls();
    } catch (error) {
      if (!current(version)) return;
      state.busy = false;
      state.operation = null;
      state.jobId = null;
      if (error.status === 404) forgetJobInURL();
      showMessage(`无法恢复该任务：${error.message}`, 'error');
      syncControls();
    }
  }

  async function startAnalysis() {
    if (!state.file || state.busy || state.result || state.submissionUncertain || state.stopped || cloudProfile.busy) return;
    const version = state.version;
    state.autoReviewPending = autoReviewProfile();
    state.autoReviewNotice = '';
    state.busy = true;
    state.operation = 'analysis';
    state.pollPaused = false;
    state.pollFailures = 0;
    setReviewError();
    syncControls();
    showMessage('正在上传音频并创建分析任务…', 'busy');
    const form = new FormData();
    form.append('file', state.file, state.file.name);
    try {
      const response = await request('/api/analyze', { method: 'POST', body: form }, version);
      if (!current(version)) return;
      state.jobId = jobIdFrom(response);
      rememberJobInURL(state.jobId);
      showMessage('已提交，等待本地分析任务…', 'busy', 0);
      schedulePoll(version);
    } catch (error) {
      if (current(version)) submissionFailed(error, 'analysis');
    }
  }

  function restoreCloudProfile() {
    if (!cloudProfile.saved) return;
    cancelAutomaticReview();
    ui.provider.value = cloudProfile.saved.provider;
    ui.model.value = cloudProfile.saved.model;
    ui.base.value = cloudProfile.saved.base_url;
    ui.key.value = '';
    ui.consent.checked = false;
    cloudProfile.message = '';
    syncControls();
  }

  async function manageCloudProfile(method) {
    if (cloudProfile.busy || (state.busy && state.operation === 'review')) return;
    const payload = method === 'POST' ? {
      provider: ui.provider.value, model: ui.model.value.trim(), api_key: ui.key.value.trim(),
      ...(usesCompatibleAPI() ? { base_url: ui.base.value.trim() } : {})
    } : null;
    if (method !== 'GET') {
      cancelAutomaticReview();
      ui.consent.checked = false;
    }
    cloudProfile.busy = true;
    cloudProfile.message = method === 'POST' ? '正在保存到 Windows…' : method === 'DELETE' ? '正在删除保存的凭据…' : '正在检查 Windows 保存状态…';
    syncControls();
    try {
      const response = await fetch('/api/cloud-profile', {
        method, credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(30000),
        ...(payload ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) } : {})
      });
      const data = await response.json();
      if (!response.ok) throw new RequestError(detailMessage(data) || '配置操作失败，请检查服务。', 'http', response.status);
      const profile = data.profile;
      if (typeof data.available !== 'boolean' || typeof data.saved !== 'boolean' ||
          (data.saved && (!object(profile) || !['qwen', 'openai', 'gemini'].includes(profile.provider) ||
           typeof profile.model !== 'string' || typeof profile.base_url !== 'string'))) {
        throw new Error('无法读取保存状态。');
      }
      cloudProfile.available = data.available;
      cloudProfile.saved = data.saved ? { provider: profile.provider, model: profile.model, base_url: profile.base_url } : null;
      cloudProfile.message = '';
      if (cloudProfile.saved) restoreCloudProfile();
      if (method === 'DELETE') {
        ui.key.value = '';
        ui.consent.checked = false;
        cloudProfile.message = '已删除 Windows 中保存的配置与密钥；不会撤销已经提交的评价。';
      }
    } catch (error) {
      if (method === 'GET' && error.status === 503) cloudProfile.available = true;
      let message = error instanceof RequestError ? error.message : '无法确认配置操作结果，请检查服务；未自动重试或使用明文保存。';
      if (payload?.api_key) message = message.split(payload.api_key).join('[密钥已隐藏]');
      cloudProfile.message = message;
    } finally {
      if (payload) payload.api_key = '';
      cloudProfile.busy = false;
      syncControls();
    }
  }

  async function startReview(automatic = false) {
    const pending = state.autoReviewPending;
    state.autoReviewPending = null;
    syncControls();
    if (automatic) {
      if (!pending) return;
      if (pending !== autoReviewProfile() || !state.result || !state.jobId || state.result.review || state.reviewRevision !== 0 ||
          state.busy || state.submissionUncertain || state.stopped) {
        state.autoReviewNotice = '自动云评已跳过：配置或任务状态已变化，不会自动补发。';
        syncControls();
        return;
      }
      state.autoReviewNotice = '已触发本曲的自动云评；失败不会自动重试，可在云端配置中手动重试。';
    } else if (ui.review.disabled) return;
    const version = state.version;
    const secret = automatic ? '' : ui.key.value.trim();
    const payload = {
      provider: ui.provider.value,
      ...(secret ? { api_key: secret } : { use_saved_key: true }),
      model: ui.model.value.trim(),
      consent: true
    };
    if (usesCompatibleAPI()) payload.base_url = ui.base.value.trim();
    state.busy = true;
    state.operation = 'review';
    state.reviewAttempt = state.reviewRevision + 1;
    state.pollPaused = false;
    state.pollFailures = 0;
    setReviewError();
    syncControls();
    showMessage('正在创建云端采样评价任务，本地结果将保留…', 'busy');
    ui.key.value = '';
    // Keys are never placed in state, storage, URLs, logging, or export data.
    try {
      const response = await request(`/api/review/${encodeURIComponent(state.jobId)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      }, version, false, secret);
      if (!current(version)) return;
      state.jobId = jobIdFrom(response);
      showMessage('云端任务已提交，等待采样评价…', 'busy', 0);
      schedulePoll(version);
    } catch (error) {
      if (current(version)) submissionFailed(error, 'review');
    } finally {
      payload.api_key = '';
    }
  }

  function schedulePoll(version) {
    clearTimeout(state.pollTimer);
    if (!current(version) || !state.busy || state.pollPaused) return;
    state.pollTimer = setTimeout(() => pollJob(version), POLL_INTERVAL);
  }

  function pausePolling(message) {
    state.pollPaused = true;
    showMessage(`${message} 已暂停查询，现有结果保留。请恢复状态查询，不要重新提交。`, 'error');
    syncControls();
  }

  async function pollJob(version) {
    if (!current(version) || !state.jobId || !state.busy || state.pollPaused) return;
    const pollingOperation = state.operation;
    const pollingAttempt = state.reviewAttempt;
    try {
      const job = await request(`/api/jobs/${encodeURIComponent(state.jobId)}`, { method: 'GET' }, version);
      if (!current(version) || state.operation !== pollingOperation || state.reviewAttempt !== pollingAttempt) return;
      if (!object(job) || !['queued', 'analyzing', 'ready', 'reviewing', 'failed'].includes(job.status) || String(job.id) !== state.jobId) {
        throw new RequestError('任务响应格式或任务 ID 不匹配。', 'protocol');
      }
      if (state.operation === 'review' && state.submissionUncertain && job.review_revision < state.reviewAttempt) {
        pausePolling('服务端尚未确认本次评价，不能把上一轮结果当作本次结果。稍后可再次恢复查询。');
        return;
      }
      state.reviewRevision = job.review_revision;
      state.submissionUncertain = false;
      state.pollFailures = 0;
      const progress = number(job.progress) === null ? state.progress : clamp(job.progress, 0, 100);
      if (job.status === 'failed') {
        const operation = state.operation;
        cancelAutomaticReview();
        state.busy = false;
        state.operation = null;
        const message = text(job.error, '任务未能完成，请检查音频或服务配置。');
        showMessage(`任务失败：${message}`, 'error');
        if (operation === 'review') setReviewError(`云端评价失败，本地结果仍然保留。${text(job.review_error) || message}`);
        syncControls();
        return;
      }
      if (job.status === 'ready' && job.result !== null && job.result !== undefined) {
        const result = normalizeResult(job.result);
        state.result = result;
        state.duration = result.duration;
        const operation = state.operation;
        state.busy = false;
        state.operation = null;
        state.pollPaused = false;
        renderResults();
        useServerAudio(result.audio_url);
        if (text(job.review_error)) {
          setReviewError(`云端评价未完成，本地结果仍然保留。${job.review_error}`);
          showMessage('基础分析可用；云端评价失败，可调整配置后再次尝试。', 'error');
        } else if (operation === 'review' && !result.review) {
          setReviewError('任务已返回，但没有云端评价内容。本地分析仍然可用。');
          showMessage('未获得云端评价，本地结果已保留。', 'error');
        } else {
          setReviewError();
          showMessage(operation === 'review' ? '采样评价已完成。请结合实际覆盖区间阅读，不代表已听完整首。' : '基础分析完成。点击波形或证据时间回听，也可选择云端采样评价。', 'success', 100);
        }
        ui.sourceBadge.textContent = state.isDemo ? '合成测试 · 已分析' : '分析完成';
        ui.fileMeta.textContent = `${formatNumber(state.file.size / (1024 * 1024), 2)} MiB · ${formatTime(result.duration)} · ${formatNumber(result.sample_rate, 0)} Hz`;
        ui.fileHint.hidden = true;
        syncControls();
        if (operation === 'analysis' && !text(job.review_error)) await startReview(true);
        return;
      }
      const labels = { queued: '任务排队中', analyzing: '正在分析声音信号', reviewing: '正在评价采样片段', ready: '等待完整结果' };
      showMessage(text(job.stage) || labels[job.status], 'busy', progress);
      schedulePoll(version);
    } catch (error) {
      if (!current(version) || state.operation !== pollingOperation || state.reviewAttempt !== pollingAttempt) return;
      state.pollFailures += 1;
      if (error.kind === 'protocol' || state.pollFailures >= 3) {
        pausePolling(error.message);
      } else {
        showMessage(`${error.message} 将继续查询（${state.pollFailures}/3），不会重新提交任务。`, 'busy', state.progress);
        schedulePoll(version);
      }
    }
  }

  // Explicitly whitelist response fields. Extra API fields, credentials, and request
  // configuration can never accidentally enter a downloadable report.
  function normalizeResult(raw) {
    if (!object(raw) || number(raw.duration) === null || raw.duration <= 0 || raw.duration > MAX_DURATION) {
      throw new RequestError('分析结果缺少有效时长，或超过 10 分钟限制。', 'protocol');
    }
    const m = object(raw.metrics) ? raw.metrics : {};
    const review = object(raw.review) ? {
      summary: text(raw.review.summary),
      dimensions: array(raw.review.dimensions).filter(object).map((item) => ({
        name: text(item.name, '未命名维度'), assessment: text(item.assessment),
        evidence_ids: array(item.evidence_ids).map(evidenceId).filter((id) => id !== '未标注'),
        certainty: ['较确定', '存疑'].includes(item.certainty) ? item.certainty : '存疑'
      })),
      moments: array(raw.review.moments).filter(object).map((item) => ({
        start: number(item.start), end: number(item.end), observation: text(item.observation), interpretation: text(item.interpretation),
        dimension: text(item.dimension), concept: text(item.concept)
      })),
      limitations: strings(raw.review.limitations),
      provider: text(raw.review.provider), model: text(raw.review.model)
    } : null;
    return {
      filename: text(raw.filename, state.file?.name || '未命名音频'), duration: raw.duration,
      sample_rate: number(raw.sample_rate),
      metrics: {
        bpm: number(m.bpm), bpm_note: text(m.bpm_note), key_candidate: text(m.key_candidate) || null,
        key_note: text(m.key_note), dynamic_range_db: number(m.dynamic_range_db),
        peak_dbfs: number(m.peak_dbfs), rms_dbfs: number(m.rms_dbfs), brightness_hz: number(m.brightness_hz)
      },
      waveform: array(raw.waveform).map((value) => number(value) === null ? 0 : clamp(value, 0, 1)),
      // Keep explicit missing samples: filtering them out would bridge chart gaps.
      energy: array(raw.energy).map((item) => ({ time: number(item?.time), db: number(item?.db) })),
      pitch_contour: array(raw.pitch_contour).map((item) => ({ time: number(item?.time), midi: number(item?.midi) })),
      segments: array(raw.segments).filter(object).map((item) => ({
        id: evidenceId(item.id), start: number(item.start), end: number(item.end),
        energy_db: number(item.energy_db), brightness_hz: number(item.brightness_hz),
        onsets_per_second: number(item.onsets_per_second), pitch_midi: number(item.pitch_midi),
        pitch_span_semitones: number(item.pitch_span_semitones), melody_direction: text(item.melody_direction, '数据不足'),
        similar_segment: text(item.similar_segment) || null, similarity: number(item.similarity),
        similarity_label: text(item.similarity_label),
        observations: strings(item.observations)
      })),
      local_summary: strings(raw.local_summary), warnings: strings(raw.warnings), review,
      coverage: normalizeRanges(raw.coverage),
      sampling_plan: normalizeRanges(raw.sampling_plan),
      separation: object(raw.separation) ? {
        status: raw.separation.status === 'ready' ? 'ready' : 'failed',
        method: text(raw.separation.method), sample_rate: number(raw.separation.sample_rate),
        stems: array(raw.separation.stems).filter((item) => object(item) && ['harmonic', 'percussive'].includes(item.id)).map((item) => ({
          id: item.id, label: text(item.label), audio_url: text(item.audio_url)
        })).filter((item, index, items) => items.findIndex((other) => other.id === item.id) === index),
        limitations: strings(raw.separation.limitations), message: text(raw.separation.message)
      } : null,
      music_tags: object(raw.music_tags) ? {
        status: ['ready', 'unavailable', 'failed'].includes(raw.music_tags.status) ? raw.music_tags.status : 'unavailable',
        model: text(raw.music_tags.model), source: text(raw.music_tags.source), license: text(raw.music_tags.license),
        message: text(raw.music_tags.message), labels: normalizeLabels(raw.music_tags.labels),
        segments: array(raw.music_tags.segments).filter(object).map((item) => ({
          start: number(item.start), end: number(item.end), labels: normalizeLabels(item.labels)
        })),
        limitations: strings(raw.music_tags.limitations)
      } : null,
      audio_url: text(raw.audio_url)
    };
  }

  function normalizeRanges(value) {
    return array(value).filter(object).map((item) => ({ start: number(item.start), end: number(item.end) }));
  }

  function normalizeLabels(value) {
    return array(value).filter(object).map((item) => ({ label: text(item.label, '未命名标签'), score: number(item.score) }));
  }

  function listInto(target, items, emptyText) {
    target.replaceChildren();
    for (const item of items.length ? items : [emptyText]) target.append(el('li', '', item));
  }

  function renderResults() {
    const result = state.result;
    ui.metricsEmpty.hidden = Boolean(result);
    ui.metricsContent.hidden = !result;
    ui.segmentsEmpty.hidden = Boolean(result?.segments.length);
    ui.segmentsContent.hidden = !result?.segments.length;
    ui.segmentsEmpty.textContent = result ? '后端未返回时间段证据。不会据此补造段落或观测。' : '分析完成后，时间线与对应观测将出现在这里。';
    ui.segmentsCount.textContent = result ? `${result.segments.length} 个时间片段` : '尚无片段';
    ui.metrics.replaceChildren();
    ui.localSummary.replaceChildren();
    ui.warnings.replaceChildren();
    ui.warningsSection.hidden = true;
    ui.timeline.replaceChildren();
    ui.segmentList.replaceChildren();
    ui.insightGrid.replaceChildren();
    ui.comparisonList.replaceChildren();
    ui.comparisons.hidden = true;
    ui.pager.hidden = true;
    ui.detailHint.textContent = '';
    state.segmentPage = 1;
    evidenceElements = new Map();
    evidencePages = new Map();
    if (result) {
      renderMetrics(result);
      listInto(ui.localSummary, result.local_summary, '后端未提供信号摘要。请结合数值与原音频阅读。');
      ui.warningsSection.hidden = !result.warnings.length;
      listInto(ui.warnings, result.warnings, '');
      renderSegments(result);
    }
    state.charts = [];
    renderSignalChart(ui.energyChart, result?.energy || [], 'db', '电平走势', 'dB · 非 LUFS');
    renderSignalChart(ui.pitchChart, result?.pitch_contour || [], 'midi', '主导音高代理', 'MIDI · 非主旋律');
    renderSeparation(result);
    renderTags(result);
    renderSamplingPlan(result);
    renderReview(result);
    renderStudy();
    ui.sourcePicker.open = !result;
    syncPreviewControls();
    updatePlayback();
  }

  function renderMetrics(result) {
    const m = result.metrics;
    const values = [
      ['节拍候选', formatNumber(m.bpm, 0), 'BPM', m.bpm_note || '估计值，可能出现倍速或半速'],
      ['调性候选', m.key_candidate || '—', '', m.key_note || '信号候选，不等于确定调性'],
      ['活跃帧电平跨度', formatNumber(m.dynamic_range_db), 'dB', '活跃帧 P95−P10，非 LRA'],
      ['音色重心', formatNumber(m.brightness_hz, 0), 'Hz', '频谱重心，不识别乐器'],
      ['峰值电平', formatNumber(m.peak_dbfs), 'dBFS', '相对数字满刻度'],
      ['均方根电平', formatNumber(m.rms_dbfs), 'dBFS', 'RMS，不是感知响度 LUFS'],
      ['音频时长', formatTime(result.duration), '', '本地分析音频的时长'],
      ['采样率', formatNumber(result.sample_rate, 0), 'Hz', '分析结果返回的采样率']
    ];
    for (const [index, [label, value, unit, note]] of values.entries()) {
      const item = el('div', 'metric');
      const dd = el('dd', index === 1 ? 'is-text' : '', value);
      if (unit && value !== '—') dd.append(el('span', 'metric-unit', unit));
      dd.append(el('p', 'metric-note', note));
      item.append(el('dt', '', label), dd);
      ui.metrics.append(item);
    }
  }

  function svgElement(tag, attributes = {}) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
    return node;
  }

  function renderSignalChart(target, samples, key, title, unit) {
    target.replaceChildren();
    const heading = el('div', 'subsection-heading');
    heading.append(el('h3', '', title), el('span', 'meta-label', unit));
    target.append(heading);
    const valid = (point) => number(point.time) !== null && point.time >= 0 && point.time <= duration() && number(point[key]) !== null;
    const points = samples.filter(valid);
    if (!points.length) {
      target.append(el('p', 'chart-empty', `没有可绘制的${title}数据；不补造曲线。`));
      return;
    }
    let min = Infinity;
    let max = -Infinity;
    for (const point of points) { min = Math.min(min, point[key]); max = Math.max(max, point[key]); }
    const bounds = el('div', 'chart-bounds');
    bounds.append(el('span', '', `低 ${formatNumber(min)}`), el('span', '', `高 ${formatNumber(max)}`));
    target.append(bounds);
    const padding = Math.max((max - min) * 0.1, 1);
    min -= padding;
    max += padding;
    const typicalInterval = Math.max(0.5, duration() / 600);
    const runs = [];
    let run = [];
    let previous = null;
    for (const point of samples) {
      if (!valid(point)) { if (run.length) runs.push(run); run = []; previous = null; continue; }
      if (previous && (point.time <= previous.time || point.time - previous.time > typicalInterval * 1.5)) {
        if (run.length) runs.push(run);
        run = [];
      }
      run.push(point);
      previous = point;
    }
    if (run.length) runs.push(run);
    const svg = svgElement('svg', { viewBox: '0 0 640 96', preserveAspectRatio: 'none', role: 'slider', tabindex: 0,
      'aria-label': `${title}时间定位，${unit}`, 'aria-describedby': 'chart-help', 'aria-valuemin': 0, 'aria-valuemax': duration(), 'aria-valuenow': 0 });
    const svgTitle = svgElement('title');
    svgTitle.textContent = `${title}；${unit}。空缺样本不连接。`;
    svg.append(svgTitle);
    for (const y of [12, 48, 84]) svg.append(svgElement('line', { x1: 0, y1: y, x2: 640, y2: y, class: 'chart-grid' }));
    const x = (point) => (point.time / duration() * 640).toFixed(2);
    const y = (point) => (84 - (point[key] - min) / (max - min) * 72).toFixed(2);
    const paths = [];
    for (const series of runs) {
      if (series.length === 1) svg.append(svgElement('circle', { cx: x(series[0]), cy: y(series[0]), r: 2.5, class: 'chart-point' }));
      else paths.push(series.map((point, index) => `${index ? 'L' : 'M'}${x(point)},${y(point)}`).join(' '));
    }
    svg.append(svgElement('path', { d: paths.join(' '), class: 'chart-line', 'vector-effect': 'non-scaling-stroke' }));
    const cursor = svgElement('line', { x1: 0, y1: 4, x2: 0, y2: 92, class: 'chart-cursor', 'vector-effect': 'non-scaling-stroke' });
    svg.append(cursor);
    svg.addEventListener('click', (event) => {
      if (event.button !== 0) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width) return;
      svg.focus();
      seek(clamp((event.clientX - rect.left) / rect.width, 0, 1) * duration());
    });
    svg.addEventListener('keydown', handleTimelineKey);
    const axis = el('div', 'waveform-axis');
    axis.setAttribute('aria-hidden', 'true');
    axis.append(el('span', '', '00:00'), el('span', '', formatTime(duration() / 2)), el('span', '', formatTime(duration())));
    target.append(svg, axis);
    state.charts.push({ svg, cursor });
  }

  function renderSeparation(result) {
    const separation = result?.separation;
    for (const option of ui.track.options) {
      if (!['harmonic', 'percussive'].includes(option.value)) continue;
      const stem = separation?.stems.find((item) => item.id === option.value);
      option.disabled = separation?.status !== 'ready' || !stem || !safeAudioURL(stem.audio_url, stem.id);
    }
    if (ui.track.selectedOptions[0]?.disabled) changeTrack('mix');
    ui.separationDetails.hidden = !separation;
    ui.separationMethod.textContent = separation ? `方法：${separation.method || '未提供'} · 采样率：${formatNumber(separation.sample_rate, 0)} Hz` : '';
    listInto(ui.separationLimitations, separation?.limitations || [], '后端未提供额外局限；HPSS 仍不是真实乐器分轨。');
    const available = Array.from(ui.track.options).filter((option) => ['harmonic', 'percussive'].includes(option.value) && !option.disabled).length;
    ui.separationStatus.textContent = !separation
      ? result ? '未返回拆分结果，目前仅可回听混音。' : '分析后显示成分音轨是否可用。'
      : separation.status === 'ready'
        ? `${available} 条成分音轨可用。${separation.message || ''}${available < 2 ? ' 缺失或无效的音轨地址不会启用。' : ''}`
        : `拆分失败，仍可回听混音。${separation.message || '后端未提供原因。'}`;
  }

  function appendLabels(target, labels) {
    if (!labels.length) { target.append(el('p', 'helper-text', '未返回标签分数。')); return; }
    for (const label of labels) {
      const item = el('span', 'tag-score');
      item.append(el('span', '', label.label), el('span', 'tag-score-value', `分数 ${formatNumber(label.score, 3)}`));
      target.append(item);
    }
  }

  function renderTags(result) {
    const tags = result?.music_tags;
    for (const target of [ui.tagsLabels, ui.tagsSegments, ui.tagsLimitations]) target.replaceChildren();
    ui.tagsDetails.hidden = !tags;
    ui.tagsStatus.textContent = !tags ? '未提供' : { ready: '模型已返回', unavailable: '不可用 · 未运行', failed: '运行失败' }[tags.status];
    ui.tagsMessage.textContent = !tags ? '后端未返回模型标签，不能视为模型已运行。'
      : tags.message || (tags.status === 'ready' ? '请将标签与原音频核对，不按分数确认乐器。' : '后端未说明原因，本页不会生成替代标签。');
    ui.tagsProvenance.textContent = tags ? `模型：${tags.model || '未提供'}；来源：${tags.source || '未提供'}；许可：${tags.license || '未提供'}` : '';
    if (!tags) return;
    if (tags.status === 'ready') {
      appendLabels(ui.tagsLabels, tags.labels);
      for (const segment of tags.segments) {
        const row = el('div', 'tag-segment');
        row.append(timeButton(segment.start, segment.end, '模型标签片段'));
        const labels = el('div', 'tag-labels');
        appendLabels(labels, segment.labels);
        row.append(labels);
        ui.tagsSegments.append(row);
      }
      if (!tags.segments.length) ui.tagsSegments.append(el('p', 'helper-text', '未返回分段标签。'));
    }
    listInto(ui.tagsLimitations, tags.limitations, '后端未提供额外局限。分数未校准，不代表概率或已确认事实。');
  }

  function renderSamplingPlan(result) {
    ui.samplingRanges.replaceChildren();
    const plan = result?.sampling_plan || [];
    if (!plan.length) {
      ui.samplingSummary.textContent = result ? '后端未提供采样计划，无法预览区间和合计时长。' : '完成基础分析后查看采样计划。';
      return;
    }
    const valid = plan.filter((range) => validRange(range.start, range.end));
    const seconds = valid.reduce((total, range) => total + range.end - range.start, 0);
    ui.samplingSummary.textContent = `计划 ${plan.length} 段 · ${valid.length === plan.length ? '合计' : '有效区间合计'} ${formatNumber(seconds)} 秒（区间相加）。${valid.length !== plan.length ? ' 存在无效区间，无法确认完整计划。' : ''}`;
    for (const range of plan) ui.samplingRanges.append(timeButton(range.start, range.end, '计划片段，仅本地试听'));
  }

  function validRange(start, end) {
    return number(start) !== null && number(end) !== null && start >= 0 && end > start && end <= duration() + 0.1;
  }

  function timeButton(start, end, label = '') {
    const button = el('button', 'time-button', `试听该段 · ${rangeText(start, end)}`);
    button.type = 'button';
    button.disabled = !validRange(start, end);
    button.setAttribute('aria-label', `${label ? `${label}，` : ''}试听该段 ${rangeText(start, end)}，段尾自动暂停，使用当前播放源`);
    button.setAttribute('aria-controls', 'audio-player');
    button.setAttribute('aria-pressed', 'false');
    button.dataset.start = String(start);
    button.dataset.end = String(end);
    button.dataset.context = label;
    button.addEventListener('click', () => {
      if (state.preview?.start === start && state.preview.originalEnd === end) stopPreview('试听已停止。', { resetLoop: true });
      else startPreview(start, end, label, button);
    });
    return button;
  }

  function appendObservations(target, observations) {
    const list = el('ul', 'plain-list');
    listInto(list, observations, '此片段没有额外观测描述。');
    if (observations.length > 2 || observations.join('').length > 160) {
      const details = el('details', 'observation-details');
      details.append(el('summary', '', `展开 ${observations.length} 条观测`), list);
      target.append(details);
    } else target.append(list);
  }

  function revealEvidence(id) {
    const location = evidencePages.get(id);
    if (!location) return;
    switchView('evidence');
    if (location.page !== state.segmentPage) {
      state.segmentPage = location.page;
      renderSegments(state.result);
    }
    const entry = evidenceElements.get(id);
    if (!entry) return;
    if (state.activeEvidence) state.activeEvidence.classList.remove('is-selected');
    entry.node.classList.add('is-selected');
    state.activeEvidence = entry.node;
    if (validRange(entry.segment.start, entry.segment.end)) seek(entry.segment.start);
    entry.node.focus({ preventScroll: true });
    entry.node.scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
  }

  function segmentLength(segment) {
    return Math.max(0, segment.end - segment.start);
  }

  function average(values) {
    return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
  }

  function buildSegmentInsights(segments) {
    const count = segments.length;
    const total = segments.reduce((sum, segment) => sum + segmentLength(segment), 0);
    const longest = segments.reduce((best, segment) => segmentLength(segment) > segmentLength(best) ? segment : best, segments[0]);
    const shortest = segments.reduce((best, segment) => segmentLength(segment) < segmentLength(best) ? segment : best, segments[0]);
    const loudest = segments.reduce((best, segment) => segment.energy_db > best.energy_db ? segment : best, segments[0]);
    const quietest = segments.reduce((best, segment) => segment.energy_db < best.energy_db ? segment : best, segments[0]);
    const densest = segments.reduce((best, segment) => segment.onsets_per_second > best.onsets_per_second ? segment : best, segments[0]);
    const brightest = segments.reduce((best, segment) => segment.brightness_hz > best.brightness_hz ? segment : best, segments[0]);
    let closest = null;
    let weakest = null;
    for (const segment of segments) {
      if (!segment.similar_segment || number(segment.similarity) === null) continue;
      const other = segments.find((item) => item.id === segment.similar_segment);
      if (!other) continue;
      if (!closest || segment.similarity > closest.similarity) {
        closest = { a: segment, b: other, similarity: segment.similarity, label: segment.similarity_label };
      }
      if (!weakest || segment.similarity < weakest.segment.similarity) {
        weakest = { segment, other, similarity: segment.similarity };
      }
    }

    let lengthDetail = `平均每段 ${formatNumber(total / count)} 秒。`;
    if (count > 1) {
      lengthDetail += Math.abs(segmentLength(longest) - segmentLength(shortest)) < 0.05
        ? '各段长度接近。'
        : `最长 ${longest.id} ${formatNumber(segmentLength(longest))} 秒，最短 ${shortest.id} ${formatNumber(segmentLength(shortest))} 秒。`;
    }

    let energyDetail = count > 1
      ? `两者相差 ${formatNumber(loudest.energy_db - quietest.energy_db)} dB。`
      : '单段没有段间能量对比。';
    if (count > 1) {
      const middle = (segments[0].start + segments[count - 1].end) / 2;
      const early = average(segments.filter((segment) => (segment.start + segment.end) / 2 < middle).map((segment) => segment.energy_db));
      const late = average(segments.filter((segment) => (segment.start + segment.end) / 2 >= middle).map((segment) => segment.energy_db));
      if (early !== null && late !== null) {
        const delta = late - early;
        energyDetail += Math.abs(delta) < 0.8
          ? '后半段均值与前半段接近。'
          : `后半段均值比前半段${delta > 0 ? '高' : '低'} ${formatNumber(Math.abs(delta))} dB。`;
      }
    }

    const pitched = segments.filter((segment) => number(segment.pitch_span_semitones) !== null);
    let pitchHeadline = '观测不足';
    let pitchDetail = '有效音高帧太少，未估计跨度或趋势。';
    if (pitched.length) {
      const spans = pitched.map((segment) => segment.pitch_span_semitones);
      const minimum = Math.min(...spans);
      const maximum = Math.max(...spans);
      const range = Math.abs(minimum - maximum) < 0.05 ? formatNumber(minimum) : `${formatNumber(minimum)}–${formatNumber(maximum)}`;
      const directions = ['平稳', '上行', '下行', '起伏']
        .map((direction) => [direction, pitched.filter((segment) => segment.melody_direction === direction).length])
        .filter(([, amount]) => amount);
      const missing = count - pitched.length;
      pitchHeadline = `${range} 半音`;
      pitchDetail = `${directions.map(([direction, amount]) => `${direction} ${amount}`).join('、')}${missing ? `；${missing} 段观测不足` : ''}。谱峰代理，不是主旋律转写。`;
    }

    let similarityHeadline = '暂无可比段';
    let similarityDetail = '至少需要两个时间段才能比较音级分布。';
    if (closest) {
      similarityHeadline = `${closest.a.id} ↔ ${closest.b.id} · ${formatNumber(closest.similarity, 2)}`;
      similarityDetail = `${closest.label || '仅作参考'}；`;
      if (weakest && weakest.segment.id !== closest.a.id) {
        similarityDetail += weakest.similarity >= 0.95
          ? '每段至少有一个音级分布接近的段落；不能据此推断所有段都相似。'
          : `${weakest.segment.id} 的最近段为 ${weakest.other.id}（${formatNumber(weakest.similarity, 2)}），${weakest.similarity >= 0.85 ? '相似度中等' : '差异相对明显'}。`;
      } else {
        similarityDetail += '可用于对照音色与节奏。';
      }
    }

    const cells = [
      { label: '分段', headline: `${count} 段 · 共 ${formatNumber(total)} 秒`, detail: lengthDetail },
      { label: '能量', headline: count > 1 ? `${loudest.id} 电平最高 · ${quietest.id} 最低` : `${loudest.id} · ${formatNumber(loudest.energy_db)} dBFS`, detail: energyDetail },
      { label: '活跃度', headline: `${densest.id} 起音最密`, detail: `${formatNumber(densest.onsets_per_second)} 次/秒；可能混合鼓击、拨弦与人声音节。` },
      { label: '音色', headline: `${brightest.id} 重心最高`, detail: `${formatNumber(brightest.brightness_hz, 0)} Hz；11 kHz 分析带宽内的代理值。` },
      { label: '音高谱峰', headline: pitchHeadline, detail: pitchDetail },
      { label: '音级关系', headline: similarityHeadline, detail: similarityDetail }
    ];

    const comparisons = [];
    if (count > 1 && quietest.id !== loudest.id) {
      comparisons.push(`先听 ${quietest.id}（${rangeText(quietest.start, quietest.end)}），再听 ${loudest.id}（${rangeText(loudest.start, loudest.end)}）：先比较响度，再注意起音密度和音色重心是否也变化。`);
    }
    if (closest) {
      comparisons.push(`对照 ${closest.a.id} 与 ${closest.b.id}：音级分布相似度 ${formatNumber(closest.similarity, 2)}；再听音色和节奏，相似不证明是同一段落。`);
    }
    if (weakest && weakest.similarity < 0.95 && (!closest || weakest.segment.id !== closest.a.id || weakest.other.id !== closest.b.id)) {
      comparisons.push(`再听 ${weakest.segment.id}（${rangeText(weakest.segment.start, weakest.segment.end)}）：它和最接近的 ${weakest.other.id} 为 ${formatNumber(weakest.similarity, 2)}，适合观察段间差异。`);
    }
    return { cells, comparisons };
  }

  function changeSegmentPage(delta) {
    if (!state.result) return;
    const pages = Math.max(1, Math.ceil(state.result.segments.length / SEGMENT_PAGE_SIZE));
    const next = clamp(state.segmentPage + delta, 1, pages);
    if (next === state.segmentPage) return;
    state.segmentPage = next;
    renderSegments(state.result);
    const first = ui.segmentList.querySelector('.segment-item');
    if (first) first.focus({ preventScroll: true });
    ui.segmentList.scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
  }

  function renderSegments(result) {
    const segments = result.segments;
    if (!segments.length) return;
    const pages = Math.max(1, Math.ceil(segments.length / SEGMENT_PAGE_SIZE));
    state.segmentPage = clamp(state.segmentPage, 1, pages);
    const start = (state.segmentPage - 1) * SEGMENT_PAGE_SIZE;
    const visible = segments.slice(start, start + SEGMENT_PAGE_SIZE);
    ui.timeline.replaceChildren();
    ui.segmentList.replaceChildren();
    evidenceElements = new Map();
    evidencePages = new Map();
    state.activeEvidence = null;

    const insights = buildSegmentInsights(segments);
    ui.insightGrid.replaceChildren();
    for (const cell of insights.cells) {
      const item = el('div', 'insight');
      item.append(el('span', 'insight-label', cell.label), el('strong', '', cell.headline), el('p', '', cell.detail));
      ui.insightGrid.append(item);
    }
    ui.comparisonList.replaceChildren();
    for (const comparison of insights.comparisons) ui.comparisonList.append(el('li', '', comparison));
    ui.comparisons.hidden = !insights.comparisons.length;
    ui.pager.hidden = pages <= 1;
    ui.pageStatus.textContent = `第 ${state.segmentPage} / ${pages} 页`;
    ui.pagePrev.disabled = state.segmentPage <= 1;
    ui.pageNext.disabled = state.segmentPage >= pages;
    ui.detailHint.textContent = pages > 1 ? `每页 ${SEGMENT_PAGE_SIZE} 段 · 共 ${segments.length} 段` : '';

    segments.forEach((segment, index) => {
      evidencePages.set(segment.id, { page: Math.floor(index / SEGMENT_PAGE_SIZE) + 1, segment });
      if (validRange(segment.start, segment.end)) {
        const piece = el('button', 'timeline-piece', String(index + 1).padStart(2, '0'));
        piece.type = 'button';
        piece.style.left = `${clamp(segment.start / result.duration * 100, 0, 100)}%`;
        piece.style.width = `${clamp((segment.end - segment.start) / result.duration * 100, 0, 100 - segment.start / result.duration * 100)}%`;
        piece.title = `证据 ${segment.id} · ${rangeText(segment.start, segment.end)}`;
        piece.setAttribute('aria-label', piece.title);
        piece.addEventListener('click', () => revealEvidence(segment.id));
        ui.timeline.append(piece);
      }
    });

    visible.forEach((segment, offset) => {
      const index = start + offset;
      const node = el('article', 'segment-item');
      node.id = `segment-${index}`;
      node.tabIndex = -1;
      node.setAttribute('aria-label', `证据 ${segment.id}，${rangeText(segment.start, segment.end)}`);
      const top = el('div', 'segment-top');
      top.append(el('h3', 'evidence-id', `证据 ${segment.id}`), timeButton(segment.start, segment.end, `证据 ${segment.id}`));
      node.append(top);
      const facts = el('dl', 'segment-facts');
      const addFact = (label, value, note = '') => {
        const item = el('div', 'segment-fact');
        const resultValue = el('dd', '', value);
        if (note) resultValue.append(el('span', '', note));
        item.append(el('dt', '', label), resultValue);
        facts.append(item);
      };
      addFact('平均能量', `${formatNumber(segment.energy_db)} dB`);
      addFact('起音密度', `${formatNumber(segment.onsets_per_second)} 次/秒`);
      addFact('音色重心', `${formatNumber(segment.brightness_hz, 0)} Hz`);
      addFact('音高谱峰', segment.pitch_span_semitones === null ? '观测不足' : `${formatNumber(segment.pitch_span_semitones)} 半音`,
        segment.pitch_span_semitones === null ? '' : text(segment.melody_direction, '数据不足'));
      addFact('主导音高', `${formatNumber(segment.pitch_midi)} MIDI`, '非主旋律');
      addFact('最近音级分布', segment.similar_segment && segment.similarity !== null
        ? `${segment.similar_segment} · ${formatNumber(segment.similarity, 2)}`
        : '无可比段', segment.similar_segment && segment.similarity !== null ? (segment.similarity_label || '仅作参考') : '');
      node.append(facts);
      appendObservations(node, segment.observations);
      ui.segmentList.append(node);
      evidenceElements.set(segment.id, { node, segment });
    });
  }

  const STUDY_TOPICS = {
    melody: {
      title: '旋律如何让你记住一句话？', dimensions: ['旋律走向'],
      concept: '动机与重复',
      definition: '动机是可辨认的短小音乐材料，可能由几个音的节奏或轮廓构成。重复建立记忆；改变句尾、节奏或音区，可以在熟悉感中制造差别。',
      mechanism: '相似的开头会建立预期，句尾的改变可能让人感到推进或收束。这是通用机制；本曲是否如此，要跟着同一个声部回听。',
      questions: ['先只跟人声或主奏，哼出一句的节奏；不要把伴奏高音当成旋律。', '第二遍比较句首与句尾：哪些保持，哪些改变？是音高、时值，还是咬字重音？', '如果只能听到音量变大，先记为力度变化，不急着写“旋律上行”。'],
      limit: '音级分布接近不等于同一旋律；混音谱峰无法确认音符、动机或实际旋律音域。'
    },
    structure: {
      title: '段落怎样铺垫，又怎样释放？', dimensions: ['段落与编曲'],
      concept: '对比、回归与张力',
      definition: '段落功能来自前后关系：铺垫可能推迟主句或逐层增加材料；释放可能带来主句回归、节奏落稳或织体展开。高音量并不自动等于副歌。',
      mechanism: '持续的重复、悬而未决的句尾或密度变化，都可能建立期待；材料回归或对比展开可能带来释放，但需要听到连续上下文才能确认。',
      questions: ['A 与 B 先比较人声角色、伴奏层数和节奏密度，最后再比较响度。', '留意进入下一段前，有没有留白、填充、长音或声部退出？', '记录“听到哪些变化”，再尝试解释段落功能；未采样空档不补写过门。'],
      limit: '本地声学分段不是曲式标注；离散采样不能证明完整的铺垫—释放过程。'
    },
    groove: {
      title: '节奏与音色如何共同形成曲风？', dimensions: ['节奏律动', '曲风', '配器与音色'],
      concept: '脉冲、重音与风格依据',
      definition: '脉冲是可以稳定跟拍的时间参照，重音是突出的落点；切分会强调预期强拍以外的位置。曲风还取决于音色、演唱与编曲，不能只凭速度命名。',
      mechanism: '稳定脉冲提供参照，人声或鼓组在参照前后组织重音，会改变推进感；音色的持续或短促也会影响同一种节奏的听感。',
      questions: ['轻拍稳定脉冲，再单独听人声或鼓：重音与拍点重合，还是错开？', 'A 与 B 哪段更“忙”？分清起音多、声音更响与节奏更快。', '为曲风判断写两条可听依据，再想一种备选解释；不要照抄模型标签。'],
      limit: '起音数不是鼓点数，BPM 可能有倍速歧义；模型标签相似不等于曲风已经确认。'
    }
  };

  function switchView(view, focus = false) {
    if (!['overview', 'study', 'evidence'].includes(view)) return;
    state.view = view;
    for (const tab of document.querySelectorAll('.workspace-tabs [role="tab"]')) {
      const selected = tab.dataset.view === view;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      $(tab.getAttribute('aria-controls')).hidden = !selected;
      if (selected && focus) tab.focus();
    }
    queueDraw();
  }

  function openSection(id) {
    const target = $(id);
    if (!target) return;
    const panel = target.closest('[role="tabpanel"]');
    if (panel) switchView(panel.id.replace('panel-', ''));
    for (let parent = target; parent; parent = parent.parentElement) {
      if (parent.tagName === 'DETAILS') parent.open = true;
    }
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  }

  function studyCoverage(result) {
    const windows = [];
    for (const range of array(result?.coverage).filter((item) => number(item.start) !== null && number(item.end) !== null &&
      item.start >= 0 && item.start < result.duration && item.end > item.start && item.end <= result.duration + 0.1).sort((a, b) => a.start - b.start)) {
      const end = Math.min(range.end, result.duration);
      const last = windows.at(-1);
      if (last && range.start <= last.end) last.end = Math.max(last.end, end);
      else windows.push({ start: range.start, end });
    }
    return windows;
  }

  function buildStudy(result, topicKey) {
    const topic = STUDY_TOPICS[topicKey];
    const segments = array(result?.segments).filter((segment) => number(segment.start) !== null && number(segment.end) !== null &&
      segment.start >= 0 && segment.start < result.duration && segment.end > segment.start && segment.end <= result.duration + 0.1);
    const dimensions = array(result?.review?.dimensions).filter((dimension) => topic.dimensions.includes(dimension.name));
    const windows = studyCoverage(result);
    const covered = (moment) => number(moment.start) !== null && number(moment.end) !== null && moment.end > moment.start &&
      windows.some((window) => moment.start >= window.start && moment.end <= window.end);
    const moments = array(result?.review?.moments).filter(covered);
    const classified = moments.filter((moment) => topic.dimensions.includes(moment.dimension));
    const legacy = moments.filter((moment) => !moment.dimension);
    const lessons = classified.length ? classified : legacy;
    const clips = [];
    let cue = '没有足够的本地片段，先完成基础分析。';
    if (dimensions.length) {
      const ids = new Set(dimensions.flatMap((dimension) => dimension.evidence_ids));
      for (const segment of segments.filter((item) => ids.has(item.id))) {
        for (const window of windows) {
          const start = Math.max(segment.start, window.start);
          const end = Math.min(segment.end, window.end);
          if (end > start) clips.push({ start, end, label: `${segment.id} · 已采样交集` });
        }
      }
      cue = clips.length ? '这些是评价引用段落与实际采样的交集，并非整段都被模型听过。'
        : '该主题没有可核对的采样引用，暂不为它补配试听区间。';
    } else if (segments.length) {
      let chosen = [segments[0]];
      if (topicKey === 'melody') {
        const base = segments.find((item) => number(item.pitch_span_semitones) !== null) || segments[0];
        const other = number(base.similarity) === null ? null : segments.find((item) => item.id === base.similar_segment && item.id !== base.id);
        chosen = other ? [base, other] : [base];
        cue = other ? `${base.id} 与 ${other.id} 的音级分布可作对照入口，尚不能确定它们重复了同一旋律。`
          : `${base.id} 可作为跟随人声或主奏的练习入口；尚无可靠的旋律重复判断。`;
      } else {
        const field = topicKey === 'structure' ? 'energy_db' : 'onsets_per_second';
        const ranked = segments.filter((item) => number(item[field]) !== null).sort((a, b) => a[field] - b[field]);
        if (ranked.length) {
          chosen = ranked.length > 1 && ranked[0][field] !== ranked.at(-1)[field] ? [ranked[0], ranked.at(-1)] : [ranked[0]];
          cue = chosen.length > 1
            ? topicKey === 'structure'
              ? `${chosen[0].id} 与 ${chosen[1].id} 整段平均电平相差 ${formatNumber(chosen[1].energy_db - chosen[0].energy_db)} dB；这不是“主歌／副歌”的判定。`
              : `${chosen[0].id} 与 ${chosen[1].id} 的整段起音密度分别为 ${formatNumber(chosen[0].onsets_per_second)}、${formatNumber(chosen[1].onsets_per_second)} 次/秒；起音可能来自鼓或人声。`
            : `${chosen[0].id} 可作为起点；没有足够的段间数值差异可用于对照。`;
        } else cue = '相关数值缺失，先试听首段，不生成段间比较结论。';
      }
      chosen.forEach((segment, index) => clips.push({ start: segment.start, end: Math.min(segment.end, segment.start + 12, result.duration), label: `${index ? 'B' : 'A'} · ${segment.id} 段首` }));
    }
    return { topic, dimensions, clips, cue, lessons, legacy: !classified.length && legacy.length > 0,
      excluded: array(result?.review?.moments).length - moments.length };
  }

  function renderStudy() {
    const result = state.result;
    const guide = buildStudy(result, state.topic);
    ui.studyEmpty.hidden = Boolean(result);
    ui.songOverview.textContent = result?.review?.summary || (result
      ? '本地证据已就绪。建议先选一个主题，听 A / B 片段；当前还没有模型听觉解释，不把数值翻译成乐理结论。'
      : '先完成本地分析，再到听辨练习室选一个问题。云端评价可选，不必先配置密钥。');
    ui.overviewSource.textContent = result?.review ? `模型摘要 · ${result.review.provider || '未注明服务'} / ${result.review.model || '未注明模型'} · 仅限采样区间，仍待回听核查`
      : '本地线索与通用学习提示，不代表已经听辨。';
    for (const button of document.querySelectorAll('[data-topic]')) button.setAttribute('aria-pressed', String(button.dataset.topic === state.topic));
    ui.studyTopic.replaceChildren();
    const heading = el('div', 'study-question');
    heading.append(el('h3', '', guide.topic.title), el('span', 'label', guide.dimensions.length ? '引用既有云评' : '本地回听练习'));
    ui.studyTopic.append(heading);
    const concept = el('section', 'concept-note');
    concept.append(el('h4', '', `概念 · ${guide.topic.concept}`), el('p', '', guide.topic.definition), el('p', 'helper-text', guide.topic.mechanism));
    ui.studyTopic.append(concept);
    if (guide.dimensions.length) {
      const reading = el('section', 'study-reading');
      reading.append(el('h4', '', '本曲的模型听觉判断 · 需核查'));
      for (const dimension of guide.dimensions) {
        const section = el('details', 'topic-assessment');
        section.open = guide.dimensions.length === 1;
        section.append(el('summary', '', `${dimension.name} · ${dimension.certainty}`), el('p', '', dimension.assessment));
        const links = el('div', 'evidence-links');
        for (const id of dimension.evidence_ids.filter((value) => evidencePages.has(value))) {
          const link = el('button', 'text-button', `核对 ${id} →`);
          link.type = 'button';
          link.addEventListener('click', () => revealEvidence(id));
          links.append(link);
        }
        section.append(links);
        reading.append(section);
      }
      ui.studyTopic.append(reading);
    } else {
      ui.studyTopic.append(el('p', 'study-caution', result?.review ? '已有云评未提供该主题的判断。以下只给学习方法，不补造本曲结论。' : '尚无云端听觉判断。以下是通用学习方法与本地线索，不是对本曲的确认。'));
    }
    const audition = el('section', 'study-audition');
    audition.append(el('h4', '', guide.dimensions.length ? '回听评价依据' : '本曲对照入口 · 尚未听辨'), el('p', 'helper-text', guide.cue));
    const clips = el('div', 'study-clips');
    for (const clip of guide.clips) {
      const item = el('div', 'study-clip');
      item.append(el('span', 'meta-label', clip.label), timeButton(clip.start, clip.end, clip.label));
      clips.append(item);
    }
    audition.append(clips);
    if (!guide.dimensions.length && guide.clips.length) audition.append(el('p', 'helper-text', '每个入口只回听段首最多 12 秒；数值统计的是整段，不能用这几秒验证整段极值。'));
    ui.studyTopic.append(audition);
    const practice = el('section', 'study-practice');
    practice.append(el('h4', '', '三遍回听，分别注意什么'));
    const questions = el('ol', 'practice-list');
    guide.topic.questions.forEach((question) => questions.append(el('li', '', question)));
    practice.append(questions, el('p', 'helper-text', guide.topic.limit));
    ui.studyTopic.append(practice);
    if (!guide.dimensions.length) {
      const cloud = el('button', 'text-button', '可选：配置云端听辨（此按钮不发送音频）');
      cloud.type = 'button';
      cloud.addEventListener('click', () => openSection('cloud-title'));
      ui.studyTopic.append(cloud);
    }
    ui.lessonSelect.replaceChildren();
    state.lessonIndex = clamp(state.lessonIndex, 0, Math.max(0, guide.lessons.length - 1));
    guide.lessons.forEach((moment, index) => {
      const option = el('option', '', `${index + 1}. ${rangeText(moment.start, moment.end)} · ${moment.dimension || '旧评价未标主题'}`);
      option.value = String(index);
      ui.lessonSelect.append(option);
    });
    ui.lessonSelect.disabled = !guide.lessons.length;
    ui.lessonSelect.value = String(state.lessonIndex);
    ui.lessonSource.textContent = guide.lessons.length ? '模型观测 / 模型解释' : '无可定位听觉结论';
    ui.lessonNote.textContent = guide.legacy ? '旧评价的片段未按主题标注，保留原文，不强行归入当前主题。'
      : '只呈现当前主题且完全位于实际采样覆盖内的时刻；不是全曲曲式分析。';
    if (guide.excluded) ui.lessonNote.textContent += ` ${guide.excluded} 条时刻因覆盖范围无法确认而未展示。`;
    renderLesson(guide);
    state.lab?.update();
    syncPreviewControls();
  }

  function renderLesson(guide = buildStudy(state.result, state.topic)) {
    ui.lessonContent.replaceChildren();
    const moment = guide.lessons[state.lessonIndex];
    if (!moment) {
      ui.lessonContent.append(el('p', 'compact-empty', state.result?.review
        ? '当前主题没有可安全定位的模型片段。可以继续上方练习，或在证据明细查看完整原文；不会自动重新请求。'
        : '还没有模型片段笔记。先用上方练习回听；需要针对本曲的解释时，再主动授权云端听辨。'));
      return;
    }
    const parts = [
      ['01 / 听到了什么', moment.observation, '模型声称听到的现象，不是人工验真记录。'],
      ['02 / 对应音乐概念', moment.concept || '这份评价未单独提供概念。上方的概念说明是通用知识，不能自动套用于此片段。', moment.dimension ? `模型标注主题：${moment.dimension}` : '旧评价未标主题，不自动归类。'],
      ['03 / 为什么产生这种效果', moment.interpretation, '模型解释：可能存在其他原因，回听不符时以声音为准。']
    ];
    for (const [heading, body, note] of parts) {
      const part = el('section', 'lesson-part');
      part.append(el('h3', '', heading), el('p', '', body), el('p', 'helper-text', note));
      ui.lessonContent.append(part);
    }
    const listen = el('section', 'lesson-part');
    listen.append(el('h3', '', '04 / 回到片段核对'), timeButton(moment.start, moment.end, '片段精读 · 实际采样内'),
      el('p', 'helper-text', '第一遍只找模型描述的现象；第二遍再判断解释是否成立。可在回听台开启循环，分不清就保留存疑。'));
    ui.lessonContent.append(listen);
    syncPreviewControls();
  }

  function renderReview(result) {
    const review = result?.review;
    ui.reviewEmpty.hidden = Boolean(review);
    ui.reviewContent.hidden = !review;
    ui.reviewSummary.textContent = '';
    ui.reviewProvenance.textContent = '';
    for (const target of [ui.coverage, ui.dimensions, ui.moments, ui.limitations]) target.replaceChildren();
    if (!review) return;
    ui.reviewProvenance.textContent = `本次评价的请求配置：${review.provider || '未提供服务方'} / ${review.model || '未提供模型'}`;
    ui.reviewSummary.textContent = review.summary || '服务没有返回评价摘要。';
    if (state.isDemo) ui.reviewSummary.prepend(el('span', 'inline-notice', '对象为合成测试音频，不是歌曲；下述内容仅为云端采样反馈。'));
    if (!result.coverage.length) ui.coverage.append(el('p', 'helper-text', '后端未提供实际覆盖区间，不能推断已评价整首音频。'));
    result.coverage.forEach((range) => ui.coverage.append(timeButton(range.start, range.end, '实际采样区间')));
    if (!review.dimensions.length) ui.dimensions.append(el('p', 'helper-text', '没有返回分维度评价。'));
    for (const dimension of review.dimensions) {
      const item = el('div', 'dimension-item');
      const heading = el('div', 'dimension-heading');
      heading.append(el('h4', '', dimension.name), el('span', 'certainty', dimension.certainty));
      item.append(heading, el('p', '', dimension.assessment));
      const links = el('div', 'evidence-links');
      if (!dimension.evidence_ids.length) links.append(el('span', 'unmatched-evidence', '未关联证据 ID'));
      for (const id of dimension.evidence_ids) {
        if (evidencePages.has(id)) {
          const button = el('button', 'text-button', `证据 ${id} ↗`);
          button.type = 'button';
          button.addEventListener('click', () => revealEvidence(id));
          links.append(button);
        } else {
          links.append(el('span', 'unmatched-evidence', `证据 ${id}（未匹配）`));
        }
      }
      item.append(links);
      ui.dimensions.append(item);
    }
    if (!review.moments.length) ui.moments.append(el('p', 'helper-text', '没有返回可定位的时刻。'));
    for (const moment of review.moments) {
      const item = el('div', 'moment-item');
      item.append(timeButton(moment.start, moment.end, '评价时刻'));
      const observation = el('p');
      observation.append(el('strong', '', '观测 · '), document.createTextNode(moment.observation));
      const interpretation = el('p');
      interpretation.append(el('strong', '', '解读 · '), document.createTextNode(moment.interpretation));
      item.append(observation);
      if (moment.dimension) item.append(el('p', 'helper-text', `主题 · ${moment.dimension}`));
      if (moment.concept) item.append(el('p', '', `音乐概念 · ${moment.concept}`));
      item.append(interpretation);
      ui.moments.append(item);
    }
    listInto(ui.limitations, review.limitations, '服务未返回额外限制说明。采样评价不代表对全曲的完整聆听。');
  }

  function safeAudioURL(path, stemId = null) {
    const sourceStem = ['vocals', 'drums', 'bass', 'other'].includes(stemId);
    if (typeof path !== 'string' || !path.startsWith(sourceStem ? '/api/source-audio/' : stemId ? '/api/stems/' : '/api/audio/')) return null;
    try {
      const url = new URL(path, window.location.origin);
      const validPath = sourceStem
        ? /^\/api\/source-audio\/[a-f0-9]{32}\/(vocals|drums|bass|other)$/.test(url.pathname) && url.pathname.endsWith(`/${stemId}`)
        : stemId ? /^\/api\/stems\/[^/]+\/(harmonic|percussive)$/.test(url.pathname) && url.pathname.endsWith(`/${stemId}`)
          : /^\/api\/audio\/[^/]+$/.test(url.pathname);
      return url.origin === window.location.origin && validPath && !url.search && !url.hash && !url.username && !url.password ? url.href : null;
    } catch { return null; }
  }

  function setAudioSource(url, message) {
    const position = state.pendingSeek ?? number(ui.audio.currentTime) ?? 0;
    stopPreview(state.preview ? '播放源已切换，片段试听已结束。' : '', { resetLoop: true });
    state.sourceVersion += 1;
    state.pendingSeek = position;
    ui.audio.pause();
    ui.audio.src = url;
    ui.audio.load();
    ui.playbackMessage.textContent = message;
    updatePlayback();
  }

  function useServerAudio(path) {
    const url = safeAudioURL(path);
    if (!url || url === state.serverAudio) return;
    state.serverAudio = url;
    if (state.track === 'mix') setAudioSource(url, '已切换到后端混音。试听按钮会播放整个所选区间；波形只定位。');
  }

  function changeTrack(id) {
    let url;
    if (id === 'mix') url = state.serverAudio || state.objectURL;
    else {
      const separation = state.result?.separation;
      const stem = state.sourceStems?.find((item) => item.id === id) || (separation?.status === 'ready' && separation.stems.find((item) => item.id === id));
      url = stem && safeAudioURL(stem.audio_url, id);
    }
    if (!url) { ui.track.value = state.track; return; }
    state.track = id;
    ui.track.value = id;
    setAudioSource(url, `正在载入${ui.track.selectedOptions[0].textContent}，不会自动播放。证据与曲线仍对应混音。`);
    state.lab?.sync();
  }

  function syncPreviewControls() {
    const preview = state.preview;
    ui.stopPreview.disabled = !preview;
    for (const button of document.querySelectorAll('.time-button[data-start]')) {
      const selected = Boolean(preview && Number(button.dataset.start) === preview.start && Number(button.dataset.end) === preview.originalEnd);
      button.setAttribute('aria-pressed', String(selected));
      const start = number(Number(button.dataset.start));
      const end = number(Number(button.dataset.end));
      const range = rangeText(start, end);
      button.textContent = `${selected ? '停止试听' : '试听该段'} · ${range}`;
      button.setAttribute('aria-label', `${button.dataset.context ? `${button.dataset.context}，` : ''}${selected ? '停止试听' : '试听该段'} ${range}${selected ? '' : '，段尾自动暂停，使用当前播放源'}`);
    }
    if (preview) {
      ui.previewStatus.textContent = `${preview.phase === 'loading' ? '等待载入' : preview.phase === 'starting' ? '正在开始' : '正在试听'} · ${rangeText(preview.start, preview.originalEnd)} · ${ui.track.selectedOptions[0].textContent}${ui.loopPreview.checked ? ' · 循环开启' : ' · 段尾自动暂停'}`;
    }
    syncWorkflow();
  }

  function stopPreview(message = '', { resetLoop = false, restoreFocus = true, pause = true } = {}) {
    const preview = state.preview;
    state.preview = null;
    clearTimeout(state.previewTimer);
    clearTimeout(state.previewLoadTimer);
    state.previewTimer = null;
    state.previewLoadTimer = null;
    if (preview && pause) ui.audio.pause();
    if (resetLoop) ui.loopPreview.checked = false;
    if (preview && restoreFocus && document.activeElement === ui.stopPreview) {
      (preview.trigger?.isConnected && preview.trigger.getClientRects().length ? preview.trigger : ui.audio).focus({ preventScroll: true });
    }
    ui.previewStatus.textContent = message || '点击“试听该段”，到段尾自动暂停。';
    syncPreviewControls();
  }

  function previewCurrent(preview) {
    return state.preview === preview && current(preview.version) && state.sourceVersion === preview.sourceVersion;
  }

  function startPreview(start, end, label, trigger) {
    if (!state.file || !validRange(start, end) || !ui.audio.getAttribute('src')) return;
    stopPreview();
    state.pendingSeek = null;
    ui.audio.pause();
    const preview = { start, end, originalEnd: end, label, trigger, version: state.version,
      sourceVersion: state.sourceVersion, phase: 'loading', expectedSeek: null };
    state.preview = preview;
    syncPreviewControls();
    if (ui.audio.readyState >= 1) void playPreview(preview);
    else {
      ui.playbackMessage.textContent = '正在等待音频元数据，载入后开始所选区间；可随时停止。';
      state.previewLoadTimer = setTimeout(() => {
        if (previewCurrent(preview)) {
          stopPreview('音频载入超时，试听未开始。请待音频可用后重试。');
          ui.playbackMessage.textContent = '未能载入音频元数据，可重试或切换播放源。';
        }
      }, 15000);
    }
  }

  async function playPreview(preview) {
    if (!previewCurrent(preview) || ui.audio.readyState < 1) return;
    clearTimeout(state.previewLoadTimer);
    clearTimeout(state.previewTimer);
    const mediaDuration = number(ui.audio.duration);
    if (mediaDuration !== null && (preview.start >= mediaDuration || preview.end > mediaDuration + 0.15)) {
      stopPreview('当前音轨长度不足以播放该区间，请切换混音或选择其他片段。');
      return;
    }
    if (mediaDuration !== null) preview.end = Math.min(preview.end, mediaDuration);
    preview.phase = 'starting';
    preview.expectedSeek = preview.start;
    syncPreviewControls();
    state.previewLoadTimer = setTimeout(() => {
      if (previewCurrent(preview) && preview.phase === 'starting') stopPreview('等待播放超时，已停止试听；请检查音频或网络后重试。');
    }, 15000);
    try {
      ui.audio.currentTime = preview.start;
      // Call play only in response to a user's range request (or its explicit loop).
      // Session and source tokens also guard delayed metadata/play promises.
      await ui.audio.play();
      if (!previewCurrent(preview)) return;
      clearTimeout(state.previewLoadTimer);
      preview.phase = 'playing';
      ui.playbackMessage.textContent = `${preview.label || '所选片段'}：使用当前播放源试听，证据数据仍对应混音。`;
      syncPreviewControls();
      checkPreviewBoundary();
    } catch (error) {
      if (!previewCurrent(preview)) return;
      const reason = error?.name === 'NotAllowedError' ? '浏览器阻止了播放，请再次点击试听或使用播放器。' : '音频暂不能播放或定位，请检查播放源后重试。';
      stopPreview(reason);
      ui.playbackMessage.textContent = reason;
    }
  }

  function checkPreviewBoundary() {
    clearTimeout(state.previewTimer);
    state.previewTimer = null;
    const preview = state.preview;
    if (!preview || preview.phase !== 'playing' || ui.audio.seeking) return;
    if (ui.audio.currentTime >= preview.end - 0.015) {
      state.listened.add(`${state.track}:${preview.start}:${preview.originalEnd}`);
      if (preview.sequence && (preview.sequence.index + 1 < preview.sequence.clips.length || ui.loopPreview.checked)) {
        const sequence = preview.sequence;
        sequence.index = (sequence.index + 1) % sequence.clips.length;
        const clip = sequence.clips[sequence.index];
        startPreview(clip.start, clip.end, clip.label, preview.trigger);
        if (state.preview) state.preview.sequence = sequence;
      } else if (ui.loopPreview.checked) {
        void playPreview(preview);
      } else {
        const end = preview.end;
        stopPreview(`试听完成 · ${rangeText(preview.start, preview.originalEnd)}，已自动暂停。`);
        try { ui.audio.currentTime = end; } catch { /* Keep the player paused even if final positioning fails. */ }
        updatePlayback();
      }
      return;
    }
    if (ui.audio.paused || ui.audio.ended) return;
    const delay = (preview.end - ui.audio.currentTime) / Math.max(ui.audio.playbackRate, 0.1) * 1000;
    state.previewTimer = setTimeout(checkPreviewBoundary, clamp(delay, 16, 1000));
  }

  function positionAudio(seconds) {
    const mediaDuration = number(ui.audio.duration);
    const target = clamp(seconds, 0, mediaDuration !== null && mediaDuration > 0 ? Math.min(duration(), mediaDuration) : duration());
    if (ui.audio.readyState < 1) {
      state.pendingSeek = target;
      ui.playbackMessage.textContent = `正在等待音频载入，随后定位到 ${formatTime(target)}。`;
      return;
    }
    try {
      ui.audio.currentTime = target;
      state.pendingSeek = null;
      ui.playbackMessage.textContent = `已定位到 ${formatTime(target)}，可使用播放器回听。`;
      updatePlayback();
    } catch {
      state.pendingSeek = target;
      ui.playbackMessage.textContent = '当前音频暂不能定位，请等待载入或使用播放器重试。';
    }
  }

  function seek(seconds) {
    if (!state.file || number(seconds) === null || duration() <= 0) return;
    stopPreview('已手动定位，片段试听与循环已结束。', { resetLoop: true });
    positionAudio(seconds);
  }

  function handleTimelineKey(event) {
    if (event.currentTarget.getAttribute('aria-disabled') === 'true') return;
    const now = state.pendingSeek ?? ui.audio.currentTime ?? 0;
    const moves = { ArrowLeft: now - 5, ArrowRight: now + 5, ArrowDown: now - 5, ArrowUp: now + 5, Home: 0, End: duration() };
    if (Object.prototype.hasOwnProperty.call(moves, event.key)) { event.preventDefault(); seek(moves[event.key]); }
  }

  function updatePlayback() {
    const total = duration();
    const position = clamp(number(ui.audio.currentTime) || 0, 0, total || 0);
    ui.playbackTime.textContent = `${formatTime(position)} / ${total ? formatTime(total) : '--:--'}`;
    const available = Boolean(state.result?.waveform.length && total > 0);
    ui.canvas.tabIndex = available ? 0 : -1;
    ui.canvas.setAttribute('aria-disabled', String(!available));
    ui.canvas.setAttribute('aria-valuemax', String(total));
    ui.canvas.setAttribute('aria-valuenow', String(Math.round(position * 10) / 10));
    ui.canvas.setAttribute('aria-valuetext', available ? `${formatTime(position)}，共 ${formatTime(total)}` : '尚无波形');
    ui.waveEmpty.hidden = available;
    ui.waveEmpty.textContent = state.result ? '后端未返回波形，仍可使用播放器与片段时间定位' : '分析后，在这里看见声音的起伏';
    ui.waveMiddle.textContent = total ? formatTime(total / 2) : '--:--';
    ui.waveEnd.textContent = total ? formatTime(total) : '--:--';
    for (const chart of state.charts) {
      const x = total ? clamp(position / total * 640, 0, 640) : 0;
      chart.cursor.setAttribute('x1', String(x));
      chart.cursor.setAttribute('x2', String(x));
      chart.svg.setAttribute('aria-valuenow', String(Math.round(position * 10) / 10));
      chart.svg.setAttribute('aria-valuetext', `${formatTime(position)}，共 ${formatTime(total)}；曲线对应混音`);
    }
    queueDraw();
  }

  function queueDraw() {
    if (state.frame !== null) return;
    state.frame = requestAnimationFrame(() => { state.frame = null; drawWaveform(); });
  }

  function drawWaveform() {
    const rect = ui.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = rect.width;
    const height = rect.height;
    const pixelWidth = Math.round(width * ratio);
    const pixelHeight = Math.round(height * ratio);
    if (ui.canvas.width !== pixelWidth || ui.canvas.height !== pixelHeight) {
      ui.canvas.width = pixelWidth;
      ui.canvas.height = pixelHeight;
    }
    const ctx = ui.canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = '#D8E5E2';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, height / 2);
    ctx.lineTo(width, height / 2);
    ctx.stroke();
    const samples = state.result?.waveform || [];
    if (!samples.length) return;
    const bars = Math.min(samples.length, Math.max(1, Math.floor(width / 4)));
    const position = duration() ? clamp((ui.audio.currentTime || 0) / duration(), 0, 1) : 0;
    for (let i = 0; i < bars; i += 1) {
      const start = Math.floor(i * samples.length / bars);
      const end = Math.max(start + 1, Math.floor((i + 1) * samples.length / bars));
      let amplitude = 0;
      for (let j = start; j < end; j += 1) amplitude = Math.max(amplitude, samples[j]);
      const barHeight = Math.max(1, amplitude * (height - 24));
      ctx.fillStyle = i / bars <= position ? '#11685F' : '#A2C3BC';
      ctx.fillRect(i * width / bars + 1, (height - barHeight) / 2, Math.max(1, width / bars - 2), barHeight);
    }
    const x = clamp(position * width, 1, width - 1);
    ctx.strokeStyle = '#11685F';
    ctx.beginPath();
    ctx.moveTo(x, 6);
    ctx.lineTo(x, height - 6);
    ctx.stroke();
  }

  function reportData() {
    const r = state.result;
    if (!r) return null;
    return {
      title: 'SongScope / 听见结构 · 信号分析与采样片段报告',
      generated_at: new Date().toISOString(),
      prototype: true,
      source: { filename: r.filename, synthetic_demo: state.isDemo },
      scope: {
        local: '本地信号分析（本应用后端计算），不是模型乐评；不能可靠判断曲风、乐器或主旋律。',
        pitch_contour: '主导音高 proxy（MIDI），非主旋律。缺测处不补全。',
        energy: '帧电平（dB），非感知响度 LUFS；曲线与时间证据均对应混音。',
        separation: 'HPSS 按声学形态拆分，不是人声／伴奏或真实乐器分轨。',
        music_tags: '标签为未校准模型分数，不是概率，也不是已确认的乐器或曲风。',
        sampling_plan: '计划发送区间，不表示已上传云端或已听音；review 后 coverage 才记录实际发送并获得评价的区间。',
        cloud: '只评价实际采样到的片段；不代表已听完整首。',
        demo: state.isDemo ? '合成测试音频，不是歌曲。' : null
      },
      local_analysis: {
        filename: r.filename, duration: r.duration, sample_rate: r.sample_rate,
        metrics: { ...r.metrics }, waveform: r.waveform, energy: r.energy, pitch_contour: r.pitch_contour,
        segments: r.segments, local_summary: r.local_summary, warnings: r.warnings,
        separation: r.separation ? {
          status: r.separation.status, method: r.separation.method, sample_rate: r.separation.sample_rate,
          stems: r.separation.stems.map((stem) => ({ id: stem.id, label: stem.label })),
          limitations: r.separation.limitations, message: r.separation.message
        } : null,
        music_tags: r.music_tags
      },
      cloud_review: { sampling_plan: r.sampling_plan, review: r.review, coverage: r.coverage }
    };
  }

  function textReport(report) {
    const r = report.local_analysis;
    const m = r.metrics;
    const lines = [
      report.title, `生成时间：${report.generated_at}`, `文件：${report.source.filename}`,
      '原型报告；不是全曲已听报告。',
      ...(state.isDemo ? ['合成测试音频，不是歌曲；本地结果并非模型乐评。'] : []),
      '', '一、本地信号分析（非模型乐评）', report.scope.local, report.scope.pitch_contour, report.scope.energy,
      `时长：${formatTime(r.duration)}（${r.duration} 秒）`, `采样率：${formatNumber(r.sample_rate, 0)} Hz`,
      `节拍候选：${formatNumber(m.bpm)} BPM；${m.bpm_note || '未提供说明'}`,
      `调性候选：${m.key_candidate || '—'}；${m.key_note || '未提供说明'}`,
      `活跃帧电平跨度（P95−P10，非 LRA）：${formatNumber(m.dynamic_range_db)} dB`, `峰值电平：${formatNumber(m.peak_dbfs)} dBFS`,
      `RMS 电平：${formatNumber(m.rms_dbfs)} dBFS`, `音色重心：${formatNumber(m.brightness_hz, 0)} Hz`,
      '', '信号摘要：', ...(r.local_summary.length ? r.local_summary.map((s) => `- ${s}`) : ['- 未提供']),
      '', '本地警告：', ...(r.warnings.length ? r.warnings.map((s) => `- ${s}`) : ['- 后端未提供；不代表结果没有不确定性']),
      '', '时间段证据（非主歌／副歌划分）：'
    ];
    if (!r.segments.length) lines.push('未返回时间段证据。');
    r.segments.forEach((segment) => {
      lines.push(`[${segment.id}] ${rangeText(segment.start, segment.end)}（${segment.start ?? '未知'}–${segment.end ?? '未知'} 秒）`,
        `能量 ${formatNumber(segment.energy_db)} dB；音色重心 ${formatNumber(segment.brightness_hz, 0)} Hz；起音 ${formatNumber(segment.onsets_per_second)} 次/秒；主导音高代理 ${formatNumber(segment.pitch_midi)} MIDI（非主旋律）`,
        `音高代理跨度 ${segment.pitch_span_semitones === null ? '数据不足' : `${formatNumber(segment.pitch_span_semitones)} 半音`}；趋势 ${segment.melody_direction}；${segment.similar_segment ? `音级分布最近 ${segment.similar_segment}（${formatNumber(segment.similarity, 2)}，${segment.similarity_label || '仅作参考'}）` : '没有可比的相邻段落'}`,
        ...segment.observations.map((s) => `- ${s}`));
    });
    lines.push('', '二、成分拆分', report.scope.separation);
    const separation = r.separation;
    if (!separation) lines.push('后端未返回拆分结果。');
    else {
      lines.push(`状态：${separation.status}`, `方法：${separation.method || '未提供'}；采样率：${formatNumber(separation.sample_rate, 0)} Hz`,
        `说明：${separation.message || '未提供'}`, '成分音轨（不保存临时音频地址）：',
        ...(separation.stems.length ? separation.stems.map((stem) => `- ${stem.id}：${stem.label || '未命名'}`) : ['- 未返回']),
        '拆分局限：', ...(separation.limitations.length ? separation.limitations.map((item) => `- ${item}`) : ['- 未提供额外说明；不代表无局限。']));
    }
    lines.push('', '三、模型标签证据', report.scope.music_tags);
    const tags = r.music_tags;
    const labelText = (labels) => labels.map((item) => `${item.label}：分数 ${formatNumber(item.score, 3)}`).join('；') || '未返回标签分数';
    if (!tags) lines.push('后端未提供模型标签，不视为模型已运行。');
    else {
      lines.push(`状态：${tags.status}；说明：${tags.message || '未提供'}`, `模型：${tags.model || '未提供'}`, `来源：${tags.source || '未提供'}`, `许可：${tags.license || '未提供'}`);
      if (tags.status === 'ready') {
        lines.push('整体标签：', labelText(tags.labels), '分段标签：');
        if (!tags.segments.length) lines.push('- 未提供分段标签。');
        for (const segment of tags.segments) lines.push(`- ${rangeText(segment.start, segment.end)}（${segment.start ?? '未知'}–${segment.end ?? '未知'} 秒）：${labelText(segment.labels)}`);
      } else lines.push('无可用模型标签，不生成替代结论。');
      lines.push('标签局限：', ...(tags.limitations.length ? tags.limitations.map((item) => `- ${item}`) : ['- 未提供额外说明；分数不是概率。']));
    }
    lines.push('', '四、云端采样评价（不代表完整聆听）', report.scope.cloud, '采样计划：', report.scope.sampling_plan);
    const plan = report.cloud_review.sampling_plan;
    if (plan.length) {
      lines.push(...plan.map((range) => `- ${rangeText(range.start, range.end)}（${range.start ?? '未知'}–${range.end ?? '未知'} 秒）`));
      const valid = plan.filter((range) => validRange(range.start, range.end));
      lines.push(`有效区间合计（区间相加）：${formatNumber(valid.reduce((sum, range) => sum + range.end - range.start, 0))} 秒${valid.length < plan.length ? '；存在无效区间，无法确认完整计划' : ''}`);
    } else lines.push('- 后端未提供计划，无法确认计划区间或总时长。');
    lines.push('实际 coverage 区间：');
    const coverage = report.cloud_review.coverage;
    lines.push(...(coverage.length ? coverage.map((range) => `- ${rangeText(range.start, range.end)}（${range.start ?? '未知'}–${range.end ?? '未知'} 秒）`) : ['- 后端未提供实际覆盖区间，不能推断全曲已评价。']));
    const review = report.cloud_review.review;
    if (!review) {
      lines.push('尚未生成云端评价。可完成配置与授权后再请求；本地指标仍可独立使用。');
    } else {
      lines.push(`模型：${review.provider || '未提供'} / ${review.model || '未提供'}`, '', '采样摘要：', review.summary, '', '评价与证据：');
      for (const d of review.dimensions) lines.push(`${d.name}（${d.certainty}）：${d.assessment}`, `证据 ID：${d.evidence_ids.join('、') || '未关联'}`);
      lines.push('', '可回听时刻：');
      for (const moment of review.moments) lines.push(`${rangeText(moment.start, moment.end)}（${moment.start ?? '未知'}–${moment.end ?? '未知'} 秒）`,
        `主题：${moment.dimension || '未标注'}`, `模型观测：${moment.observation}`, `音乐概念：${moment.concept || '未单独提供，不自动补写'}`, `模型解释（待回听核查）：${moment.interpretation}`);
      lines.push('', '评价限制：', ...(review.limitations.length ? review.limitations.map((s) => `- ${s}`) : ['- 服务未返回额外限制；仅限实际采样区间。']));
    }
    return lines.join('\n');
  }

  function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[character]));
  }

  function htmlReport(report) {
    const r = report.local_analysis;
    const m = r.metrics;
    const tags = r.music_tags;
    const review = report.cloud_review.review;
    const e = escapeHTML;
    const metricRows = [
      ['时长', `${formatTime(r.duration)}（${r.duration} 秒）`],
      ['采样率', `${formatNumber(r.sample_rate, 0)} Hz`],
      ['节拍候选', `${formatNumber(m.bpm)} BPM；${m.bpm_note || '未提供说明'}`],
      ['调性候选', `${m.key_candidate || '—'}；${m.key_note || '未提供说明'}`],
      ['活跃帧电平跨度', `${formatNumber(m.dynamic_range_db)} dB（P95−P10，非 LRA）`],
      ['峰值 / RMS', `${formatNumber(m.peak_dbfs)} / ${formatNumber(m.rms_dbfs)} dBFS`],
      ['音色重心', `${formatNumber(m.brightness_hz, 0)} Hz`]
    ].map(([name, value]) => `<div class="metric"><span>${e(name)}</span><strong>${e(value)}</strong></div>`).join('');
    const segmentRows = r.segments.map((segment) => `<tr>
      <td>${e(segment.id)}</td>
      <td>${e(rangeText(segment.start, segment.end))}</td>
      <td>${e(formatNumber(segment.energy_db))} dB</td>
      <td>${e(formatNumber(segment.brightness_hz, 0))} Hz</td>
      <td>${e(formatNumber(segment.onsets_per_second))}/s</td>
      <td>${segment.pitch_span_semitones === null ? '—' : `${e(formatNumber(segment.pitch_span_semitones))} 半音`}</td>
      <td>${e(segment.melody_direction)}</td>
      <td>${segment.similar_segment ? e(`${segment.similar_segment} · ${formatNumber(segment.similarity, 2)}`) : '—'}</td>
    </tr>`).join('');
    const tagText = (labels) => labels.map((item) => `${item.label} ${formatNumber(item.score, 3)}`).join('；') || '未返回';
    const tagSection = tags && tags.status === 'ready'
      ? `<p><strong>整体标签：</strong>${e(tagText(tags.labels))}</p>
         <p><strong>分段标签：</strong></p><ul>${(tags.segments.length ? tags.segments : []).map((segment) => `<li>${e(rangeText(segment.start, segment.end))}：${e(tagText(segment.labels))}</li>`).join('') || '<li>未提供</li>'}</ul>
         <p class="muted">未校准模型分数，不是概率，也不是确认的曲风或乐器。</p>`
      : `<p class="muted">${e(tags ? `${tags.status}：${tags.message || '无可用标签'}` : '未提供模型标签')}</p>`;
    const reviewSection = review ? `
      <p class="muted">请求配置：${e(review.provider || '未提供')} / ${e(review.model || '未提供')}</p>
      <p class="lead">${e(review.summary)}</p>
      <h3>实际采样覆盖</h3>
      <p>${report.cloud_review.coverage.map((range) => `<span class="chip">${e(rangeText(range.start, range.end))}</span>`).join('') || '未提供'}</p>
      ${review.dimensions.map((dimension) => `<div class="dimension"><h3>${e(dimension.name)} <span class="certainty">${e(dimension.certainty)}</span></h3><p>${e(dimension.assessment)}</p><p class="muted">证据 ID：${e(dimension.evidence_ids.join('、') || '未关联')}</p></div>`).join('')}
      <h3>值得回听的时刻</h3>
      ${review.moments.map((moment) => `<div class="moment"><strong>${e(rangeText(moment.start, moment.end))} · ${e(moment.dimension || '未标注主题')}</strong><p>模型观测：${e(moment.observation)}</p><p>音乐概念：${e(moment.concept || '未单独提供，不自动补写')}</p><p>模型解释（待回听核查）：${e(moment.interpretation)}</p></div>`).join('') || '<p class="muted">未返回可定位时刻。</p>'}
      <h3>评价的边界</h3><ul>${review.limitations.map((item) => `<li>${e(item)}</li>`).join('')}</ul>`
      : `<p class="muted">尚未生成云端评价。本地信号结果可独立使用，云评不是必需项。</p>`;
    return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SongScope 报告 · ${e(r.filename)}</title>
<style>
:root{color-scheme:light}*{box-sizing:border-box}body{max-width:980px;margin:0 auto;padding:40px 28px 64px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;color:#202A32;background:#F5F7F8}
header{border-bottom:2px solid #11685F;padding-bottom:18px;margin-bottom:28px}h1{font-size:24px;margin:0 0 6px}h2{font-size:17px;margin:36px 0 12px;padding-bottom:6px;border-bottom:1px solid #D8DFE5}h3{font-size:13px;margin:18px 0 6px}p{margin:6px 0}.muted{color:#546371;font-size:12px}.lead{font-size:15px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px 18px;margin:14px 0}.metric{display:flex;justify-content:space-between;gap:12px;border-bottom:1px dotted #D8DFE5;padding:4px 0}.metric span{color:#546371}.metric strong{font-weight:600;text-align:right}
table{width:100%;border-collapse:collapse;font-size:12px;margin-top:10px}th,td{border-bottom:1px solid #D8DFE5;padding:7px 8px;text-align:left;vertical-align:top}th{background:#EDF1F2;font-weight:600;white-space:nowrap}
.note{background:#F0F3F4;border-left:3px solid #11685F;padding:10px 14px;margin:12px 0;font-size:12px;color:#546371}
.chip{display:inline-block;border:1px solid #B4D1CA;background:#E7F3F1;color:#11685F;border-radius:3px;padding:1px 7px;margin:2px 4px 2px 0;font-size:12px}
.dimension,.moment{border-top:1px solid #E3E8EB;padding-top:10px;margin-top:10px}.certainty{font-size:10px;font-weight:600;color:#775B2C;background:#FAF7EF;border:1px solid #EBDFC4;border-radius:3px;padding:1px 5px;vertical-align:middle}
ul{padding-left:20px;margin:6px 0}footer{margin-top:40px;padding-top:14px;border-top:1px solid #D8DFE5;color:#546371;font-size:11px}
@media print{body{background:#fff;padding:0}.chip{background:#fff}}
</style></head><body>
<header><p class="muted">SongScope / 听见结构 · 原型报告</p><h1>${e(r.filename)}</h1><p class="muted">生成时间：${e(report.generated_at)}${report.source.synthetic_demo ? ' · 合成测试音频，不是歌曲' : ''}</p></header>
<div class="note">本报告把可复算的信号证据、模型提示和主观听感分开列出，不输出客观总分。时间证据不等于已人工抽听通过；云端评价只覆盖实际采样区间。</div>
<h2>一、本地信号</h2>
<div class="metrics">${metricRows}</div>
<p class="muted">${e(report.scope.local)}</p>
<h3>信号摘要</h3><ul>${r.local_summary.map((item) => `<li>${e(item)}</li>`).join('')}</ul>
<h3>阅读边界</h3><ul>${r.warnings.map((item) => `<li>${e(item)}</li>`).join('')}</ul>
<h2>二、时间段证据</h2>
<p class="muted">段号由声学变化启发式划分，不自动等同于前奏、主歌或副歌；“趋势”来自主导音高代理的线性拟合（每 10 秒半音数），可能跟随伴奏或泛音。</p>
<table><thead><tr><th>段</th><th>时间</th><th>能量</th><th>亮度</th><th>起音</th><th>音高代理跨度</th><th>趋势</th><th>音级分布最近</th></tr></thead><tbody>${segmentRows || '<tr><td colspan="8">未返回时间段证据。</td></tr>'}</tbody></table>
<h2>三、成分拆分与模型标签</h2>
<p class="muted">${e(report.scope.separation)}</p>
${r.separation ? `<p>状态：${e(r.separation.status)}；方法：${e(r.separation.method || '未提供')}</p><ul>${r.separation.limitations.map((item) => `<li>${e(item)}</li>`).join('')}</ul>` : '<p class="muted">后端未返回拆分结果。</p>'}
${tagSection}
<h2>四、云端采样评价</h2>
<p class="muted">${e(report.scope.cloud)} 采样只代表实际发送的片段，不能据此推断整首。</p>
${reviewSection}
<footer>SongScope / 听见结构 · 听感可以主观，证据应当具体。本文件不包含密钥或临时播放地址。</footer>
</body></html>`;
  }

  function downloadReport(format) {
    const report = reportData();
    if (!report) return;
    try {
      const payload = format === 'json'
        ? { content: JSON.stringify(report, null, 2), type: 'application/json;charset=utf-8', extension: 'json', label: 'JSON' }
        : format === 'html'
          ? { content: htmlReport(report), type: 'text/html;charset=utf-8', extension: 'html', label: 'HTML' }
          : { content: `\uFEFF${textReport(report)}`, type: 'text/plain;charset=utf-8', extension: 'txt', label: '文字' };
      const blob = new Blob([payload.content], { type: payload.type });
      const url = URL.createObjectURL(blob);
      downloadURLs.add(url);
      const link = document.createElement('a');
      const filename = report.source.filename.replace(/\.[^.]+$/, '').replace(/[<>:"/\\|?*\u0000-\u001F]/g, '_').slice(0, 100) || 'audio';
      link.href = url;
      link.download = `SongScope-${filename}-采样报告.${payload.extension}`;
      link.hidden = true;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => { URL.revokeObjectURL(url); downloadURLs.delete(url); }, 30000);
      ui.exportStatus.textContent = `已生成${payload.label}报告下载，不包含密钥或服务配置。`;
    } catch {
      ui.exportStatus.textContent = '报告下载失败，请检查浏览器是否允许下载后重试。';
      showMessage('报告下载失败，现有分析结果仍然保留。', 'error');
    }
  }

  const wait = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

  async function waitForStop() {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      await wait(500);
      try {
        await fetch('/api/health', { cache: 'no-store', redirect: 'error' });
      } catch {
        document.body.dataset.stopped = 'true';
        showMessage('本机服务已停止。可以关闭此窗口；下次双击桌面 SongScope 重新启动。', 'success', 100);
        return;
      }
    }
    showMessage('服务尚未完全退出；请稍等后关闭窗口，不要重复启动。', 'error');
  }

  async function stopService() {
    if (state.stopped || (state.lab && !state.lab.canLeave())) return;
    if (!window.confirm('停止本机服务会结束当前分析与云评任务，并清理临时音频。确定停止？')) return;
    ui.stopService.disabled = true;
    ui.stopService.textContent = '正在停止…';
    try {
      const response = await fetch('/api/shutdown', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10000)
      });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(text(detail.detail, '无法从页面停止服务。'));
      }
      state.stopped = true;
      state.busy = false;
      state.operation = null;
      state.pollPaused = false;
      if (state.pollTimer) clearTimeout(state.pollTimer);
      showMessage('服务正在停止，临时音频将一并清理。', 'busy');
      syncControls();
      await waitForStop();
    } catch (error) {
      ui.stopService.disabled = false;
      ui.stopService.textContent = '停止本机服务';
      showMessage(error?.message || '停止失败，服务仍在运行。', 'error');
    }
  }

  for (const tab of document.querySelectorAll('.workspace-tabs [role="tab"]')) {
    tab.addEventListener('click', () => switchView(tab.dataset.view));
    tab.addEventListener('keydown', (event) => {
      const tabs = [...document.querySelectorAll('.workspace-tabs [role="tab"]')];
      const index = tabs.indexOf(tab);
      const next = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length
        : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : null;
      if (next === null) return;
      event.preventDefault();
      switchView(tabs[next].dataset.view, true);
    });
  }
  for (const button of document.querySelectorAll('[data-open-view]')) {
    button.addEventListener('click', () => { switchView(button.dataset.openView, true); $('tab-' + state.view).scrollIntoView({ block: 'nearest' }); });
  }
  for (const button of document.querySelectorAll('[data-topic]')) {
    button.addEventListener('click', () => {
      state.topic = button.dataset.topic;
      state.lessonIndex = 0;
      renderStudy();
    });
  }
  ui.lessonSelect.addEventListener('change', () => { state.lessonIndex = Number(ui.lessonSelect.value); renderLesson(); });
  ui.exportHTML.addEventListener('click', () => downloadReport('html'));
  ui.stopService.addEventListener('click', () => { void stopService(); });
  ui.pagePrev.addEventListener('click', () => changeSegmentPage(-1));
  ui.pageNext.addEventListener('click', () => changeSegmentPage(1));
  ui.choose.addEventListener('click', () => ui.input.click());
  ui.input.addEventListener('change', () => { const file = ui.input.files?.[0]; if (file) void selectFile(file); });
  ui.clear.addEventListener('click', () => {
    if (state.lab && !state.lab.canLeave()) return;
    resetSession();
    forgetJobInURL();
    ui.key.value = '';
    showMessage('已清空音频与本页结果。选择文件，开始新的分析。');
    ui.choose.focus();
  });
  ui.demo.addEventListener('click', () => { void loadDemo(); });
  ui.analyze.addEventListener('click', () => { void startAnalysis(); });
  ui.review.addEventListener('click', () => { void startReview(); });
  try { ui.autoReview.checked = localStorage.getItem('songscope.autoReview') !== 'off'; } catch { ui.autoReview.checked = false; }
  ui.autoReview.addEventListener('change', () => {
    cancelAutomaticReview();
    if (ui.autoReview.checked) state.autoReviewNotice = state.busy || state.result
      ? '已开启，将用于下一首新分析的歌曲；当前任务不会补发，已提交的请求不受影响。' : '';
    try { localStorage.setItem('songscope.autoReview', ui.autoReview.checked ? 'on' : 'off'); } catch {
      state.autoReviewNotice = '浏览器无法保存偏好；此选择仅在本页有效。';
    }
    syncControls();
  });
  ui.saveProfile.addEventListener('click', () => { void manageCloudProfile('POST'); });
  ui.restoreProfile.addEventListener('click', restoreCloudProfile);
  ui.forgetProfile.addEventListener('click', () => { void manageCloudProfile('DELETE'); });
  ui.resume.addEventListener('click', () => {
    if (!state.pollPaused || !state.jobId) return;
    state.pollPaused = false;
    state.pollFailures = 0;
    showMessage('正在恢复查询已有任务，不会重新提交…', 'busy', state.progress);
    syncControls();
    void pollJob(state.version);
  });
  ui.provider.addEventListener('change', () => {
    cancelAutomaticReview();
    const models = { qwen: 'qwen3.8-omni-flash', openai: 'gpt-audio', gemini: 'gemini-2.5-flash' };
    ui.model.value = models[ui.provider.value] || '';
    ui.base.value = ui.provider.value === 'openai' ? 'https://api.openai.com/v1' : '';
    ui.key.value = '';
    ui.consent.checked = false;
    cloudProfile.message = '';
    if (cloudProfile.saved?.provider === ui.provider.value) restoreCloudProfile();
    syncControls();
  });
  for (const control of [ui.key, ui.model, ui.base, ui.consent]) {
    control.addEventListener('input', () => {
      if (control !== ui.consent) cancelAutomaticReview();
      if (control === ui.base || control === ui.model) ui.consent.checked = false;
      if (control === ui.base) ui.key.value = '';
      cloudProfile.message = '';
      syncControls();
    });
  }
  ui.exportText.addEventListener('click', () => downloadReport('text'));
  ui.exportJSON.addEventListener('click', () => downloadReport('json'));

  let dragDepth = 0;
  ui.drop.addEventListener('dragenter', (event) => { event.preventDefault(); dragDepth += 1; ui.drop.classList.add('is-dragging'); });
  ui.drop.addEventListener('dragover', (event) => { event.preventDefault(); if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'; });
  ui.drop.addEventListener('dragleave', () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) ui.drop.classList.remove('is-dragging'); });
  ui.drop.addEventListener('drop', (event) => {
    event.preventDefault();
    dragDepth = 0;
    ui.drop.classList.remove('is-dragging');
    const files = event.dataTransfer?.files;
    if (!files?.length) return;
    if (files.length !== 1) {
      showMessage('一次请选择一个音频文件。当前文件和任务未改变。', 'error', state.busy ? state.progress : null);
      return;
    }
    void selectFile(files[0]);
  });
  // Prevent a dropped file outside the upload target from navigating away.
  for (const type of ['dragover', 'drop']) document.addEventListener(type, (event) => {
    if (Array.from(event.dataTransfer?.types || []).includes('Files')) event.preventDefault();
  });

  ui.track.addEventListener('change', () => changeTrack(ui.track.value));
  ui.stopPreview.addEventListener('click', () => stopPreview('试听已停止。', { resetLoop: true }));
  ui.loopPreview.addEventListener('change', syncPreviewControls);
  ui.audio.addEventListener('loadedmetadata', () => {
    if (!state.file || ui.audio.readyState < 1 || ui.audio.currentSrc !== ui.audio.src) return;
    const seconds = number(ui.audio.duration);
    if (seconds !== null && seconds > MAX_DURATION + 0.15) {
      resetSession();
      showMessage('音频超过 10 分钟，已停止本页处理。请截取较短片段后重试。', 'error');
      return;
    }
    if (seconds !== null && seconds > 0 && !state.result) state.duration = seconds;
    ui.playbackMessage.textContent = '音频已载入。点击“试听该段”播放到段尾，或用波形定位。';
    if (state.preview?.phase === 'loading') void playPreview(state.preview);
    else if (state.pendingSeek !== null) positionAudio(state.pendingSeek);
    updatePlayback();
  });
  ui.audio.addEventListener('error', () => {
    if (!state.file || !ui.audio.getAttribute('src') || !ui.audio.error) return;
    stopPreview('音频加载失败，试听已停止。', { resetLoop: true });
    if (state.track !== 'mix') {
      changeTrack('mix');
      ui.playbackMessage.textContent = '成分音轨无法播放，已返回混音；不会自动继续试听。';
    } else if (state.serverAudio && state.objectURL && ui.audio.src === state.serverAudio) {
      state.serverAudio = null;
      setAudioSource(state.objectURL, '后端混音暂不可用，正在尝试原始文件；请重新点击试听。');
    } else {
      ui.playbackMessage.textContent = '浏览器无法播放此音频。仍可提交基础分析；分析后将尝试后端音频，或请转换为 WAV / MP3。';
    }
  });
  ui.audio.addEventListener('seeking', () => {
    const preview = state.preview;
    if (!preview) return;
    clearTimeout(state.previewTimer);
    if (preview.expectedSeek !== null && Math.abs(ui.audio.currentTime - preview.expectedSeek) < 0.15) return;
    stopPreview('播放器已手动定位，片段试听与循环已结束。', { resetLoop: true });
  });
  ui.audio.addEventListener('seeked', () => {
    if (state.preview) state.preview.expectedSeek = null;
    checkPreviewBoundary();
  });
  ui.audio.addEventListener('pause', () => {
    if (!state.preview || state.preview.phase === 'loading' || !ui.audio.paused) return;
    if (ui.audio.ended) { checkPreviewBoundary(); return; }
    stopPreview('播放器已暂停，片段试听已结束。', { pause: false });
  });
  ui.audio.addEventListener('ended', () => {
    checkPreviewBoundary();
    if (state.preview?.phase === 'playing' && ui.audio.ended) stopPreview('音频提前结束，未完成所选片段。');
  });
  for (const type of ['timeupdate', 'playing', 'ratechange']) ui.audio.addEventListener(type, checkPreviewBoundary);
  ui.audio.addEventListener('waiting', () => { clearTimeout(state.previewTimer); });
  for (const type of ['timeupdate', 'seeked', 'durationchange', 'ended']) ui.audio.addEventListener(type, updatePlayback);
  ui.canvas.addEventListener('click', (event) => {
    if (ui.canvas.getAttribute('aria-disabled') === 'true' || event.button !== 0) return;
    const rect = ui.canvas.getBoundingClientRect();
    ui.canvas.focus();
    seek(clamp((event.clientX - rect.left) / rect.width, 0, 1) * duration());
  });
  ui.canvas.addEventListener('keydown', handleTimelineKey);
  if ('ResizeObserver' in window) new ResizeObserver(queueDraw).observe(ui.canvas.parentElement);
  else window.addEventListener('resize', queueDraw);

  // Background timers can be throttled: do not let a bounded preview overrun there.
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && state.preview) stopPreview('页面已进入后台，片段试听已停止；返回后可重新试听。', { resetLoop: true, restoreFocus: false });
  });
  window.addEventListener('pagehide', () => {
    resetSession();
    ui.key.value = '';
    for (const url of downloadURLs) URL.revokeObjectURL(url);
    downloadURLs.clear();
  });
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) showMessage('页面已恢复。为保护隐私，音频和密钥已清空，请重新选择。');
  });
  state.lab = window.createSongScopeLab({
    audio: ui.audio,
    context: () => ({ result: state.result, jobId: state.jobId, topic: state.topic, track: state.track, stems: state.sourceStems, busy: state.busy, stopped: state.stopped }),
    guide: () => buildStudy(state.result, state.topic),
    track: changeTrack,
    topic: (topic) => { state.topic = topic; state.lessonIndex = 0; renderStudy(); },
    stop: () => { stopPreview('试听已暂停。', { resetLoop: true }); ui.audio.pause(); },
    loop: (enabled) => { ui.loopPreview.checked = enabled; syncPreviewControls(); },
    play: (clips, loop) => {
      ui.loopPreview.checked = loop;
      const clip = clips[0];
      startPreview(clip.start, clip.end, clip.label, document.activeElement);
      if (state.preview && clips.length > 1) state.preview.sequence = { clips, index: 0 };
    },
    stems: (stems) => {
      state.sourceStems = array(stems).filter(item => ['vocals', 'drums', 'bass', 'other'].includes(item.id) && safeAudioURL(item.audio_url, item.id));
      for (const option of [...ui.track.options]) if (['vocals', 'drums', 'bass', 'other'].includes(option.value)) option.remove();
      for (const stem of state.sourceStems) {
        const option = el('option', '', stem.label);
        option.value = stem.id;
        ui.track.append(option);
      }
      ui.track.value = state.track;
    },
    open: async (jobId, notebook) => {
      if (!JOB_ID_PATTERN.test(jobId)) throw new Error('存档未返回有效任务编号。');
      resetSession();
      rememberJobInURL(jobId);
      await recoverFromQuery();
      if (!state.result || state.jobId !== jobId) throw new Error('存档音频尚未恢复，请返回总览重试。');
      state.lab.restore(notebook);
      switchView('study', true);
    }
  });
  // Explicitly clear any browser-restored credentials/consent on initial load.
  ui.key.value = '';
  ui.consent.checked = false;
  renderResults();
  syncControls();
  void manageCloudProfile('GET');
  void recoverFromQuery();
})();
