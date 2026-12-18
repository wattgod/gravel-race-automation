(function() {
  if (window.__ggTrainingFormLoaded) return;
  window.__ggTrainingFormLoaded = true;

  // Per-brand overrides — this file is shared verbatim between
  // gravelgodcycling.com and roadielabs.com. The page may set
  // window.__TP_FORM_CONFIG before loading this script; defaults are gravel.
  var BRAND_CFG = window.__TP_FORM_CONFIG || {};
  var RACE_PLACEHOLDER = BRAND_CFG.racePlaceholder || 'e.g., Unbound 200';
  var FORM_SOURCE = BRAND_CFG.source || 'gravelgodcycling.com/training-plans/questionnaire';
  var GA_ATTRIBUTION_TIMEOUT_MS = 500;

  var API_BASE = 'https://athlete-custom-training-plan-pipeline-production.up.railway.app/api';
  var API_URL = API_BASE + '/create-checkout';
  var form = document.getElementById('gg-training-form');
  var messageEl = document.getElementById('gg-form-message');
  var submitBtn = form.querySelector('.gg-submit-btn');
  var racesContainer = document.getElementById('races-container');
  var addRaceBtn = document.getElementById('add-race-btn');

  var raceCount = 0;
  var MAX_RACES = 10;
  var formStarted = false;
  // The race the customer arrived from (?race=slug). Carried to the backend so
  // the pipeline resolves the target race by ID (exact) instead of fuzzy-
  // matching the typed name — kills the wrong-edition / not-found order-killers.
  var prefilledRaceSlug = null;
  var prefilledRaceName = null;
  var formSubmitted = false;
  var intentBeaconSent = false;
  var sectionsSeen = {};
  var STORAGE_KEY = 'gg_training_form';

  // ---- Pricing constants (must match server) ----
  // GENERATED from data/pricing.json by scripts/generate_pricing_js.py — do
  // not hand-edit the lines below (docs/specs/goals-2027-funnel-spec.md D18).
  // GG_PRICING_CONSTANTS_START
  var PLAN_PRODUCT = 'race_plan_4weekly';
  function ggPlanMoney(c){c=Math.round(c);var d=Math.floor(c/100),r=c%100;return '$'+d.toLocaleString('en-US')+'.'+(r<10?'0':'')+r;}
  function ggPlanQuote(raceDateStr,todayStr){
    if(!raceDateStr||!/^\d{4}-\d{2}-\d{2}$/.test(raceDateStr))return null;
    var race=new Date(raceDateStr+'T00:00:00');if(isNaN(race.getTime()))return null;
    var today=todayStr?new Date(todayStr+'T00:00:00'):new Date();today.setHours(0,0,0,0);
    var days=Math.round((race-today)/86400000);if(days<=0)return null;
    var weeks=Math.ceil(days/7);
    var full=Math.floor(weeks/4),left=weeks%4;
    var payments=full+(left?1:0);
    var total=full*4999+left*1250;
    var first=full?4999:left*1250;
    return {weeks:weeks,payments:payments,totalCents:total,total:ggPlanMoney(total),
      firstCents:first,first:ggPlanMoney(first)};
  }
  // GG_PRICING_CONSTANTS_END

  // Plan billed every 4 weeks (2026-11-13): $49.99 per 4-week block until
  // race week, a shorter last block pro rata. ggPlanQuote() above is the
  // server's own math (race_plan_subscription.payment_plan), so the payments
  // and total shown here are what Stripe will charge.
  function computePrice(raceDateStr) {
    return ggPlanQuote(raceDateStr);
  }

  function updatePriceDisplay() {
    var races = getRaces();
    var aRace = races.find(function(r) { return r.priority === 'A'; }) || races[0];
    if (aRace && aRace.date) {
      var pricing = computePrice(aRace.date);
      if (pricing) {
        submitBtn.textContent = 'Submit & Pay ' + pricing.first + ' today';
        return;
      }
    }
    submitBtn.textContent = 'Submit & Pay';
  }

  // ---- GA4 Analytics Helper ----
  // ---- Entry surface + form version (funnel attribution, Sep 2026) ----
  // Every questionnaire link on the site carries ?src=<surface> (race_profile,
  // race_plan_page, product_page, race_configurator, race_sticky). It is kept in
  // sessionStorage so a bounce back from Stripe keeps the same attribution, and
  // stamped on every event this script sends as `entry_surface`.
  // form_version names the rendered markup, not this script: the purchase-terms
  // block ships separately through the Elementor widget, so a page with it and a
  // page without it must report differently.
  var FORM_VERSION = document.getElementById('gg-plan-total') ? '2026-09-10-terms' : '2026-09-10';

  // Set only in the instant before redirecting to Stripe Checkout, and
  // consumed (read once, then removed) the moment this script next runs —
  // the one reliable way to tell "this pageload is a genuine bounce back
  // from Stripe, still the same checkout attempt" apart from "this is a
  // later, unrelated visit that happens to still be the same browser tab."
  // Without it, sessionStorage has no concept of expiry: an entry surface
  // (or offer variant / entry src, below) captured once would otherwise
  // keep re-hydrating on every later visit for the rest of the session.
  var CHECKOUT_PENDING_KEY = 'gg_tp_checkout_pending';
  var IS_CHECKOUT_RETURN = false;
  try {
    IS_CHECKOUT_RETURN = sessionStorage.getItem(CHECKOUT_PENDING_KEY) === '1';
    sessionStorage.removeItem(CHECKOUT_PENDING_KEY);
  } catch (e) {}

  var ENTRY_SURFACE_KEY = 'gg_tp_entry_surface';
  var ENTRY_SURFACE_RE = /^[a-z_]{1,32}$/;
  function resolveEntrySurface() {
    var fromUrl = '';
    try { fromUrl = new URLSearchParams(window.location.search).get('src') || ''; } catch (e) {}
    if (ENTRY_SURFACE_RE.test(fromUrl)) {
      try { sessionStorage.setItem(ENTRY_SURFACE_KEY, fromUrl); } catch (e) {}
      return fromUrl;
    }
    // Only a genuine bounce back from Stripe reuses the stored surface —
    // a later, unrelated visit with no ?src= and no checkout in flight
    // must not silently inherit an old attribution just for sharing a tab.
    if (IS_CHECKOUT_RETURN) {
      try {
        var stored = sessionStorage.getItem(ENTRY_SURFACE_KEY) || '';
        if (ENTRY_SURFACE_RE.test(stored)) return stored;
      } catch (e) {}
    }
    var ref = document.referrer || '';
    if (!ref) return 'direct';
    var refOrigin = '';
    try { refOrigin = new URL(ref).origin; } catch (e) { return 'external'; }
    if (refOrigin !== window.location.origin) return 'external';
    if (/\/race\/[^/]+\/training-plan\//.test(ref)) return 'race_plan_page_untagged';
    if (/\/race\//.test(ref)) return 'race_profile_untagged';
    return 'internal_other';
  }
  var ENTRY_SURFACE = resolveEntrySurface();

  // Which of the /goals/ results-screen offer variants (A/B/C, goals-2027-
  // funnel-spec.md) sent this visitor here, if any. Kept in sessionStorage
  // for the same reason as entry surface: a bounce back from Stripe must not
  // lose the attribution.
  //
  // The stored value is only trusted on a genuine Stripe-bounce pageload
  // (IS_CHECKOUT_RETURN) — the same expiry rule as ENTRY_SURFACE above, for
  // the same reason: otherwise a stale offer_variant from an earlier
  // /goals/ visit this session would keep riding along into a later,
  // unrelated arrival that carries no offer_variant of its own to
  // overwrite it with.
  var OFFER_VARIANT_KEY = 'gg_tp_offer_variant';
  var OFFER_VARIANT_RE = /^[ABC]$/;
  function resolveOfferVariant() {
    var fromUrl = '';
    try { fromUrl = new URLSearchParams(window.location.search).get('offer_variant') || ''; } catch (e) {}
    if (OFFER_VARIANT_RE.test(fromUrl)) {
      try { sessionStorage.setItem(OFFER_VARIANT_KEY, fromUrl); } catch (e) {}
      return fromUrl;
    }
    if (!IS_CHECKOUT_RETURN) { return ''; }
    try {
      var stored = sessionStorage.getItem(OFFER_VARIANT_KEY) || '';
      if (OFFER_VARIANT_RE.test(stored)) return stored;
    } catch (e) {}
    return '';
  }
  var OFFER_VARIANT = resolveOfferVariant();

  // Which surface (home / race) sent the visitor to /goals/ in the first
  // place — distinct from ENTRY_SURFACE, which for a goals-funnel arrival is
  // always the fixed value "goals". Same expiry rule as OFFER_VARIANT, and
  // for the same reason.
  var ENTRY_SRC_KEY = 'gg_tp_entry_src';
  var ENTRY_SRC_RE = /^[a-z_]{1,24}$/;
  function resolveEntrySrc() {
    var fromUrl = '';
    try { fromUrl = new URLSearchParams(window.location.search).get('entry_src') || ''; } catch (e) {}
    if (ENTRY_SRC_RE.test(fromUrl)) {
      try { sessionStorage.setItem(ENTRY_SRC_KEY, fromUrl); } catch (e) {}
      return fromUrl;
    }
    if (!IS_CHECKOUT_RETURN) { return ''; }
    try {
      var stored = sessionStorage.getItem(ENTRY_SRC_KEY) || '';
      if (ENTRY_SRC_RE.test(stored)) return stored;
    } catch (e) {}
    return '';
  }
  var ENTRY_SRC = resolveEntrySrc();

  function track(event, params) {
    var payload = { entry_surface: ENTRY_SURFACE, form_version: FORM_VERSION };
    if (OFFER_VARIANT) { payload.offer_variant = OFFER_VARIANT; }
    if (ENTRY_SRC) { payload.entry_src = ENTRY_SRC; }
    if (params) { for (var k in params) payload[k] = params[k]; }
    if (typeof gtag === 'function') {
      gtag('event', event, payload);
    } else if (window.dataLayer) {
      var obj = { event: event };
      for (var k2 in payload) obj[k2] = payload[k2];
      window.dataLayer.push(obj);
    }
  }

  function analyticsConsentGranted() {
    if (/(^|; )gg_consent=declined/.test(document.cookie)) return false;
    if (/(^|; )gg_consent=accepted/.test(document.cookie)) return true;
    return window.ggConsentRequiresOptIn === false;
  }

  function findGaMeasurementId() {
    var configured = BRAND_CFG.gaMeasurementId || '';
    if (/^G-[A-Z0-9]+$/i.test(configured)) return configured;

    var scripts = document.querySelectorAll(
      'script[src*="googletagmanager.com/gtag/js"]'
    );
    for (var i = 0; i < scripts.length; i++) {
      try {
        var id = new URL(scripts[i].src, window.location.href).searchParams.get('id') || '';
        if (/^G-[A-Z0-9]+$/i.test(id)) return id;
      } catch (error) {
        // A malformed unrelated script URL must never block checkout.
      }
    }
    return '';
  }

  function readGtagValue(measurementId, field) {
    return new Promise(function(resolve) {
      var settled = false;
      var timer = setTimeout(function() {
        if (!settled) {
          settled = true;
          resolve('');
        }
      }, GA_ATTRIBUTION_TIMEOUT_MS);

      try {
        gtag('get', measurementId, field, function(value) {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          resolve(String(value || ''));
        });
      } catch (error) {
        clearTimeout(timer);
        settled = true;
        resolve('');
      }
    });
  }

  function getGa4Attribution() {
    if (!analyticsConsentGranted() || typeof gtag !== 'function') {
      return Promise.resolve({});
    }
    var measurementId = findGaMeasurementId();
    if (!measurementId) return Promise.resolve({});

    return Promise.all([
      readGtagValue(measurementId, 'client_id'),
      readGtagValue(measurementId, 'session_id')
    ]).then(function(values) {
      var attribution = { analytics_consent: 'granted' };
      if (/^\d+\.\d+$/.test(values[0])) attribution.ga4_client_id = values[0];
      if (/^\d+$/.test(values[1])) attribution.ga4_session_id = values[1];
      return attribution;
    });
  }

  track('tp_page_view', { page: 'questionnaire' });

  // ---- localStorage persistence ----
  function saveForm() {
    try {
      var formData = new FormData(form);
      var data = {};
      formData.forEach(function(val, key) {
        if (key === '_honeypot') return;
        if (data[key] !== undefined) {
          if (!Array.isArray(data[key])) data[key] = [data[key]];
          data[key].push(val);
        } else {
          data[key] = val;
        }
      });
      data._savedAt = Date.now();
      if (prefilledRaceSlug) data._raceSlug = prefilledRaceSlug;
      localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
    } catch(e) {}
  }

  function restoreForm() {
    try {
      var saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
      if (!saved) return;
      if (!saved._savedAt || Date.now() - saved._savedAt > 7*24*60*60*1000) {
        localStorage.removeItem(STORAGE_KEY);
        return;
      }
      var urlRace = new URLSearchParams(window.location.search).get('race');
      var restoreRaces = !(urlRace && urlRace !== saved._raceSlug);
      if (restoreRaces) {
        var maxRaceIdx = -1;
        for (var rkey in saved) {
          var rm = rkey.match(/^race_(\d+)_/);
          if (rm && parseInt(rm[1], 10) > maxRaceIdx) maxRaceIdx = parseInt(rm[1], 10);
        }
        while (raceCount <= maxRaceIdx) addRace();
      }
      for (var key in saved) {
        if (key.charAt(0) === '_') continue;
        if (key.startsWith('race_') && !restoreRaces) continue;
        var val = saved[key];
        if (Array.isArray(val)) {
          val.forEach(function(v) {
            var cb = form.querySelector('input[name="' + key + '"][value="' + v + '"]');
            if (cb) cb.checked = true;
          });
        } else {
          var el = form.querySelector('[name="' + key + '"]');
          if (!el) continue;
          if (el.type === 'radio') {
            var radio = form.querySelector('input[name="' + key + '"][value="' + val + '"]');
            if (radio) radio.checked = true;
          } else {
            el.value = val;
          }
        }
      }
      // Trigger conditional fields
      var powerOrHr = form.querySelector('input[name="powerOrHr"]:checked');
      if (powerOrHr) powerOrHr.dispatchEvent(new Event('change', { bubbles: true }));
      if (sexSelect) sexSelect.dispatchEvent(new Event('change'));
      calculateWkg();
    } catch(e) {}
  }

  // ---- Field name mapping (camelCase form → snake_case worker) ----
  var FIELD_MAP = {
    heightFeet: 'height_ft',
    heightInches: 'height_in',
    yearsCycling: 'years_cycling',
    typicalSleep: 'sleep_quality',
    stressLevel: 'stress_level',
    recentRideDuration: 'longest_ride',
    weeklyHours: 'hours_per_week',
    trainerType: 'trainer_access',
    currentStrength: 'strength_current',
    includeStrength: 'strength_want',
    strengthEquipment: 'strength_equipment',
    additionalNotes: 'notes',
    _honeypot: 'website',
    maxHr: 'hr_max',
    lthr: 'hr_threshold',
    restingHr: 'hr_resting',
    longRideDays: 'long_ride_days',
    intervalDays: 'interval_days',
    daysOff: 'off_days',
    travelDates: 'travel_dates'
  };

  function mapToWorkerFormat(data) {
    var mapped = {};
    for (var key in data) {
      if (!data.hasOwnProperty(key)) continue;
      var newKey = FIELD_MAP[key] || key;
      mapped[newKey] = data[key];
    }

    // Flatten A-race (or first race) for worker validation
    var races = data.races || [];
    var aRace = races.find(function(r) { return r.priority === 'A'; }) || races[0];
    if (aRace) {
      mapped.race_name = aRace.name;
      mapped.race_date = aRace.date;
      mapped.race_distance = aRace.distance || '';
      mapped.race_goal = aRace.goal || '';
      // Carry the slug ONLY if the A-race is still the one we prefilled from
      // ?race= (the customer didn't swap it). The backend resolves the target
      // race by this ID exactly; a stale slug would point at the wrong race.
      if (prefilledRaceSlug && aRace.name === prefilledRaceName) {
        mapped.race_slug = prefilledRaceSlug;
      }
    }

    // Keep full races array for reference
    mapped.races = races;

    return mapped;
  }

  // ---- Race Entries ----
  function createRaceEntry(index) {
    var entry = document.createElement('div');
    entry.className = 'gg-race-entry';
    entry.dataset.raceIndex = index;

    var header = document.createElement('div');
    header.className = 'gg-race-entry-header';

    var numSpan = document.createElement('span');
    numSpan.className = 'gg-race-number';
    numSpan.textContent = 'Race ' + (index + 1);
    header.appendChild(numSpan);

    var removeBtn = document.createElement('button');
    removeBtn.type = 'button';
    removeBtn.className = 'gg-remove-race';
    removeBtn.textContent = 'Remove';
    removeBtn.addEventListener('click', function() {
      removeRace(parseInt(entry.dataset.raceIndex, 10));
    });
    header.appendChild(removeBtn);
    entry.appendChild(header);

    var fields = document.createElement('div');
    fields.className = 'gg-race-fields';

    function makeGroup(labelText, required, control) {
      var group = document.createElement('div');
      group.className = 'gg-form-group';
      var label = document.createElement('label');
      label.appendChild(document.createTextNode(labelText));
      if (required) {
        label.appendChild(document.createTextNode(' '));
        var reqSpan = document.createElement('span');
        reqSpan.className = 'required';
        reqSpan.textContent = '*';
        label.appendChild(reqSpan);
      }
      group.appendChild(label);
      group.appendChild(control);
      return group;
    }

    function makeSelect(name, options, required) {
      var sel = document.createElement('select');
      sel.name = name;
      if (required) sel.required = true;
      options.forEach(function(opt) {
        var o = document.createElement('option');
        o.value = opt[0];
        o.textContent = opt[1];
        sel.appendChild(o);
      });
      return sel;
    }

    var nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.name = 'race_' + index + '_name';
    nameInput.required = true;
    nameInput.placeholder = RACE_PLACEHOLDER;
    fields.appendChild(makeGroup('Race Name', true, nameInput));

    var dateInput = document.createElement('input');
    dateInput.type = 'date';
    dateInput.name = 'race_' + index + '_date';
    dateInput.required = true;
    fields.appendChild(makeGroup('Date', true, dateInput));

    var distanceOptions = [
      ['', 'Select'],
      ['50', '~50 mi'],
      ['75', '~75 mi'],
      ['100', '~100 mi'],
      ['130', '~130 mi'],
      ['150', '~150 mi'],
      ['200', '200+ mi']
    ];
    fields.appendChild(makeGroup('Distance', false, makeSelect('race_' + index + '_distance', distanceOptions, false)));

    var goalOptions = [
      ['', 'Select'],
      ['survive', 'Survive'],
      ['finish-strong', 'Finish Strong'],
      ['compete', 'Compete'],
      ['podium', 'Podium']
    ];
    fields.appendChild(makeGroup('Goal', false, makeSelect('race_' + index + '_goal', goalOptions, false)));

    var priorityOptions = [
      ['', 'Select'],
      ['A', 'A - Main Goal'],
      ['B', 'B - Important'],
      ['C', 'C - Training']
    ];
    fields.appendChild(makeGroup('Priority', true, makeSelect('race_' + index + '_priority', priorityOptions, true)));

    entry.appendChild(fields);
    return entry;
  }

  function addRace() {
    if (raceCount >= MAX_RACES) return;
    racesContainer.appendChild(createRaceEntry(raceCount));
    raceCount++;
    updateAddButton();
  }

  window.removeRace = function(index) {
    var entry = racesContainer.querySelector('[data-race-index="' + index + '"]');
    if (entry) { entry.remove(); renumberRaces(); }
  };

  function renumberRaces() {
    var entries = racesContainer.querySelectorAll('.gg-race-entry');
    raceCount = entries.length;
    entries.forEach(function(entry, i) {
      entry.dataset.raceIndex = i;
      entry.querySelector('.gg-race-number').textContent = 'Race ' + (i + 1);
      entry.querySelectorAll('input, select').forEach(function(field) {
        field.name = field.name.replace(/race_\d+_/, 'race_' + i + '_');
      });
    });
    updateAddButton();
  }

  function updateAddButton() {
    if (raceCount >= MAX_RACES) {
      addRaceBtn.disabled = true;
      addRaceBtn.textContent = 'Maximum ' + MAX_RACES + ' races';
    } else {
      addRaceBtn.disabled = false;
      addRaceBtn.textContent = '+ Add Race';
    }
  }

  addRace(); // First race by default
  addRaceBtn.addEventListener('click', addRace);

  // ---- Pre-populate from ?race= URL param ----
  function mapDistanceOption(distanceMi) {
    var n = parseFloat(distanceMi);
    if (!isFinite(n) || n <= 0) return '';
    if (n >= 200) return '200';
    var opts = [50, 75, 100, 130, 150, 200];
    var best = opts[0];
    var bestDiff = Math.abs(n - opts[0]);
    for (var i = 1; i < opts.length; i++) {
      var diff = Math.abs(n - opts[i]);
      if (diff < bestDiff) {
        best = opts[i];
        bestDiff = diff;
      }
    }
    return String(best);
  }

  function parseFutureIsoDate(rawDate) {
    if (typeof rawDate !== 'string') return '';
    var trimmed = rawDate.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return '';
    return ggPlanQuote(trimmed) ? trimmed : '';
  }

  (function prefillFromURL() {
    var params = new URLSearchParams(window.location.search);
    var raceSlug = params.get('race');
    if (!raceSlug) return;
    prefilledRaceSlug = raceSlug;

    // Humanize slug as fallback name: "unbound-200" → "Unbound 200"
    var fallbackName = raceSlug.replace(/-/g, ' ').replace(/\b\w/g, function(c) { return c.toUpperCase(); });

    function applyPrefill(match, raceDates) {
      prefilledRaceName = (match && match.name) ? match.name : fallbackName;
      var nameField = form.querySelector('input[name="race_0_name"]');
      if (nameField && !nameField.value) {
        nameField.value = prefilledRaceName;
      }

      var rawDate = (raceDates && raceDates[raceSlug]) || (match && match.date) || '';
      var futureDate = parseFutureIsoDate(rawDate);
      var dateField = form.querySelector('input[name="race_0_date"]');
      if (dateField && !dateField.value && futureDate) {
        dateField.value = futureDate;
      }

      var distOpt = match && match.distance_mi ? mapDistanceOption(match.distance_mi) : '';
      var distField = form.querySelector('select[name="race_0_distance"]');
      if (distField && !distField.value && distOpt) {
        distField.value = distOpt;
      }

      var priorityField = form.querySelector('select[name="race_0_priority"]');
      if (priorityField && !priorityField.value) {
        priorityField.value = 'A';
      }

      updatePriceDisplay();
      track('tp_race_prefill', { race_slug: raceSlug, matched: !!match, date_prefilled: !!futureDate });
    }

    // Fetch race-index.json (display name + distance) and race-dates.json (exact YYYY-MM-DD)
    var indexPromise = fetch('/wp-content/uploads/race-index.json')
      .then(function(r) { return r.ok ? r.json() : null; })
      .catch(function() { return null; });
    var datesPromise = fetch('/wp-content/uploads/race-dates.json')
      .then(function(r) { return r.ok ? r.json() : {}; })
      .catch(function() { return {}; });

    Promise.all([indexPromise, datesPromise]).then(function(results) {
      var races = Array.isArray(results[0]) ? results[0] : [];
      var raceDates = (results[1] && typeof results[1] === 'object') ? results[1] : {};
      var match = races.find(function(r) { return r.slug === raceSlug; }) || null;
      applyPrefill(match, raceDates);
    });
  })();

  // ---- Update price when race fields change ----
  racesContainer.addEventListener('change', updatePriceDisplay);
  racesContainer.addEventListener('input', function() {
    clearTimeout(racesContainer._priceTimeout);
    racesContainer._priceTimeout = setTimeout(updatePriceDisplay, 500);
  });

  // ---- Power/HR toggle ----
  var powerHrRadios = document.querySelectorAll('input[name="powerOrHr"]');
  var powerFields = document.getElementById('powerFields');
  var hrFields = document.getElementById('hrFields');

  powerHrRadios.forEach(function(radio) {
    radio.addEventListener('change', function() {
      var val = this.value;
      powerFields.style.display = (val === 'power' || val === 'both') ? 'block' : 'none';
      hrFields.style.display = (val === 'hr' || val === 'both') ? 'block' : 'none';
    });
  });

  // ---- W/kg calculation ----
  var ftpInput = document.getElementById('ftpInput');
  var weightInput = document.querySelector('input[name="weight"]');
  var sexSelect = document.querySelector('select[name="sex"]');
  var pwCalc = document.getElementById('pwCalc');
  var wkgValue = document.getElementById('wkgValue');
  var catValue = document.getElementById('catValue');

  function calculateWkg() {
    var ftp = parseFloat(ftpInput ? ftpInput.value : '');
    var weightLbs = parseFloat(weightInput ? weightInput.value : '');
    var sex = sexSelect ? sexSelect.value : '';
    if (ftp && weightLbs) {
      var weightKg = weightLbs * 0.453592;
      var wkg = (ftp / weightKg).toFixed(2);
      wkgValue.textContent = wkg;
      var w = parseFloat(wkg);
      var category;
      if (sex === 'female') {
        if (w >= 4.5) category = 'Elite';
        else if (w >= 3.8) category = 'Cat 1-2';
        else if (w >= 3.2) category = 'Cat 3';
        else if (w >= 2.6) category = 'Cat 4';
        else category = 'Cat 5';
      } else {
        if (w >= 5.0) category = 'Elite';
        else if (w >= 4.2) category = 'Cat 1-2';
        else if (w >= 3.5) category = 'Cat 3';
        else if (w >= 2.9) category = 'Cat 4';
        else category = 'Cat 5';
      }
      catValue.textContent = category;
      pwCalc.style.display = 'block';
    } else {
      pwCalc.style.display = 'none';
    }
  }

  if (ftpInput) ftpInput.addEventListener('input', calculateWkg);
  if (weightInput) weightInput.addEventListener('input', calculateWkg);
  if (sexSelect) sexSelect.addEventListener('change', calculateWkg);

  // ---- Menstrual cycle fields (sex = female) ----
  var cycleRow = document.getElementById('cycle-row');
  if (sexSelect && cycleRow) {
    sexSelect.addEventListener('change', function() {
      cycleRow.style.display = this.value === 'female' ? 'flex' : 'none';
    });
  }

  // ---- Flexible checkbox logic ----
  function setupFlexibleToggle(groupId) {
    var group = document.getElementById(groupId);
    if (!group) return;
    var checkboxes = group.querySelectorAll('input[type="checkbox"]');
    var flexibleCb = group.querySelector('input[value="Flexible"]');
    checkboxes.forEach(function(cb) {
      cb.addEventListener('change', function() {
        if (this.value === 'Flexible' && this.checked) {
          checkboxes.forEach(function(other) { if (other !== cb) other.checked = false; });
        } else if (this.value !== 'Flexible' && this.checked && flexibleCb) {
          flexibleCb.checked = false;
        }
      });
    });
  }

  setupFlexibleToggle('longRideDays');
  setupFlexibleToggle('intervalDays');

  function getCheckboxValues(name) {
    var checked = form.querySelectorAll('input[name="' + name + '"]:checked');
    return Array.from(checked).map(function(cb) { return cb.value; });
  }

  function getRaces() {
    var races = [];
    racesContainer.querySelectorAll('.gg-race-entry').forEach(function(entry, i) {
      var name = form.querySelector('input[name="race_' + i + '_name"]');
      var date = form.querySelector('input[name="race_' + i + '_date"]');
      var distance = form.querySelector('select[name="race_' + i + '_distance"]');
      var goal = form.querySelector('select[name="race_' + i + '_goal"]');
      var priority = form.querySelector('select[name="race_' + i + '_priority"]');
      if (name && name.value && date && date.value) {
        races.push({
          name: name.value, date: date.value,
          distance: distance ? distance.value : '',
          goal: goal ? goal.value : '',
          priority: priority ? priority.value : ''
        });
      }
    });
    return races;
  }

  function identifyBlindspots(data) {
    var bs = [];
    if (data.typicalSleep === 'poor' || data.typicalSleep === 'fair')
      bs.push('Sleep deficit may limit recovery');
    if (data.stressLevel === 'high' || data.stressLevel === 'very-high')
      bs.push('High life stress may require reduced training load');
    if (data.injuries) bs.push('Injury/limitation considerations noted');
    var aRace = (data.races || []).find(function(r) { return r.priority === 'A'; });
    if (aRace && parseInt(aRace.distance) >= 100 && data.recentRideDuration === '<2hrs')
      bs.push('Significant endurance gap for A-race distance');
    if (data.weeklyHours === '3-5' && aRace && parseInt(aRace.distance) >= 100)
      bs.push('Limited hours for long-distance A-race');
    if (data.travelDuringPlan === 'multi' || data.travelDuringPlan === 'frequent')
      bs.push('Frequent travel will disrupt training consistency');
    if (data.priorPlanExperience === 'none')
      bs.push('First structured plan - may need onboarding guidance');
    return bs;
  }

  // ---- Intent beacon (fire once when user provides name + email) ----
  function sendIntentBeacon() {
    if (intentBeaconSent) return;
    var nameVal = (form.querySelector('[name="name"]') || {}).value || '';
    var emailVal = (form.querySelector('[name="email"]') || {}).value || '';
    if (nameVal.trim() && emailVal.trim() && emailVal.indexOf('@') > 0) {
      intentBeaconSent = true;
      var payload = JSON.stringify({
        name: nameVal.trim(),
        email: emailVal.trim(),
        sections_reached: Object.keys(sectionsSeen).length,
        source: 'questionnaire'
      });
      // Use keepalive fetch with credentials omitted so cross-origin POST to
      // Railway does not fail CORS preflight (sendBeacon sends credentials:
      // 'include', which requires Access-Control-Allow-Credentials: true).
      fetch(API_BASE + '/questionnaire-started', {
        method: 'POST',
        body: payload,
        headers: {'Content-Type': 'application/json'},
        keepalive: true,
        credentials: 'omit'
      }).catch(function() {});
    }
  }

  // ---- Form section progress tracking ----
  form.addEventListener('focusin', function(e) {
    if (!formStarted) {
      formStarted = true;
      track('tp_form_start', {});
    }
    var section = e.target.closest('.gg-form-section');
    if (section) {
      var num = section.querySelector('.gg-section-number');
      var sectionId = num ? num.textContent.trim() : '?';
      if (!sectionsSeen[sectionId]) {
        sectionsSeen[sectionId] = true;
        track('tp_form_section', { section: sectionId });
        // Fire intent beacon when user reaches section 2+ (has passed contact info)
        if (parseInt(sectionId) >= 2) sendIntentBeacon();
      }
    }
  });

  // ---- Travel dates: show the date field once travel is indicated ----
  var travelSelect = form.querySelector('[name="travelDuringPlan"]');
  var travelDatesGroup = document.getElementById('travelDatesGroup');
  function syncTravelDates() {
    if (!travelSelect || !travelDatesGroup) return;
    var v = travelSelect.value;
    travelDatesGroup.style.display = (v && v !== 'none') ? '' : 'none';
  }
  if (travelSelect && travelDatesGroup) {
    travelSelect.addEventListener('change', syncTravelDates);
    syncTravelDates(); // restore-from-save support
  }

  // ---- Auto-save on change ----
  form.addEventListener('change', saveForm);
  form.addEventListener('input', function() {
    clearTimeout(form._saveTimeout);
    form._saveTimeout = setTimeout(saveForm, 1000);
  });

  // ---- Abandonment tracking ----
  window.addEventListener('beforeunload', function() {
    if (formStarted && !formSubmitted) {
      sendIntentBeacon();  // Capture contact info on abandon if available
      track('tp_form_abandon', {
        sections_reached: Object.keys(sectionsSeen).length,
        last_section: Object.keys(sectionsSeen).pop() || '0',
        transport_type: 'beacon'
      });
    }
  });

  // ---- Restore saved form data ----
  restoreForm();
  updatePriceDisplay(); // Show price from restored race dates

  // ---- Form submission → Stripe Checkout ----
  form.addEventListener('submit', async function(e) {
    e.preventDefault();
    var races = getRaces();
    if (races.length === 0) {
      messageEl.className = 'gg-form-message error';
      messageEl.textContent = 'Please add at least one race.';
      messageEl.style.display = 'block';
      track('tp_form_error', { error: 'no_races' });
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = 'Preparing checkout...';
    messageEl.style.display = 'none';

    // GA4 begin_checkout (standard e-commerce funnel event).
    var aRaceForCheckout = races.find(function(r) { return r.priority === 'A'; }) || races[0];
    var checkoutPricing = aRaceForCheckout ? computePrice(aRaceForCheckout.date) : null;
    // Value = the first payment, the only money charged at checkout.
    var checkoutValue = checkoutPricing ? checkoutPricing.firstCents / 100 : 0;
    track('begin_checkout', {
      currency: 'USD',
      value: checkoutValue,
      items: [{
        item_name: 'Custom Training Plan, every 4 weeks',
        item_category: PLAN_PRODUCT,
        price: checkoutValue
      }]
    });
    var ga4AttributionPromise = getGa4Attribution();

    // Build data object with camelCase field names
    var formData = new FormData(form);
    var data = Object.fromEntries(formData.entries());

    // Remove individual race fields (we use the races array)
    Object.keys(data).forEach(function(key) {
      if (key.startsWith('race_')) delete data[key];
    });
    data.races = races;
    data.longRideDays = getCheckboxValues('longRideDays');
    data.intervalDays = getCheckboxValues('intervalDays');
    data.daysOff = getCheckboxValues('daysOff');

    if (ftpInput && ftpInput.value && weightInput && weightInput.value) {
      var wKg = parseFloat(weightInput.value) * 0.453592;
      data.pwRatio = (parseFloat(ftpInput.value) / wKg).toFixed(2);
      data.estimatedCategory = catValue ? catValue.textContent : '';
    }

    // Compute blindspots BEFORE mapping (uses camelCase field names)
    data.blindspots = identifyBlindspots(data);
    data._source = FORM_SOURCE;

    // Map to worker format (camelCase → snake_case)
    var workerData = mapToWorkerFormat(data);
    // The plan billed every 4 weeks (the server's race_plan_4weekly). This
    // one-page form is its only entry: the server refuses intake_flow for it,
    // so nothing here may send one.
    workerData.product = PLAN_PRODUCT;
    // Entry surface and (for a /goals/ referral) offer variant, so a purchase
    // can be attributed back to which offer copy and which page sent the
    // visitor here. The checkout server (athlete-custom-training-plan-
    // pipeline, a separate repo) must read these two fields and carry them
    // into the Stripe Checkout Session metadata and the order/reconciliation
    // record for the attribution to reach a purchase — not done in this repo.
    workerData.entry_surface = ENTRY_SURFACE;
    if (OFFER_VARIANT) { workerData.offer_variant = OFFER_VARIANT; }
    if (ENTRY_SRC) { workerData.entry_src = ENTRY_SRC; }
    var ga4Attribution = await ga4AttributionPromise;
    workerData.analytics_consent = ga4Attribution.analytics_consent || 'denied';
    if (ga4Attribution.ga4_client_id) {
      workerData.ga4_client_id = ga4Attribution.ga4_client_id;
    }
    if (ga4Attribution.ga4_session_id) {
      workerData.ga4_session_id = ga4Attribution.ga4_session_id;
    }

    var CHECKOUT_TIMEOUT_MS = 20000;
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timeoutId = controller ? setTimeout(function() { controller.abort(); }, CHECKOUT_TIMEOUT_MS) : null;

    try {
      var fetchOpts = {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(workerData)
      };
      if (controller) fetchOpts.signal = controller.signal;
      var response = await fetch(API_URL, fetchOpts);
      var result = null;
      try {
        result = await response.json();
      } catch (parseErr) {
        if (parseErr && parseErr.name === 'AbortError') throw parseErr;
        result = null;
      }

      if (!response.ok) {
        throw new Error(
          (result && result.error) ||
          'Checkout is temporarily unavailable (HTTP ' + response.status + '). Please try again.'
        );
      }
      if (!result) {
        throw new Error('Unexpected response from checkout server. Please try again.');
      }

      if (result.checkout_url) {
        // Success — redirect to Stripe Checkout
        formSubmitted = true;
        var aRace = races.find(function(r) { return r.priority === 'A'; }) || races[0];
        var pricing = aRace ? computePrice(aRace.date) : null;
        track('tp_form_submit', {
          races_count: races.length,
          has_power: !!(ftpInput && ftpInput.value),
          sections_completed: Object.keys(sectionsSeen).length,
          product: PLAN_PRODUCT,
          price: pricing ? pricing.firstCents / 100 : 0,
          payments: pricing ? pricing.payments : 0,
          total: pricing ? pricing.totalCents / 100 : 0,
          weeks: pricing ? pricing.weeks : 0,
          transport_type: 'beacon'
        });
        // Marks the next pageload here as a genuine return from Stripe, so
        // resolveEntrySurface/resolveOfferVariant/resolveEntrySrc know
        // their stored values are still trustworthy — see IS_CHECKOUT_RETURN.
        try { sessionStorage.setItem(CHECKOUT_PENDING_KEY, '1'); } catch (e) {}
        window.location.href = result.checkout_url;
        return; // Don't re-enable button — page is navigating away
      } else {
        throw new Error(result.error || 'Failed to create checkout session');
      }
    } catch (error) {
      var isTimeout = error && error.name === 'AbortError';
      var errMsg = isTimeout
        ? 'Checkout timed out. Please check your connection and try again.'
        : (error && error.message && error.message !== 'Failed to fetch'
            ? error.message
            : 'Could not reach checkout. Please try again.');
      messageEl.className = 'gg-form-message error';
      messageEl.textContent = errMsg;
      track('tp_form_error', { error: isTimeout ? 'timeout' : (error && error.message ? error.message : 'unknown') });
      messageEl.style.display = 'block';
      submitBtn.disabled = false;
      updatePriceDisplay();
      messageEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    } finally {
      if (timeoutId) clearTimeout(timeoutId);
    }
  });
})();
