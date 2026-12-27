(() => {
  'use strict';
  const TOPICS = {
    melody: { question: '这两句，哪里一样，哪里不一样？', checks: ['只跟随一个人声或主奏', '比较了句首与句尾', '试着哼出了重复的部分'] },
    structure: { question: '从 A 到 B，是什么发生了变化？', checks: ['比较了声部的进入与退出', '把音量变化与材料变化分开', '回听了段落交界的上下文'] },
    groove: { question: '鼓与贝斯，怎样一起组织律动？', checks: ['先轻拍了稳定脉冲', '分别注意鼓点和低音的落点', '给曲风猜测写了不止一种依据'] }
  };
  const LABELS = { mix: '混音', vocals: '人声', drums: '鼓', bass: '贝斯', other: '其他伴奏' };
  const validClip = (clip, duration) => Boolean(clip && Number.isFinite(clip.start) && Number.isFinite(clip.end) && clip.start >= 0 && clip.end > clip.start && clip.end <= duration);
  const stamp = value => `${Math.floor(value / 60).toString().padStart(2, '0')}:${Math.floor(value % 60).toString().padStart(2, '0')}`;
  const node = (tag, text, className = '') => {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  };

  window.createSongScopeLab = bridge => {
    const $ = id => document.getElementById(id);
    const refs = Object.fromEntries(['question', 'cue', 'map', 'play-a', 'play-b', 'play-pair', 'stop', 'loop', 'speed', 'play-status', 'separate', 'separation-status', 'separation-refresh', 'checklist', 'notes', 'reveal', 'reference', 'theory', 'lesson', 'save', 'save-status', 'export'].map(id => [id, $(`lab-${id}`)]));
    let jobId = null;
    let resultReady = false;
    let topic = 'melody';
    let slot = 'a';
    let clips = { a: { start: 0, end: 0 }, b: { start: 0, end: 0 } };
    let checked = new Set();
    let revealed = false;
    let dirty = false;
    let revision = 0;
    let timer = null;
    let generation = 0;
    let separation = { status: 'idle', stems: [] };
    let capability = null;
    let saving = false;
    let opening = false;
    let submitting = false;
    let uncertain = false;
    let statusRequest = 0;
    let downloadURL = null;

    async function api(path, method = 'GET', body) {
      const response = await fetch(path, { method, credentials: 'same-origin', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(90000), ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : `请求失败（${response.status}），请稍后重试。`);
      return payload;
    }

    function changed() {
      revision += 1;
      dirty = true;
      refs['save-status'].textContent = '有未保存的修改。保存后，重启仍可接着听。';
    }

    function notebook() {
      return { topic, clips: structuredClone(clips), notes: refs.notes.value, checked: [...checked], revealed };
    }

    function paintClips() {
      for (const key of ['a', 'b']) for (const side of ['start', 'end']) $(`lab-${key}-${side}`).value = String(clips[key][side]);
    }

    function setClip(key, start, end) {
      clips[key] = { start: Math.round(start * 10) / 10, end: Math.floor(end * 10) / 10 };
      paintClips();
      changed();
      sync();
    }

    function paintReference() {
      refs.reference.hidden = !revealed;
      refs.lesson.hidden = !revealed;
      refs.reveal.textContent = revealed ? '收起解释，回到声音' : '查看概念与模型线索';
      refs.reveal.setAttribute('aria-expanded', String(revealed));
      refs.theory.replaceChildren();
      for (const concept of (window.SONGSCOPE_THEORY || []).filter(item => item.topic === topic)) {
        const card = node('details', undefined, 'theory-card');
        card.append(node('summary', concept.title));
        card.append(node('p', concept.definition));
        card.append(node('p', `怎么听 · ${concept.listen}`, 'theory-listen'));
        card.append(node('p', `试一试 · ${concept.exercise}`));
        card.append(node('p', concept.pitfall, 'helper-text'));
        const link = node('a', `概念来源：${concept.sourceTitle}`, 'theory-source');
        try {
          const url = new URL(concept.sourceUrl);
          if (url.protocol === 'https:') { link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer'; }
        } catch { /* Invalid references remain plain text. */ }
        card.append(link);
        refs.theory.append(card);
      }
      refs.theory.append(node('p', '以上为教材概念的中文学习释义，来源不证明本曲采用了该手法；下方模型判断仍需回听核查。', 'helper-text'));
    }

    function paintChecklist() {
      refs.checklist.replaceChildren();
      TOPICS[topic].checks.forEach((text, index) => {
        const id = `${topic}-${index}`;
        const label = node('label');
        const input = node('input');
        input.type = 'checkbox';
        input.checked = checked.has(id);
        input.addEventListener('change', () => {
          if (input.checked) checked.add(id); else checked.delete(id);
          changed();
        });
        label.append(input, node('span', text));
        refs.checklist.append(label);
      });
    }

    function paintMap() {
      refs.map.replaceChildren();
      const result = bridge.context().result;
      if (!result) return;
      for (const segment of result.segments.filter(item => validClip(item, result.duration))) {
        const button = node('button', `${segment.id} · ${stamp(segment.start)}`);
        button.type = 'button';
        button.style.flexGrow = String(segment.end - segment.start);
        button.title = `${stamp(segment.start)} — ${stamp(segment.end)}，填入 ${slot.toUpperCase()} 的前 8 秒`;
        button.addEventListener('click', () => setClip(slot, segment.start, Math.min(segment.end, segment.start + 8, result.duration)));
        refs.map.append(button);
      }
    }

    function paintSeparation() {
      const busy = ['queued', 'running'].includes(separation.status);
      const message = separation.message || ({ idle: '按需生成四分轨，仅在本机计算。', queued: '分轨任务正在排队，可继续回听混音。', running: '正在本机分离，可继续回听混音。', ready: '四分轨已就绪。它们是模型估计，不是原始录音轨。', failed: '本次分离失败，混音和原分析不受影响。', unavailable: '分离环境或模型尚未就绪。' }[separation.status]);
      refs['separation-status'].textContent = message + (separation.status === 'ready' && Number.isFinite(separation.elapsed_seconds) ? ` · ${Math.round(separation.elapsed_seconds)} 秒 · ${separation.device || '本机'}` : '');
      refs.separate.textContent = busy ? '正在分离…' : separation.status === 'ready' ? '四分轨已就绪' : separation.status === 'failed' ? '重试本机分离' : '生成四分轨';
      refs['separation-refresh'].hidden = !uncertain;
      sync();
    }

    async function readSeparation() {
      if (!jobId || bridge.context().stopped) return;
      clearTimeout(timer);
      const id = jobId;
      const token = generation;
      const requestId = ++statusRequest;
      try {
        const payload = await api(`/api/source-separation/${id}`);
        if (id !== jobId || token !== generation || requestId !== statusRequest) return;
        separation = payload;
        uncertain = false;
        bridge.stems(payload.status === 'ready' ? payload.stems : []);
        paintSeparation();
        if (['queued', 'running'].includes(payload.status)) timer = setTimeout(readSeparation, 1500);
      } catch (error) {
        if (id !== jobId || token !== generation || requestId !== statusRequest) return;
        uncertain = true;
        refs['separation-status'].textContent = `无法查询分轨状态：${error.message} 不会重新提交。`;
        refs['separation-refresh'].hidden = false;
        sync();
      }
    }

    async function separate() {
      if (refs.separate.disabled || !jobId) return;
      const token = generation;
      const id = jobId;
      submitting = true;
      statusRequest += 1;
      clearTimeout(timer);
      sync();
      refs['separation-status'].textContent = '正在提交本机分轨任务…';
      try {
        await api(`/api/source-separation/${id}`, 'POST', {});
        if (id !== jobId || token !== generation) return;
        await readSeparation();
      } catch (error) {
        if (id !== jobId || token !== generation) return;
        uncertain = true;
        refs['separation-status'].textContent = `提交结果未确认：${error.message} 请先查询已有任务，不自动重试。`;
        refs['separation-refresh'].hidden = false;
      } finally {
        if (id === jobId && token === generation) { submitting = false; sync(); }
      }
    }

    async function refreshLibrary() {
      const target = $('library-list');
      $('library-refresh').disabled = true;
      try {
        const data = await api('/api/library');
        target.replaceChildren();
        for (const project of data.projects || []) {
          const row = node('div', undefined, 'library-entry');
          const description = node('div');
          description.append(node('strong', project.filename), node('span', `${stamp(project.duration)} · 保存在本机`));
          const button = node('button', '继续学习 →', 'text-button');
          button.type = 'button';
          button.addEventListener('click', () => openProject(project.id));
          row.append(description, button);
          target.append(row);
        }
        $('library-status').textContent = data.projects?.length ? `${data.projects.length} 个学习项目 · 打开不会触发云评` : '还没有保存的项目。可以先分析一首歌，再去练习室。';
      } catch (error) { $('library-status').textContent = `无法读取项目列表：${error.message}`; }
      finally { $('library-refresh').disabled = false; }
    }

    function canLeave() {
      return !dirty || window.confirm('当前听辨笔记有未保存的修改。继续会放弃这些修改，确定？');
    }

    async function openProject(id) {
      if (opening || saving || bridge.context().busy || !/^[a-f0-9]{32}$/.test(id) || !canLeave()) return;
      opening = true;
      const token = generation;
      $('library-status').textContent = '正在恢复本机音频与笔记…';
      try {
        const data = await api(`/api/library/${id}/open`, 'POST', {});
        if (generation !== token) return;
        await bridge.open(data.job_id, data.notebook);
        $('library-status').textContent = '已恢复，未发起云端请求。';
      } catch (error) { $('library-status').textContent = `恢复失败：${error.message}`; }
      finally { opening = false; sync(); }
    }

    async function save() {
      if (refs.save.disabled || !jobId) return;
      const content = notebook();
      const token = generation;
      const version = revision;
      const id = jobId;
      saving = true;
      sync();
      refs['save-status'].textContent = '正在将音频、已有分轨和笔记保存到本机…';
      try {
        await api(`/api/library/${id}`, 'POST', { notebook: content });
        if (generation !== token || jobId !== id) return;
        dirty = revision !== version;
        refs['save-status'].textContent = dirty ? '已保存提交时的笔记；你刚才的新修改尚未保存。' : '已保存到本机。关闭窗口或重启服务后，可从歌曲总览继续。';
        void refreshLibrary();
      } catch (error) {
        if (generation === token) refs['save-status'].textContent = `保存未确认：${error.message} 当前笔记仍保留在页面。`;
      } finally {
        if (generation === token) { saving = false; sync(); }
      }
    }

    function exportNotes() {
      const ctx = bridge.context();
      if (!ctx.result) return;
      const lines = ['SongScope / 听辨笔记', ctx.result.filename, TOPICS[topic].question, '', `A：${clips.a.start} — ${clips.a.end} 秒`, `B：${clips.b.start} — ${clips.b.end} 秒`, '', '我的记录（未经自动判分）', refs.notes.value || '尚未填写', '', '已完成的练习', ...Object.entries(TOPICS).flatMap(([key, value]) => value.checks.filter((_, i) => checked.has(`${key}-${i}`))), '', '概念参考（不证明本曲使用了这些手法）', ...(window.SONGSCOPE_THEORY || []).filter(item => item.topic === topic).map(item => `${item.title}：${item.definition}\n${item.sourceTitle}\n${item.sourceUrl}`), '', '声部分离是模型估计，可能串音；本地分段不是主副歌标注。'];
      if (downloadURL) URL.revokeObjectURL(downloadURL);
      downloadURL = URL.createObjectURL(new Blob(['\ufeff', lines.join('\r\n')], { type: 'text/plain;charset=utf-8' }));
      const link = node('a');
      link.href = downloadURL;
      link.download = 'SongScope-听辨笔记.txt';
      document.body.append(link);
      link.click();
      link.remove();
    }

    function sync() {
      const ctx = bridge.context();
      const available = Boolean(ctx.result && jobId && !ctx.stopped);
      const validA = available && validClip(clips.a, ctx.result.duration);
      const validB = available && validClip(clips.b, ctx.result.duration);
      refs['play-a'].disabled = !validA;
      refs['play-b'].disabled = !validB;
      refs['play-pair'].disabled = !(validA && validB);
      refs.save.disabled = !(validA && validB) || saving || ctx.busy || submitting || uncertain || ['queued', 'running'].includes(separation.status);
      refs.export.disabled = !(validA && validB);
      refs.separate.disabled = !available || capability?.status === 'unavailable' || submitting || uncertain || ['queued', 'running', 'ready'].includes(separation.status);
      refs.speed.disabled = !available;
      for (const button of document.querySelectorAll('[data-lab-track]')) {
        button.disabled = !available || (button.dataset.labTrack !== 'mix' && !ctx.stems.some(item => item.id === button.dataset.labTrack));
        button.setAttribute('aria-pressed', String(ctx.track === button.dataset.labTrack));
      }
      for (const input of document.querySelectorAll('.lab-range input')) input.disabled = !available;
      for (const button of document.querySelectorAll('[data-lab-capture]')) button.disabled = !available;
    }

    function update() {
      const ctx = bridge.context();
      const newJob = ctx.jobId !== jobId;
      const newTopic = ctx.topic !== topic;
      if (newJob) {
        reset();
        jobId = ctx.jobId;
      }
      const newResult = Boolean(ctx.result) && !resultReady;
      resultReady = Boolean(ctx.result);
      topic = ctx.topic;
      refs.question.textContent = TOPICS[topic].question;
      if (newJob || newTopic || newResult) {
        const guide = bridge.guide();
        if (ctx.result && (newJob || newResult || (!dirty && !clips.a.end))) {
          const first = guide.clips[0] || { start: 0, end: Math.min(8, ctx.result.duration) };
          const second = guide.clips[1] || { start: Math.max(0, ctx.result.duration - 8), end: ctx.result.duration };
          clips = { a: { start: first.start, end: Math.min(first.end, first.start + 12) }, b: { start: second.start, end: Math.min(second.end, second.start + 12) } };
          paintClips();
        }
        refs.cue.textContent = ctx.result ? 'A / B 是回听起点，不是已经确认的相似旋律或主副歌；请自由调整。' : '导入并分析音频后，即可选取自己的 A / B 片段。';
        paintChecklist();
        paintReference();
        paintMap();
        if ((newJob || newResult) && jobId && ctx.result) void readSeparation();
        if (newTopic && ctx.result && !newJob) changed();
      }
      sync();
    }

    function reset() {
      generation += 1;
      statusRequest += 1;
      clearTimeout(timer);
      jobId = null;
      resultReady = false;
      clips = { a: { start: 0, end: 0 }, b: { start: 0, end: 0 } };
      checked = new Set();
      revealed = false;
      dirty = false;
      saving = false;
      submitting = false;
      uncertain = false;
      separation = { status: 'idle', stems: [] };
      refs.notes.value = '';
      refs.speed.value = '1';
      refs.loop.checked = false;
      bridge.audio.playbackRate = 1;
      refs['save-status'].textContent = '笔记尚未保存。显式保存会连同音频保留在本机，不发送云端。';
      paintClips();
      paintChecklist();
      paintReference();
      paintMap();
      paintSeparation();
    }

    function restore(content) {
      const ctx = bridge.context();
      if (!content || !ctx.result) return;
      for (const key of ['a', 'b']) if (validClip(content.clips?.[key], ctx.result.duration)) clips[key] = { ...content.clips[key] };
      refs.notes.value = typeof content.notes === 'string' ? content.notes.slice(0, 10000) : '';
      checked = new Set(Array.isArray(content.checked) ? content.checked : []);
      revealed = content.revealed === true;
      if (Object.hasOwn(TOPICS, content.topic)) bridge.topic(content.topic);
      topic = bridge.context().topic;
      dirty = false;
      paintClips();
      paintChecklist();
      paintReference();
      refs['save-status'].textContent = '已恢复本机保存的听辨笔记。修改后请再次保存。';
      sync();
    }

    function play(keys) {
      const ctx = bridge.context();
      if (!ctx.result || !keys.every(key => validClip(clips[key], ctx.result.duration))) return;
      bridge.play(keys.map(key => ({ ...clips[key], label: `练习 ${key.toUpperCase()}` })), refs.loop.checked);
      refs['play-status'].textContent = `${keys.map(key => key.toUpperCase()).join(' → ')} · ${LABELS[ctx.track] || '当前音轨'} · ${refs.loop.checked ? '循环开启' : '结束自动暂停'}`;
    }

    for (const key of ['a', 'b']) {
      refs[`play-${key}`].addEventListener('click', () => play([key]));
      for (const side of ['start', 'end']) $(`lab-${key}-${side}`).addEventListener('input', event => {
        clips[key][side] = event.target.value.trim() ? Number(event.target.value) : NaN;
        changed();
        sync();
        const ctx = bridge.context();
        refs['play-status'].textContent = ctx.result && validClip(clips[key], ctx.result.duration) ? '片段已更新；正在播放的试听不会被修改，下次点击生效。' : '请输入有效区间：开始小于结束，且不超过歌曲时长。';
      });
    }
    refs['play-pair'].addEventListener('click', () => play(['a', 'b']));
    refs.stop.addEventListener('click', () => { bridge.stop(); refs['play-status'].textContent = '已暂停。'; });
    refs.loop.addEventListener('change', () => { bridge.loop(refs.loop.checked); });
    refs.speed.addEventListener('change', () => { bridge.audio.preservesPitch = true; bridge.audio.playbackRate = Number(refs.speed.value); });
    refs.notes.addEventListener('input', changed);
    refs.reveal.addEventListener('click', () => { revealed = !revealed; paintReference(); changed(); });
    refs.save.addEventListener('click', save);
    refs.export.addEventListener('click', exportNotes);
    refs.separate.addEventListener('click', separate);
    refs['separation-refresh'].addEventListener('click', readSeparation);
    $('library-refresh').addEventListener('click', refreshLibrary);
    for (const button of document.querySelectorAll('[data-lab-slot]')) button.addEventListener('click', () => {
      slot = button.dataset.labSlot;
      for (const other of document.querySelectorAll('[data-lab-slot]')) other.setAttribute('aria-pressed', String(other === button));
      paintMap();
    });
    for (const button of document.querySelectorAll('[data-lab-capture]')) button.addEventListener('click', () => {
      const total = bridge.context().result?.duration;
      if (!total) return;
      const start = Math.max(0, Math.min(bridge.audio.currentTime, total - 0.5));
      setClip(button.dataset.labCapture, start, Math.min(start + 8, total));
    });
    for (const button of document.querySelectorAll('[data-lab-track]')) button.addEventListener('click', () => { bridge.track(button.dataset.labTrack); sync(); });
    window.addEventListener('beforeunload', event => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
    window.addEventListener('pagehide', () => { clearTimeout(timer); if (downloadURL) URL.revokeObjectURL(downloadURL); });
    void api('/api/separation-capability').then(value => {
      capability = value;
      if (value.status === 'unavailable' && separation.status === 'idle') refs['separation-status'].textContent = value.message || '本机分离环境未就绪；其余练习功能可用。';
      sync();
    }).catch(() => { refs['separation-status'].textContent = '暂时无法检查分离环境，完成分析后可再尝试。'; });
    void refreshLibrary();
    paintChecklist();
    paintReference();
    sync();
    return { update, sync, reset, restore, notebook, canLeave };
  };
})();
