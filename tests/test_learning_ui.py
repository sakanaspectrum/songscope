"""Isolated Node/vm regressions for the learning UI; no server or network access."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="JavaScript unit checks require Node.js")

# Evaluate only definitions, never the application bootstrap or API/profile code.
HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
function extract(start, end) {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, `Missing app.js definition: ${start}`);
  return source.slice(from, to);
}
const context = vm.createContext({
  assert, config: JSON.parse(process.argv[2]),
  state: {file: null, result: null, isDemo: false, topic: 'melody', lessonIndex: 0},
  RequestError: class RequestError extends Error {},
  fetch: () => assert.fail('Learning UI tests must not make network requests')
});
for (const [start, end] of [
  ['  const MAX_DURATION =', '  const POLL_INTERVAL ='],
  ['  const number =', '  function el('],
  ['  function el(', '  function duration('],
  ['  function normalizeResult(', '  function listInto('],
  ['  const STUDY_TOPICS =', '  function switchView('],
  ['  function switchView(', '  function openSection('],
  ['  function studyCoverage(', '  function renderReview('],
  ['  function reportData(', '  function downloadReport(']
]) vm.runInContext(extract(start, end), context, {timeout: 2000});
vm.runInContext(`
  function result(overrides = {}) {
    return normalizeResult({filename: 'test.wav', duration: 90, ...overrides});
  }
  function segment(id, start, end, metrics = {}) {
    return {id, start, end, ...metrics};
  }
  function moment(start, end, fields = {}) {
    return {start, end, observation: 'Original observation', interpretation: 'Original explanation', ...fields};
  }
  function dimension(name, evidence_ids = []) {
    return {name, evidence_ids, assessment: 'Model claim, not verified', certainty: '存疑'};
  }
  function ranges(clips) { return clips.map(({start, end}) => [start, end]); }
`, context);
"""


def run_js(body, **config):
    script = HARNESS + "\nvm.runInContext(" + json.dumps(body) + ", context, {timeout: 2000});"
    completed = subprocess.run(
        [NODE, "-e", script, str(APP_JS), json.dumps(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


DOM = r"""
class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.hidden = false;
    this.focusCount = 0;
    this._text = '';
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent ?? String(child)).join('\n'); }
  set innerHTML(value) { assert.fail('Untrusted learning text must not be assigned to innerHTML'); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this._text = ''; this.children = children; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name]; }
  addEventListener() {}
  focus() { this.focusCount += 1; }
}
const topicButtons = Object.keys(STUDY_TOPICS).map(topic => {
  const button = new Element('button');
  button.dataset.topic = topic;
  return button;
});
const document = {
  createElement: tag => new Element(tag),
  querySelectorAll: selector => {
    assert.equal(selector, '[data-topic]');
    return topicButtons;
  }
};
const ui = Object.fromEntries([
  'studyEmpty', 'songOverview', 'overviewSource', 'studyTopic', 'lessonSelect',
  'lessonSource', 'lessonNote', 'lessonContent'
].map(name => [name, new Element()]));
const evidencePages = new Map();
const previewCalls = [];
function timeButton(start, end, label) {
  previewCalls.push([start, end]);
  return el('button', '', label);
}
function syncPreviewControls() {}
"""


def test_topic_definitions_offer_distinct_educational_prompts():
    run_js(r"""
      assert.deepEqual(Object.keys(STUDY_TOPICS), ['melody', 'structure', 'groove']);
      assert.deepEqual(STUDY_TOPICS.melody.dimensions, ['旋律走向']);
      assert.deepEqual(STUDY_TOPICS.structure.dimensions, ['段落与编曲']);
      assert.deepEqual(STUDY_TOPICS.groove.dimensions, ['节奏律动', '曲风', '配器与音色']);
      for (const topic of Object.values(STUDY_TOPICS)) {
        for (const key of ['title', 'concept', 'definition', 'mechanism', 'limit']) {
          assert.equal(typeof topic[key], 'string');
          assert.ok(topic[key].trim());
        }
        assert.equal(topic.questions.length, 3);
        assert.ok(topic.questions.every(question => typeof question === 'string' && question.trim()));
      }
    """)


@pytest.mark.parametrize("topic", ["melody", "structure", "groove"])
def test_empty_or_missing_analysis_has_no_invented_evidence(topic):
    run_js(r"""
      for (const input of [null, undefined, {}, result()]) {
        assert.deepEqual(studyCoverage(input), []);
        const guide = buildStudy(input, config.topic);
        assert.equal(guide.topic, STUDY_TOPICS[config.topic]);
        for (const key of ['clips', 'dimensions', 'lessons']) assert.deepEqual(guide[key], []);
        assert.equal(guide.legacy, false);
        assert.equal(guide.excluded, 0);
      }
    """, topic=topic)


@pytest.mark.parametrize("topic,field,low,high", [
    ("structure", "energy_db", -30, -10),
    ("groove", "onsets_per_second", 0, 4.5),
])
def test_local_comparisons_use_numeric_extremes_and_accept_zero(topic, field, low, high):
    run_js(r"""
      const input = result({segments: [
        segment('missing', 0, 15),
        segment('high', 15, 45, {[config.field]: config.high}),
        segment('low', 45, 90, {[config.field]: config.low})
      ]});
      const before = JSON.stringify(input);
      const guide = buildStudy(input, config.topic);
      assert.deepEqual(ranges(guide.clips), [[45, 57], [15, 27]]);
      assert.match(guide.clips[0].label, /low/);
      assert.match(guide.clips[1].label, /high/);
      assert.ok(guide.cue.includes(config.topic === 'structure' ? '20.0' : '0.0'));
      assert.doesNotMatch(guide.cue, /NaN|undefined/);
      assert.deepEqual(guide.dimensions, []);
      assert.deepEqual(guide.lessons, []);
      assert.equal(JSON.stringify(input), before, 'Ranking must not mutate analysis');
    """, topic=topic, field=field, low=low, high=high)


def test_local_melody_uses_available_pitch_and_referenced_segment():
    run_js(r"""
      const input = result({segments: [
        segment('missing', 0, 20),
        segment('base', 20, 50, {pitch_span_semitones: 0, similar_segment: 'repeat', similarity: 0.8}),
        segment('repeat', 50, 90, {pitch_span_semitones: 7})
      ]});
      const guide = buildStudy(input, 'melody');
      assert.deepEqual(ranges(guide.clips), [[20, 32], [50, 62]]);
      assert.match(guide.cue, /尚不能确定/);
      assert.deepEqual(guide.lessons, []);
    """)


def test_null_similarity_does_not_turn_a_reference_into_a_melody_comparison():
    run_js(r"""
      const input = result({segments: [
        segment('first', 0, 30, {pitch_span_semitones: 8, similar_segment: 'second', similarity: null}),
        segment('second', 30, 60, {pitch_span_semitones: 7})
      ]});
      const guide = buildStudy(input, 'melody');
      assert.deepEqual(ranges(guide.clips), [[0, 12]], 'A reference without a numeric similarity is not comparison evidence');
      assert.match(guide.cue, /尚无可靠/);
    """)


@pytest.mark.parametrize("topic", ["melody", "structure", "groove"])
def test_missing_metrics_do_not_fabricate_local_comparison(topic):
    run_js(r"""
      const input = result({segments: [
        segment('first', 0, 30, {energy_db: null, onsets_per_second: null, pitch_span_semitones: null}),
        segment('second', 30, 60),
        segment('not-numbers', 60, 90, {energy_db: '-5', onsets_per_second: NaN, pitch_span_semitones: Infinity})
      ]});
      const guide = buildStudy(input, config.topic);
      assert.deepEqual(ranges(guide.clips), [[0, 12]]);
      assert.doesNotMatch(guide.cue, /NaN|undefined|相差|分别为/);
      if (config.topic !== 'melody') assert.match(guide.cue, /数值缺失/);
    """, topic=topic)


@pytest.mark.parametrize("topic,field", [("structure", "energy_db"), ("groove", "onsets_per_second")])
@pytest.mark.parametrize("second", [None, 0])
def test_single_or_equal_numeric_metric_does_not_claim_contrast(topic, field, second):
    run_js(r"""
      const guide = buildStudy(result({segments: [
        segment('first', 0, 30, {[config.field]: 0}),
        segment('second', 30, 60, {[config.field]: config.second})
      ]}), config.topic);
      assert.deepEqual(ranges(guide.clips), [[0, 12]]);
      assert.doesNotMatch(guide.cue, /相差|分别为/);
    """, topic=topic, field=field, second=second)


@pytest.mark.parametrize("topic", ["melody", "structure", "groove"])
@pytest.mark.parametrize("start,end,expected_end", [(0, 30, 12), (20, 25, 25), (88, 90.05, 90)])
def test_local_snippets_are_at_most_twelve_seconds_and_within_audio(topic, start, end, expected_end):
    run_js(r"""
      const guide = buildStudy(result({segments: [segment('valid', config.start, config.end)]}), config.topic);
      assert.deepEqual(ranges(guide.clips), [[config.start, config.expected_end]]);
      assert.ok(guide.clips.every(clip => clip.end - clip.start <= 12 && clip.end <= 90));
    """, topic=topic, start=start, end=end, expected_end=expected_end)


def test_invalid_segment_ranges_are_not_playable_local_evidence():
    run_js(r"""
      const input = result({segments: [
        segment('null-start', null, 12), segment('null-end', 0, null),
        segment('negative', -1, 8), segment('empty', 10, 10),
        segment('reversed', 15, 10), segment('too-long', 0, 91),
        segment('past-duration', 90.02, 90.05)
      ]});
      for (const topic of Object.keys(STUDY_TOPICS)) assert.deepEqual(buildStudy(input, topic).clips, []);
    """)


def test_coverage_sorts_and_merges_adjacent_and_overlapping_ranges_without_mutation():
    run_js(r"""
      const input = result({coverage: [
        {start: 20, end: 30}, {start: 5, end: 10}, {start: 0, end: 5}, {start: 9, end: 15},
        {start: 40, end: 41}, {start: 80, end: 90.05},
        {start: null, end: 5}, {start: 1, end: null}, {start: -1, end: 2},
        {start: 12, end: 12}, {start: 10, end: 9}, {start: 80, end: 91}
      ]});
      const before = JSON.stringify(input);
      assert.deepEqual(ranges(studyCoverage(input)), [[0, 15], [20, 30], [40, 41], [80, 90]]);
      assert.equal(JSON.stringify(input), before);
    """)


@pytest.mark.parametrize("start,end,accepted", [
    (2, 7, True), (0, 15, True), (7, 13, True), (20, 40, True),
    (4, 26, False), (14, 21, False), (15, 20, False),
    (-1, 4, False), (39, 42, False), (None, 5, False),
    (2, None, False), (5, 5, False), (6, 2, False),
])
def test_model_moments_require_full_coverage_never_clip_text_to_fit(start, end, accepted):
    run_js(r"""
      const input = result({duration: 40, coverage: [
        {start: 0, end: 8}, {start: 8, end: 15}, {start: 20, end: 40}
      ], review: {moments: [moment(config.start, config.end, {dimension: '旋律走向', concept: '动机'})]}});
      const before = JSON.stringify(input);
      const guide = buildStudy(input, 'melody');
      assert.equal(guide.lessons.length, config.accepted ? 1 : 0);
      assert.equal(guide.excluded, config.accepted ? 0 : 1);
      if (config.accepted) {
        assert.equal(guide.lessons[0], input.review.moments[0], 'Preserve original moment and its entire text');
        assert.deepEqual(ranges(guide.lessons), [[config.start, config.end]]);
      }
      assert.equal(JSON.stringify(input), before, 'Never rewrite model text or timestamps to salvage a moment');
    """, start=start, end=end, accepted=accepted)


@pytest.mark.parametrize("topic,matching,other", [
    ("melody", "旋律走向", "段落与编曲"),
    ("structure", "段落与编曲", "曲风"),
    ("groove", "节奏律动", "旋律走向"),
    ("groove", "曲风", "旋律走向"),
    ("groove", "配器与音色", "旋律走向"),
])
def test_classified_moments_take_priority_without_relabeling_other_topics(topic, matching, other):
    run_js(r"""
      const input = result({coverage: [{start: 0, end: 30}], review: {moments: [
        moment(1, 4), moment(4, 8, {dimension: config.other}),
        moment(8, 12, {dimension: config.matching, concept: 'Original concept'}),
        moment(12, 16, {dimension: 'unknown-topic'})
      ]}});
      const before = JSON.stringify(input);
      const guide = buildStudy(input, config.topic);
      assert.deepEqual(guide.lessons, [input.review.moments[2]]);
      assert.equal(guide.legacy, false);
      assert.equal(guide.excluded, 0, 'Other-topic moments are not coverage failures');
      assert.equal(JSON.stringify(input), before);
      input.review.moments.splice(2, 1);
      const fallback = buildStudy(input, config.topic);
      assert.deepEqual(fallback.lessons, [input.review.moments[0]]);
      assert.equal(fallback.legacy, true);
      assert.equal(fallback.lessons[0].dimension, '', 'Legacy notes must remain unclassified');
      input.review.moments.shift();
      const unrelated = buildStudy(input, config.topic);
      assert.deepEqual(unrelated.lessons, []);
      assert.equal(unrelated.legacy, false);
    """, topic=topic, matching=matching, other=other)


def test_sampling_plan_does_not_substitute_for_actual_coverage():
    run_js(r"""
      const input = result({segments: [segment('S1', 0, 60)], sampling_plan: [{start: 0, end: 60}],
        review: {dimensions: [dimension('旋律走向', ['S1'])], moments: [moment(1, 8)]}});
      const guide = buildStudy(input, 'melody');
      assert.deepEqual(studyCoverage(input), []);
      assert.deepEqual(guide.clips, []);
      assert.deepEqual(guide.lessons, []);
      assert.equal(guide.excluded, 1);
    """)


@pytest.mark.parametrize("ids", [[], None, [None], [False], [{}], [[]], ["unknown"], ["S1<script>"]])
def test_invalid_or_unknown_cloud_evidence_ids_do_not_fall_back_to_local_clips(ids):
    run_js(r"""
      const input = result({segments: [segment('S1', 0, 60, {pitch_span_semitones: 8})],
        coverage: [{start: 0, end: 60}], review: {dimensions: [dimension('旋律走向', config.ids)]}});
      const guide = buildStudy(input, 'melody');
      assert.equal(guide.dimensions.length, 1);
      assert.deepEqual(guide.clips, []);
      assert.match(guide.cue, /没有可核对/);
    """, ids=ids)


def test_invalid_cloud_id_cannot_match_an_invalid_segments_display_placeholder():
    run_js(r"""
      const input = result({segments: [segment(null, 0, 60)], coverage: [{start: 0, end: 60}],
        review: {dimensions: [dimension('旋律走向', [null])]}});
      const guide = buildStudy(input, 'melody');
      assert.deepEqual(guide.clips, [], 'Invalid IDs normalized to the same display label are not an evidence link');
    """)


def test_cloud_reference_intersections_are_separate_across_unsampled_gaps():
    run_js(r"""
      const input = result({segments: [segment('S1', 4, 60), segment('unreferenced', 60, 90)],
        coverage: [{start: 24, end: 48}, {start: 0, end: 8}, {start: 8, end: 12}, {start: 64, end: 70}],
        review: {dimensions: [dimension('段落与编曲', ['S1', 'S1', 'unknown'])]}});
      const before = JSON.stringify(input);
      const guide = buildStudy(input, 'structure');
      assert.deepEqual(ranges(guide.clips), [[4, 12], [24, 48]]);
      assert.ok(guide.clips.every(clip => clip.label.includes('S1') && !clip.label.includes('unreferenced')));
      assert.ok(guide.clips.every(clip => studyCoverage(input).some(window =>
        clip.start >= window.start && clip.end <= window.end)));
      assert.equal(JSON.stringify(input), before);
    """)


def test_normalization_preserves_optional_educational_fields_and_legacy_defaults():
    run_js(r"""
      const input = result({review: {moments: [
        moment(1, 4, {dimension: '旋律走向', concept: '重复 <动机> & 变化', extra: 'drop me'}),
        moment(4, 8), moment(8, 12, {dimension: null, concept: 123}),
        moment(12, 16, {dimension: {}, concept: ['not text']})
      ]}});
      assert.equal(input.review.moments[0].dimension, '旋律走向');
      assert.equal(input.review.moments[0].concept, '重复 <动机> & 变化');
      assert.equal(input.review.moments[0].observation, 'Original observation');
      assert.equal(input.review.moments[0].interpretation, 'Original explanation');
      assert.equal(Object.hasOwn(input.review.moments[0], 'extra'), false);
      for (const entry of input.review.moments.slice(1)) {
        assert.equal(entry.dimension, '');
        assert.equal(entry.concept, '');
      }
    """)


def test_render_study_empty_and_legacy_states_do_not_claim_topic_specific_findings():
    run_js(DOM + r"""
      renderStudy();
      assert.equal(ui.studyEmpty.hidden, false);
      assert.equal(ui.lessonSelect.disabled, true);
      assert.deepEqual(previewCalls, []);
      assert.match(ui.lessonContent.textContent, /还没有模型片段/);
      state.result = result({coverage: [{start: 0, end: 20}], review: {moments: [moment(2, 6)]}});
      state.lessonIndex = 50;
      renderStudy();
      assert.equal(ui.studyEmpty.hidden, true);
      assert.equal(state.lessonIndex, 0);
      assert.equal(ui.lessonSelect.disabled, false);
      assert.equal(ui.lessonSelect.children.length, 1);
      assert.match(ui.lessonNote.textContent, /旧评价.*不强行归入/);
      assert.match(ui.lessonContent.textContent, /未单独提供概念/);
      assert.match(ui.lessonContent.textContent, /Original observation/);
      assert.match(ui.lessonContent.textContent, /Original explanation/);
      assert.deepEqual(previewCalls, [[2, 6]]);
      for (const button of topicButtons) {
        assert.equal(button.getAttribute('aria-pressed'), String(button.dataset.topic === 'melody'));
      }
    """)


def test_render_lesson_treats_concept_and_dimension_as_text_not_markup():
    run_js(DOM + r"""
      const concept = '<img src=x onerror="alert(1)"> & concept';
      const unsafeDimension = '<svg onload="alert(2)">';
      const entry = moment(2, 6, {concept, dimension: unsafeDimension, observation: '<b>not markup</b>'});
      renderLesson({lessons: [entry]});
      assert.equal(ui.lessonContent.children.length, 4);
      const conceptPart = ui.lessonContent.children[1];
      assert.equal(conceptPart.children[1].textContent, concept);
      assert.equal(conceptPart.children[2].textContent, `模型标注主题：${unsafeDimension}`);
      assert.ok(ui.lessonContent.textContent.includes('<b>not markup</b>'));
      assert.deepEqual(previewCalls, [[2, 6]]);
    """)


@pytest.mark.parametrize("educational", [True, False])
def test_exports_preserve_learning_fields_without_executable_markup(educational):
    run_js(r"""
      const unsafe = '<img src=x onerror="alert(1)"> & concept';
      state.result = result({coverage: [{start: 0, end: 20}], review: {moments: [
        moment(2, 6, config.educational ? {dimension: unsafe, concept: unsafe} : {})
      ]}});
      const report = reportData();
      const html = htmlReport(report);
      const exportedText = textReport(report);
      assert.ok(html.includes('Original observation') && html.includes('Original explanation'));
      assert.ok(exportedText.includes('Original observation') && exportedText.includes('Original explanation'));
      assert.ok(html.includes('模型解释（待回听核查）'));
      if (config.educational) {
        assert.equal(report.cloud_review.review.moments[0].concept, unsafe);
        assert.ok(exportedText.includes(unsafe));
        assert.ok(!html.includes(unsafe));
        assert.ok(html.includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; concept'));
      } else {
        assert.ok(exportedText.includes('未单独提供，不自动补写'));
        assert.ok(html.includes('未单独提供，不自动补写'));
      }
    """, educational=educational)


def test_switch_view_updates_accessibility_without_resetting_shared_audio():
    run_js(r"""
      const panels = Object.fromEntries(['overview', 'study', 'evidence'].map(view => [`panel-${view}`, {hidden: true}]));
      const tabs = Object.keys(panels).map(id => ({
        dataset: {view: id.slice(6)}, attrs: {'aria-controls': id}, tabIndex: -1, focusCount: 0,
        setAttribute(name, value) { this.attrs[name] = value; },
        getAttribute(name) { return this.attrs[name]; },
        focus() { this.focusCount += 1; }
      }));
      const document = {querySelectorAll(selector) {
        assert.equal(selector, '.workspace-tabs [role="tab"]');
        return tabs;
      }};
      const $ = id => panels[id];
      let draws = 0;
      function queueDraw() { draws += 1; }
      const audio = {src: 'blob:local-test-audio', currentTime: 8, paused: false,
        play: () => assert.fail('Tab changes must not play audio'),
        pause: () => assert.fail('Tab changes must not pause audio'),
        load: () => assert.fail('Tab changes must not reload audio')};
      const ui = {audio, loopPreview: {checked: true}, track: {value: 'harmonic'}};
      Object.assign(state, {view: 'overview', track: 'harmonic', sourceVersion: 7,
        pendingSeek: 8, preview: {start: 2, end: 12}, previewTimer: 99,
        objectURL: audio.src, result: result(), listened: new Set(['S1'])});
      const snapshot = {...state};
      const uiSnapshot = JSON.stringify(ui);
      switchView('study');
      assert.equal(tabs[1].focusCount, 0, 'Default switch must not move focus');
      for (const view of ['evidence', 'overview', 'study']) {
        switchView(view, true);
        assert.equal(state.view, view);
        for (const tab of tabs) {
          const selected = tab.dataset.view === view;
          assert.equal(tab.attrs['aria-selected'], String(selected));
          assert.equal(tab.tabIndex, selected ? 0 : -1);
          assert.equal(panels[tab.attrs['aria-controls']].hidden, !selected);
        }
      }
      assert.ok(tabs.every(tab => tab.focusCount === 1));
      assert.equal(draws, 4);
      switchView('invalid', true);
      assert.equal(state.view, 'study');
      assert.equal(draws, 4);
      for (const [key, value] of Object.entries(snapshot)) {
        if (key !== 'view') assert.equal(state[key], value, `Shared state changed: ${key}`);
      }
      assert.equal(JSON.stringify(ui), uiSnapshot);
    """)
