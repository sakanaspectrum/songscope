"""Node/vm learning-lab regressions; all DOM, network and clocks are in memory."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="JavaScript unit checks require Node.js")

HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const appSource = fs.readFileSync(process.argv[2], 'utf8');
function extract(start, end) {
  const from = appSource.indexOf(start);
  const to = appSource.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, `Missing app.js definition: ${start}`);
  return appSource.slice(from, to);
}
const context = vm.createContext({assert, URL, URLSearchParams, Blob, structuredClone,
  config: JSON.parse(process.argv[3]),
  AbortSignal: {timeout: milliseconds => ({timeout: milliseconds})}});
context.evaluateApp = (start, end) => vm.runInContext(extract(start, end), context, {timeout: 2000});
vm.runInContext(`
class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.children = []; this.dataset = {};
    this.attributes = {}; this.style = {}; this.listeners = new Map();
    this.hidden = false; this.disabled = false; this.checked = false;
    this.value = ''; this._text = ''; this.isConnected = true;
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(item => item.textContent ?? String(item)).join('\\n'); }
  set innerHTML(value) { assert.fail('Untrusted content assigned to innerHTML: ' + value); }
  set outerHTML(value) { assert.fail('Untrusted content assigned to outerHTML: ' + value); }
  insertAdjacentHTML() { assert.fail('Untrusted content inserted as HTML'); }
  append(...items) { for (const item of items) { this.children.push(item); item.parent = this; } }
  replaceChildren(...items) { this._text = ''; this.children = []; this.append(...items); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? (name === 'src' ? this.src : null); }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(type, callback) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(callback);
  }
  async emit(type, fields = {}) {
    const event = {target: this, preventDefault() {}, ...fields};
    for (const callback of this.listeners.get(type) || []) await callback(event);
  }
  click() { return this.disabled ? Promise.resolve() : this.emit('click'); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); }
  focus() { document.activeElement = this; }
  getClientRects() { return [{}]; }
  get options() { return this.children; }
  get selectedOptions() { return this.children.filter(item => item.value === this.value); }
}
const elements = new Map();
const get = id => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
const groups = {};
for (const [selector, key, values] of [
  ['[data-lab-track]', 'labTrack', ['mix', 'vocals', 'drums', 'bass', 'other']],
  ['[data-lab-slot]', 'labSlot', ['a', 'b']],
  ['[data-lab-capture]', 'labCapture', ['a', 'b']],
  ['[data-topic]', 'topic', ['melody', 'structure', 'groove']]
]) groups[selector] = values.map(value => { const item = new Element('button'); item.dataset[key] = value; return item; });
groups['.lab-range input'] = ['a', 'b'].flatMap(key => ['start', 'end'].map(side => get('lab-' + key + '-' + side)));
const document = {getElementById: get, createElement: tag => new Element(tag),
  body: new Element('body'), activeElement: null,
  querySelectorAll: selector => groups[selector] || []};
const windowEvents = new Element();
let confirmResult = true;
let confirms = 0;
const window = {location: {origin: 'http://songscope.test', search: ''},
  confirm: () => { confirms++; return confirmResult; },
  addEventListener: (type, fn) => windowEvents.addEventListener(type, fn),
  SONGSCOPE_THEORY: [{topic: 'melody', title: '<img src=x onerror=attack()>',
    definition: '<script>attack()</script>', listen: 'Listen', exercise: 'Try', pitfall: 'Limits',
    sourceTitle: 'Reference', sourceUrl: 'https://example.test/theory'}]};
let timerId = 0;
const timers = new Map();
const setTimeout = (fn, delay) => { timers.set(++timerId, {fn, delay}); return timerId; };
const clearTimeout = id => timers.delete(id);
async function tick() {
  const entry = timers.entries().next().value;
  assert.ok(entry, 'Expected a scheduled timer');
  timers.delete(entry[0]); await entry[1].fn(); await flush();
}
async function flush() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; }
const requests = [];
let route = null;
async function fetch(path, options = {}) {
  const call = {path, method: options.method || 'GET', options,
    body: options.body === undefined ? undefined : JSON.parse(options.body)};
  requests.push(call);
  let payload;
  if (route) payload = await route(call);
  if (payload === undefined) {
    if (path === '/api/separation-capability' && call.method === 'GET') payload = {status: 'idle', stems: []};
    else if (path === '/api/library' && call.method === 'GET') payload = {projects: []};
    else if (/^\\/api\\/source-separation\\/[a-f0-9]{32}$/.test(path) && call.method === 'GET') payload = {status: 'idle', stems: []};
    else assert.fail('Unexpected network request (no real network permitted): ' + call.method + ' ' + path);
  }
  return {ok: true, status: 200, json: async () => payload};
}
const blobs = [], revoked = [];
URL.createObjectURL = blob => { blobs.push(blob); return 'blob:mock-' + blobs.length; };
URL.revokeObjectURL = url => revoked.push(url);
const JOB_A = 'a'.repeat(32), JOB_B = 'b'.repeat(32);
const audio = new Element('audio');
Object.assign(audio, {currentTime: 0, duration: 60, playbackRate: 1, readyState: 1,
  paused: true, ended: false, seeking: false, src: 'blob:local', plays: 0, pauses: 0, loads: 0,
  play() { this.plays++; this.paused = false; this.ended = false; return Promise.resolve(); },
  pause() { this.pauses++; this.paused = true; }, load() { this.loads++; }});
function song() { return {filename: 'test.wav', duration: 60, segments: [
  {id: 'S1', start: 2, end: 12}, {id: 'S2', start: 30, end: 45}], coverage: [], review: null}; }
const ctx = {jobId: JOB_A, result: song(), topic: 'melody', track: 'mix', stems: [], busy: false, stopped: false};
const calls = {play: [], stop: 0, loop: [], stems: [], open: []};
const bridge = {audio, context: () => ctx,
  guide: () => ({clips: [{start: 2, end: 10}, {start: 30, end: 38}]}),
  play: (clips, loop) => calls.play.push({clips, loop}), stop: () => { calls.stop++; },
  loop: enabled => calls.loop.push(enabled), track: id => { ctx.track = id; },
  topic: value => { ctx.topic = value; },
  stems: stems => { calls.stems.push(stems); ctx.stems = stems; },
  open: async (jobId, notebook) => { calls.open.push({jobId, notebook}); ctx.jobId = jobId; lab.update(); lab.restore(notebook); }};
let lab;
async function boot() { lab = window.createSongScopeLab(bridge); lab.update(); await flush(); }
async function input(id, value) { get(id).value = String(value); await get(id).emit('input'); }
// Native structuredClone returns host-realm objects; normalize only assertion data.
const plain = value => JSON.parse(JSON.stringify(value));
function postCalls() { return requests.filter(call => call.method === 'POST'); }
function sourceCalls() { return requests.filter(call => call.path.startsWith('/api/source-separation/')); }
`, context);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context, {timeout: 2000});
"""


def run_js(body, *, app=False, **config):
    script = HARNESS + "\nvm.runInContext(" + json.dumps(
        "(async () => {\n" + (APP_SETUP if app else "") + body + "\n})()"
    ) + ", context, {timeout: 4000}).then(() => console.log('CHECKS_PASSED')).catch(error => {console.error(error); process.exitCode = 1;});"
    completed = subprocess.run(
        [NODE, "-e", script, str(ROOT / "static" / "learning-lab.js"),
         str(ROOT / "static" / "app.js"), json.dumps(config)],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "CHECKS_PASSED" in completed.stdout, "Unsettled test promise: " + completed.stderr


# Actual app bridge, source validation, study rendering, recovery and playback functions.
# Unrelated application chrome/session setup is stubbed; no bootstrap/profile/cloud calls.
APP_SETUP = r"""
const state = {version: 1, sourceVersion: 1, jobId: JOB_A, result: song(), file: {name: 'test.wav'},
  duration: 60, topic: 'melody', lessonIndex: 0, track: 'mix', sourceStems: [], busy: false,
  stopped: false, listened: new Set(), preview: null, previewTimer: null, previewLoadTimer: null,
  serverAudio: null, objectURL: 'blob:local', pendingSeek: null};
// evaluateApp executes in the vm global scope, so expose this fixture explicitly.
globalThis.state = state;
const ui = new Proxy({audio}, {get(target, key) { return target[key] ||= get('app-' + key); }});
globalThis.ui = ui;
for (const id of ['mix', 'harmonic', 'percussive']) {
  const option = new Element('option'); option.value = id; option.textContent = id; ui.track.append(option);
}
ui.track.value = 'mix';
Object.assign(globalThis, {
  MAX_DURATION: 600, JOB_ID_PATTERN: /^[a-f0-9]{32}$/i,
  evidencePages: new Map(), syncWorkflow() {}, updatePlayback() {}, syncControls() {},
  showMessage() {}, setReviewError() {}, forgetJobInURL() {},
  RequestError: class RequestError extends Error {},
  request: async (path, options) => (await fetch(path, options)).json(),
  rememberJobInURL: id => { window.location.search = '?job=' + id; },
  switchView: view => { state.view = view; },
  resetSession: () => {
    state.version++; state.result = null; state.jobId = null; state.sourceStems = [];
    state.autoReviewPending = null; state.lab?.reset();
  },
  renderResults: () => renderStudy(),
  timeButton: () => new Element('button'),
  startReview: () => assert.fail('Library recovery must never initiate cloud review'),
  maybeStartAutomaticReview: () => assert.fail('Library recovery must never initiate automatic review')
});
evaluateApp('  const number =', '  function showMessage(');
evaluateApp('  function normalizeResult(', '  function listInto(');
evaluateApp('  const STUDY_TOPICS =', '  function switchView(');
evaluateApp('  function studyCoverage(', '  function renderReview(');
evaluateApp('  function validRange(', '  function timeButton(');
evaluateApp('  function safeAudioURL(', '  function positionAudio(');
evaluateApp('  async function recoverFromQuery(', '  async function startAnalysis(');
evaluateApp("  ui.audio.addEventListener('pause',", "  ui.audio.addEventListener('ended',");
evaluateApp("  ui.audio.addEventListener('ended',", "  for (const type of ['timeupdate', 'playing', 'ratechange'])");
evaluateApp('  state.lab = window.createSongScopeLab(', '  // Explicitly clear any browser-restored');
lab = state.lab;
renderStudy();
await flush();
"""


@pytest.mark.parametrize("slot", ["a", "b"])
@pytest.mark.parametrize("start,end", [
    ("", ""), ("", "8"), ("0", ""), ("abc", "8"), ("NaN", "8"),
    ("Infinity", "8"), ("0", "Infinity"), ("-1", "8"), ("8", "8"),
    ("9", "8"), ("60", "61"), ("0", "60.1"),
])
def test_invalid_ranges_disable_play_export_save_and_do_not_submit(slot, start, end):
    run_js(r"""
      await boot();
      await input('lab-' + config.slot + '-start', config.start);
      await input('lab-' + config.slot + '-end', config.end);
      assert.equal(get('lab-play-' + config.slot).disabled, true);
      assert.equal(get('lab-play-pair').disabled, true);
      assert.equal(get('lab-save').disabled, true);
      assert.equal(get('lab-export').disabled, true);
      // Invoke handlers as well as checking disabled, to test their defensive guards.
      await get('lab-play-' + config.slot).emit('click'); await get('lab-play-pair').emit('click');
      await get('lab-save').emit('click');
      assert.deepEqual(calls.play, []); assert.deepEqual(postCalls(), []);
      assert.equal(get('lab-play-' + (config.slot === 'a' ? 'b' : 'a')).disabled, false,
        'An invalid clip should not invalidate the other slot');
    """, slot=slot, start=start, end=end)


def test_empty_lab_disables_actions_and_never_fetches_separation():
    run_js(r"""
      ctx.jobId = null; ctx.result = null;
      await boot();
      for (const name of ['play-a', 'play-b', 'play-pair', 'save', 'export', 'separate'])
        assert.equal(get('lab-' + name).disabled, true, name);
      await get('lab-play-pair').emit('click'); await get('lab-save').emit('click');
      assert.deepEqual(calls.play, []); assert.deepEqual(sourceCalls(), []);
      assert.deepEqual(postCalls(), []);
    """)


def test_result_arriving_after_job_initialization_sets_ranges_and_fetches_stems():
    run_js(r"""
      ctx.result = null;
      await boot();
      assert.deepEqual(sourceCalls(), []);
      ctx.result = song();
      lab.update(); await flush();
      assert.equal(get('lab-play-pair').disabled, false);
      assert.equal(sourceCalls().length, 1);
      assert.deepEqual(plain(lab.notebook().clips.a), {start: 2, end: 10});
      await input('lab-a-start', 3);
      lab.update(); await flush();
      assert.equal(lab.notebook().clips.a.start, 3);
      assert.equal(sourceCalls().length, 1);
    """)


@pytest.mark.parametrize("loop", [False, True])
def test_valid_a_b_and_pair_forward_exact_ranges_and_loop(loop):
    run_js(r"""
      await boot();
      await input('lab-a-start', 0); await input('lab-a-end', 5.5);
      await input('lab-b-start', 52); await input('lab-b-end', 60);
      get('lab-loop').checked = config.loop; await get('lab-loop').emit('change');
      for (const name of ['play-a', 'play-b', 'play-pair']) await get('lab-' + name).click();
      assert.deepEqual(calls.play.map(call => call.clips.map(({start, end}) => [start, end])),
        [[[0, 5.5]], [[52, 60]], [[0, 5.5], [52, 60]]]);
      assert.ok(calls.play.every(call => call.loop === config.loop));
      assert.deepEqual(calls.loop, [config.loop]);
      await get('lab-stop').click(); assert.equal(calls.stop, 1);
      assert.deepEqual(postCalls(), [], 'Editing and playback are not implicit saves');
    """, loop=loop)


def test_map_slot_and_capture_change_only_selected_clip():
    run_js(r"""
      ctx.result.segments.push({id: 'bad', start: -1, end: 12}, {id: 'past', start: 61, end: 62});
      await boot();
      assert.equal(get('lab-map').children.length, 2);
      await groups['[data-lab-slot]'][1].click();
      await get('lab-map').children[0].click();
      assert.deepEqual(plain(lab.notebook().clips), {a: {start: 2, end: 10}, b: {start: 2, end: 10}});
      audio.currentTime = 59.9;
      await groups['[data-lab-capture]'][0].click();
      assert.deepEqual(plain(lab.notebook().clips.a), {start: 59.5, end: 60});
      assert.deepEqual(postCalls(), []);
    """)


def test_reveal_checklist_notes_are_explicitly_saved_and_safe_text():
    run_js(r"""
      await boot();
      assert.equal(get('lab-reference').hidden, true);
      await get('lab-reveal').click();
      assert.equal(get('lab-reference').hidden, false);
      assert.equal(get('lab-reveal').getAttribute('aria-expanded'), 'true');
      assert.ok(get('lab-theory').textContent.includes('<script>attack()</script>'));
      const check = get('lab-checklist').children[1].children[0]; check.checked = true; await check.emit('change');
      const unsafe = '<img src=x onerror=attack()> & 我的笔记';
      await input('lab-notes', unsafe);
      assert.deepEqual(postCalls(), []);
      route = call => call.method === 'POST' ? {} : undefined;
      await get('lab-save').click(); await flush();
      assert.equal(postCalls().length, 1);
      assert.equal(postCalls()[0].path, '/api/library/' + JOB_A);
      assert.deepEqual(postCalls()[0].body.notebook, {topic: 'melody',
        clips: {a: {start: 2, end: 10}, b: {start: 30, end: 38}}, notes: unsafe,
        checked: ['melody-1'], revealed: true});
      assert.equal(lab.canLeave(), true); assert.equal(confirms, 0);
    """)


def test_export_has_utf8_bom_plain_text_and_revokes_previous_blob():
    run_js(r"""
      await boot();
      const unsafe = '<script>doNotExecute()</script> & 中文';
      await input('lab-notes', unsafe); await get('lab-export').click();
      const bytes = new Uint8Array(await blobs[0].arrayBuffer());
      assert.deepEqual(Array.from(bytes.slice(0, 3)), [239, 187, 191]);
      assert.equal(blobs[0].type, 'text/plain;charset=utf-8');
      assert.ok((await blobs[0].text()).includes(unsafe));
      assert.ok((await blobs[0].text()).includes('A：2 — 10 秒'));
      await get('lab-export').click(); assert.deepEqual(revoked, ['blob:mock-1']);
      await windowEvents.emit('pagehide'); assert.deepEqual(revoked, ['blob:mock-1', 'blob:mock-2']);
      assert.deepEqual(postCalls(), []);
    """)


def test_pending_save_keeps_new_edits_dirty_and_prevents_duplicate_submission():
    run_js(r"""
      await boot(); await input('lab-notes', 'submitted version');
      const pending = deferred();
      route = call => call.method === 'POST' ? pending.promise : undefined;
      const save = get('lab-save').click(); await flush();
      assert.equal(get('lab-save').disabled, true);
      await get('lab-save').emit('click'); assert.equal(postCalls().length, 1);
      await input('lab-notes', 'new unsaved version');
      pending.resolve({}); await save; await flush();
      assert.equal(postCalls()[0].body.notebook.notes, 'submitted version');
      assert.equal(lab.notebook().notes, 'new unsaved version');
      assert.match(get('lab-save-status').textContent, /新修改尚未保存/);
      confirmResult = false; assert.equal(lab.canLeave(), false);
      assert.equal(get('lab-save').disabled, false);
      route = call => call.method === 'POST' ? {} : undefined;
      await get('lab-save').click(); await flush();
      assert.equal(lab.canLeave(), true);
    """)


def test_stale_save_does_not_mark_new_job_saved():
    run_js(r"""
      await boot(); const pending = deferred();
      route = call => call.method === 'POST' ? pending.promise : undefined;
      const saving = get('lab-save').click(); await flush();
      ctx.jobId = JOB_B; lab.update(); await flush(); await input('lab-notes', 'new job');
      pending.resolve({}); await saving; await flush();
      assert.match(get('lab-save-status').textContent, /未保存/);
      assert.equal(lab.notebook().notes, 'new job');
      confirmResult = false; assert.equal(lab.canLeave(), false);
    """)


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("reject", [False, True])
def test_old_job_separation_response_cannot_overwrite_new_job(method, reject):
    run_js(r"""
      await boot(); const pending = deferred();
      route = call => call.path.endsWith(JOB_A) && call.method === config.method ? pending.promise : undefined;
      const old = get(config.method === 'POST' ? 'lab-separate' : 'lab-separation-refresh').click();
      await flush(); ctx.jobId = JOB_B; lab.update(); await flush();
      const status = get('lab-separation-status').textContent;
      const count = calls.stems.length;
      if (config.reject) pending.reject(new Error('old failure'));
      else pending.resolve({status: 'ready', stems: [{id: 'vocals', audio_url: '/old'}]});
      await old; await flush();
      assert.equal(get('lab-separation-status').textContent, status);
      assert.equal(calls.stems.length, count); assert.deepEqual(ctx.stems, []);
      assert.equal(get('lab-separation-refresh').hidden, true);
      assert.equal(get('lab-separate').disabled, false);
      assert.equal(sourceCalls().filter(call => call.path.endsWith(JOB_A) && call.method === 'GET').length,
        config.method === 'GET' ? 2 : 1, 'Stale POST must not trigger a follow-up GET');
      assert.equal(timers.size, 0);
    """, method=method, reject=reject)


def test_latest_status_request_wins_even_within_same_job():
    run_js(r"""
      await boot(); const pending = deferred(); let count = 0;
      route = call => call.path.includes('/source-separation/') ? (++count === 1 ? pending.promise : {status: 'failed', message: 'latest failure', stems: []}) : undefined;
      const older = get('lab-separation-refresh').emit('click'); await flush();
      await get('lab-separation-refresh').emit('click');
      pending.resolve({status: 'running', message: 'old running', stems: []}); await older; await flush();
      assert.equal(get('lab-separation-status').textContent, 'latest failure');
      assert.equal(timers.size, 0); assert.deepEqual(postCalls(), []);
    """)


def test_separation_polling_is_get_only_and_failed_tasks_never_auto_retry():
    run_js(r"""
      await boot(); let reads = 0;
      route = call => {
        if (!call.path.includes('/source-separation/')) return;
        if (call.method === 'POST') return {status: 'queued'};
        return {status: ['queued', 'running', 'failed'][reads++], stems: []};
      };
      await get('lab-separate').click(); await flush();
      assert.equal(get('lab-save').disabled, true);
      assert.equal(timers.size, 1); await tick(); assert.equal(timers.size, 1);
      await tick(); assert.equal(timers.size, 0);
      assert.equal(postCalls().length, 1);
      assert.equal(get('lab-separate').disabled, false, 'Explicit retry remains possible');
      lab.update(); lab.sync(); await flush();
      assert.equal(postCalls().length, 1); assert.equal(timers.size, 0);
    """)


@pytest.mark.parametrize("failed_method", ["GET", "POST"])
def test_uncertain_separation_disables_resubmit_and_recovers_only_via_get(failed_method):
    run_js(r"""
      await boot();
      route = call => {
        if (call.path.includes('/source-separation/') && call.method === config.failed_method)
          throw new Error('simulated transport failure');
      };
      await get(config.failed_method === 'POST' ? 'lab-separate' : 'lab-separation-refresh').emit('click');
      assert.equal(get('lab-separation-refresh').hidden, false);
      assert.equal(get('lab-separate').disabled, true); assert.equal(get('lab-save').disabled, true);
      await get('lab-separate').emit('click');
      lab.update(); await flush(); assert.equal(timers.size, 0);
      const before = postCalls().length;
      route = call => call.path.includes('/source-separation/') ? {status: 'ready', stems: []} : undefined;
      await get('lab-separation-refresh').click(); await flush();
      assert.equal(postCalls().length, before);
      assert.equal(sourceCalls().at(-1).method, 'GET');
      assert.equal(get('lab-separation-refresh').hidden, true);
      assert.match(get('lab-separation-status').textContent, /已就绪/);
    """, failed_method=failed_method)


def test_initial_restore_of_running_task_polls_without_post_and_pagehide_cancels_timer():
    run_js(r"""
      route = call => call.path.includes('/source-separation/') ? {status: 'running', stems: []} : undefined;
      await boot(); assert.equal(timers.size, 1);
      await tick(); assert.deepEqual(postCalls(), []);
      await windowEvents.emit('pagehide'); assert.equal(timers.size, 0);
    """)


def test_stopped_context_blocks_status_queries_and_disables_controls():
    run_js(r"""
      await boot(); ctx.stopped = true; lab.sync(); const count = requests.length;
      await get('lab-separation-refresh').emit('click');
      assert.equal(requests.length, count);
      for (const name of ['play-a', 'play-b', 'play-pair', 'save', 'separate']) assert.equal(get('lab-' + name).disabled, true);
    """)


def test_library_open_restores_notebook_and_real_app_recovery_has_no_cloud_requests():
    run_js(r"""
      const notebook = {topic: 'groove', clips: {a: {start: 4, end: 9}, b: {start: 42, end: 49}},
        notes: '<svg onload=attack()> saved notes', checked: ['groove-0', 'melody-1'], revealed: true};
      route = call => {
        if (call.path === '/api/library') return {projects: [{id: JOB_B, filename: '<img onerror=attack()>', duration: 60}]};
        if (call.path === '/api/library/' + JOB_B + '/open') return {job_id: JOB_B, notebook};
        if (call.path === '/api/jobs/' + JOB_B) return {id: JOB_B, status: 'ready', result: {...song(), audio_url: '/api/audio/' + JOB_B}};
      };
      await get('library-refresh').click();
      assert.ok(get('library-list').textContent.includes('<img onerror=attack()>'));
      await get('library-list').children[0].children[1].click(); await flush();
      assert.equal(state.jobId, JOB_B); assert.equal(state.view, 'study');
      assert.deepEqual(plain(lab.notebook()), notebook);
      assert.equal(get('lab-checklist').children[0].children[0].checked, true);
      assert.equal(get('lab-reference').hidden, false);
      assert.equal(get('lab-notes').value, notebook.notes);
      assert.equal(confirms, 0); assert.equal(lab.canLeave(), true);
      assert.deepEqual(postCalls().map(call => call.path), ['/api/library/' + JOB_B + '/open']);
      assert.ok(requests.some(call => call.path === '/api/jobs/' + JOB_B && call.method === 'GET'));
      assert.ok(!requests.some(call => /review|cloud|profile/.test(call.path)));
    """, app=True)


def test_invalid_restored_clips_are_not_applied_and_notes_are_bounded():
    run_js(r"""
      await boot(); const before = lab.notebook().clips;
      lab.restore({topic: 'unknown', clips: {a: {start: -1, end: 5}, b: {start: 0, end: 61}}, notes: 'x'.repeat(10001), checked: null});
      assert.deepEqual(lab.notebook().clips, before);
      assert.equal(lab.notebook().notes.length, 10000);
      assert.deepEqual(lab.notebook().checked, []); assert.equal(lab.notebook().topic, 'melody');
    """)


@pytest.mark.parametrize("stem", ["vocals", "drums", "bass", "other"])
def test_source_audio_accepts_only_exact_four_same_origin_routes(stem):
    run_js(r"""
      const path = '/api/source-audio/' + JOB_A + '/' + config.stem;
      assert.equal(safeAudioURL(path, config.stem), window.location.origin + path);
      const invalid = [
        'https://evil.test' + path, '//evil.test' + path, path + '?token=x', path + '#fragment',
        path + '/', path.replace(JOB_A, 'not-a-job'), path.replace(JOB_A, 'A'.repeat(32)),
        path.replace('/' + config.stem, '/mix'), path.replace('/source-audio/', '/audio/'),
        '/api/source-audio/../audio/' + JOB_A + '/' + config.stem,
        '/api/source-audio/' + JOB_A + '/%76ocals', null, {}, 1
      ];
      for (const value of invalid) assert.equal(safeAudioURL(value, config.stem), null, String(value));
      for (const id of ['mix', 'harmonic', 'percussive', 'unknown', null]) assert.equal(safeAudioURL(path, id), null);
    """, app=True, stem=stem)


def test_real_bridge_filters_source_stems_and_repeated_render_preserves_playback():
    run_js(r"""
      route = call => call.path.includes('/source-separation/') ? {status: 'ready', stems: [
        {id: 'vocals', label: '人声', audio_url: '/api/source-audio/' + JOB_A + '/vocals'},
        {id: 'drums', audio_url: 'https://evil.test/api/source-audio/' + JOB_A + '/drums'},
        {id: 'bass', audio_url: '/api/source-audio/' + JOB_A + '/vocals'},
        {id: 'synth', audio_url: '/api/source-audio/' + JOB_A + '/synth'}]} : undefined;
      await get('lab-separation-refresh').emit('click');
      assert.deepEqual(state.sourceStems.map(item => item.id), ['vocals']);
      lab.sync();
      assert.equal(groups['[data-lab-track]'][1].disabled, false);
      assert.equal(groups['[data-lab-track]'][2].disabled, true);
      await groups['[data-lab-track]'][1].click();
      assert.equal(state.track, 'vocals');
      await get('lab-play-pair').click(); await flush();
      audio.currentTime = 4;
      const preview = state.preview, sourceVersion = state.sourceVersion;
      const snapshot = [audio.src, audio.currentTime, audio.paused, audio.plays, audio.pauses, audio.loads];
      for (let i = 0; i < 3; i++) {
        renderStudy(); lab.sync(); await get('lab-separation-refresh').emit('click');
      }
      assert.equal(state.preview, preview); assert.equal(state.sourceVersion, sourceVersion);
      assert.deepEqual([audio.src, audio.currentTime, audio.paused, audio.plays, audio.pauses, audio.loads], snapshot);
      assert.equal(ui.track.options.filter(item => item.value === 'vocals').length, 1);
    """, app=True)


@pytest.mark.parametrize("loop", [False, True])
def test_real_player_a_to_b_completes_or_loops_and_marks_both_listened(loop):
    run_js(r"""
      await input('lab-a-start', 2); await input('lab-a-end', 5);
      await input('lab-b-start', 20); await input('lab-b-end', 24);
      get('lab-loop').checked = config.loop;
      await get('lab-play-pair').click(); await flush();
      assert.equal(state.preview.start, 2); assert.equal(state.preview.sequence.index, 0);
      audio.currentTime = 5; checkPreviewBoundary(); await flush();
      assert.equal(state.preview.start, 20); assert.equal(state.preview.sequence.index, 1);
      assert.equal(audio.currentTime, 20);
      audio.currentTime = 24; checkPreviewBoundary(); await flush();
      assert.ok(state.listened.has('mix:2:5')); assert.ok(state.listened.has('mix:20:24'));
      if (config.loop) {
        assert.equal(state.preview.start, 2); assert.equal(state.preview.sequence.index, 0);
        assert.equal(audio.currentTime, 2); assert.equal(audio.paused, false);
      } else {
        assert.equal(state.preview, null); assert.equal(audio.paused, true);
        assert.equal(audio.currentTime, 24); assert.equal(timers.size, 0);
      }
    """, app=True, loop=loop)


@pytest.mark.parametrize("action", ["pause", "stop"])
def test_manual_pause_or_stop_ends_pair_and_cancels_queued_boundaries(action):
    run_js(r"""
      get('lab-loop').checked = true; await get('lab-play-pair').click(); await flush();
      const plays = audio.plays;
      if (config.action === 'pause') { audio.pause(); await audio.emit('pause'); }
      else await get('lab-stop').click();
      assert.equal(state.preview, null); assert.equal(audio.paused, true); assert.equal(timers.size, 0);
      audio.currentTime = 60; checkPreviewBoundary(); await flush();
      assert.equal(audio.plays, plays, 'No A/B continuation after manual stop');
      if (config.action === 'stop') assert.equal(ui.loopPreview.checked, false);
    """, app=True, action=action)


def test_media_ended_at_final_b_restarts_a_only_when_loop_enabled():
    run_js(r"""
      await input('lab-a-start', 2); await input('lab-a-end', 5);
      await input('lab-b-start', 55); await input('lab-b-end', 60);
      get('lab-loop').checked = true; await get('lab-play-pair').click(); await flush();
      audio.currentTime = 5; checkPreviewBoundary(); await flush();
      audio.currentTime = 60; audio.ended = true; audio.paused = true;
      await audio.emit('pause'); await audio.emit('ended'); await flush();
      assert.ok(state.preview, 'An ended event must not cancel the newly started A');
      assert.equal(state.preview.start, 2); assert.equal(audio.paused, false);
    """, app=True)
