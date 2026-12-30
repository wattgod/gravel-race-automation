import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test, { mock } from 'node:test';

const workerPath = new URL('../workers/fueling-lead-intake/worker.js', import.meta.url);
const workerSource = readFileSync(workerPath, 'utf8');
const { default: worker } = await import(
  `data:text/javascript;base64,${Buffer.from(workerSource).toString('base64')}`,
);

const ALL_ORIGINS = 'https://gravelgodcycling.com,https://roadielabs.com,https://xcskilabs.com';
const env = {
  ALLOWED_ORIGINS: ALL_ORIGINS,
};

// The worker takes the brand from the Origin, so a payload that names a
// brand comes from that brand's site unless the test says otherwise.
const BRAND_SITES = {
  gravelgod: 'https://gravelgodcycling.com',
  roadielabs: 'https://roadielabs.com',
  xcskilabs: 'https://xcskilabs.com',
};
function siteFor(payload) {
  const named = typeof payload.brand === 'string' ? payload.brand.toLowerCase() : '';
  return BRAND_SITES[named] || 'https://gravelgodcycling.com';
}

function intakeRequest(payload, origin = siteFor(payload)) {
  return new Request('https://fueling-lead-intake.example.test', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Origin: origin,
    },
    body: JSON.stringify({ website: '', ...payload }),
  });
}

test('accepts bikepacking_guide and forwards guide_chapter to Mission Control', async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    return new Response(null, { status: 204 });
  };

  try {
    const response = await worker.fetch(intakeRequest({
      email: 'bikepacking-guide@example.com',
      source: 'bikepacking_guide',
      guide_chapter: 'Fueling for multi-day rides',
    }), {
      ...env,
      MC_WEBHOOK_URL: 'https://mission-control.example.test',
      MC_WEBHOOK_SECRET: 'test-secret',
    });

    assert.equal(response.status, 200);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, 'https://mission-control.example.test/webhooks/subscriber');
    assert.deepEqual(JSON.parse(requests[0].options.body), {
      email: 'bikepacking-guide@example.com',
      name: '',
      brand: 'gravelgod',
      source: 'bikepacking_guide',
      race_slug: '',
      race_name: '',
      guide_chapter: 'Fueling for multi-day rides',
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('continues to reject an unknown source', async () => {
  const response = await worker.fetch(intakeRequest({
    email: 'unknown-source@example.com',
    source: 'totally_unknown',
  }), env);

  assert.equal(response.status, 400);
  assert.deepEqual(await response.json(), { error: 'Unknown source' });
});

// --- athlete_exit: the exit survey at /coaching/exit/ ---------------------

const exitFixture = JSON.parse(readFileSync(
  new URL('./fixtures/exit_survey_submission.json', import.meta.url), 'utf8',
));

const exitEnv = {
  ...env,
  MC_WEBHOOK_URL: 'https://mission-control.example.test',
  MC_WEBHOOK_SECRET: 'test-secret',
  RESEND_API_KEY: 'test-resend-key',
  NOTIFICATION_EMAIL: 'coach@example.com',
};

async function runExit(payload, {
  mcStatus = 200, resendStatus = 200, now = '2026-09-29T12:00:00Z', envOverrides = {}, origin,
} = {}) {
  const originalFetch = globalThis.fetch;
  const originalError = console.error;
  const requests = [];
  const errors = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url: String(url), body: JSON.parse(options.body) });
    const status = String(url).includes('mission-control') ? mcStatus : resendStatus;
    return new Response(JSON.stringify({ status: 'ok', id: 'x' }), { status });
  };
  console.error = (...args) => { errors.push(args.map(String).join(' ')); };
  mock.timers.enable({ apis: ['Date'], now: new Date(now) });
  try {
    const response = await worker.fetch(intakeRequest(payload, origin || siteFor(payload)), { ...exitEnv, ...envOverrides });
    const mc = requests.find((r) => r.url.endsWith('/webhooks/subscriber'));
    const alert = requests.find((r) => r.url === 'https://api.resend.com/emails');
    return { response, requests, errors, mc: mc && mc.body, alert: alert && alert.body };
  } finally {
    mock.timers.reset();
    console.error = originalError;
    globalThis.fetch = originalFetch;
  }
}

function nextActions(html) {
  return [...html.matchAll(/<li style="margin:0 0 6px">(.*?)<\/li>/g)].map((m) => m[1]
    .replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'));
}

function exitPayload(answers = exitFixture.goal_answers, extra = {}) {
  return {
    source: 'athlete_exit', brand: 'gravelgod',
    name: exitFixture.name, email: exitFixture.email, athlete: exitFixture.athlete,
    goal_answers: answers, ...extra,
  };
}

test('athlete_exit forwards every answer and the athlete tag to Mission Control', async () => {
  const { response, mc } = await runExit(exitPayload());
  assert.equal(response.status, 200);
  assert.equal(mc.source, 'athlete_exit');
  assert.equal(mc.athlete, 'test-rider-a');
  assert.deepEqual(mc.goal_answers, exitFixture.goal_answers);
});

test('athlete_exit never carries lead context to Mission Control', async () => {
  const { mc } = await runExit(exitPayload(exitFixture.goal_answers, {
    race_slug: 'unbound-200', race_name: 'Unbound', offer_variant: 'A', entry_src: 'race',
    goal_type: 'finish', viewed_races: ['Unbound'], guide_chapter: 'Race Selection',
  }));
  assert.equal(mc.race_slug, '');
  assert.equal(mc.race_name, '');
  for (const key of ['offer_variant', 'entry_src', 'goal_type', 'viewed_races', 'guide_chapter']) {
    assert.equal(key in mc, false, key);
  }
});

test('athlete_review (a coached athlete) never carries lead context to Mission Control', async () => {
  const { response, mc } = await runExit({
    source: 'athlete_review', brand: 'gravelgod',
    name: 'Test Rider B', email: 'test.rider.b@example.com', athlete: 'test-rider-b',
    goal_answers: { outcome_goal: 'Test answer: finish.' },
    race_slug: 'unbound-200', race_name: 'Unbound', offer_variant: 'A', entry_src: 'race',
    goal_type: 'finish', viewed_races: ['Unbound'], guide_chapter: 'Race Selection',
  });
  assert.equal(response.status, 200);
  assert.equal(mc.source, 'athlete_review');
  assert.equal(mc.athlete, 'test-rider-b');
  assert.deepEqual(mc.goal_answers, { outcome_goal: 'Test answer: finish.' });
  assert.equal(mc.race_slug, '');
  assert.equal(mc.race_name, '');
  for (const key of ['offer_variant', 'entry_src', 'goal_type', 'viewed_races', 'guide_chapter']) {
    assert.equal(key in mc, false, key);
  }
});

test('athlete_exit alerts Matti through Resend only, never a marketing list', async () => {
  const { requests, alert } = await runExit(exitPayload());
  assert.deepEqual(requests.map((r) => r.url).sort(), [
    'https://api.resend.com/emails',
    'https://mission-control.example.test/webhooks/subscriber',
  ]);
  assert.equal(alert.subject, '[GG] Exit survey · Test Rider A · Life got full');
  assert.equal(alert.from, 'Gravel God <noreply@gravelgodcycling.com>');
  assert.deepEqual(alert.to, ['coach@example.com']);
  assert.equal(alert.reply_to, exitFixture.email);
});

for (const [brand, tag, label, site, social, audience] of [
  ['roadielabs', 'RL', 'Roadie Labs', 'roadielabs.com', 'Roadie Labs social posts', 'riders'],
  ['xcskilabs', 'XC', 'XC Ski Labs', 'xcskilabs.com', 'XC Ski Labs social posts', 'skiers'],
]) {
  test(`athlete_exit uses ${label} alert identity and consent channels`, async () => {
    const { mc, alert } = await runExit(exitPayload(undefined, { brand }));
    assert.equal(mc.brand, brand);
    assert.equal(alert.subject, `[${tag}] Exit survey · Test Rider A · Life got full`);
    assert.equal(alert.from, `${label} <noreply@gravelgodcycling.com>`);
    assert.ok(alert.html.includes(`${label} &middot;`));
    assert.ok(alert.html.includes(
      `channels: ${site}, ${social}, Emails to ${audience} thinking about coaching, `
      + 'My TrainingPeaks coach profile;',
    ));
  });
}

test('the alert carries every answer, and the next actions come first', async () => {
  const { alert } = await runExit(exitPayload());
  const html = alert.html;
  for (const key of Object.keys(exitFixture.goal_answers)) {
    assert.ok(html.includes(`>${key}</td>`), `answer ${key} missing from the alert`);
  }
  const next = html.indexOf('NEXT ACTIONS');
  assert.ok(next > 0 && next < html.indexOf('<table'));
  assert.ok(html.includes(
    'Consent to share: first name + last initial; channels: gravelgodcycling.com, '
    + 'Gravel God social posts, Emails to riders thinking about coaching, My TrainingPeaks coach profile; '
    + "connection: We're friends or ride together. Next: send the exact wording + render for approval. "
    + 'Ledger entry needs quote_approved_at and render_approved_at before it can render.',
  ), html);
  assert.ok(html.includes('Add to the talk-to-an-athlete roster (ask first).'));
  assert.ok(html.includes('Check in around March 2027 (In about six months).'));
  assert.ok(html.includes('Asked for: A summary of my zones and latest tests; Notes for training on my own; '
    + 'Confirmation that billing has stopped; Help with my TrainingPeaks account.'));
  assert.ok(html.includes('<b>Recommend:</b> 8/10'));
  assert.ok(html.includes('test-rider-a'));
});

test('check-in months count on from today and preseason follows the sport', async () => {
  const month = async (checkin, now, brand = 'gravelgod') => {
    const { alert } = await runExit(exitPayload(
      { exit_reason: 'done', checkin }, { brand },
    ), { now });
    return (alert.html.match(/Check in around ([A-Za-z]+ \d{4})/) || [])[1];
  };
  assert.equal(await month('3m', '2026-09-29T12:00:00Z'), 'December 2026');
  assert.equal(await month('6m', '2026-09-29T12:00:00Z'), 'March 2027');
  assert.equal(await month('3m', '2026-11-30T12:00:00Z'), 'February 2027');
  assert.equal(await month('preseason', '2026-09-29T12:00:00Z'), 'January 2027');
  assert.equal(await month('preseason', '2027-02-10T12:00:00Z'), 'January 2028');
  assert.equal(await month('preseason', '2026-09-29T12:00:00Z', 'xcskilabs'), 'September 2027');
  assert.equal(await month('preseason', '2027-02-10T12:00:00Z', 'xcskilabs'), 'September 2027');
  assert.equal(await month('none', '2026-09-29T12:00:00Z'), undefined);
});

test('no consent line without any text to share, or when they said keep it private', async () => {
  const noQuote = { ...exitFixture.goal_answers };
  delete noQuote.quote;
  delete noQuote.not_for;
  for (const answers of [noQuote, { ...exitFixture.goal_answers, share_as: 'private' }]) {
    const { alert } = await runExit(exitPayload(answers));
    assert.equal(alert.html.includes('Consent to share'), false);
  }
});

test('reference yes reads yes; no answers asked for means no actions', async () => {
  const { alert } = await runExit(exitPayload({ exit_reason: 'fit', reference: 'yes', checkin: 'none' }));
  assert.ok(alert.html.includes('Add to the talk-to-an-athlete roster (yes).'));
  const bare = await runExit(exitPayload({ exit_reason: 'fit', reference: 'no' }));
  assert.ok(bare.alert.html.includes('NEXT ACTIONS</p>\n    <p style="margin:0 0 16px">None.</p>'));
  assert.ok(bare.alert.html.includes('<b>Recommend:</b> not answered'));
  assert.equal(bare.alert.subject, '[GG] Exit survey · Test Rider A · The coaching wasn\'t the right fit');
});

test('answers are escaped in the alert', async () => {
  const { alert } = await runExit(exitPayload({ exit_reason: 'other', last_word: '<script>x</script>' }));
  assert.equal(alert.html.includes('<script>'), false);
  assert.ok(alert.html.includes('&lt;script&gt;x&lt;/script&gt;'));
});

test('athlete_exit is storage-required: a Mission Control failure is a 503', async () => {
  const { response } = await runExit(exitPayload(), { mcStatus: 500 });
  assert.equal(response.status, 503);
});

test('the exit popup source is untouched and still separate', async () => {
  const { response, requests } = await runExit({ source: 'exit_intent', email: 'popup@example.com' });
  assert.equal(response.status, 200);
  assert.equal(requests.some((r) => r.url.includes('resend')), false);
});

test('a Resend rejection is logged as an error, and the answers still land', async () => {
  const { response, errors, mc, alert } = await runExit(exitPayload(), { resendStatus: 422 });
  assert.equal(response.status, 200);
  assert.ok(alert, 'the alert was attempted');
  assert.deepEqual(mc.goal_answers, exitFixture.goal_answers);
  assert.ok(errors.some((e) => e.includes('REJECTED by Resend') && e.includes('422')), errors.join('\n'));
});

for (const unset of ['NOTIFICATION_EMAIL', 'RESEND_API_KEY']) {
  test(`with ${unset} unset the exit alert is not sent, and says so`, async () => {
    const { response, errors, requests, mc } = await runExit(exitPayload(), { envOverrides: { [unset]: '' } });
    assert.equal(response.status, 200);
    assert.ok(mc, 'Mission Control (and its backup alert) still gets the answers');
    assert.equal(requests.some((r) => r.url.includes('resend')), false);
    assert.ok(errors.some((e) => e.includes('Athlete exit alert NOT sent')), errors.join('\n'));
  });
}

test('consent covers "who shouldn\'t hire me" on its own', async () => {
  const answers = { exit_reason: 'done', share_as: 'full', not_for: 'Test answer: riders who hate data.',
    connection: 'none' };
  const { alert } = await runExit(exitPayload(answers));
  assert.ok(nextActions(alert.html)[0].startsWith('Consent to share: full name; channels: none ticked; '
    + 'connection: No, just coaching.'));
});

test('an under-18 athlete needs a parent before anything renders', async () => {
  const answers = { ...exitFixture.goal_answers, age_group: 'under_18' };
  const { alert } = await runExit(exitPayload(answers));
  assert.ok(nextActions(alert.html).includes("Under 18: needs a parent's sign-off before anything renders."));
  assert.ok(alert.html.includes('Under 18 (under_18)'));
});

test('age-group sharing without an age group, and no connection answer, are flagged', async () => {
  const answers = { ...exitFixture.goal_answers, share_as: 'age_group' };
  delete answers.age_group;
  delete answers.connection;
  const actions = nextActions((await runExit(exitPayload(answers))).alert.html);
  assert.ok(actions.includes('Ask their age group at approval.'), actions.join('\n'));
  assert.ok(actions.includes('Connection not answered: ask before approval.'), actions.join('\n'));
  assert.ok(actions[0].includes('connection: not answered.'));
});

test('none of the approval flags without consent to share', async () => {
  const answers = { exit_reason: 'fit', share_as: 'age_group' };
  const actions = nextActions((await runExit(exitPayload(answers))).alert.html);
  assert.deepEqual(actions, []);
});

// --- plan_debrief: the race debrief at /race-debrief/ (GG and Roadie) -------

const debriefFixture = JSON.parse(readFileSync(
  new URL('./fixtures/race_debrief_submission.json', import.meta.url), 'utf8',
));
const roadieDebriefFixture = JSON.parse(readFileSync(
  new URL('./fixtures/race_debrief_submission_roadie.json', import.meta.url), 'utf8',
));

function debriefPayload(fixture = debriefFixture, extra = {}) {
  return {
    source: 'plan_debrief', brand: fixture.brand, name: fixture.name, email: fixture.email,
    plan: fixture.plan, goal_answers: fixture.goal_answers, ...extra,
  };
}

test('plan_debrief forwards every answer and the plan to Mission Control', async () => {
  const { response, mc } = await runExit(debriefPayload());
  assert.equal(response.status, 200);
  assert.equal(mc.source, 'plan_debrief');
  assert.equal(mc.brand, 'gravelgod');
  assert.equal(mc.plan, '123456');
  assert.equal('ref' in mc, false);
  assert.deepEqual(mc.goal_answers, debriefFixture.goal_answers);
});

test('a custom plan ref is forwarded as ref', async () => {
  const { mc } = await runExit(debriefPayload(debriefFixture, { plan: '', ref: 'test-ref-0001' }));
  assert.equal(mc.ref, 'test-ref-0001');
  assert.equal('plan' in mc, false);
});

test('a plan or ref that does not match whole is dropped, never forwarded', async () => {
  for (const [plan, ref] of [['12ab34', 'bad'], ['1234567890123', 'has space1'], [' 123456', 'test-ref-0001\n'],
    ['123456\n', 'a'.repeat(33)], [123456.5, { x: 1 }], [['123456'], null]]) {
    const { response, mc } = await runExit(debriefPayload(debriefFixture, { plan, ref }));
    assert.equal(response.status, 200, `${plan} / ${ref}`);
    assert.equal('plan' in mc, false, `plan ${JSON.stringify(plan)}`);
    assert.equal('ref' in mc, false, `ref ${JSON.stringify(ref)}`);
  }
});

test('plan and ref ride only on a debrief', async () => {
  const { mc } = await runExit({ source: 'goal_2027', email: 'goal@example.com', plan: '123456',
    ref: 'test-ref-0001', goal_answers: { outcome_goal: 'x' } });
  assert.equal('plan' in mc, false);
  assert.equal('ref' in mc, false);
});

test('plan_debrief never carries lead context to Mission Control', async () => {
  const { mc } = await runExit(debriefPayload(debriefFixture, {
    race_slug: 'unbound-200', race_name: 'Unbound', offer_variant: 'A', entry_src: 'race',
    goal_type: 'finish', viewed_races: ['Unbound'], guide_chapter: 'Race Selection',
  }));
  assert.equal(mc.race_slug, '');
  assert.equal(mc.race_name, '');
  for (const key of ['offer_variant', 'entry_src', 'goal_type', 'viewed_races', 'guide_chapter']) {
    assert.equal(key in mc, false, key);
  }
});

test('plan_debrief alerts Matti through Resend only, with the plan in the subject', async () => {
  const { requests, alert } = await runExit(debriefPayload());
  assert.deepEqual(requests.map((r) => r.url).sort(), [
    'https://api.resend.com/emails',
    'https://mission-control.example.test/webhooks/subscriber',
  ]);
  assert.equal(alert.subject, '[GG] Race debrief · Test Rider B · plan 123456');
  assert.equal(alert.from, 'Gravel God <noreply@gravelgodcycling.com>');
  assert.deepEqual(alert.to, ['coach@example.com']);
  assert.equal(alert.reply_to, debriefFixture.email);
  assert.ok(alert.html.includes('href="https://www.trainingpeaks.com/training-plans/cycling/tp-123456"'));
});

test('the subject says custom plan, or plan unknown', async () => {
  const custom = await runExit(debriefPayload(debriefFixture, { plan: '', ref: 'test-ref-0001' }));
  assert.equal(custom.alert.subject, '[GG] Race debrief · Test Rider B · custom plan');
  assert.ok(custom.alert.html.includes('custom plan (ref test-ref-0001)'));
  const bare = await runExit(debriefPayload(debriefFixture, { plan: '' }));
  assert.equal(bare.alert.subject, '[GG] Race debrief · Test Rider B · plan unknown');
});

test('the debrief alert carries every answer, and the next actions come first', async () => {
  const { alert } = await runExit(debriefPayload());
  const html = alert.html;
  for (const key of Object.keys(debriefFixture.goal_answers)) {
    assert.ok(html.includes(`>${key}</td>`), `answer ${key} missing from the alert`);
  }
  assert.ok(html.indexOf('NEXT ACTIONS') > 0 && html.indexOf('NEXT ACTIONS') < html.indexOf('<table'));
  assert.deepEqual(nextActions(html), [
    'Consent to share: first name + last initial; channels: gravelgodcycling.com, Gravel God social posts, '
    + "Emails to riders choosing a plan, The plan's TrainingPeaks page; connection: No, only the plan. "
    + 'Next: send the exact wording + render for approval. '
    + 'Ledger entry needs quote_approved_at and render_approved_at before it can render.',
    'Add to the talk-to-a-rider roster for plan 123456 (ask first).',
    'Wants coaching: reply personally. Next race: Test answer: the same race next June.',
  ]);
  assert.ok(html.includes('<b>Recommend:</b> 9/10'));
  assert.ok(html.includes('Finished (finished)'));
  assert.ok(html.includes('ticked: The plan&#39;s TrainingPeaks page') || html.includes("ticked: The plan's TrainingPeaks page"));
});

test('a Roadie debrief is tagged [RL], sent as Roadie Labs, with Roadie channels', async () => {
  const { response, mc, alert } = await runExit(debriefPayload(roadieDebriefFixture));
  assert.equal(response.status, 200);
  assert.equal(mc.brand, 'roadielabs');
  assert.equal(mc.plan, '654321');
  assert.deepEqual(mc.goal_answers, roadieDebriefFixture.goal_answers);
  assert.equal(alert.subject, '[RL] Race debrief · Test Rider C · plan 654321');
  assert.equal(alert.from, 'Roadie Labs <noreply@gravelgodcycling.com>');
  const actions = nextActions(alert.html);
  assert.ok(actions[0].startsWith('Consent to share: full name; channels: roadielabs.com, Roadie Labs social posts, '));
  assert.ok(actions.includes('Wants a plan built around them: reply personally. Next race: Test answer: the same race next June.'));
  assert.equal(alert.html.includes('gravelgodcycling.com,'), false);
});

test('another plan is an ask; a break or not sure is not', async () => {
  const ask = await runExit(debriefPayload(debriefFixture, { goal_answers: { raced: 'dnf', next_want: 'another_plan' } }));
  assert.deepEqual(nextActions(ask.alert.html), ['Asked for another plan.']);
  for (const want of ['break', 'unsure']) {
    const none = await runExit(debriefPayload(debriefFixture, { goal_answers: { raced: 'dns', next_want: want } }));
    assert.deepEqual(nextActions(none.alert.html), []);
    assert.ok(none.alert.html.includes('<b>Recommend:</b> not answered'));
  }
});

test('debrief answers are escaped in the alert', async () => {
  const { alert } = await runExit(debriefPayload(debriefFixture, {
    name: '<b>Test</b> Rider', goal_answers: { raced: 'finished', last_word: '<script>x</script>' } }));
  assert.equal(alert.html.includes('<script>'), false);
  assert.equal(alert.html.includes('<b>Test</b>'), false);
  assert.ok(alert.html.includes('&lt;script&gt;x&lt;/script&gt;'));
});

test('plan_debrief is storage-required: a Mission Control failure is a 503', async () => {
  const { response } = await runExit(debriefPayload(), { mcStatus: 500 });
  assert.equal(response.status, 503);
});

test('a Resend rejection of the debrief alert is logged, and the answers still land', async () => {
  const { response, errors, mc } = await runExit(debriefPayload(), { resendStatus: 422 });
  assert.equal(response.status, 200);
  assert.deepEqual(mc.goal_answers, debriefFixture.goal_answers);
  assert.ok(errors.some((e) => e.includes('Race debrief notification REJECTED by Resend') && e.includes('422')),
    errors.join('\n'));
});

for (const unset of ['NOTIFICATION_EMAIL', 'RESEND_API_KEY']) {
  test(`with ${unset} unset the debrief alert is not sent, and says so`, async () => {
    const { response, errors, requests, mc } = await runExit(debriefPayload(), { envOverrides: { [unset]: '' } });
    assert.equal(response.status, 200);
    assert.ok(mc);
    assert.equal(requests.some((r) => r.url.includes('resend')), false);
    assert.ok(errors.some((e) => e.includes('Race debrief alert NOT sent')), errors.join('\n'));
  });
}

test('a debrief can carry a full form: every answer at 4000 characters', async () => {
  const answers = {};
  for (const [k, v] of Object.entries(debriefFixture.goal_answers)) {
    answers[k] = v.startsWith('Test answer') || v.startsWith('https://') ? 'x'.repeat(4000) : v;
  }
  const { mc } = await runExit(debriefPayload(debriefFixture, { goal_answers: answers }));
  assert.deepEqual(Object.keys(mc.goal_answers), Object.keys(answers));
});

// --- plan_intake: the XC Ski Labs custom-plan questionnaire (/questionnaire/) ---

const PLAN_INTAKE_ANSWERS = {
  target_race: 'American Birkebeiner', race_date: 'February 27, 2027', race_distance: '50km',
  technique: 'classic', weekly_hours: '8', email: 'skier@example.com', name: 'Test Skier',
  injuries: 'Test answer: left knee', goal_ref: 'a'.repeat(64),
};

function planIntakePayload(extra = {}) {
  return {
    source: 'plan_intake', brand: 'xcskilabs', name: 'Test Skier', email: 'skier@example.com',
    race_slug: 'american-birkebeiner', race_name: 'American Birkebeiner',
    goal_answers: PLAN_INTAKE_ANSWERS, ...extra,
  };
}

test('plan_intake forwards every answer and keeps its race context (it is a lead)', async () => {
  const { response, mc } = await runExit(planIntakePayload());
  assert.equal(response.status, 200);
  assert.equal((await response.json()).success, true);
  assert.equal(mc.source, 'plan_intake');
  assert.equal(mc.brand, 'xcskilabs');
  assert.equal(mc.name, 'Test Skier');
  assert.equal(mc.race_slug, 'american-birkebeiner');
  assert.equal(mc.race_name, 'American Birkebeiner');
  assert.deepEqual(mc.goal_answers, PLAN_INTAKE_ANSWERS);
});

test('plan_intake sends no worker alert: Mission Control alerts Matti after storing', async () => {
  const { requests } = await runExit(planIntakePayload());
  assert.equal(requests.some((r) => r.url.includes('resend')), false);
});

test('plan_intake is storage-required: a Mission Control failure is a 503, nothing lost', async () => {
  for (const mcStatus of [500, 502]) {
    const { response, requests } = await runExit(planIntakePayload(), { mcStatus });
    assert.equal(response.status, 503);
    assert.deepEqual(await response.json(),
      { error: 'Could not store your answers. Nothing was lost — please try again.' });
    assert.equal(requests.some((r) => r.url.includes('resend')), false, 'no lost-lead alert either');
  }
});

test('plan_intake from xcskilabs.com passes CORS with the deployed origin list', async () => {
  const toml = readFileSync(new URL('../workers/fueling-lead-intake/wrangler.toml', import.meta.url), 'utf8');
  const origins = toml.match(/^ALLOWED_ORIGINS = "([^"]+)"/m)[1];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('{}', { status: 200 });
  try {
    const response = await worker.fetch(new Request('https://fueling-lead-intake.example.test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: 'https://xcskilabs.com' },
      body: JSON.stringify({ website: '', ...planIntakePayload() }),
    }), { ...exitEnv, ALLOWED_ORIGINS: origins });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('Access-Control-Allow-Origin'), 'https://xcskilabs.com');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('plan_intake honeypot filled is refused', async () => {
  const { response, requests } = await runExit(planIntakePayload({ website: 'bot' }));
  assert.equal(response.status, 400);
  assert.deepEqual(requests, []);
});

// plan_intake must name its brand: no gravelgod default (a skier filed as GG).
for (const [label, extra] of [
  ['missing', { brand: undefined }],
  ['empty', { brand: '' }],
  ['unknown', { brand: 'nordicgod' }],
  ['not a string', { brand: ['xcskilabs'] }],
]) {
  test(`plan_intake with brand ${label} is a 400 and sends nothing`, async () => {
    const { response, requests } = await runExit(planIntakePayload(extra));
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'Unknown brand' });
    assert.deepEqual(requests, []);
  });
}

test('plan_intake accepts every supported brand, case-insensitive', async () => {
  for (const brand of ['xcskilabs', 'XCSkiLabs', 'roadielabs', 'gravelgod']) {
    const { response, mc } = await runExit(planIntakePayload({ brand }));
    assert.equal(response.status, 200, brand);
    assert.equal(mc.brand, brand.toLowerCase());
  }
});

// Every source: the brand is the site the form was on (Origin). No default.
for (const [site, brand] of [
  ['https://gravelgodcycling.com', 'gravelgod'],
  ['https://www.gravelgodcycling.com', 'gravelgod'],
  ['https://roadielabs.com', 'roadielabs'],
  ['https://www.roadielabs.com', 'roadielabs'],
  ['https://xcskilabs.com', 'xcskilabs'],
  ['https://www.xcskilabs.com', 'xcskilabs'],
]) {
  test(`a lead with no brand from ${site} is filed as ${brand}`, async () => {
    const { response, mc } = await runExit({ source: 'exit_intent', email: 'popup@example.com' }, {
      origin: site,
      envOverrides: { ALLOWED_ORIGINS: `${ALL_ORIGINS},${site}` },
    });
    assert.equal(response.status, 200);
    assert.equal(mc.brand, brand);
  });
}

test('a named brand that matches its site is accepted, case-insensitive', async () => {
  const { response, mc } = await runExit({ source: 'race_quiz', email: 'q@example.com', brand: 'RoadieLabs' });
  assert.equal(response.status, 200);
  assert.equal(mc.brand, 'roadielabs');
});

for (const [label, payload, origin] of [
  ['a Roadie brand sent from gravelgodcycling.com', { brand: 'roadielabs' }, 'https://gravelgodcycling.com'],
  ['a Gravel God brand sent from xcskilabs.com', { brand: 'gravelgod' }, 'https://xcskilabs.com'],
  ['an unknown brand', { brand: 'nordicgod' }, 'https://xcskilabs.com'],
  ['a brand that is not a string', { brand: ['roadielabs'] }, 'https://roadielabs.com'],
]) {
  test(`${label} is a 400 and sends nothing`, async () => {
    const { response, requests } = await runExit(
      { source: 'exit_intent', email: 'popup@example.com', ...payload }, { origin });
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'Unknown brand' });
    assert.deepEqual(requests, []);
  });
}

test('an allowed origin that is no brand\'s site is a 400, not Gravel God', async () => {
  const { response, requests } = await runExit({ source: 'exit_intent', email: 'popup@example.com' }, {
    origin: 'https://staging.example.com',
    envOverrides: { ALLOWED_ORIGINS: `${ALL_ORIGINS},https://staging.example.com` },
  });
  assert.equal(response.status, 400);
  assert.deepEqual(await response.json(), { error: 'Unknown brand' });
  assert.deepEqual(requests, []);
});

test('the fueling calculator (no source field) takes its brand from the site too', async () => {
  const { response, mc } = await runExit({
    email: 'fuel@example.com', weight_lbs: 160, race_slug: 'unbound-200', race_name: 'Unbound 200',
  }, { origin: 'https://roadielabs.com' });
  assert.equal(response.status, 200);
  assert.equal(mc.brand, 'roadielabs');
});

test('no gravelgod default is left in the worker\'s brand routing', () => {
  assert.doesNotMatch(workerSource, /data\.brand \|\| 'gravelgod'/);
  assert.doesNotMatch(workerSource, /String\(data\.brand \|\| /);
});

// No submitted address (or name) in any worker log line, on success or failure.
async function planIntakeLogs(opts) {
  const lines = [];
  const saved = {};
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
    saved[level] = console[level];
    console[level] = (...args) => {
      lines.push(args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a) ?? String(a))).join(' '));
    };
  }
  try {
    const result = await runExit(planIntakePayload(), opts);
    return { ...result, lines: [...lines, ...result.errors] };
  } finally {
    for (const [level, fn] of Object.entries(saved)) console[level] = fn;
  }
}

test('a stored plan_intake logs nothing containing the skier\'s address or name', async () => {
  const { response, lines } = await planIntakeLogs();
  assert.equal(response.status, 200);
  assert.ok(lines.length > 0, 'the success path does log something');
  for (const line of lines) {
    assert.ok(!line.includes('skier@example.com'), line);
    assert.ok(!line.includes('Test Skier'), line);
  }
});

test('a failed plan_intake logs nothing containing the skier\'s address or name', async () => {
  for (const mcStatus of [500, 502]) {
    const { response, lines } = await planIntakeLogs({ mcStatus });
    assert.equal(response.status, 503);
    assert.ok(lines.length > 0, 'the failure path does log something');
    for (const line of lines) {
      assert.ok(!line.includes('skier@example.com'), line);
      assert.ok(!line.includes('Test Skier'), line);
    }
  }
});

// --- Storage-required sources with no Mission Control URL (Devin on #421) ---

const STORAGE_REQUIRED_BODIES = {
  goal_2027: { source: 'goal_2027', email: 'goal@example.com', goal_answers: { outcome_goal: 'Test answer: x' } },
  athlete_review: { source: 'athlete_review', email: 'review@example.com', goal_answers: { proudest: 'Test answer: x' } },
  athlete_exit: exitPayload(),
  plan_debrief: debriefPayload(),
  plan_intake: planIntakePayload(),
};

for (const [source, body] of Object.entries(STORAGE_REQUIRED_BODIES)) {
  test(`${source} with MC_WEBHOOK_URL unset is a 503 and sends nothing`, async () => {
    const { response, requests, errors } = await runExit(body, { envOverrides: { MC_WEBHOOK_URL: '' } });
    assert.equal(response.status, 503);
    assert.deepEqual(await response.json(),
      { error: 'Could not store your answers. Nothing was lost — please try again.' });
    assert.deepEqual(requests, [], 'no alert for answers that were never stored');
    assert.ok(errors.some((e) => e.includes(`${source} answers NOT stored: MC_WEBHOOK_URL is unset`)),
      errors.join('\n'));
  });
}

test('a lead capture with MC_WEBHOOK_URL unset still answers 200', async () => {
  const { response } = await runExit({ source: 'exit_intent', email: 'popup@example.com' },
    { envOverrides: { MC_WEBHOOK_URL: '' } });
  assert.equal(response.status, 200);
});

test('every storage-required source is covered above', () => {
  const m = workerSource.match(/const STORAGE_REQUIRED = \[([^\]]*)\]/);
  const listed = m[1].split(',').map((s) => s.trim().replace(/'/g, '')).filter(Boolean);
  assert.deepEqual(listed.sort(), Object.keys(STORAGE_REQUIRED_BODIES).sort());
});

// --- Lost leads: a Mission Control failure for an ordinary source emails the owner ---

let freshCount = 0;
async function freshWorker() {
  // A fresh module per test, so the alert flood counter starts at zero.
  freshCount += 1;
  const src = `${workerSource}\n// fresh copy ${freshCount}\n`;
  const mod = await import(`data:text/javascript;base64,${Buffer.from(src).toString('base64')}`);
  return mod.default;
}

const leadEnv = {
  ...env,
  MC_WEBHOOK_URL: 'https://mission-control.example.test',
  MC_WEBHOOK_SECRET: 'test-secret',
  RESEND_API_KEY: 'test-resend-key',
  NOTIFICATION_EMAIL: 'coach@example.com',
};

async function runLead(w, payload, { mc = 'ok', envOverrides = {}, now = '2026-11-10T12:00:00Z' } = {}) {
  const originalFetch = globalThis.fetch;
  const originalError = console.error;
  const originalLog = console.log;
  const requests = [];
  const errors = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url: String(url), options, body: JSON.parse(options.body) });
    if (String(url).includes('mission-control')) {
      if (mc === 'timeout') { throw new DOMException('The operation timed out.', 'TimeoutError'); }
      if (mc === 'network') { throw new TypeError('fetch failed'); }
      return new Response(JSON.stringify({ status: 'ok' }), { status: mc === 'ok' ? 200 : mc });
    }
    return new Response(JSON.stringify({ id: 'x' }), { status: 200 });
  };
  console.error = (...args) => { errors.push(args.map(String).join(' ')); };
  console.log = () => {};
  mock.timers.enable({ apis: ['Date'], now: new Date(now) });
  try {
    const response = await w.fetch(intakeRequest(payload), { ...leadEnv, ...envOverrides });
    const alerts = requests.filter((r) => r.url === 'https://api.resend.com/emails');
    const mcReq = requests.find((r) => r.url.endsWith('/webhooks/subscriber'));
    return { response, body: await response.json(), alerts, errors, mcReq };
  } finally {
    mock.timers.reset();
    console.error = originalError;
    console.log = originalLog;
    globalThis.fetch = originalFetch;
  }
}

const prepKitLead = {
  source: 'prep_kit_gate', email: 'rider@example.com', name: 'Rider One',
  race_slug: 'unbound-200', race_name: 'Unbound 200', brand: 'gravelgod',
};

test('MC 500 for an ordinary lead: one alert, and the visitor still gets success', async () => {
  const w = await freshWorker();
  const { response, body, alerts } = await runLead(w, prepKitLead, { mc: 500 });
  assert.equal(response.status, 200);
  assert.equal(body.success, true);
  assert.equal(alerts.length, 1);
  const a = alerts[0].body;
  assert.equal(a.subject, 'Lead not saved: prep_kit_gate');
  assert.match(a.from, /<noreply@gravelgodcycling\.com>$/);
  assert.deepEqual(a.to, ['coach@example.com']);
  for (const want of ['rider@example.com', 'Rider One', 'prep_kit_gate', 'unbound-200', 'gravelgod', '500']) {
    assert.ok(a.text.includes(want), `alert body lacks ${want}`);
  }
});

test('MC timeout for an ordinary lead: alert, visitor success, and the fetch carries a timeout', async () => {
  const w = await freshWorker();
  const { response, alerts, mcReq } = await runLead(w, prepKitLead, { mc: 'timeout' });
  assert.equal(response.status, 200);
  assert.equal(alerts.length, 1);
  assert.ok(alerts[0].body.text.includes('timeout'));
  assert.ok(mcReq.options.signal instanceof AbortSignal);
});

test('MC network error for an ordinary lead: alert', async () => {
  const w = await freshWorker();
  const { response, alerts } = await runLead(w, prepKitLead, { mc: 'network' });
  assert.equal(response.status, 200);
  assert.equal(alerts.length, 1);
});

test('MC ok: no alert', async () => {
  const w = await freshWorker();
  const { response, alerts } = await runLead(w, prepKitLead, { mc: 'ok' });
  assert.equal(response.status, 200);
  assert.equal(alerts.length, 0);
});

test('fueling_calculator failure: no extra alert beyond its usual lead email', async () => {
  const w = await freshWorker();
  const fueling = { email: 'fuel@example.com', weight_lbs: '170', race_slug: 'unbound-200' };
  const { response, alerts } = await runLead(w, fueling, { mc: 500 });
  assert.equal(response.status, 200);
  assert.equal(alerts.length, 1);
  assert.ok(!alerts[0].body.subject.startsWith('Lead not saved'));
});

test('storage-required sources keep their 503 and get no lost-lead alert', async () => {
  const w = await freshWorker();
  const { response, alerts } = await runLead(w, exitPayload(), { mc: 500 });
  assert.equal(response.status, 503);
  assert.ok(alerts.every((a) => !a.body.subject.startsWith('Lead not saved')));
});

test('6 failures in a row: 5 alerts, then one capped line', async () => {
  const w = await freshWorker();
  let alertCount = 0;
  const allErrors = [];
  for (let i = 0; i < 6; i += 1) {
    const { response, alerts, errors } = await runLead(
      w, { ...prepKitLead, email: `rider${i}@example.com` }, { mc: 500, now: '2026-11-10T12:00:00Z' },
    );
    assert.equal(response.status, 200);
    alertCount += alerts.length;
    allErrors.push(...errors);
  }
  assert.equal(alertCount, 5);
  assert.equal(allErrors.filter((e) => e.includes('capped at 5')).length, 1);
});

test('the cap resets after 10 minutes and reports how many were not alerted', async () => {
  const w = await freshWorker();
  for (let i = 0; i < 7; i += 1) {
    await runLead(w, prepKitLead, { mc: 500, now: '2026-11-10T12:00:00Z' });
  }
  const { alerts, errors } = await runLead(w, prepKitLead, { mc: 500, now: '2026-11-10T12:11:00Z' });
  assert.equal(alerts.length, 1);
  assert.ok(errors.some((e) => e.includes('2 more not alerted')));
});

test('no RESEND_API_KEY or NOTIFICATION_EMAIL: skipped quietly, logged once', async () => {
  const w = await freshWorker();
  const first = await runLead(w, prepKitLead, { mc: 500, envOverrides: { NOTIFICATION_EMAIL: '' } });
  const second = await runLead(w, prepKitLead, { mc: 500, envOverrides: { RESEND_API_KEY: '' } });
  assert.equal(first.response.status, 200);
  assert.equal(second.response.status, 200);
  assert.equal(first.alerts.length + second.alerts.length, 0);
  const unset = [...first.errors, ...second.errors].filter((e) => e.includes('is unset'));
  assert.equal(unset.length, 1);
});

test('goal_2027 still hands back its poster_token', async () => {
  const w = await freshWorker();
  const originalFetch = globalThis.fetch;
  const originalLog = console.log;
  globalThis.fetch = async (url) => (String(url).includes('mission-control')
    ? new Response(JSON.stringify({ poster_token: 'tok-123' }), { status: 200 })
    : new Response('{}', { status: 200 }));
  console.log = () => {};
  try {
    const response = await w.fetch(intakeRequest(STORAGE_REQUIRED_BODIES.goal_2027), leadEnv);
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.equal(body.poster_token, 'tok-123');
  } finally {
    globalThis.fetch = originalFetch;
    console.log = originalLog;
  }
});

// --- newsletter_subscribe: a brand's own newsletter list (RL-16, Roadie Labs first) ---

const roadieNewsletter = { source: 'newsletter_subscribe', brand: 'roadielabs', email: 'roadie@example.com' };

test('newsletter_subscribe from roadielabs.com reaches Mission Control as a Roadie lead', async () => {
  const toml = readFileSync(new URL('../workers/fueling-lead-intake/wrangler.toml', import.meta.url), 'utf8');
  const origins = toml.match(/^ALLOWED_ORIGINS = "([^"]+)"/m)[1];
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url: String(url), body: JSON.parse(options.body) });
    return new Response('{}', { status: 200 });
  };
  try {
    const response = await worker.fetch(new Request('https://fueling-lead-intake.example.test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: 'https://roadielabs.com' },
      body: JSON.stringify({ website: '', ...roadieNewsletter }),
    }), { ...exitEnv, ALLOWED_ORIGINS: origins });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('Access-Control-Allow-Origin'), 'https://roadielabs.com');
    const mc = requests.filter((r) => r.url.endsWith('/webhooks/subscriber'));
    assert.equal(mc.length, 1);
    assert.deepEqual(mc[0].body, {
      email: 'roadie@example.com', name: '', brand: 'roadielabs',
      source: 'newsletter_subscribe', race_slug: '', race_name: '',
    });
    assert.equal(requests.some((r) => r.url.includes('resend')), false, 'no alert on success');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// No gravelgod default: a sign-up with no brand has no list to join.
for (const [label, extra] of [
  ['missing', { brand: undefined }],
  ['empty', { brand: '' }],
  ['unknown', { brand: 'roadgod' }],
  ['not a string', { brand: ['roadielabs'] }],
]) {
  test(`newsletter_subscribe with brand ${label} is a 400 and sends nothing`, async () => {
    const { response, requests } = await runExit({ ...roadieNewsletter, ...extra });
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'Unknown brand' });
    assert.deepEqual(requests, []);
  });
}

test('newsletter_subscribe still needs a real email address', async () => {
  for (const email of ['', 'not-an-email', 'x@mailinator.com']) {
    const { response, requests } = await runExit({ ...roadieNewsletter, email });
    assert.equal(response.status, 400, email);
    assert.deepEqual(requests, []);
  }
});

test('newsletter_subscribe honeypot filled is refused', async () => {
  const { response, requests } = await runExit({ ...roadieNewsletter, website: 'bot' });
  assert.equal(response.status, 400);
  assert.deepEqual(requests, []);
});

test('newsletter_subscribe MC 500: the lost-lead alert fires with the Roadie brand', async () => {
  const w = await freshWorker();
  const { response, alerts } = await runLead(w, roadieNewsletter, { mc: 500 });
  assert.equal(response.status, 200);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].body.subject, 'Lead not saved: newsletter_subscribe');
  for (const want of ['roadie@example.com', 'roadielabs', '500']) {
    assert.ok(alerts[0].body.text.includes(want), `alert body lacks ${want}`);
  }
});

// --- planner_result: the page may say "Sent" only when Mission Control did ---

const PLANNER = {
  email: 'rider@riders.test',
  source: 'planner_result',
  brand: 'roadielabs',
  race_slug: 'letape-du-tour',
  race_name: 'Free words the email must not carry',
  request_id: '3f2a9c1e-7a55-4f0b-9a35-0d9b7a1c2e44',
  planner_result: { kind: 'road', finish_time: '5h 12m', avg_speed: '17.3 mph', climb_power: '225 W · 3.13 W/kg' },
};
const PLANNER_ENV = {
  ...env,
  MC_WEBHOOK_URL: 'https://mission-control.example.test',
  MC_WEBHOOK_SECRET: 'test-secret',
};

async function postPlanner(mcReply, payload = PLANNER, workerEnv = PLANNER_ENV, origin = undefined) {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    if (String(url).includes('mission-control')) return mcReply();
    return new Response('{"id":"alert"}', { status: 200 });
  };
  try {
    const response = await worker.fetch(intakeRequest(payload, origin), workerEnv);
    return { response, body: await response.json(), requests };
  } finally {
    globalThis.fetch = originalFetch;
  }
}
const mcJson = (status, body) => () => new Response(JSON.stringify(body), { status });

test('planner_result: 200 sent:true only when Mission Control sent it', async () => {
  const { response, body, requests } = await postPlanner(mcJson(200, { status: 'ok', sent: true }));
  assert.equal(response.status, 200);
  assert.deepEqual(body, { success: true, sent: true });
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'https://mission-control.example.test/webhooks/planner-result');
  assert.equal(requests[0].options.headers.Authorization, 'Bearer test-secret');
  assert.deepEqual(JSON.parse(requests[0].options.body), {
    email: PLANNER.email,
    brand: 'roadielabs',
    race_slug: 'letape-du-tour',
    planner_result: PLANNER.planner_result,
    request_id: PLANNER.request_id,
  });
});

test('planner_result: a 200 that does not say sent is a failure', async () => {
  for (const reply of [mcJson(200, { status: 'ok' }), mcJson(200, { sent: 'true' }), () => new Response('ok', { status: 200 })]) {
    const { response, body } = await postPlanner(reply);
    assert.equal(response.status, 503);
    assert.equal(body.sent, false);
    assert.equal(body.success, undefined);
  }
});

test('planner_result: the address cap has its own message', async () => {
  const { response, body } = await postPlanner(mcJson(429, { detail: 'address cap' }));
  assert.equal(response.status, 429);
  assert.deepEqual(body, { sent: false, error: 'That address has had five today. Try again tomorrow.' });
});

test('planner_result: Mission Control down or broken is a failure and alerts the owner', async () => {
  const alertEnv = { ...PLANNER_ENV, RESEND_API_KEY: 'k', NOTIFICATION_EMAIL: 'owner@owner.test' };
  const lost = [
    () => { throw new Error('down'); }, mcJson(500, {}), mcJson(401, { detail: 'Invalid secret' }),
    () => new Response('upstream unavailable', { status: 503 }), mcJson(503, { detail: 'no Resend key' }),
  ];
  for (const reply of lost) {
    const { response, body, requests } = await postPlanner(reply, PLANNER, alertEnv);
    assert.equal(response.status, 503);
    assert.equal(body.sent, false);
    assert.equal(requests.length, 2);
    assert.match(requests[1].url, /resend/);
  }
});

test('planner_result: not live yet is a failure without an owner alert', async () => {
  const alertEnv = { ...PLANNER_ENV, RESEND_API_KEY: 'k', NOTIFICATION_EMAIL: 'owner@owner.test' };
  const { response, requests } = await postPlanner(mcJson(503, { detail: 'not switched on yet' }), PLANNER, alertEnv);
  assert.equal(response.status, 503);
  assert.equal(requests.length, 1);
});

test('planner_result: a missing or oversized result never reaches Mission Control', async () => {
  for (const planner_result of [undefined, null, 'x', [], { kind: 'road', pad: 'x'.repeat(9000) }]) {
    const { response, body, requests } = await postPlanner(mcJson(200, { sent: true }), { ...PLANNER, planner_result });
    assert.equal(response.status, 400);
    assert.equal(body.sent, false);
    assert.equal(requests.length, 0);
  }
});

test('planner_result: the page must name its own brand', async () => {
  for (const brand of [undefined, 'gravelgod']) {
    const { response, requests } = await postPlanner(
      mcJson(200, { sent: true }), { ...PLANNER, brand }, PLANNER_ENV, 'https://roadielabs.com');
    assert.equal(response.status, 400);
    assert.equal(requests.length, 0);
  }
});

test('planner_result: Mission Control unset is a failure', async () => {
  const { response, body } = await postPlanner(mcJson(200, { sent: true }), PLANNER, env);
  assert.equal(response.status, 503);
  assert.equal(body.sent, false);
});
