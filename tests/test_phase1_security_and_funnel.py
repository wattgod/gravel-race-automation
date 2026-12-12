"""Regression tests for Phase 1A security & funnel fixes.

Covers:
- Reflected DOM XSS fix in web/gravel-race-search.js (renderActivePills)
- Safe DOM construction in wordpress/generate_quiz.py and web/training-plans-form.js
- /questionnaire/ prefill (date + distance + updatePriceDisplay), UA beacon removal,
  and cache-busting version in wordpress/mu-plugins/gg-training-form.php
- Restored #prep-kit-capture on race pages without web/race-packs/{slug}.json
- Canonical slugs in wordpress/mu-plugins/gg-race-ctas.php
- Exact CORS matching in review-intake worker + HTML escaping; removal of orphaned training-plan-intake worker
- Multi-v1 Stripe signature rotation, timestamp window, and bundle revenue split in course-access
- Constant-time auth comparison in course-nudge and Mission Control webhooks
- Svix replay-window enforcement and per-caller IP rate limiting in Mission Control webhooks
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "wordpress"))


# ── 1 & 2. Safe DOM Construction (No XSS / No Inline Handlers) ──────────────


def _extract_js_function(src: str, name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\(", src)
    assert m is not None, f"Function {name} not found"
    i = src.index("{", m.end())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    raise AssertionError(f"Unclosed function {name}")


class TestSafeDomConstruction:
    def test_render_active_pills_uses_safe_dom_not_innerhtml(self):
        src = (ROOT / "web" / "gravel-race-search.js").read_text(encoding="utf-8")
        fn = _extract_js_function(src, "renderActivePills")
        assert "innerHTML" not in fn
        assert "onclick" not in fn
        assert "document.createElement" in fn
        assert "addEventListener" in fn
        assert "gg-filter-pill" in fn
        assert "gg-clear-all" in fn
        assert "toggleFavoritesFilter" in fn
        assert "activateNearMe" in fn
        assert "clearAllFilters" in fn

    def test_generate_quiz_has_no_innerhtml(self):
        src = (ROOT / "wordpress" / "generate_quiz.py").read_text(encoding="utf-8")
        assert "innerHTML" not in src
        assert "document.createElement" in src
        assert "textContent" in src

    def test_training_plans_form_no_innerhtml_or_inline_onclick(self):
        src = (ROOT / "web" / "training-plans-form.js").read_text(encoding="utf-8")
        assert "innerHTML" not in src
        assert "onclick" not in src
        assert "google-analytics.com/collect" not in src

    def test_render_saved_bar_uses_safe_dom_not_innerhtml(self):
        src = (ROOT / "web" / "gravel-race-search.js").read_text(encoding="utf-8")
        fn = _extract_js_function(src, "renderSavedBar")
        assert "innerHTML" not in fn
        assert "onclick" not in fn
        assert "document.createElement" in fn
        assert "createTextNode" in fn
        assert "gg-saved-btn" in fn
        assert "gg-saved-pill" in fn
        assert "gg-saved-delete" in fn

    def test_gravel_race_search_has_no_inline_handlers_and_escapes_calendar_compare(self):
        src = (ROOT / "web" / "gravel-race-search.js").read_text(encoding="utf-8")
        pat_inline_on = re.compile(r"(?<![.\w$])\bon[a-z]{2,}\s*=", re.I)
        inline_hits = [
            (idx, line.strip())
            for idx, line in enumerate(src.splitlines(), 1)
            if pat_inline_on.search(line)
        ]
        assert inline_hits == [], f"Unexpected inline on*= in web/gravel-race-search.js: {inline_hits}"

        map_fn = _extract_js_function(src, "updateMapMarkers")
        cal_fn = _extract_js_function(src, "renderCalendar")
        card_fn = _extract_js_function(src, "renderCard")
        cmp_fn = _extract_js_function(src, "renderComparePanel")
        assert "safeHref(race.profile_url)" in map_fn
        assert "escHtml(race.name)" in map_fn
        assert "escHtml(race.location" in map_fn
        assert "escHtml(race.month)" in map_fn
        assert "safeHref(r.profile_url)" in cal_fn
        assert "escHtml(r.name)" in cal_fn
        assert "escHtml(r.location" in cal_fn
        assert "safeHref(race.profile_url)" in card_fn
        assert "safeHref(r.profile_url)" in cmp_fn
        assert "escHtml(r.name)" in cmp_fn
        assert "escHtml(r.location" in cmp_fn
        assert "escHtml(r.month" in cmp_fn

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_gravel_race_search_delegated_clicks_and_saved_bar_xss_safety(self, tmp_path):
        js_path = ROOT / "web" / "gravel-race-search.js"
        script = r"""
import fs from 'node:fs';

const src = fs.readFileSync(process.argv[2], 'utf8');

function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach(c => { if (c) set.add(c); }); el._syncClass(); },
    remove(...cls) { cls.forEach(c => set.delete(c)); el._syncClass(); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); el._syncClass(); return false; }
        set.add(c); el._syncClass(); return true;
      }
      if (force) set.add(c); else set.delete(c);
      el._syncClass();
      return !!force;
    },
    contains(c) { return set.has(c); },
    _set: set,
  };
}

function makeElement(tagName, id = '') {
  const el = {
    tagName: tagName.toUpperCase(),
    id,
    children: [],
    parentNode: null,
    style: {},
    dataset: {},
    attributes: {},
    value: '',
    selectedIndex: 0,
    checked: false,
    disabled: false,
    title: '',
    type: '',
    _text: '',
    _innerHTML: '',
    _listeners: {},
    _syncClass() { this.attributes.class = Array.from(this.classList._set).join(' '); },
    set className(val) {
      this.classList._set.clear();
      String(val || '').split(/\s+/).filter(Boolean).forEach(c => this.classList._set.add(c));
      this._syncClass();
    },
    get className() { return Array.from(this.classList._set).join(' '); },
    set textContent(val) { this.children = []; this._innerHTML = ''; this._text = String(val ?? ''); },
    get textContent() {
      if (this.children.length === 0) return this._text;
      return this._text + this.children.map(c => c.textContent).join('');
    },
    set innerHTML(val) { this.children = []; this._text = ''; this._innerHTML = String(val ?? ''); },
    get innerHTML() { return this._innerHTML; },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    setAttribute(k, v) {
      this.attributes[k] = String(v);
      if (k === 'id') this.id = String(v);
    },
    getAttribute(k) { return this.attributes[k] ?? null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
    addEventListener(ev, fn) { (this._listeners[ev] ||= []).push(fn); },
    dispatchEvent(ev) { (this._listeners[ev.type] || []).forEach(fn => fn(ev)); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    scrollIntoView() {},
    closest(selector) {
      let cur = this;
      while (cur) {
        if (matchesSimple(cur, selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
  };
  el.classList = makeClassList(el);
  if (id) el.attributes.id = id;
  return el;
}

function matchesSimple(el, selector) {
  if (!el || !el.tagName) return false;
  return selector.split(',').some(part => {
    const s = part.trim();
    if (s.startsWith('.')) return el.classList.contains(s.slice(1));
    if (s.startsWith('button.')) return el.tagName === 'BUTTON' && el.classList.contains(s.slice(7));
    return el.tagName === s.toUpperCase();
  });
}

const byId = new Map();
function reg(tag, id, initial = {}) {
  const el = makeElement(tag, id);
  Object.assign(el, initial);
  byId.set(id, el);
  return el;
}

const searchEl = reg('input', 'gg-search');
const tierSel = reg('select', 'gg-tier');
const regionSel = reg('select', 'gg-region');
const distSel = reg('select', 'gg-distance');
const monthSel = reg('select', 'gg-month');
const discSel = reg('select', 'gg-discipline', { value: 'gravel' });
const sliderGrid = reg('div', 'gg-slider-grid');
const tierContainer = reg('div', 'gg-tier-container');
const countEl = reg('div', 'gg-count');
const activeFilters = reg('div', 'gg-active-filters');
const savedBar = reg('div', 'gg-saved-bar');
const compareBar = reg('div', 'gg-compare-bar');
const comparePills = reg('div', 'gg-compare-pills');
const compareBtn = reg('button', 'gg-btn-compare');
const resetBtn = reg('button', 'gg-btn-reset');
const favToggle = reg('button', 'gg-fav-toggle');
const mapContainer = reg('div', 'gg-map-container');
const calContainer = reg('div', 'gg-calendar-container');

['distance', 'technicality', 'climbing', 'adventure', 'competition', 'prestige', 'budget'].forEach(k => {
  const s = reg('input', 'gg-q-' + k, { value: '3' });
  s.className = 'gg-slider-input';
  sliderGrid.appendChild(s);
});

const resetSelectA = makeElement('select');
resetSelectA.selectedIndex = 2;
const resetSliderA = makeElement('input');
resetSliderA.className = 'gg-slider-input';
resetSliderA.value = '5';

const docListeners = {};
const winListeners = {};
const document = {
  readyState: 'complete',
  getElementById(id) { return byId.get(id) || null; },
  createElement(tag) { return makeElement(tag); },
  createTextNode(text) {
    return {
      nodeType: 3,
      parentNode: null,
      get textContent() { return String(text); },
      closest() { return null; },
    };
  },
  querySelectorAll(sel) {
    if (sel === '#gg-race-search select') return [resetSelectA];
    if (sel === '#gg-race-search .gg-slider-input, #gg-slider-grid input[type="range"]') return [resetSliderA];
    return [];
  },
  addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
};

let promptReply = null;
const window = {
  location: { search: '', pathname: '/gravel-races/', hash: '' },
  history: { replaceState() {} },
  addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
  dispatchEvent(ev) { (winListeners[ev.type] || []).forEach(fn => fn(ev)); },
};
globalThis.window = window;
globalThis.history = window.history;
globalThis.Event = class Event { constructor(type) { this.type = type; } };
globalThis.URLSearchParams = URLSearchParams;
globalThis.prompt = () => promptReply;

const xssName = '<img src=x onerror=alert(1)>';
const store = {
  'gg-favorites': '[]',
  'gg-saved-filters': JSON.stringify([
    { name: xssName, filters: { search: 'xss-loaded', discipline: 'gravel' } },
    { name: 'Second Saved', filters: { search: 'second', discipline: 'gravel' } },
  ]),
};
const localStorage = {
  getItem(k) { return store[k] ?? null; },
  setItem(k, v) { store[k] = String(v); },
};

const races = Array.from({ length: 45 }, (_, i) => ({
  slug: 'race-' + i,
  name: 'Race ' + i,
  tier: i < 25 ? 1 : 2,
  discipline: 'gravel',
  region: 'West',
  distance_mi: 100,
  elevation_ft: 5000,
  month: 'June',
  location: 'Boulder, CO',
  overall_score: 80 - i,
  has_profile: true,
  profile_url: '/race/race-' + i + '/',
  scores: { length: 4, technicality: 3, elevation: 4, climate: 3, altitude: 3, logistics: 3, adventure: 4, field_depth: 3, race_quality: 4, prestige: 3, value: 3, expenses: 3 },
}));

globalThis.fetch = async () => ({ ok: true, status: 200, async json() { return races; } });

new Function('window', 'document', 'localStorage', src)(window, document, localStorage);
await new Promise(r => setTimeout(r, 20));

const clickHandler = (docListeners.click || [])[0];
function clickEl(el) { clickHandler({ target: el }); }

// 1. Saved bar XSS safety & click delegation
const pills = savedBar.children.filter(c => c.classList && c.classList.contains('gg-saved-pill'));
const xssPill = pills[0];
const imgNodes = [];
(function walk(node) {
  if (node.tagName === 'IMG') imgNodes.push(node);
  (node.children || []).forEach(walk);
})(savedBar);
const xssTextSafe = xssPill.textContent === xssName + '\u00d7' && imgNodes.length === 0 && savedBar.innerHTML === '';

// Click pill -> loads saved config
clickEl(xssPill);
const loadedSearch = searchEl.value;

// Click delete button inside pill -> deletes without loading config
searchEl.value = 'keep-me';
const secondPill = savedBar.children.filter(c => c.classList && c.classList.contains('gg-saved-pill'))[1];
const delBtn = secondPill.children.find(c => c.classList && c.classList.contains('gg-saved-delete'));
clickEl(delBtn);
const keptSearchAfterDelete = searchEl.value;
const remainingSavedCount = JSON.parse(store['gg-saved-filters']).length;

// Click SAVE button -> saves new config
searchEl.value = '';
promptReply = 'My Config';
const saveBtn = savedBar.children.find(c => c.classList && c.classList.contains('gg-saved-btn'));
clickEl(saveBtn);
const afterSaveCount = JSON.parse(store['gg-saved-filters']).length;

// 2. Tier mode: header toggles tier, tier link does NOT toggle tier, load-more expands tier
window.toggleDisplayMode('tiers');
const beforeTierLinkHtml = tierContainer.innerHTML;
const tierHeader = makeElement('button');
tierHeader.className = 'gg-tier-section-header tier-1';
tierHeader.dataset.tier = '1';
const tierLink = makeElement('a');
tierLink.className = 'gg-tier-name-link';
tierHeader.appendChild(tierLink);

clickEl(tierLink);
const linkDidNotToggle = tierContainer.innerHTML === beforeTierLinkHtml && /aria-expanded="true"/.test(tierContainer.innerHTML);

clickEl(tierHeader);
const headerToggledClosed = /aria-expanded="false"/.test(tierContainer.innerHTML);
clickEl(tierHeader);
const headerToggledOpen = /aria-expanded="true"/.test(tierContainer.innerHTML);

const tierMoreBtn = makeElement('button');
tierMoreBtn.className = 'gg-load-more';
tierMoreBtn.dataset.loadMore = 'tier';
tierMoreBtn.dataset.tier = '1';
clickEl(tierMoreBtn);
const tierLoadedMore = tierContainer.innerHTML.includes('Showing 45 of 45 races');

// 3. Stream mode load-more
window.toggleDisplayMode('stream');
const streamBefore = countEl.textContent;
const streamHadBtn = tierContainer.innerHTML.includes('data-load-more="stream"');
const streamMoreBtn = makeElement('button');
streamMoreBtn.className = 'gg-load-more';
streamMoreBtn.dataset.loadMore = 'stream';
clickEl(streamMoreBtn);
const streamLoadedAll = !tierContainer.innerHTML.includes('data-load-more="stream"');

// 4. Match mode load-more & reset
window.runMatch();
const matchHadBtn = tierContainer.innerHTML.includes('data-load-more="matches"');
const matchMoreBtn = makeElement('button');
matchMoreBtn.className = 'gg-load-more';
matchMoreBtn.dataset.loadMore = 'matches';
clickEl(matchMoreBtn);
const matchExpanded = tierContainer.innerHTML.includes('Showing 40 of 45 races');

const matchResetBtn = makeElement('button');
matchResetBtn.className = 'gg-match-reset-btn';
clickEl(matchResetBtn);
const matchResetWorked = !tierContainer.innerHTML.includes('gg-match-banner');

// 5. Compare exit
window.toggleCompare('race-0', true);
window.toggleCompare('race-1', true);
window.showCompare();
const compareShown = tierContainer.innerHTML.includes('gg-compare-exit-btn');
const compareExitBtn = makeElement('button');
compareExitBtn.className = 'gg-compare-exit-btn';
clickEl(compareExitBtn);
const compareExited = !tierContainer.innerHTML.includes('gg-compare-banner');

// 6. No-results reset
let resetEventFired = false;
window.addEventListener('gg-reset-filters', () => { resetEventFired = true; });
const noResBtn = makeElement('button');
noResBtn.className = 'gg-no-results-reset';
clickEl(noResBtn);
const noResResetWorked = resetEventFired && resetSelectA.selectedIndex === 0 && resetSliderA.value === 3;

console.log(JSON.stringify({
  clickListeners: (docListeners.click || []).length,
  xssTextSafe,
  loadedSearch,
  keptSearchAfterDelete,
  remainingSavedCount,
  afterSaveCount,
  linkDidNotToggle,
  headerToggledClosed,
  headerToggledOpen,
  tierLoadedMore,
  streamHadBtn,
  streamLoadedAll,
  matchHadBtn,
  matchExpanded,
  matchResetWorked,
  compareShown,
  compareExited,
  noResResetWorked,
}));
"""
        runner = tmp_path / "test_gravel_search.mjs"
        runner.write_text(script, encoding="utf-8")
        out = subprocess.run(
            ["node", str(runner), str(js_path)],
            capture_output=True, text=True, timeout=30,
        )
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res == {
            "clickListeners": 1,
            "xssTextSafe": True,
            "loadedSearch": "xss-loaded",
            "keptSearchAfterDelete": "keep-me",
            "remainingSavedCount": 1,
            "afterSaveCount": 2,
            "linkDidNotToggle": True,
            "headerToggledClosed": True,
            "headerToggledOpen": True,
            "tierLoadedMore": True,
            "streamHadBtn": True,
            "streamLoadedAll": True,
            "matchHadBtn": True,
            "matchExpanded": True,
            "matchResetWorked": True,
            "compareShown": True,
            "compareExited": True,
            "noResResetWorked": True,
        }

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_gravel_race_search_map_xss_scheme_tier_zero_and_reset_ux(self, tmp_path):
        js_path = ROOT / "web" / "gravel-race-search.js"
        script = r"""
import fs from 'node:fs';

const src = fs.readFileSync(process.argv[2], 'utf8');

function makeClassList(el) {
  const set = new Set();
  return {
    add(...cls) { cls.forEach(c => { if (c) set.add(c); }); el._syncClass(); },
    remove(...cls) { cls.forEach(c => set.delete(c)); el._syncClass(); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); el._syncClass(); return false; }
        set.add(c); el._syncClass(); return true;
      }
      if (force) set.add(c); else set.delete(c);
      el._syncClass();
      return !!force;
    },
    contains(c) { return set.has(c); },
    _set: set,
  };
}

function makeElement(tagName, id = '') {
  const tag = tagName.toUpperCase();
  const el = {
    tagName: tag,
    id,
    children: [],
    parentNode: null,
    style: {},
    dataset: {},
    attributes: {},
    _options: [],
    _value: '',
    _selectedIndex: 0,
    checked: false,
    disabled: false,
    title: '',
    type: '',
    _text: '',
    _innerHTML: '',
    _listeners: {},
    _syncClass() { this.attributes.class = Array.from(this.classList._set).join(' '); },
    set className(val) {
      this.classList._set.clear();
      String(val || '').split(/\s+/).filter(Boolean).forEach(c => this.classList._set.add(c));
      this._syncClass();
    },
    get className() { return Array.from(this.classList._set).join(' '); },
    set textContent(val) { this.children = []; this._innerHTML = ''; this._text = String(val ?? ''); },
    get textContent() { return this._text; },
    set innerHTML(val) {
      this.children = [];
      this._text = '';
      this._innerHTML = String(val ?? '');
      if (tag === 'SELECT') {
        this._options = [];
        const optMatches = this._innerHTML.matchAll(/<option\b[^>]*value="([^"]*)"[^>]*>/gi);
        for (const m of optMatches) {
          this._options.push({ tagName: 'OPTION', value: m[1] });
        }
        this._selectedIndex = 0;
        this._value = this._options[0] ? this._options[0].value : '';
      }
    },
    get innerHTML() { return this._innerHTML; },
    get options() { return this._options; },
    get value() { return this._value; },
    set value(v) {
      const s = String(v ?? '');
      if (tag === 'SELECT' && this._options.length > 0) {
        const idx = this._options.findIndex(o => o.value === s);
        if (idx !== -1) {
          this._selectedIndex = idx;
          this._value = s;
        }
        return;
      }
      this._value = s;
    },
    get selectedIndex() { return this._selectedIndex; },
    set selectedIndex(idx) {
      this._selectedIndex = Number(idx) || 0;
      if (tag === 'SELECT' && this._options[this._selectedIndex]) {
        this._value = this._options[this._selectedIndex].value;
      }
    },
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      if (tag === 'SELECT' && child.tagName === 'OPTION') {
        this._options.push(child);
      }
      return child;
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] ?? null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
    addEventListener(ev, fn) { (this._listeners[ev] ||= []).push(fn); },
    dispatchEvent(ev) { (this._listeners[ev.type] || []).forEach(fn => fn(ev)); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    scrollIntoView() {},
    closest(selector) {
      let cur = this;
      while (cur) {
        if (selector.startsWith('.') ? cur.classList.contains(selector.slice(1)) : cur.tagName === selector.toUpperCase()) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
  };
  el.classList = makeClassList(el);
  if (id) el.attributes.id = id;
  return el;
}

const byId = new Map();
function reg(tag, id, initial = {}) {
  const el = makeElement(tag, id);
  Object.assign(el, initial);
  byId.set(id, el);
  return el;
}

const searchEl = reg('input', 'gg-search');
const tierSel = reg('select', 'gg-tier');
const regionSel = reg('select', 'gg-region');
const distSel = reg('select', 'gg-distance');
const monthSel = reg('select', 'gg-month');
const discSel = reg('select', 'gg-discipline');
discSel.innerHTML = '<option value="">All Types</option><option value="gravel" selected>Gravel</option>';
discSel.value = 'gravel';
const sliderGrid = reg('div', 'gg-slider-grid');
const tierContainer = reg('div', 'gg-tier-container');
const countEl = reg('div', 'gg-count');
const activeFilters = reg('div', 'gg-active-filters');
const savedBar = reg('div', 'gg-saved-bar');
const compareBar = reg('div', 'gg-compare-bar');
const comparePills = reg('div', 'gg-compare-pills');
const compareBtn = reg('button', 'gg-btn-compare');
const resetBtn = reg('button', 'gg-btn-reset');
const favToggle = reg('button', 'gg-fav-toggle');
const mapContainer = reg('div', 'gg-map-container');
const calContainer = reg('div', 'gg-calendar-container');
const nearMeBtn = reg('button', 'gg-nearme-btn');
const nearMeRadiusSel = reg('select', 'gg-nearme-radius', { style: { display: 'none' }, value: '500' });
const nearMeStatus = reg('span', 'gg-nearme-status');

['distance', 'technicality', 'climbing', 'adventure', 'competition', 'prestige', 'budget'].forEach(k => {
  const s = reg('input', 'gg-q-' + k, { value: '3' });
  s.className = 'gg-slider-input';
  sliderGrid.appendChild(s);
});

const docListeners = {};
const winListeners = {};
const head = {
  appendChild(node) {
    if (node.tagName === 'SCRIPT' && typeof node.onload === 'function') node.onload();
  },
};
const document = {
  readyState: 'complete',
  head,
  getElementById(id) { return byId.get(id) || null; },
  createElement(tag) { return makeElement(tag); },
  createTextNode(text) { return { nodeType: 3, parentNode: null, textContent: String(text), closest() { return null; } }; },
  querySelectorAll(sel) {
    if (sel === '#gg-race-search select') return [tierSel, regionSel, distSel, monthSel, discSel, nearMeRadiusSel];
    if (sel === '#gg-race-search .gg-slider-input, #gg-slider-grid input[type="range"]') return [];
    return [];
  },
  addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
};

let lastReplaceUrl = '';
const window = {
  location: { search: '', pathname: '/gravel-races/', hash: '' },
  history: { replaceState(_state, _title, url) { lastReplaceUrl = String(url || ''); } },
  addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
  dispatchEvent(ev) { (winListeners[ev.type] || []).forEach(fn => fn(ev)); },
};
globalThis.window = window;
globalThis.history = window.history;
globalThis.Event = class Event { constructor(type) { this.type = type; } };
globalThis.URLSearchParams = URLSearchParams;
const navigatorStub = {
  geolocation: {
    getCurrentPosition(ok) { ok({ coords: { latitude: 40.0, longitude: -105.0 } }); },
  },
};

const boundPopups = [];
globalThis.L = {
  map() { return { setView() { return this; }, removeLayer() {}, invalidateSize() {} }; },
  tileLayer() { return { addTo() {} }; },
  circleMarker() {
    return {
      bindPopup(html) { boundPopups.push(html); return this; },
      addTo() { return this; },
    };
  },
};

const localStorage = { getItem() { return null; }, setItem() {} };

const races = [
  {
    slug: 'xss-js-scheme',
    name: '<img src=x onerror=alert(1)>',
    tier: 1,
    discipline: 'gravel',
    region: 'West',
    distance_mi: 100,
    elevation_ft: 5000,
    month: 'June',
    location: '" onclick="alert(1)',
    overall_score: 90,
    lat: 40.0,
    lng: -105.0,
    has_profile: true,
    profile_url: 'javascript:alert(1)',
    thumb: 'javascript:alert(10)',
  },
  {
    slug: 'xss-ctrl-scheme',
    name: 'Ctrl Scheme',
    tier: 2,
    discipline: 'gravel',
    region: 'West',
    distance_mi: 80,
    elevation_ft: 4000,
    month: 'July" onmouseover="alert(2)',
    location: 'Moab, UT',
    overall_score: 82,
    lat: 38.5,
    lng: -109.5,
    has_profile: true,
    profile_url: '  \tjava\nscript:alert(2)',
    thumb: '//evil.example/thumb.png',
  },
  {
    slug: 'xss-numeric-fields',
    name: 'Numeric XSS',
    tier: '2" onclick="alert(7)',
    discipline: '<img src=x onerror=alert(8)>',
    region: 'West',
    distance_mi: '100"><img src=x onerror=alert(2)>',
    elevation_ft: '5000"><img src=x onerror=alert(9)>',
    month: 'May',
    location: 'Bend, OR',
    overall_score: '90"><img src=x onerror=alert(3)>',
    racer_pct: '85"><img src=x onerror=alert(4)>',
    racer_count: '5"><img src=x onerror=alert(5)>',
    series_id: '" onclick="alert(12)',
    series_name: '<img src=x onerror=alert(13)>',
    lat: 44.0,
    lng: -121.3,
    has_profile: true,
    profile_url: '/race/numeric-xss/',
  },
  {
    slug: 'xss-numeric-pending',
    name: 'Numeric Pending XSS',
    tier: 3,
    discipline: 'gravel',
    region: 'West',
    distance_mi: 75,
    elevation_ft: 3000,
    month: 'April',
    location: 'Prescott, AZ',
    overall_score: '82" style="width:1%" onclick="alert(11)',
    racer_pct: null,
    racer_count: '2"><img src=x onerror=alert(6)>',
    lat: 34.5,
    lng: -112.4,
    has_profile: true,
    profile_url: '/race/numeric-pending/',
  },
  {
    slug: 'valid-rel',
    name: 'Valid Rel',
    tier: 1,
    discipline: 'gravel',
    region: 'Midwest',
    distance_mi: 200,
    elevation_ft: 9000,
    month: 'June',
    location: 'Emporia, KS',
    overall_score: 95,
    racer_pct: 92,
    racer_count: 14,
    thumb: '/race-photos/unbound-200/unbound-200-video-1.jpg',
    lat: 38.4,
    lng: -96.1,
    has_profile: true,
    profile_url: '/race/unbound-200/',
  },
  {
    slug: 'valid-https',
    name: 'Valid Https',
    tier: 2,
    discipline: 'gravel',
    region: 'West',
    distance_mi: 120,
    elevation_ft: 6000,
    month: 'August',
    location: 'Steamboat, CO',
    overall_score: 88,
    lat: 40.4,
    lng: -106.8,
    has_profile: true,
    profile_url: 'https://gravelgodcycling.com/race/steamboat-gravel/',
  },
  {
    slug: 'proto-rel',
    name: 'Proto Rel',
    tier: 3,
    discipline: 'gravel',
    region: 'South',
    distance_mi: 60,
    elevation_ft: 2500,
    month: 'September',
    location: 'Austin, TX',
    overall_score: 75,
    lat: 30.2,
    lng: -97.7,
    has_profile: true,
    profile_url: '//evil.example/phish',
  },
];

globalThis.fetch = async () => ({ ok: true, status: 200, async json() { return races; } });

new Function('window', 'document', 'localStorage', 'navigator', src)(window, document, localStorage, navigatorStub);
await new Promise(r => setTimeout(r, 20));

const clickHandler = (docListeners.click || [])[0];
function clickEl(el) { clickHandler({ target: el }); }

const initialDiscGravel = discSel.value === 'gravel' && !lastReplaceUrl.includes('discipline=');

// Show all disciplines so hostile non-gravel discipline badge also renders in card/calendar/map
discSel.value = '';
discSel.dispatchEvent(new Event('change'));

const hasRawInlineHandler = html => /<[a-z][^>]*\bon[a-z]+\s*=/i.test(html);

// 1. Card rendering escapes XSS and neutralizes javascript:/protocol-relative URLs
const cardHtml = tierContainer.innerHTML;
const cardSafe =
  !cardHtml.includes('javascript:alert') &&
  !cardHtml.includes('//evil.example') &&
  !cardHtml.includes('<img src=x') &&
  !hasRawInlineHandler(cardHtml) &&
  !cardHtml.includes('" onclick="') &&
  !cardHtml.includes('" onmouseover="') &&
  cardHtml.includes('href="#"') &&
  cardHtml.includes('href="/race/unbound-200/"') &&
  cardHtml.includes('href="https://gravelgodcycling.com/race/steamboat-gravel/"') &&
  cardHtml.includes('src="/race-photos/unbound-200/unbound-200-video-1.jpg"') &&
  cardHtml.includes('92%') &&
  cardHtml.includes('14 ratings') &&
  cardHtml.includes('&lt;img src=x onerror=alert(1)&gt;') &&
  cardHtml.includes('&lt;img src=x onerror=alert(8)&gt;') &&
  cardHtml.includes('&lt;img src=x onerror=alert(13)&gt;') &&
  cardHtml.includes('&quot; onclick=&quot;alert(1)');

// 2. Calendar rendering escapes XSS and neutralizes javascript:/protocol-relative URLs
window.toggleView('calendar');
const calHtml = calContainer.innerHTML;
const calSafe =
  !calHtml.includes('javascript:alert') &&
  !calHtml.includes('//evil.example') &&
  !calHtml.includes('<img src=x') &&
  !hasRawInlineHandler(calHtml) &&
  !calHtml.includes('" onclick="') &&
  !calHtml.includes('" onmouseover="') &&
  calHtml.includes('href="#"') &&
  calHtml.includes('href="/race/unbound-200/"') &&
  calHtml.includes('&lt;img src=x onerror=alert(1)&gt;');

// 3. Compare panel escapes XSS and neutralizes javascript: URLs (including hostile numeric/tier fields)
window.toggleCompare('xss-js-scheme', true);
window.toggleCompare('xss-ctrl-scheme', true);
window.toggleCompare('xss-numeric-fields', true);
window.toggleCompare('xss-numeric-pending', true);
window.showCompare();
const cmpHtml = tierContainer.innerHTML;
const cmpSafe =
  !cmpHtml.includes('javascript:alert') &&
  !cmpHtml.includes('<img src=x') &&
  !hasRawInlineHandler(cmpHtml) &&
  !cmpHtml.includes('" onclick="') &&
  !cmpHtml.includes('" onmouseover="') &&
  cmpHtml.includes('href="#"') &&
  cmpHtml.includes('&lt;img src=x onerror=alert(1)&gt;') &&
  cmpHtml.includes('&quot; onmouseover=&quot;alert(2)');
window.clearCompare();

// 4. updateMapMarkers() escapes name/location/month and sanitizes profile_url
window.toggleView('map');
const mapPopupJoined = boundPopups.join('\n');
const mapSafe =
  boundPopups.length === races.length &&
  !mapPopupJoined.includes('javascript:alert') &&
  !mapPopupJoined.includes('//evil.example') &&
  !mapPopupJoined.includes('<img src=x') &&
  !hasRawInlineHandler(mapPopupJoined) &&
  !mapPopupJoined.includes('" onclick="') &&
  !mapPopupJoined.includes('" onmouseover="') &&
  mapPopupJoined.includes('href="#"') &&
  mapPopupJoined.includes('href="/race/unbound-200/"') &&
  mapPopupJoined.includes('&lt;img src=x onerror=alert(1)&gt;') &&
  mapPopupJoined.includes('&quot; onclick=&quot;alert(1)') &&
  mapPopupJoined.includes('&quot; onmouseover=&quot;alert(2)');

// 5. renderTierSections() emits noResultsHtml() when 0 races match in tiers mode
window.toggleView('list');
window.toggleDisplayMode('tiers');
searchEl.value = 'definitely-no-match-xyz';
tierSel.dispatchEvent(new Event('change'));
const tierZeroHasNoResults =
  tierContainer.innerHTML.includes('gg-no-results') &&
  tierContainer.innerHTML.includes('gg-no-results-reset') &&
  countEl.textContent === '0 races found';

// 6. .gg-no-results-reset clears #gg-search, resets Near Me UI, restores #gg-discipline to 'gravel', and restores gravel races
window.activateNearMe();
nearMeStatus.textContent = 'Within 500 mi';
searchEl.value = 'definitely-no-match-xyz';
tierSel.dispatchEvent(new Event('change'));
const zeroWithNearMe = countEl.textContent === '0 races found' && nearMeBtn.classList.contains('active');

const noResBtn = makeElement('button');
noResBtn.className = 'gg-no-results-reset';
clickEl(noResBtn);

const gravelCount = races.filter(r => (r.discipline || 'gravel') === 'gravel').length;
const resetRestored =
  searchEl.value === '' &&
  discSel.value === 'gravel' &&
  !lastReplaceUrl.includes('discipline=') &&
  !nearMeBtn.classList.contains('active') &&
  nearMeBtn.textContent === 'NEAR ME' &&
  nearMeRadiusSel.style.display === 'none' &&
  nearMeStatus.textContent === '' &&
  countEl.textContent === gravelCount + ' races found';

console.log(JSON.stringify({
  initialDiscGravel,
  cardSafe,
  calSafe,
  cmpSafe,
  mapSafe,
  tierZeroHasNoResults,
  zeroWithNearMe,
  resetRestored,
}));
"""
        runner = tmp_path / "test_gravel_search_ux_xss.mjs"
        runner.write_text(script, encoding="utf-8")
        out = subprocess.run(
            ["node", str(runner), str(js_path)],
            capture_output=True, text=True, timeout=30,
        )
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res == {
            "initialDiscGravel": True,
            "cardSafe": True,
            "calSafe": True,
            "cmpSafe": True,
            "mapSafe": True,
            "tierZeroHasNoResults": True,
            "zeroWithNearMe": True,
            "resetRestored": True,
        }

    def test_repo_wide_no_inline_handlers_or_unallowlisted_dom_html_sinks(self):
        web_js_files = sorted((ROOT / "web").rglob("*.js"))
        wp_js_files = sorted(
            p for p in (ROOT / "wordpress").rglob("*.js") if "vendor" not in p.parts
        )
        js_files = web_js_files + wp_js_files
        py_files = sorted((ROOT / "wordpress").rglob("*.py"))
        assert len(web_js_files) >= 7
        assert len(wp_js_files) >= 7
        assert len(py_files) >= 160

        pat_js_inline_on = re.compile(
            r"(?<![.\w$])\bon[a-z]{2,}\s*=|\.setAttribute\s*\(\s*['\"`]on[a-z]{2,}['\"`]",
            re.I,
        )
        pat_py_inline_on = re.compile(
            r"<[^>]*\bon[a-z]{2,}\s*=|(?<![.\w$])\bon[a-z]{2,}\s*=\s*(?:['\"`]|f['\"]|[A-Za-z_$][\w$.]*\()|\.setAttribute\s*\(\s*['\"`]on[a-z]{2,}['\"`]",
            re.I,
        )
        pat_dom_sink = re.compile(
            r"(?:\.(?:inner|outer)HTML|\[['\"`](?:inner|outer)HTML['\"`]\]|\.srcdoc|\[['\"`]srcdoc['\"`]\])\s*[+]?=|\.setAttribute\s*\(\s*['\"`]srcdoc['\"`]|\b(?:insertAdjacentHTML|document\.write(?:ln)?|createContextualFragment)\s*\(|(?:document\s*\[['\"`]write(?:ln)?['\"`]\]|\[['\"`](?:insertAdjacentHTML|createContextualFragment)['\"`]\])\s*\(|\bDOMParser\s*\(\s*\)\s*\.parseFromString\s*\(|\bparseFromString\s*\([^;]*['\"`]text/html['\"`]",
            re.S,
        )
        pat_forbidden_sink = re.compile(
            r"(?:\.outerHTML|\[['\"`]outerHTML['\"`]\]|\.srcdoc|\[['\"`]srcdoc['\"`]\])\s*[+]?=|\.setAttribute\s*\(\s*['\"`]srcdoc['\"`]|\b(?:document\.write(?:ln)?|createContextualFragment)\s*\(|(?:document\s*\[['\"`]write(?:ln)?['\"`]\]|\[['\"`]createContextualFragment['\"`]\])\s*\(|\bDOMParser\s*\(\s*\)\s*\.parseFromString\s*\(|\bparseFromString\s*\([^;]*['\"`]text/html['\"`]",
            re.S,
        )
        pat_unsafe_js_sink_rhs = re.compile(
            r"(?:\.innerHTML|\[['\"`]innerHTML['\"`]\]|\binsertAdjacentHTML|\[['\"`]insertAdjacentHTML['\"`]\])\s*(?:[+]?=|\()\s*(?:[^'\"`;&\n]|'[^'\n]*'|\"[^\"\n]*\"|`[^`$\n]*`|&[a-zA-Z0-9#]+;|&|(?<=[+=,(])[ \t]*\n|\n(?=[ \t]*[+=,)]))*?(?:`[^`]*\$\{|\$\{|location\.(?:search|hash)|document\.URL|window\.name|URLSearchParams)",
            re.S,
        )
        pat_tainted_js_var = re.compile(
            r"(?:^|[;\n])[ \t]*(?:(?:const|let|var)[ \t]+)?([A-Za-z_$][\w$]*)[ \t]*[+]?=[ \t]*(?:[^'\"`;\n]|'[^'\n]*'|\"[^\"\n]*\")*?(?:`[^`]*\$\{|location\.(?:search|hash)|document\.URL|window\.name|URLSearchParams)",
        )

        def find_tainted_sink_writes(text: str) -> list[str]:
            hits: list[str] = []
            for m in pat_tainted_js_var.finditer(text):
                var = m.group(1)
                sink = re.search(
                    rf"(?:\.innerHTML|\[['\"`]innerHTML['\"`]\]|\binsertAdjacentHTML|\[['\"`]insertAdjacentHTML['\"`]\])\s*(?:[+]?=|\([^,]*,)\s*\b{re.escape(var)}\b",
                    text,
                )
                if sink:
                    hits.append(f"{var} -> {sink.group(0).strip()}")
            return hits

        # Self-test guard regexes against known adversarial bypass vectors.
        assert pat_js_inline_on.search('<div ondblclick="alert(1)">')
        assert pat_js_inline_on.search('<div oncontextmenu=alert(1) ontouchstart=x()>')
        assert pat_js_inline_on.search(
            'img.onload = function() { d.innerHTML = "<img src=x onclick=alert(1)>"; };'
        )
        assert pat_js_inline_on.search("btn.setAttribute('onclick', 'alert(1)');")
        assert pat_js_inline_on.search('btn.setAttribute("onmouseover", handler);')
        assert pat_py_inline_on.search('html = f"""<div\n  onclick={handler}>"""')
        assert pat_py_inline_on.search("btn.setAttribute('onclick', 'alert(1)');")
        assert pat_dom_sink.search('el[`innerHTML`] = x;')
        assert pat_dom_sink.search("el['innerHTML'] = x;")
        assert pat_dom_sink.search("range.createContextualFragment(x);")
        assert pat_dom_sink.search("iframe.srcdoc = x;")
        assert pat_dom_sink.search("iframe.setAttribute('srcdoc', userInput);")
        assert pat_dom_sink.search('iframe.setAttribute("srcdoc", userInput);')
        assert pat_dom_sink.search("el.innerHTML\n  = x;")
        assert pat_dom_sink.search("el['insertAdjacentHTML']('beforeend', userInput);")
        assert pat_dom_sink.search('el["insertAdjacentHTML"]("beforeend", userInput);')
        assert pat_dom_sink.search("document['write'](userInput);")
        assert pat_dom_sink.search("new DOMParser().parseFromString(userInput, 'text/html');")
        assert pat_forbidden_sink.search("range.createContextualFragment(x);")
        assert pat_forbidden_sink.search("iframe.srcdoc = x;")
        assert pat_forbidden_sink.search("iframe.setAttribute('srcdoc', userInput);")
        assert pat_forbidden_sink.search("document['write'](userInput);")
        assert pat_forbidden_sink.search('document["writeln"](userInput);')
        assert pat_forbidden_sink.search("new DOMParser().parseFromString(userInput, 'text/html');")
        assert pat_forbidden_sink.search("parser.parseFromString(userInput, 'text/html');")
        assert pat_unsafe_js_sink_rhs.search("el.innerHTML = `${location.search}`;")
        assert pat_unsafe_js_sink_rhs.search('el.innerHTML = "&nbsp;" + `${location.search}`;')
        assert pat_unsafe_js_sink_rhs.search("el.innerHTML = `&nbsp;${location.search}`;")
        assert pat_unsafe_js_sink_rhs.search("el.innerHTML = '<div>' + location.hash + '</div>';")
        assert pat_unsafe_js_sink_rhs.search("el.innerHTML = document.URL;")
        assert pat_unsafe_js_sink_rhs.search("el['insertAdjacentHTML']('beforeend', window.name);")
        assert pat_unsafe_js_sink_rhs.search('el.innerHTML = `\n  <div>${location.search}</div>\n`;')
        assert find_tainted_sink_writes("const html = `<div>${location.search}</div>`;\nel.innerHTML = html;")

        # Pre-existing verified-safe static inline handlers in wordpress/**/*.py only.
        # Zero inline handlers are allowed in web/**/*.js or wordpress/**/*.js.
        py_inline_allowlist = {
            "wordpress/generate_admin_dashboard.py": 3,
            # 1 real inline handler (the offline-retry <button onclick=...>) plus 2
            # regex false positives: `tx.onerror =` / `tx.oncomplete =` are legitimate
            # IndexedDB transaction property assignments (PR #798's offline SW replay
            # queue), not inline HTML attributes. pat_py_inline_on's tag-open heuristic
            # (`<[^>]*\bon[a-z]{2,}\s*=`) false-matches because an unrelated `<` from a
            # `for (let i = 0; i < ...)` loop a few lines earlier has no `>` before it.
            "wordpress/generate_courses.py": 3,
            "wordpress/generate_guide.py": 2,
        }

        # Pre-existing verified-safe DOM HTML sinks (static/escaped/build-time).
        # Any new file or count increase fails immediately.
        dom_sink_allowlist = {
            "web/embed/gg-embed.js": 2,
            "web/gravel-race-search.js": 13,
            "web/training-plans-details.js": 1,
            "web/training-plans.js": 1,
            "wordpress/generate_admin_dashboard.py": 1,
            "wordpress/generate_blog_index_page.py": 2,
            "wordpress/generate_coaching_apply.py": 1,
            "wordpress/generate_guide_cluster.py": 5,
            "wordpress/generate_insights.py": 4,
            "wordpress/generate_neo_brutalist.py": 1,
            "wordpress/generate_prep_kit.py": 1,
            "wordpress/generate_training_plans.py": 1,
        }

        observed_js_inline: dict[str, int] = {}
        observed_py_inline: dict[str, int] = {}
        observed_sinks: dict[str, int] = {}
        forbidden_hits: list[tuple[str, int, str]] = []
        unsafe_js_sink_hits: list[tuple[str, str]] = []

        for path in js_files:
            rel = str(path.relative_to(ROOT))
            text = path.read_text(encoding="utf-8")
            inline_count = len(pat_js_inline_on.findall(text))
            sink_count = len(pat_dom_sink.findall(text))
            for m in pat_forbidden_sink.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                forbidden_hits.append((rel, line_no, m.group(0).strip()))
            for m in pat_unsafe_js_sink_rhs.finditer(text):
                unsafe_js_sink_hits.append((rel, m.group(0).strip()))
            for taint_hit in find_tainted_sink_writes(text):
                unsafe_js_sink_hits.append((rel, taint_hit))
            if inline_count:
                observed_js_inline[rel] = inline_count
            if sink_count:
                observed_sinks[rel] = sink_count

        for path in py_files:
            rel = str(path.relative_to(ROOT))
            text = path.read_text(encoding="utf-8")
            inline_count = len(pat_py_inline_on.findall(text))
            sink_count = len(pat_dom_sink.findall(text))
            for m in pat_forbidden_sink.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                forbidden_hits.append((rel, line_no, m.group(0).strip()))
            for m in pat_unsafe_js_sink_rhs.finditer(text):
                unsafe_js_sink_hits.append((rel, m.group(0).strip()))
            for taint_hit in find_tainted_sink_writes(text):
                unsafe_js_sink_hits.append((rel, taint_hit))
            if inline_count:
                observed_py_inline[rel] = inline_count
            if sink_count:
                observed_sinks[rel] = sink_count

        assert forbidden_hits == [], (
            f"Forbidden outerHTML/srcdoc/document.write/createContextualFragment/DOMParser sinks: {forbidden_hits}"
        )
        assert unsafe_js_sink_hits == [], (
            f"Unsafe template-literal/location/URLSearchParams DOM sink writes: {unsafe_js_sink_hits}"
        )
        assert observed_js_inline == {}, (
            f"Inline on*= handlers found in web/**/*.js or wordpress/**/*.js: {observed_js_inline}"
        )

        unexpected_py_inline = {
            k: v for k, v in observed_py_inline.items()
            if k not in py_inline_allowlist or v > py_inline_allowlist[k]
        }
        assert unexpected_py_inline == {}, (
            f"Unallowlisted or increased inline on*= handlers in wordpress/**/*.py: {unexpected_py_inline}"
        )

        unexpected_sinks = {
            k: v for k, v in observed_sinks.items()
            if k not in dom_sink_allowlist or v > dom_sink_allowlist[k]
        }
        assert unexpected_sinks == {}, (
            f"Unallowlisted or increased DOM HTML sinks (.innerHTML/insertAdjacentHTML): {unexpected_sinks}"
        )

        embed_js = (ROOT / "web" / "embed" / "gg-embed.js").read_text(encoding="utf-8")
        assert "safeUrl(" in embed_js


# ── 3. Questionnaire Prefill & Cache-Busting ────────────────────────────────


class TestQuestionnairePrefillAndCaching:
    def test_prefill_populates_date_distance_and_updates_price(self):
        src = (ROOT / "web" / "training-plans-form.js").read_text(encoding="utf-8")
        assert "/wp-content/uploads/race-dates.json" in src
        assert 'input[name="race_0_date"]' in src
        assert 'select[name="race_0_distance"]' in src
        assert "mapDistanceOption" in src
        assert "parseFutureIsoDate" in src
        assert "updatePriceDisplay();" in src

    def test_gg_training_form_mu_plugin_uses_cache_busting_version(self):
        php = (ROOT / "wordpress" / "mu-plugins" / "gg-training-form.php").read_text(encoding="utf-8")
        assert "filemtime(" not in php
        assert "hash_file(" in php or "md5_file(" in php
        assert "file_exists(" in php
        assert "is_readable(" in php
        assert re.search(r"wp_enqueue_script\(\s*'gg-training-form'.*?\$version", php, re.S)
        # Ensure literal `null` version is gone from wp_enqueue_script
        enqueue_block = php[php.index("wp_enqueue_script"):]
        assert ",\n        null," not in enqueue_block


# ── 4. Restored #prep-kit-capture on Races Without Race-Pack JSON ──────────


class TestPrepKitCaptureRestored:
    def test_bwr_mexico_emits_prep_kit_capture_without_race_pack(self):
        import generate_neo_brutalist as gnb

        race_file = ROOT / "race-data" / "bwr-mexico.json"
        pack_file = ROOT / "web" / "race-packs" / "bwr-mexico.json"
        assert race_file.exists(), "Expected race-data/bwr-mexico.json to exist"
        assert not pack_file.exists(), "Test relies on bwr-mexico having no race-pack JSON"

        raw = json.loads(race_file.read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        html = gnb.generate_page(rd, [])

        assert 'id="prep-kit-capture"' in html
        assert 'id="gg-email-capture-form"' in html
        assert 'id="train-for-race"' not in html
        assert "window.__GG_RACE_DATA__=" not in html

    def test_build_train_for_race_still_empty_when_no_prep_kit_passed(self):
        import generate_neo_brutalist as gnb

        raw = json.loads((ROOT / "race-data" / "bwr-mexico.json").read_text(encoding="utf-8"))
        rd = gnb.normalize_race_data(raw)
        assert gnb.build_train_for_race(rd) == ""


# ── 5. gg-race-ctas.php Canonical Slugs ─────────────────────────────────────


class TestRaceCtaSlugs:
    def test_all_race_cta_slugs_exist_in_race_data(self):
        php = (ROOT / "wordpress" / "mu-plugins" / "gg-race-ctas.php").read_text(encoding="utf-8")
        map_block = re.search(r"\$race_map\s*=\s*array\((.*?)\);", php, re.S)
        names_block = re.search(r"\$names\s*=\s*array\((.*?)\);", php, re.S)
        assert map_block and names_block

        map_slugs = set(re.findall(r"=>\s*'([a-z0-9-]+)'", map_block.group(1)))
        name_slugs = set(re.findall(r"'([a-z0-9-]+)'\s*=>", names_block.group(1)))
        assert map_slugs == name_slugs
        assert "bighorn-gravel" in map_slugs
        assert "big-horn-gravel" not in php
        assert "iron-horse-bicycle-classic" not in php
        assert "foco-fondo" not in php

        missing = [s for s in sorted(map_slugs) if not (ROOT / "race-data" / f"{s}.json").exists()]
        assert missing == [], f"Broken slugs in gg-race-ctas.php: {missing}"


# ── 6. Cloudflare Workers Security Hardening ────────────────────────────────


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
class TestWorkerSecurityHardening:
    def test_review_intake_exact_cors_rejects_prefix_spoof(self, tmp_path):
        shutil.copy(ROOT / "workers" / "review-intake" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
const env = {
  ALLOWED_ORIGINS: 'https://gravelgodcycling.com,https://roadielabs.com',
  RACE_REVIEWS: { async put() {} },
};
const evilPost = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', Origin: 'https://gravelgodcycling.com.evil.com' },
  body: JSON.stringify({ email: 'a@b.com', race_slug: 'unbound-200', stars: 5 }),
}), env);
const evilOpt = await worker.fetch(new Request('https://w.example/', {
  method: 'OPTIONS',
  headers: { Origin: 'https://gravelgodcycling.com.evil.com' },
}), env);
const goodOpt = await worker.fetch(new Request('https://w.example/', {
  method: 'OPTIONS',
  headers: { Origin: 'https://gravelgodcycling.com' },
}), env);
const missingOrigin = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ email: 'a@b.com', race_slug: 'unbound-200', stars: 5 }),
}), env);
console.log(JSON.stringify({
  evilPostStatus: evilPost.status,
  evilOptAcao: evilOpt.headers.get('Access-Control-Allow-Origin'),
  goodOptAcao: goodOpt.headers.get('Access-Control-Allow-Origin'),
  missingOriginStatus: missingOrigin.status,
}));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["evilPostStatus"] == 403
        assert res["evilOptAcao"] == ""
        assert res["goodOptAcao"] == "https://gravelgodcycling.com"
        assert res["missingOriginStatus"] == 403

    def test_orphaned_training_plan_intake_removed(self):
        assert not (ROOT / "workers" / "training-plan-intake").exists()
        review_src = (ROOT / "workers" / "review-intake" / "worker.js").read_text(encoding="utf-8")
        assert "function esc(" in review_src
        assert "${esc(" in review_src

    def test_course_access_stripe_sig_rotation_and_timestamp_window(self, tmp_path):
        shutil.copy(ROOT / "workers" / "course-access" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import { verifyStripeSignature } from './worker.mjs';
import crypto from 'node:crypto';

const secret = 'whsec_test_secret_123';
const payload = '{"id":"evt_1","type":"checkout.session.completed"}';
const now = Math.floor(Date.now() / 1000);

function sign(ts, sec = secret) {
  return crypto.createHmac('sha256', sec).update(`${ts}.${payload}`).digest('hex');
}

const validSig = sign(now);
const oldSecretSig = sign(now, 'whsec_previous_secret');

const multiV1SecondValid = await verifyStripeSignature(
  payload, `t=${now},v1=${oldSecretSig},v1=${validSig}`, secret
);
const multiV1FirstValid = await verifyStripeSignature(
  payload, `t=${now},v1=${validSig},v1=${oldSecretSig}`, secret
);
const expiredTs = now - 301;
const expiredRejected = await verifyStripeSignature(
  payload, `t=${expiredTs},v1=${sign(expiredTs)}`, secret
);
const futureTs = now + 301;
const futureRejected = await verifyStripeSignature(
  payload, `t=${futureTs},v1=${sign(futureTs)}`, secret
);
const nonNumericRejected = await verifyStripeSignature(
  payload, `t=notanumber,v1=${validSig}`, secret
);

console.log(JSON.stringify({
  multiV1SecondValid,
  multiV1FirstValid,
  expiredRejected,
  futureRejected,
  nonNumericRejected,
}));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["multiV1SecondValid"] is True
        assert res["multiV1FirstValid"] is True
        assert res["expiredRejected"] is False
        assert res["futureRejected"] is False
        assert res["nonNumericRejected"] is False

    def test_course_access_bundle_splits_revenue_without_double_counting(self, tmp_path):
        shutil.copy(ROOT / "workers" / "course-access" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
import crypto from 'node:crypto';

const secret = 'whsec_bundle_test';
const inserted = [];
const db = {
  prepare(sql) {
    let args = [];
    return {
      bind(...a) { args = a; return this; },
      async first() {
        if (sql.includes('SELECT * FROM users')) return { id: 7, email: 'rider@example.com' };
        return null;
      },
      async run() {
        if (sql.includes('INSERT OR IGNORE INTO enrollments')) {
          inserted.push({ user_id: args[0], course_id: args[1], session_id: args[2], amount_cents: args[3] });
        }
        return { success: true };
      },
    };
  },
};

const event = {
  type: 'checkout.session.completed',
  data: {
    object: {
      id: 'cs_bundle_1',
      customer_email: 'rider@example.com',
      metadata: { course_id: 'course-a,course-b,course-c' },
      amount_total: 10000,
      currency: 'usd',
    },
  },
};
const payload = JSON.stringify(event);
const now = Math.floor(Date.now() / 1000);
const sig = crypto.createHmac('sha256', secret).update(`${now}.${payload}`).digest('hex');

const origLog = console.log;
console.log = () => {};
const resp = await worker.fetch(new Request('https://w.example/webhook', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', 'stripe-signature': `t=${now},v1=${sig}` },
  body: payload,
}), { DB: db, STRIPE_WEBHOOK_SECRET: secret });
console.log = origLog;

console.log(JSON.stringify({ status: resp.status, inserted }));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["status"] == 200
        assert [r["course_id"] for r in res["inserted"]] == ["course-a", "course-b", "course-c"]
        assert sum(r["amount_cents"] for r in res["inserted"]) == 10000

    def test_course_nudge_uses_timing_safe_admin_key_check(self, tmp_path):
        src = (ROOT / "workers" / "course-nudge" / "worker.js").read_text(encoding="utf-8")
        assert "timingSafeEqual(token, env.ADMIN_API_KEY)" in src
        assert "token !== env.ADMIN_API_KEY" not in src

        shutil.copy(ROOT / "workers" / "course-nudge" / "worker.js", tmp_path / "worker.mjs")
        script = r"""
import worker from './worker.mjs';
const db = {
  prepare() {
    return {
      bind() { return this; },
      async all() { return { results: [] }; },
    };
  },
};
const env = { ADMIN_API_KEY: 'super-secret-key', DB: db, DRY_RUN: 'true' };
const bad = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { Authorization: 'Bearer wrong-key' },
}), env);
const good = await worker.fetch(new Request('https://w.example/', {
  method: 'POST',
  headers: { Authorization: 'Bearer super-secret-key' },
}), env);
console.log(JSON.stringify({ bad: bad.status, good: good.status }));
"""
        (tmp_path / "run.mjs").write_text(script)
        out = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        res = json.loads(out.stdout.strip().splitlines()[-1])
        assert res["bad"] == 401
        assert res["good"] == 200


# ── 7. Mission Control Webhook Hardening ────────────────────────────────────


class TestMissionControlWebhookHardening:
    def _sign_svix(self, secret_b64: str, msg_id: str, ts: str, body: bytes) -> str:
        key = base64.b64decode(secret_b64 + "=" * (-len(secret_b64) % 4))
        signed = f"{msg_id}.{ts}.".encode() + body
        return base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()

    def test_svix_enforces_replay_window(self, monkeypatch):
        from mission_control.routers.webhooks import _verify_svix_signature

        secret = base64.b64encode(b"phase1-svix-secret").decode()
        monkeypatch.setattr("mission_control.config.RESEND_WEBHOOK_SECRET", f"whsec_{secret}")
        body = b'{"type":"email.opened"}'
        now = int(time.time())

        fresh_ts = str(now)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_1",
            "svix-timestamp": fresh_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_1', fresh_ts, body)}",
        }) is True

        stale_ts = str(now - 301)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_2",
            "svix-timestamp": stale_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_2', stale_ts, body)}",
        }) is False

        future_ts = str(now + 301)
        assert _verify_svix_signature(body, {
            "svix-id": "msg_3",
            "svix-timestamp": future_ts,
            "svix-signature": f"v1,{self._sign_svix(secret, 'msg_3', future_ts, body)}",
        }) is False

        assert _verify_svix_signature(body, {
            "svix-id": "msg_4",
            "svix-timestamp": "not-an-int",
            "svix-signature": "v1,abc",
        }) is False

    def test_resend_webhook_uses_constant_time_bearer_compare(self):
        src = (ROOT / "mission_control" / "routers" / "webhooks.py").read_text(encoding="utf-8")
        assert 'authorization == f"Bearer {WEBHOOK_SECRET}"' not in src
        assert 'hmac.compare_digest(\n        authorization.encode(), f"Bearer {WEBHOOK_SECRET}".encode()' in src

    def test_rate_limit_isolates_forwarded_client_ips(self):
        from fastapi import HTTPException
        from mission_control.routers import webhooks

        webhooks._rate_buckets.clear()

        def make_req(headers: dict[str, str], host: str = "10.0.0.1"):
            lower = {k.lower(): v for k, v in headers.items()}
            return SimpleNamespace(headers=lower, client=SimpleNamespace(host=host))

        bot_req = make_req({"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
        legit_req = make_req({"X-Forwarded-For": "198.51.100.42, 10.0.0.1"})

        for _ in range(webhooks._RATE_LIMIT):
            webhooks._check_rate_limit(bot_req)

        with pytest.raises(HTTPException) as exc_info:
            webhooks._check_rate_limit(bot_req)
        assert exc_info.value.status_code == 429

        # Legitimate caller behind the same Railway proxy IP is unaffected
        webhooks._check_rate_limit(legit_req)
        webhooks._rate_buckets.clear()
