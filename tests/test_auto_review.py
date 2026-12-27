"""Run auto-review functions in Node/vm without real HTTP or credentials."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="JavaScript unit checks require Node.js")

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(process.argv[1], 'utf8');
function extract(start, end) {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, `Missing app.js definition: ${start}`);
  return source.slice(from, to);
}
const context = vm.createContext({
  assert, config: JSON.parse(process.argv[2]), URL, URLSearchParams, AbortController,
  AbortSignal: {timeout: () => undefined}
});
vm.runInContext(`
  // Property bags plus event dispatch are enough; do not simulate a browser.
  const controls = new Map();
  const document = {getElementById(id) {
    if (!controls.has(id)) {
      const listeners = new Map();
      controls.set(id, {
        value: '', checked: false, disabled: false, hidden: false, dataset: {},
        setAttribute(name, value) { this[name] = value; },
        removeAttribute(name) { delete this[name]; },
        addEventListener(type, listener) {
          if (!listeners.has(type)) listeners.set(type, []);
          listeners.get(type).push(listener);
        },
        fire(type) { for (const listener of listeners.get(type) || []) listener({target: this}); },
        pause() {}, load() {}, focus() {}
      });
    }
    return controls.get(id);
  }};
  const storageReads = [], storageWrites = [];
  const localStorage = {
    getItem(key) {
      storageReads.push(key);
      assert.equal(key, 'songscope.autoReview');
      if (config.storageUnavailable) throw new Error('Storage unavailable');
      return config.preference ?? null;
    },
    setItem(key, value) {
      storageWrites.push([key, value]);
      assert.equal(key, 'songscope.autoReview');
      assert.ok(['on', 'off'].includes(value), 'Only a non-sensitive preference may be stored');
      if (config.storageUnavailable) throw new Error('Storage unavailable');
    }
  };
  const window = {location: new URL('https://songscope.invalid/')};
  const history = {replaceState(_state, _title, url) { window.location = new URL(url); }};
  const timers = new Map();
  let nextTimer = 0;
  function setTimeout(callback, delay) { timers.set(++nextTimer, {callback, delay}); return nextTimer; }
  function clearTimeout(id) { timers.delete(id); }
  class FormData {
    constructor() { this.fields = []; }
    append(...field) { this.fields.push(field); }
  }
  const calls = [], replies = [], unexpected = [], rendered = [];
  function reply(path, method, data, status = 200) { replies.push({path, method, data, status}); }
  async function fetch(path, options) {
    calls.push({path, ...options});
    const expected = replies.shift();
    if (!expected || expected.path !== path || expected.method !== options.method) {
      unexpected.push({path, method: options.method});
      throw new Error('Unexpected mock request: ' + options.method + ' ' + path);
    }
    if (expected.data instanceof Error) throw expected.data;
    const data = await expected.data;
    return {ok: expected.status >= 200 && expected.status < 300,
      status: expected.status, json: async () => data};
  }
  function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
  }
  // Rendering/playback are unrelated boundaries; all review/control logic is real.
  function renderResults() { rendered.push(state.result); }
  function useServerAudio() {}
  function stopPreview() {}
  function switchView() {}
`, context);
for (const [start, end] of [
  ['  const MAX_BYTES =', '  function el('],
  ['  function formatTime(', '  function validateFile('],
  ['  class RequestError', '  async function loadDemo('],
  ['  function jobIdFrom(', '  function listInto('],
  ['  ui.clear.addEventListener(', '  ui.exportText.addEventListener(']
]) vm.runInContext(extract(start, end), context, {timeout: 2000});
vm.runInContext(`
  const JOB = '0123456789abcdef0123456789abcdef';
  const JOB_PATH = '/api/jobs/' + JOB;
  const REVIEW_PATH = '/api/review/' + JOB;
  const PROFILE = {
    provider: config.provider || 'openai', model: 'fixture-audio-model',
    base_url: config.provider === 'gemini' ? '' : 'https://provider.invalid/v1'
  };
  const RAW_LOCAL = {
    filename: 'chosen-song.wav', duration: 90, sample_rate: 44100,
    metrics: {bpm: 120}, waveform: [0.2, 0.8], local_summary: ['Local evidence'],
    segments: [{id: 'S1', start: 0, end: 20, energy_db: -12}],
    sampling_plan: [{start: 0, end: 12}], review: null
  };
  cloudProfile.saved = {...PROFILE};
  cloudProfile.available = true;
  Object.assign(ui.provider, {value: PROFILE.provider});
  ui.model.value = PROFILE.model;
  ui.base.value = PROFILE.base_url;
  state.file = {name: RAW_LOCAL.filename, size: 1024};
  function localReady(overrides = {}) {
    return {id: JOB, status: 'ready', review_revision: 0, result: RAW_LOCAL, ...overrides};
  }
  function reviewCalls() { return calls.filter(call => call.path.startsWith('/api/review/')); }
  function toggle(enabled) { ui.autoReview.checked = enabled; ui.autoReview.fire('change'); }
  function installLocal() {
    Object.assign(state, {jobId: JOB, result: normalizeResult(RAW_LOCAL),
      busy: false, operation: null, reviewRevision: 0, submissionUncertain: false,
      pollPaused: false, stopped: false, isDemo: false});
    syncControls();
  }
  async function beginAnalysis() {
    reply('/api/analyze', 'POST', {job_id: JOB});
    await startAnalysis();
    assert.equal(state.operation, 'analysis');
    assert.equal(state.jobId, JOB);
  }
  async function finishAnalysis(reviewResponse = {job_id: JOB}, status = 200) {
    reply(JOB_PATH, 'GET', localReady());
    reply(REVIEW_PATH, 'POST', reviewResponse, status);
    await pollJob(state.version);
  }
  function changeEligibility(change) {
    switch (change) {
      case 'off': ui.autoReview.checked = false; break;
      case 'missing': cloudProfile.saved = null; break;
      case 'provider': ui.provider.value = 'gemini'; break;
      case 'base': ui.base.value = 'https://other.invalid/v1'; break;
      case 'model': ui.model.value = 'different-model'; break;
      case 'key': ui.key.value = 'SYNTHETIC-UNSAVED-KEY'; break;
      case 'invalid-base':
        ui.base.value = 'http://provider.invalid/v1';
        cloudProfile.saved.base_url = ui.base.value;
        break;
      case 'demo': state.isDemo = true; break;
      case 'identity': cloudProfile.saved = {...cloudProfile.saved}; break;
      case 'profile-busy': cloudProfile.busy = true; break;
      default: assert.fail('Unknown eligibility case: ' + change);
    }
  }
  syncControls();
`, context);
"""


def run_js(body, **config):
    script = HARNESS + "\n(async () => {\n await vm.runInContext(" + json.dumps(
        "(async () => {\n" + body + "\n})()"
    ) + ", context, {timeout: 2000});\n" + r"""
      vm.runInContext(`
        assert.deepEqual(unexpected, [], 'No unplanned or real network access is permitted');
        assert.equal(replies.length, 0, 'Every planned mock request must be exercised');
        assert.deepEqual(storageReads, ['songscope.autoReview']);
        for (const [key, value] of storageWrites) {
          assert.equal(key, 'songscope.autoReview');
          assert.ok(['on', 'off'].includes(value));
        }
      `, context);
      process.stdout.write('auto-review-ok\n');
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """
    completed = subprocess.run(
        [NODE, "-e", script, str(APP_JS), json.dumps(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout == "auto-review-ok\n", "Node exited before async assertions completed"


@pytest.mark.parametrize("provider", ["openai", "qwen", "gemini"])
def test_local_ready_submits_exactly_one_automatic_saved_key_review(provider):
    run_js(r"""
      assert.equal(ui.autoReview.checked, true);
      assert.equal(ui.consent.checked, false);
      const saved = cloudProfile.saved;
      await beginAnalysis();
      assert.equal(state.autoReviewPending, saved, 'Snapshot the saved object, not a boolean/copy');
      assert.equal(calls.length, 1);
      assert.deepEqual(calls[0].body.fields, [['file', state.file, state.file.name]]);
      for (const status of ['queued', 'analyzing']) {
        reply(JOB_PATH, 'GET', {id: JOB, status, review_revision: 0, result: null});
        await pollJob(state.version);
        assert.equal(state.autoReviewPending, saved);
        assert.equal(reviewCalls().length, 0);
      }
      await finishAnalysis();
      assert.equal(state.autoReviewPending, null);
      assert.equal(state.operation, 'review');
      assert.equal(state.busy, true);
      assert.equal(ui.consent.checked, false, 'Automatic mode must not check manual consent');
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
      assert.equal(state.result, rendered.at(-1));
      const [request] = reviewCalls();
      const payload = JSON.parse(request.body);
      assert.deepEqual(payload, {provider: PROFILE.provider, model: PROFILE.model,
        use_saved_key: true, consent: true,
        ...(PROFILE.provider === 'gemini' ? {} : {base_url: PROFILE.base_url})});
      assert.equal(Object.hasOwn(payload, 'api_key'), false);
      assert.deepEqual(request.headers, {'Content-Type': 'application/json'});
      assert.equal(request.path, REVIEW_PATH);
      assert.deepEqual(storageWrites, []);
      reply(JOB_PATH, 'GET', localReady({review_revision: 1,
        result: {...RAW_LOCAL, coverage: [{start: 0, end: 12}], review: {summary: 'Sample only'}}}));
      await pollJob(state.version);
      assert.equal(state.result.review.summary, 'Sample only');
      await startReview(true);
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 1, 'Review completion must not start another review');
    """, provider=provider)


@pytest.mark.parametrize("typed_key", [False, True])
def test_manual_review_still_requires_separate_consent(typed_key):
    run_js(r"""
      toggle(false);
      installLocal();
      if (config.typedKey) ui.key.value = 'SYNTHETIC-MANUAL-KEY';
      syncControls();
      assert.equal(ui.review.disabled, true);
      await startReview();
      assert.equal(calls.length, 0);
      ui.consent.checked = true;
      ui.consent.fire('input');
      assert.equal(ui.review.disabled, false);
      reply(REVIEW_PATH, 'POST', {job_id: JOB});
      await startReview();
      assert.equal(reviewCalls().length, 1);
      const payload = JSON.parse(reviewCalls()[0].body);
      assert.equal(payload.consent, true);
      if (config.typedKey) {
        assert.equal(payload.api_key, 'SYNTHETIC-MANUAL-KEY');
        assert.equal(Object.hasOwn(payload, 'use_saved_key'), false);
      } else {
        assert.equal(payload.use_saved_key, true);
        assert.equal(Object.hasOwn(payload, 'api_key'), false);
      }
      assert.equal(ui.key.value, '');
      assert.deepEqual(storageWrites, [['songscope.autoReview', 'off']]);
    """, typedKey=typed_key)


@pytest.mark.parametrize("change", [
    "off", "missing", "provider", "base", "model", "key", "invalid-base", "demo",
])
def test_ineligible_analysis_never_arms_auto_review(change):
    run_js(r"""
      changeEligibility(config.change);
      assert.equal(autoReviewProfile(), null);
      await beginAnalysis();
      assert.equal(state.autoReviewPending, null);
      reply(JOB_PATH, 'GET', localReady());
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 0);
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
    """, change=change)


@pytest.mark.parametrize("change", [
    "off", "missing", "provider", "base", "model", "key", "invalid-base",
    "demo", "identity", "profile-busy",
])
def test_changed_profile_at_ready_consumes_pending_without_reposting(change):
    run_js(r"""
      await beginAnalysis();
      const snapshot = state.autoReviewPending;
      changeEligibility(config.change);
      reply(JOB_PATH, 'GET', localReady());
      await pollJob(state.version);
      assert.equal(state.autoReviewPending, null);
      assert.equal(reviewCalls().length, 0);
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
      // Even restoring the original identity after the guard failed cannot rearm it.
      cloudProfile.saved = snapshot;
      Object.assign(snapshot, PROFILE);
      cloudProfile.busy = false;
      state.isDemo = false;
      toggle(true);
      restoreCloudProfile();
      assert.equal(autoReviewProfile(), snapshot);
      await startReview(true);
      assert.equal(reviewCalls().length, 0);
    """, change=change)


@pytest.mark.parametrize("guard", [
    "no-result", "no-job", "has-review", "revision", "busy", "uncertain", "stopped",
])
def test_automatic_guard_consumes_pending_before_returning(guard):
    run_js(r"""
      await beginAnalysis();
      installLocal();
      switch (config.guard) {
        case 'no-result': state.result = null; break;
        case 'no-job': state.jobId = null; break;
        case 'has-review': state.result.review = {summary: 'Already reviewed'}; break;
        case 'revision': state.reviewRevision = 1; break;
        case 'busy': state.busy = true; break;
        case 'uncertain': state.submissionUncertain = true; break;
        case 'stopped': state.stopped = true; break;
      }
      await startReview(true);
      assert.equal(state.autoReviewPending, null);
      assert.equal(reviewCalls().length, 0);
      installLocal();
      await startReview(true);
      assert.equal(reviewCalls().length, 0, 'Removing a guard must not retry consumed intent');
    """, guard=guard)


def test_disabled_manual_attempt_also_consumes_automatic_pending():
    run_js(r"""
      await beginAnalysis();
      installLocal();
      assert.equal(ui.review.disabled, true);
      await startReview();
      assert.equal(state.autoReviewPending, null);
      await startReview(true);
      assert.equal(reviewCalls().length, 0);
    """)


@pytest.mark.parametrize("control", ["toggle", "provider", "key", "model", "base", "restore"])
def test_cancel_then_restore_during_analysis_never_rearms_pending(control):
    run_js(r"""
      await beginAnalysis();
      assert.equal(state.autoReviewPending, cloudProfile.saved);
      if (config.control === 'toggle') {
        toggle(false);
        assert.equal(state.autoReviewPending, null);
        toggle(true);
      } else if (config.control !== 'restore') {
        ui[config.control].value = config.control === 'provider' ? 'gemini' : 'changed';
        ui[config.control].fire(config.control === 'provider' ? 'change' : 'input');
        assert.equal(state.autoReviewPending, null, 'The input event itself must cancel pending intent');
      }
      ui.restoreProfile.fire('click');
      assert.equal(autoReviewProfile(), cloudProfile.saved);
      assert.equal(state.autoReviewPending, null);
      assert.ok(state.autoReviewNotice);
      reply(JOB_PATH, 'GET', localReady());
      await pollJob(state.version);
      await startReview(true);
      assert.equal(reviewCalls().length, 0);
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
    """, control=control)


def test_concurrent_duplicate_ready_callbacks_do_not_duplicate_cloud_post():
    run_js(r"""
      await beginAnalysis();
      const gate = deferred();
      reply(JOB_PATH, 'GET', gate.promise);
      reply(JOB_PATH, 'GET', gate.promise);
      reply(REVIEW_PATH, 'POST', {job_id: JOB});
      const first = pollJob(state.version);
      const duplicate = pollJob(state.version);
      gate.resolve(localReady());
      await Promise.all([first, duplicate]);
      await startReview(true);
      await startReview(true);
      assert.equal(state.autoReviewPending, null);
      assert.equal(reviewCalls().length, 1);
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
    """)


@pytest.mark.parametrize("late_status", [200, 503])
def test_late_duplicate_analysis_ready_keeps_new_review_polling_active(late_status):
    run_js(r"""
      await beginAnalysis();
      const firstReady = deferred(), lateReady = deferred();
      reply(JOB_PATH, 'GET', firstReady.promise);
      reply(JOB_PATH, 'GET', lateReady.promise, config.lateStatus);
      reply(REVIEW_PATH, 'POST', {job_id: JOB});
      const first = pollJob(state.version);
      const duplicate = pollJob(state.version);
      firstReady.resolve(localReady());
      await first;
      assert.equal(state.busy, true);
      assert.equal(state.operation, 'review');
      lateReady.resolve(localReady());
      await duplicate;
      assert.equal(reviewCalls().length, 1);
      assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
      assert.equal(state.busy, true, 'An old analysis-ready reply must not stop the new cloud review');
      assert.equal(state.operation, 'review');
      assert.equal(state.pollFailures, 0);
      assert.equal(state.pollPaused, false);
    """, lateStatus=late_status)


@pytest.mark.parametrize("late_status", [200, 503])
def test_late_review_reply_cannot_overwrite_a_new_manual_attempt(late_status):
    run_js(r"""
      await beginAnalysis();
      await finishAnalysis();
      const first = deferred(), late = deferred();
      reply(JOB_PATH, 'GET', first.promise);
      reply(JOB_PATH, 'GET', late.promise, config.lateStatus);
      const firstPoll = pollJob(state.version), latePoll = pollJob(state.version);
      const completed = localReady({review_revision: 1, result: {...RAW_LOCAL, review: {summary: 'First review'}}});
      first.resolve(completed);
      await firstPoll;
      assert.equal(state.busy, false);
      ui.consent.checked = true;
      reply(REVIEW_PATH, 'POST', {job_id: JOB});
      await startReview();
      assert.equal(state.reviewAttempt, 2);
      late.resolve(completed);
      await latePoll;
      assert.equal(state.busy, true);
      assert.equal(state.operation, 'review');
      assert.equal(state.reviewAttempt, 2);
      assert.equal(state.pollFailures, 0);
      assert.equal(state.pollPaused, false);
      assert.equal(reviewCalls().length, 2);
    """, lateStatus=late_status)


@pytest.mark.parametrize("operation", ["review", "recovery", None])
def test_ready_for_other_operations_never_invokes_automatic_review(operation):
    run_js(r"""
      await beginAnalysis();
      const pending = state.autoReviewPending;
      state.operation = config.operation;
      reply(JOB_PATH, 'GET', localReady());
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 0);
      assert.equal(state.autoReviewPending, pending, 'startReview must not even be called');
    """, operation=operation)


@pytest.mark.parametrize("outcome", ["failed", "missing-result", "invalid-result", "review-error"])
def test_unsuccessful_local_completion_does_not_start_cloud_review(outcome):
    run_js(r"""
      await beginAnalysis();
      const job = localReady();
      if (config.outcome === 'failed') Object.assign(job, {status: 'failed', error: 'Local decode failed'});
      if (config.outcome === 'missing-result') job.result = null;
      if (config.outcome === 'invalid-result') job.result = {duration: -1};
      if (config.outcome === 'review-error') job.review_error = 'Existing review error';
      reply(JOB_PATH, 'GET', job);
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 0);
      if (config.outcome === 'failed') assert.equal(state.autoReviewPending, null);
      if (config.outcome === 'review-error') assert.deepEqual(state.result, normalizeResult(RAW_LOCAL));
      else assert.equal(state.result, null);
    """, outcome=outcome)


@pytest.mark.parametrize("failure", [401, 429, 500, 503, "network"])
def test_review_submission_failure_never_retries_or_loses_local_data(failure):
    run_js(r"""
      await beginAnalysis();
      const uncertain = config.failure === 'network' || config.failure >= 500;
      await finishAnalysis(config.failure === 'network' ? new TypeError('Mock connection lost')
        : {detail: 'Mock HTTP failure'}, config.failure === 'network' ? 200 : config.failure);
      const local = state.result;
      assert.equal(local, rendered.at(-1));
      assert.deepEqual(local, normalizeResult(RAW_LOCAL));
      assert.equal(state.autoReviewPending, null);
      assert.equal(state.submissionUncertain, uncertain);
      assert.equal(state.pollPaused, uncertain);
      assert.equal(state.busy, uncertain);
      assert.equal(ui.reviewError.hidden, false);
      toggle(false);
      toggle(true);
      restoreCloudProfile();
      await startReview(true);
      await startReview(); // Manual consent remains unchecked, including after a 4xx.
      await pollJob(state.version);
      assert.equal(state.result, local);
      if (uncertain) {
        // Resuming queries may not interpret the previous revision as this attempt.
        state.pollPaused = false;
        reply(JOB_PATH, 'GET', localReady());
        await pollJob(state.version);
        assert.equal(state.pollPaused, true);
        assert.equal(state.submissionUncertain, true);
        assert.equal(state.result, local);
        state.pollPaused = false;
        reply(JOB_PATH, 'GET', localReady({review_revision: 1, review_error: 'Mock cloud failure'}));
        await pollJob(state.version);
        assert.equal(state.busy, false);
        assert.equal(state.submissionUncertain, false);
        assert.deepEqual(state.result, local);
      }
      await startReview(true);
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 1);
      assert.deepEqual(state.result, local);
    """, failure=failure)


def test_failed_cloud_job_keeps_local_result_without_automatic_retry():
    run_js(r"""
      await beginAnalysis();
      await finishAnalysis();
      const local = state.result;
      reply(JOB_PATH, 'GET', {id: JOB, status: 'failed', review_revision: 1,
        error: 'Mock cloud failure', review_error: 'Mock cloud failure'});
      await pollJob(state.version);
      assert.equal(state.result, local);
      assert.equal(ui.reviewError.hidden, false);
      assert.equal(state.autoReviewPending, null);
      await startReview(true);
      assert.equal(reviewCalls().length, 1);
    """)


def test_reset_file_clears_pending_and_ignores_inflight_local_ready():
    run_js(r"""
      await beginAnalysis();
      const version = state.version;
      const gate = deferred();
      reply(JOB_PATH, 'GET', gate.promise);
      const polling = pollJob(version);
      assert.ok(state.autoReviewPending);
      ui.clear.fire('click'); // Actual clear-file listener calls resetSession().
      assert.equal(state.version, version + 1);
      assert.equal(state.autoReviewPending, null);
      assert.equal(state.file, null);
      assert.equal(state.jobId, null);
      assert.equal(state.result, null);
      assert.equal(ui.consent.checked, false);
      assert.equal(window.location.search, '');
      assert.equal(state.pollTimer, null);
      gate.resolve(localReady());
      await polling; // The aborted mock fetch settles here, clearing its request timeout.
      assert.equal(timers.size, 0);
      await startReview(true);
      assert.equal(state.result, null);
      assert.equal(reviewCalls().length, 0);
    """)


@pytest.mark.parametrize("preference,expected", [(None, True), ("on", True), ("off", False)])
def test_toggle_defaults_on_and_only_persists_non_sensitive_preference(preference, expected):
    run_js(r"""
      assert.equal(ui.autoReview.checked, config.expected);
      assert.deepEqual(storageReads, ['songscope.autoReview']);
      toggle(false);
      toggle(true);
      syncAutoReview();
      assert.deepEqual(storageWrites, [['songscope.autoReview', 'off'], ['songscope.autoReview', 'on']]);
      assert.equal(state.autoReviewPending, null);
      assert.equal(calls.length, 0);
    """, preference=preference, expected=expected)


def test_unavailable_preference_storage_fails_closed_without_cloud_request():
    run_js(r"""
      assert.equal(ui.autoReview.checked, false);
      toggle(true);
      assert.ok(state.autoReviewNotice);
      assert.equal(state.autoReviewPending, null);
      assert.equal(calls.length, 0);
    """, storageUnavailable=True)


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize("has_result", [False, True])
def test_profile_load_save_delete_or_restore_alone_cannot_start_cloud(method, has_result):
    run_js(r"""
      if (config.hasResult) installLocal();
      if (config.method === 'POST') ui.key.value = 'SYNTHETIC-SAVE-KEY';
      reply('/api/cloud-profile', config.method, {available: true, saved: config.method !== 'DELETE',
        profile: {...PROFILE, api_key: 'SYNTHETIC-RESPONSE-KEY-MUST-BE-DISCARDED'}});
      await manageCloudProfile(config.method);
      if (config.method !== 'DELETE') assert.deepEqual(cloudProfile.saved, PROFILE);
      else assert.equal(cloudProfile.saved, null);
      assert.equal(ui.key.value, '');
      assert.equal(ui.consent.checked, false);
      toggle(false);
      toggle(true);
      restoreCloudProfile();
      await startReview(true);
      assert.equal(state.autoReviewPending, null);
      assert.equal(reviewCalls().length, 0);
      assert.deepEqual(calls.map(call => call.path), ['/api/cloud-profile']);
      assert.doesNotMatch(JSON.stringify({state, cloudProfile, storageWrites}), /SYNTHETIC-/);
    """, method=method, hasResult=has_result)


def test_saving_profile_after_unconfigured_analysis_does_not_arm_that_song():
    run_js(r"""
      cloudProfile.saved = null;
      await beginAnalysis();
      assert.equal(state.autoReviewPending, null);
      ui.key.value = 'SYNTHETIC-SAVE-KEY';
      reply('/api/cloud-profile', 'POST', {available: true, saved: true, profile: PROFILE});
      await manageCloudProfile('POST');
      assert.equal(autoReviewProfile(), cloudProfile.saved);
      assert.equal(state.autoReviewPending, null);
      reply(JOB_PATH, 'GET', localReady());
      await pollJob(state.version);
      assert.equal(reviewCalls().length, 0);
    """)


@pytest.mark.parametrize("has_review", [False, True])
def test_query_recovery_with_saved_config_never_reposts_review(has_review):
    run_js(r"""
      state.file = null;
      window.location = new URL('https://songscope.invalid/?job=' + JOB);
      const result = {...RAW_LOCAL, review: config.hasReview ? {summary: 'Previous review'} : null};
      reply(JOB_PATH, 'GET', localReady({result, review_revision: config.hasReview ? 1 : 0}));
      await recoverFromQuery();
      assert.equal(state.busy, false);
      assert.equal(state.jobId, JOB);
      assert.deepEqual(state.result, normalizeResult(result));
      assert.equal(state.autoReviewPending, null);
      toggle(false);
      toggle(true);
      restoreCloudProfile();
      await startReview(true);
      await startAnalysis();
      await pollJob(state.version);
      assert.equal(calls.length, 1);
      assert.equal(reviewCalls().length, 0);
    """, hasReview=has_review)
