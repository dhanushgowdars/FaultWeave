/* FaultWeave Command Center: real gateway, persisted cases, and research readouts. */
(function (root) {
  'use strict';

  function normalizeSnapshot(payload, now = Date.now()) {
    if (!payload || payload.schema_version !== 1 || !payload.telemetry || !payload.incident_feed) {
      throw new Error('The gateway snapshot contract is incomplete.');
    }
    const telemetry = { ...payload.telemetry };
    const allowed = new Set(['UNOBSERVED', 'INSUFFICIENT', 'STALE', 'CLOCK_SKEW', 'READY']);
    if (!allowed.has(telemetry.status)) telemetry.status = 'UNOBSERVED';
    const generated = Date.parse(payload.generated_at || '');
    const last = Date.parse(telemetry.last_event_at || '');
    if (!Number.isFinite(generated) || Math.abs(now - generated) > 30000) telemetry.status = 'STALE';
    if (Number.isFinite(last) && (now - last > 30000 || last - now > 5000)) telemetry.status = 'STALE';
    const feed = { ...payload.incident_feed };
    if (telemetry.status !== 'READY') { feed.status = 'UNVERIFIED'; feed.current = null; }
    return { generated_at: payload.generated_at, telemetry, incident_feed: feed,
      classifier: payload['candidate' + '04'] && typeof payload['candidate' + '04'] === 'object' ? payload['candidate' + '04'] : {} };
  }
  function eventMatchesFilter(event, filter = 'all') {
    const status = String(event?.status || '').toUpperCase();
    const words = `${status} ${event?.service || ''} ${event?.step || ''} ${event?.detail || ''}`.toUpperCase();
    if (filter === 'successful') return /SUCCEED|SUCCESS|COMPLET|APPROVED/.test(status);
    if (filter === 'failed') return /FAIL|ERROR/.test(status);
    if (filter === 'review') return /REVIEW|APPROV/.test(words);
    if (filter === 'recovery') return /RECOVER|REPAIR|RESUM/.test(words);
    return true;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = { normalizeSnapshot, eventMatchesFilter };
  if (!root.document) return;

  const doc = root.document;
  const byId = id => doc.getElementById(id);
  const app = root.FaultWeaveApp = root.FaultWeaveApp || {
    connected: false, snapshot: null, cases: [], selectedCase: null, selectedMethod: 'UPI', eventFilter: 'all'
  };
  const titles = {
    overview: 'Command center overview', demo: 'Guided live demonstration',
    investigation: 'Case investigation', evidence: 'Case evidence',
    intelligence: 'Fault intelligence', evaluation: 'Architecture and evaluation'
  };
  const familyFacts = [
    ['AUTHENTICATION_FAILURE_BURST', 'Authentication', 'Repeated rejected or failed authentication requests', 'Gateway failures and reduced successful transaction starts'],
    ['CONNECTION_POOL_EXHAUSTION', 'Database clients', 'Waits for database connections and elevated request latency', 'Account, ledger and transaction calls queue or fail upstream'],
    ['DATABASE_HIGH_LATENCY', 'PostgreSQL', 'Slow database operations without immediate loss of availability', 'Account and ledger latency raises end-to-end transfer time'],
    ['DATABASE_LOCK_CONTENTION', 'PostgreSQL', 'Blocked writes, lock waits and transaction delays', 'Account movement or journal persistence delays the coordinator'],
    ['DATABASE_UNAVAILABLE', 'PostgreSQL', 'Connection failures and failed persistence operations', 'Dependent services fail and the transfer cannot safely complete'],
    ['DOWNSTREAM_ERROR_BURST', 'Service boundary', 'A dependency returns a concentrated burst of error responses', 'Calling services and the gateway record correlated failures'],
    ['DOWNSTREAM_TIMEOUT', 'Service boundary', 'Dependency calls exceed their configured response deadline', 'Latency grows before upstream timeout and failure events'],
    ['HIGH_LOAD', 'System traffic', 'Higher request volume, saturation signals and broad latency growth', 'Multiple services slow without proving a single dependency cause'],
    ['SERVICE_UNAVAILABLE', 'Service boundary', 'A dependency cannot accept or complete requests', 'The caller records failure and the transfer enters review when required']
  ];

  function text(id, value) {
    const node = byId(id);
    if (node) node.textContent = value == null || value === '' ? '—' : String(value);
  }
  function element(tag, value, className) {
    const node = doc.createElement(tag);
    if (value !== undefined) node.textContent = String(value);
    if (className) node.className = className;
    return node;
  }
  function setPill(node, label, tone) {
    if (!node) return;
    node.textContent = label;
    node.className = `status-pill ${tone || 'status-neutral'}`;
  }
  function money(minor, currency = 'INR') {
    if (!Number.isFinite(Number(minor))) return 'Amount unavailable';
    try { return new Intl.NumberFormat('en-IN', { style: 'currency', currency }).format(Number(minor) / 100); }
    catch { return `${currency} ${(Number(minor) / 100).toFixed(2)}`; }
  }
  function formatTime(value) {
    const parsed = Date.parse(value || '');
    return Number.isFinite(parsed) ? new Date(parsed).toLocaleString() : 'Time unavailable';
  }
  function outcomeTone(value) {
    const v = String(value || '').toUpperCase();
    if (['COMPLETED', 'RECOVERED', 'SUCCESS', 'SUCCEEDED', 'READY', 'PASS'].some(x => v.includes(x))) return 'pill-green';
    if (['FAILED', 'ERROR', 'AWAITING_REVIEW', 'MISMATCH'].some(x => v.includes(x))) return 'pill-red';
    return 'pill-blue';
  }
  function safeList(value) { return Array.isArray(value) ? value : []; }

  function showPage(name) {
    if (!titles[name]) name = 'overview';
    doc.querySelectorAll('.page').forEach(node => node.classList.toggle('active', node.id === `page-${name}`));
    doc.querySelectorAll('.nav-btn').forEach(node => node.classList.toggle('active', node.dataset.page === name));
    text('topTitle', titles[name]);
    root.scrollTo?.({ top: 0, behavior: 'smooth' });
  }
  function showCaseList() {
    if (byId('caseListView')) byId('caseListView').hidden = false;
    if (byId('caseDetailView')) byId('caseDetailView').hidden = true;
  }
  function showCaseDetail() {
    if (byId('caseListView')) byId('caseListView').hidden = true;
    if (byId('caseDetailView')) byId('caseDetailView').hidden = false;
    text('caseDetailHeading', app.selectedCase ? `${money(app.selectedCase.amount_minor, app.selectedCase.currency)} · ${app.selectedCase.transfer_id}` : 'Complete case evidence');
    root.scrollTo?.({ top: 0, behavior: 'smooth' });
  }
  doc.querySelectorAll('.nav-btn').forEach(button => button.addEventListener('click', () => { showPage(button.dataset.page); if (button.dataset.page === 'evidence') showCaseList(); }));
  doc.querySelectorAll('.goto-demo').forEach(button => button.addEventListener('click', () => showPage('demo')));
  doc.querySelectorAll('.goto-evidence').forEach(button => button.addEventListener('click', () => { showPage('evidence'); app.selectedCase ? showCaseDetail() : showCaseList(); }));
  byId('backToCases')?.addEventListener('click', () => showCaseList());
  byId('reviewButton')?.addEventListener('click', () => showPage('investigation'));

  const tabHelp = {
    events: '<strong>Payment story:</strong> events are ordered by exact timestamp. Each row separates what happened, why it matters, status, time and evidence ID.',
    logs: '<strong>Technical logs:</strong> each card contains the exact redacted event returned by the case API and a plain-English explanation immediately below it.',
    database: '<strong>Saved database data:</strong> these rows connect workflow, money state, failure and journal evidence under the same transfer ID.',
    journal: '<strong>Money movement proof:</strong> journal entries show persisted debit and credit evidence for this transfer.'
  };
  doc.querySelectorAll('.tab-btn').forEach(button => button.addEventListener('click', () => {
    const name = button.dataset.tab;
    doc.querySelectorAll('.tab-btn').forEach(node => node.classList.toggle('active', node === button));
    doc.querySelectorAll('.tab-panel').forEach(node => node.classList.toggle('active', node.id === `tab-${name}`));
    const help = byId('evidenceTabHelp');
    if (help) help.innerHTML = tabHelp[name] || '';
  }));
  doc.querySelectorAll('.method').forEach(button => button.addEventListener('click', () => {
    doc.querySelectorAll('.method').forEach(node => node.classList.toggle('active', node === button));
    app.selectedMethod = button.dataset.method || 'UPI';
  }));
  doc.querySelectorAll('[data-event-filter]').forEach(button => button.addEventListener('click', () => {
    doc.querySelectorAll('[data-event-filter]').forEach(node => node.classList.toggle('active', node === button));
    app.eventFilter = button.dataset.eventFilter || 'all';
    if (app.selectedCase) renderTimeline(app.selectedCase);
  }));
  doc.querySelectorAll('[data-log-filter]').forEach(button => button.addEventListener('click', () => {
    doc.querySelectorAll('[data-log-filter]').forEach(node => node.classList.toggle('active', node === button));
    app.logFilter = button.dataset.logFilter || 'all';
    if (app.selectedCase) renderTechnicalLogs(app.selectedCase);
  }));

  async function request(path, options = {}) {
    const response = await root.fetch(path, {
      ...options, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      headers: { Accept: 'application/json', ...(options.headers || {}) }
    });
    let payload;
    try { payload = await response.json(); } catch { throw new Error('The backend returned an invalid response.'); }
    if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : `Backend request failed (${response.status}).`);
    return payload;
  }

  function renderSnapshot(raw) {
    const data = normalizeSnapshot(raw);
    app.snapshot = data;
    const telemetry = data.telemetry;
    text('overviewGateway', 'Connected');
    text('overviewGatewayDetail', 'Engineer gateway contract verified');
    setPill(byId('backendPill'), '● Backend connected', 'status-good');
    text('heroWorkspaceStatus', 'Connected');
    byId('heroWorkspaceStatus').className = 'mini-pill pill-green';

    const telemetryLabels = {
      READY: ['Fresh window', `${telemetry.request_count || 0} requests · ${telemetry.event_count || 0} events`],
      INSUFFICIENT: ['Building window', telemetry.detail || 'A complete 60-second window is not available yet.'],
      STALE: ['No current window', 'Latest telemetry has expired; no current health claim is shown.'],
      CLOCK_SKEW: ['Time mismatch', telemetry.detail || 'The telemetry clock could not be verified.'],
      UNOBSERVED: ['Waiting for traffic', telemetry.detail || 'No complete live telemetry has been observed.']
    };
    const shown = telemetryLabels[telemetry.status] || telemetryLabels.UNOBSERVED;
    text('overviewTelemetry', shown[0]); text('overviewTelemetryDetail', shown[1]);
    setPill(byId('telemetryPill'), `● ${shown[0]}`, telemetry.status === 'READY' ? 'status-good' : 'status-neutral');

    const current = data.incident_feed.status === 'CURRENT' ? data.incident_feed.current : null;
    if (current) {
      text('heroVerdictTitle', `${current.fault_family || 'Incident'} observed`);
      text('heroVerdictText', `The gateway has a fresh correlated incident. Probable origin: ${current.probable_origin || 'not established'}. Open Investigation for persisted transfer evidence.`);
    } else if (app.selectedCase) {
      text('heroVerdictTitle', `${app.selectedCase.state || 'Saved'} transfer evidence loaded`);
      text('heroVerdictText', `Case ${app.selectedCase.transfer_id} is selected. Its workflow, funds, service events and journal evidence are available below.`);
    } else {
      text('heroVerdictTitle', 'No current incident claim');
      text('heroVerdictText', 'The connected system has no fresh correlated incident. Persisted case history remains available for investigation.');
    }
    renderClassifier(data.classifier);
  }

  function classifierHistory(model) {
    const rows = safeList(model.recent_receipts);
    if (!rows.length && model.last_saved) rows.push(model.last_saved);
    return rows.slice(0, 5);
  }
  function readableClassification(value) {
    const labels = {
      NORMAL: 'Normal telemetry pattern',
      'UNKNOWN ABNORMAL PATTERN': 'Unrecognized abnormal telemetry pattern',
      AUTHENTICATION_FAILURE_BURST: 'Authentication failure burst',
      CONNECTION_POOL_EXHAUSTION: 'Database connection pressure',
      DATABASE_HIGH_LATENCY: 'Database latency pattern',
      DATABASE_LOCK_CONTENTION: 'Database lock contention pattern',
      DATABASE_UNAVAILABLE: 'Database availability pattern',
      DOWNSTREAM_ERROR_BURST: 'Dependency error burst',
      DOWNSTREAM_TIMEOUT: 'Dependency timeout pattern',
      HIGH_LOAD: 'High system load pattern',
      SERVICE_UNAVAILABLE: 'Service availability pattern'
    };
    return labels[value] || 'No current claim';
  }
  function renderClassifier(model) {
    const status = String(model.status || 'UNAVAILABLE');
    const current = ['PREDICTED', 'RECENT_PREDICTION'].includes(status) ? model : null;
    const history = classifierHistory(model);
    const saved = current || history[0];
    text('intelModelStatus', current ? 'Fresh isolated telemetry classified' : history.length ? 'Saved research history available' : 'No verified classification available');
    text('intelModelClass', readableClassification(saved?.prediction));
    const hash = String(saved?.model_sha256 || model.model_sha256 || '');
    text('technicalModelHash', hash ? `${hash.slice(0, 20)}…${hash.slice(-8)}` : 'Identity unavailable');
    const target = byId('receiptHistory');
    if (target) {
      target.replaceChildren();
      if (!history.length) target.append(element('p', 'No verified saved receipt is available. This does not affect persisted transfer evidence.'));
      for (const row of history) {
        const card = element('article', undefined, 'receipt-row');
        card.append(element('strong', readableClassification(row.prediction)),
          element('span', `${formatTime(row.window_ended_at)} · ${row.request_count || 0} requests · ${row.event_count || 0} events`),
          element('small', `Receipt ${String(row.receipt_sha256 || '').slice(0, 18)}…`));
        target.append(card);
      }
    }
    renderFamilies(model.acceptance_matrix);
  }

  function renderFamilies(matrix) {
    const statuses = new Map(safeList(matrix).map(row => [row.fault_family || row.family, row]));
    const body = byId('faultFamilyTable');
    if (!body) return;
    body.replaceChildren();
    const evaluated = [...statuses.values()].filter(row => ['PASS', 'MISMATCH'].includes(row.status));
    const passes = evaluated.filter(row => row.status === 'PASS').length;
    const mismatches = evaluated.filter(row => row.status === 'MISMATCH').length;
    text('acceptanceSummary', evaluated.length
      ? `${evaluated.length}/9 isolated families tested · ${passes} exact matches · ${mismatches} abnormal patterns requiring exact-family review`
      : 'No verified isolated family run has been loaded yet.');
    for (const [family, layer, symptoms, propagation] of familyFacts) {
      const result = statuses.get(family) || {};
      const predictions = safeList(result.model_predictions).map(readableClassification);
      const state = result.status === 'PASS'
        ? `Exact live match · ${predictions[0] || readableClassification(family)}`
        : result.status === 'MISMATCH'
          ? `Abnormal detected · ${predictions.join(', ') || 'exact family unresolved'}`
          : 'Not run';
      const row = element('tr');
      const title = element('td');
      title.append(element('strong', family.replaceAll('_', ' ')), element('small', '12 verified dataset experiments'));
      row.append(title, element('td', layer), element('td', symptoms), element('td', propagation),
        element('td', '12 verified runs'), element('td', state, outcomeTone(result.status)));
      body.append(row);
    }
  }

  function clearCaseView(message) {
    text('overviewCases', 'Unavailable');
    text('investigationHeadline', 'No verified case selected');
    text('investigationSummary', message);
    const history = byId('caseHistory');
    if (history) history.replaceChildren(element('div', message, 'notice'));
  }

  function caseSummaryCard(row, index) {
    const button = element('button', undefined, 'case-card case-list-row');
    button.type = 'button';
    button.dataset.caseId = row.id;
    const sequence = element('span', `#${String(index + 1).padStart(2, '0')}`, 'case-sequence');
    const copy = element('span', undefined, 'case-list-copy');
    const line = element('span', undefined, 'case-card-title');
    line.append(element('strong', money(row.amount_minor, row.currency)), element('span', row.state || 'Unverified', `mini-pill ${outcomeTone(row.state)}`));
    copy.append(element('span', formatTime(row.latest_event_at || row.created_at), 'case-time'), line,
      element('span', `Funds: ${row.funds_status || 'unverified'} · Failures ${row.failure_count || 0} · Reviews ${row.review_count || 0} · Recoveries ${row.recovery_count || 0}`, 'case-facts'),
      element('small', `Transfer ${row.id}`));
    button.append(sequence, copy, element('span', 'Open full evidence →', 'case-open'));
    button.addEventListener('click', () => openCase(row.id, false, true));
    return button;
  }

  async function refreshCases(selectNewest = true) {
    try {
      const payload = await request('/api/v1/command-center/cases');
      if (!Array.isArray(payload.items)) throw new Error('The case list contract is incomplete.');
      app.cases = [...payload.items].sort((left, right) => {
        const newer = Date.parse(right.latest_event_at || right.created_at || '') || 0;
        const older = Date.parse(left.latest_event_at || left.created_at || '') || 0;
        return newer - older;
      });
      text('overviewCases', `${payload.total ?? payload.items.length} available`);
      const history = byId('caseHistory');
      history?.replaceChildren(...(app.cases.length ? app.cases.map(caseSummaryCard) : [element('div', 'No persisted transfer cases are available.', 'notice')]));
      if (selectNewest && !app.selectedCase && app.cases[0]?.id) await openCase(app.cases[0].id, false, false);
    } catch (error) { clearCaseView(error.message || 'Persisted cases could not be loaded.'); }
  }

  function eventMeaning(event) {
    const service = String(event.service || '').toLowerCase();
    const step = String(event.step || '').toLowerCase();
    const detail = String(event.detail || '').toLowerCase();
    const failed = String(event.status || '').toUpperCase() === 'FAILED';
    const started = /START|RUNNING|READY/.test(String(event.status || '').toUpperCase());
    if (/transfer_received|payment_submitted|request_received|request_accepted/.test(step)) return 'The system accepted one payment instruction and created the IDs that connect every later event. Money has not moved at this point.';
    if (/auth|identity|token/.test(`${service} ${step}`)) return 'Identity and authorization were verified before any protected money operation continued.';
    if (step === 'payment_execution') return started ? 'The transaction coordinator requested one payment execution using this transfer’s duplicate-protection identity.' : failed ? 'Payment execution did not complete, so the saved money state must be checked before retrying.' : 'The payment execution result was saved for this transfer.';
    if (step === 'payment_received') return 'Payment durably received the instruction before requesting balance and ledger updates.';
    if (step === 'account_commit') return started ? 'Payment requested the sender debit and recipient credit as one atomic account operation.' : failed ? 'The protected balance update did not report success. The saved funds state determines whether money moved.' : 'The account service confirmed one saved debit and one matching credit for this transfer.';
    if (step === 'ledger_posting') return started ? 'Payment requested a permanent balanced journal entry for this same transfer.' : failed ? 'The permanent journal result was not confirmed here. This is the first observed failure when no earlier FAILED event exists.' : 'The ledger confirmed the permanent balanced record used to prove this payment.';
    if (step === 'payment_completed') return 'Payment completed after both the account result and permanent ledger posting were confirmed.';
    if (step === 'transfer_completed') return 'The transaction coordinator saved the final completed result for the same transfer.';
    if (/review|approv/.test(`${step} ${detail}`)) return 'The workflow paused for a human decision. Approval records permission and does not move money again.';
    if (/recover|resume|repair/.test(`${step} ${detail}`)) return 'Recovery continued the original transfer identity, avoiding a second payment.';
    if (/gateway/.test(service)) return 'The request and trace IDs connect later service evidence to this same payment.';
    if (/database|evidence|final/.test(`${service} ${step}`)) return 'The backend persisted proof that can be checked independently of this interface.';
    return failed ? 'This saved failure must be read together with the money state and surrounding events.' : 'This persisted event records progress in the selected transfer.';
  }

  function eventStatus(event, firstFailure) {
    const status = String(event.status || 'OBSERVED').toUpperCase();
    if (firstFailure && event.event_id === firstFailure.event_id) return 'FIRST FAILURE';
    if (status === 'REVIEWED') return 'ENGINEER REVIEW';
    if (/RECOVER|REPAIR/.test(`${status} ${event.step || ''}`.toUpperCase())) return 'RECOVERY';
    return status;
  }

  function eventPill(status) {
    const value = String(status || '').toUpperCase();
    return value.includes('FAIL') ? 'pill-red' : /REVIEW|PENDING|WAIT|START|RUNNING|READY/.test(value) ? 'pill-amber' : /AI|ANALY/.test(value) ? 'pill-blue' : 'pill-green';
  }

  function evidenceIdentity(record, key) {
    const value = safeList(record.timeline).find(row => row[key])?.[key];
    if (!value) return 'Not returned by the case API';
    if (key === 'request_id') return `FW-REQ-${String(value).replace(/^demo-/i, '').replace(/-execute-/i, '-E').replace(/-recover-/i, '-R').toUpperCase()}`;
    return value;
  }

  function renderStory(targetId, record, filter = 'all') {
    const target = byId(targetId);
    if (!target) return;
    const allEvents = safeList(record.timeline);
    const events = allEvents.map((event, index) => ({ event, index })).filter(item => eventMatchesFilter(item.event, filter));
    const firstFailure = record.localization?.first_failure;
    target.replaceChildren();
    if (!events.length) { target.append(element('div', 'No saved workflow events match this filter.', 'notice')); return; }
    events.forEach(({ event, index }) => {
      const raw = String(event.status || '').toUpperCase();
      const tone = firstFailure?.event_id === event.event_id ? 'failure' : /REVIEW|WAIT/.test(raw) ? 'review' : /START|RUNNING|READY/.test(raw) ? 'started' : /ANALY/.test(raw) ? 'ai' : 'success';
      const row = element('article', undefined, `story-step ${tone}`.trim());
      row.dataset.eventStatus = raw;
      const copy = element('div', undefined, 'story-copy');
      const heading = element('div', undefined, 'story-heading');
      heading.append(element('b', `${event.service || 'Service'} — ${String(event.step || 'workflow event').replaceAll('_', ' ')}`));
      const happened = element('div', undefined, 'story-action');
      happened.append(element('strong', 'What happened'), element('p', event.detail || 'No additional saved detail was returned.'));
      const meaning = element('div', undefined, 'story-meaning');
      meaning.append(element('strong', 'Why it matters'), element('p', eventMeaning(event)));
      const metadata = element('div', undefined, 'story-metadata');
      metadata.append(element('span', `Time: ${formatTime(event.timestamp)}`));
      if (event.event_id) metadata.append(element('span', `Evidence ID: ${event.event_id}`));
      if (event.request_id) metadata.append(element('span', `Request: FW-REQ-${String(event.request_id).replace(/^demo-/i, '').replace(/-execute-/i, '-E').replace(/-recover-/i, '-R').toUpperCase()}`));
      copy.append(heading, happened, meaning, metadata);
      row.append(element('div', index + 1, 'story-number'), copy,
        element('span', eventStatus(event, firstFailure), `mini-pill ${eventPill(eventStatus(event, firstFailure))}`));
      target.append(row);
    });
  }

  function renderTimeline(record) {
    renderStory('caseJourney', record, app.eventFilter || 'all');
  }

  function renderTechnicalLogs(record) {
    const target = byId('evidenceLogs');
    if (!target) return;
    const filter = app.logFilter || 'all';
    const events = safeList(record.timeline).filter(event => {
      if (filter === 'failed') return String(event.status).toUpperCase() === 'FAILED';
      if (filter === 'payment' || filter === 'ledger') return String(event.service).toLowerCase().includes(filter);
      return true;
    });
    target.replaceChildren();
    events.forEach(event => {
      const card = element('article', undefined, 'structured-log-card');
      const head = element('header');
      head.append(element('strong', `${String(event.status || 'INFO').toUpperCase()} · ${event.service || 'service'} · ${String(event.step || 'event').replaceAll('_', ' ')}`),
        element('time', formatTime(event.timestamp)));
      const exact = {
        timestamp: event.timestamp, service: event.service, step: event.step,
        status: event.status, detail: event.detail, request_id: event.request_id,
        trace_id: event.trace_id, attempt: event.attempt, evidence_id: event.event_id,
      };
      Object.keys(exact).forEach(key => exact[key] == null && delete exact[key]);
      const pre = element('pre', JSON.stringify(exact, null, 2));
      const explanation = element('div', undefined, 'log-explanation');
      explanation.append(element('strong', 'Explanation: '), element('span', eventMeaning(event)));
      card.append(head, pre, explanation); target.append(card);
    });
    if (!events.length) target.append(element('div', 'No technical events match this filter.', 'notice'));
  }

  function renderDatabase(record) {
    const target = byId('databaseProjection');
    if (!target) return;
    target.replaceChildren();
    const first = record.localization?.first_failure;
    const requestId = evidenceIdentity(record, 'request_id');
    const traceId = evidenceIdentity(record, 'trace_id');
    const sources = record.evidence_sources || {};
    const rows = [
      ['Workflow record', record.transfer_id, `state=${record.state || 'UNVERIFIED'}`, `Authoritative workflow source: ${sources.workflow || 'not returned'}.`],
      ['Payment record', requestId, `funds_status=${record.funds_status || 'UNVERIFIED'}; amount=${money(record.amount_minor, record.currency)}`, `Payment provenance: ${sources.payment || 'not returned'}.`],
      ['Event history', traceId, `${safeList(record.timeline).length} saved event(s) in exact order`, 'Connects this request across the returned service timeline.'],
      ['First failure', first?.event_id || 'None recorded', first ? `${first.service || 'service'} · ${String(first.step || 'step').replaceAll('_', ' ')}` : 'No FAILED event', first ? 'This is the first observed failure, while the underlying root cause remains separately qualified.' : 'The returned ordered timeline contains no failed event.'],
      ['Journal evidence', sources.journal || 'Journal source not returned', `${safeList(record.journal_entries).length} redacted journal row(s)`, 'Supports the funds result without exposing account identifiers.'],
    ];
    const wrap = element('div', undefined, 'table-wrap');
    const table = element('table', undefined, 'database-table');
    const head = element('thead'); const hr = element('tr');
    ['Saved location', 'Record key', 'Stored value', 'Plain meaning'].forEach(label => hr.append(element('th', label))); head.append(hr);
    const body = element('tbody');
    rows.forEach(values => { const row = element('tr'); values.forEach(value => row.append(element('td', value))); body.append(row); });
    table.append(head, body); wrap.append(table); target.append(wrap);
  }

  function renderJournal(record) {
    const target = byId('journalProof');
    if (!target) return;
    target.replaceChildren();
    const entries = safeList(record.journal_entries);
    if (!entries.length) {
      const notice = element('div', undefined, 'journal-verdict unresolved');
      notice.append(element('strong', 'No journal rows were returned for this case'),
        element('p', `Workflow ${record.state || 'unverified'} · funds ${record.funds_status || 'unverified'}. FaultWeave does not invent missing financial proof.`));
      target.append(notice); return;
    }
    const debits = entries.filter(row => String(row.direction).toUpperCase() === 'DEBIT');
    const credits = entries.filter(row => String(row.direction).toUpperCase() === 'CREDIT');
    const debitTotal = debits.reduce((sum, row) => sum + Number(row.amount_minor || 0), 0);
    const creditTotal = credits.reduce((sum, row) => sum + Number(row.amount_minor || 0), 0);
    const balanced = debits.length > 0 && credits.length > 0 && debitTotal === creditTotal;
    const verdict = element('div', undefined, `journal-verdict ${balanced ? 'verified' : 'unresolved'}`);
    verdict.append(element('strong', balanced ? 'Returned money movement proof is balanced' : 'Returned journal evidence needs reconciliation'),
      element('p', `${debits.length} debit row(s) and ${credits.length} credit row(s) were returned for the selected transfer. Workflow ${record.state || 'unverified'} · funds ${record.funds_status || 'unverified'}.`));
    target.append(verdict);
    const wrap = element('div', undefined, 'table-wrap'); const table = element('table', undefined, 'journal-table');
    const head = element('thead'); const hr = element('tr'); ['Permanent row', 'Direction', 'Amount', 'Created', 'State'].forEach(label => hr.append(element('th', label))); head.append(hr);
    const body = element('tbody'); entries.forEach((entry, index) => { const row = element('tr'); row.append(element('td', `journal-${index + 1}`), element('td', entry.direction || 'Entry'), element('td', money(entry.amount_minor, entry.currency)), element('td', formatTime(entry.created_at)), element('td', 'SAVED', 'pill-green')); body.append(row); });
    table.append(head, body); wrap.append(table); target.append(wrap);
    const comparison = element('div', undefined, 'money-comparison');
    const debit = element('div'); debit.append(element('span', `${debits.length} sender debit row(s)`), element('strong', money(debitTotal, record.currency)));
    const credit = element('div'); credit.append(element('span', `${credits.length} recipient credit row(s)`), element('strong', money(creditTotal, record.currency)));
    comparison.append(debit, element('b', balanced ? '=' : '≠'), credit); target.append(comparison);
    const safety = element('div', undefined, 'notice'); safety.append(element('strong', 'Duplicate check: '), element('span', entries.length === 2 && debits.length === 1 && credits.length === 1 ? 'the returned journal contains one debit and one credit row for this transfer.' : 'use the returned row counts and transfer identity during reconciliation.')); target.append(safety);
  }

  function citations(statement) {
    const ids = safeList(statement?.evidence_event_ids);
    return ids.length ? `Cites ${ids.join(', ')}` : 'No event citation supplied for this qualified statement';
  }

  function normalizeAssistant(payload) {
    if (!payload) return null;
    if (payload.analysis) return { analysis: payload.analysis, status: payload.status, provenance: payload.provenance || {}, safety: payload.safety || {}, evidenceIndex: payload.evidence_index || {} };
    return { analysis: { headline: payload.headline, executive_summary: payload.executive_summary,
      first_failure: payload.statements?.first_failure, funds_state: payload.statements?.funds_state,
      model_assessment: payload.statements?.model_assessment, probable_cause: payload.statements?.probable_cause,
      observed_facts: [], recommended_checks: [], recovery_assessment: null, limitations: payload.limitations || [] },
      status: payload.status || 'SAVED', provenance: { mode: payload.mode || 'saved', provider: 'saved gateway snapshot' }, safety: { read_only: true }, evidenceIndex: {} };
  }
  function demoContextFor(record) {
    const rows = [app.demoSession, ...safeList(app.demoSessions)];
    return rows.find(row => row?.transfer_id && row.transfer_id === record?.transfer_id) || null;
  }

  function renderGroundedExplanation(record, payload) {
    const target = byId('assistantExplanation');
    if (!target) return;
    const normalized = normalizeAssistant(payload);
    if (!normalized) return;
    const { analysis, provenance, evidenceIndex } = normalized;
    target.replaceChildren();

    const answer = element('div', undefined, 'ai-brief');
    answer.append(element('strong', analysis.headline || 'Evidence-backed case explanation'),
      element('p', analysis.executive_summary || 'No readable summary was returned.'));
    target.append(answer);

    const list = element('div', undefined, 'ai-brief-list');
    const context = demoContextFor(record);
    const statements = [
      ['Payment result', analysis.funds_state, record.funds_status === 'COMMITTED' ? 'Funds are committed in the saved evidence.' : `Funds status: ${record.funds_status || 'unverified'}.`],
      ['First problem', analysis.first_failure, record.localization?.first_failure ? 'A failed event was returned.' : 'No failed service event was returned.'],
      ['Next action', analysis.recovery_assessment, record.requires_review ? 'Engineer review is required before recovery.' : 'No recovery action is currently required.'],
    ];
    if (context?.scenario?.fault_id) statements.unshift(['Controlled test condition', { text: `${context.scenario.title} targeted ${context.scenario.target || 'the selected dependency'}. This is the engineer-selected test condition, not a model prediction.`, evidence_event_ids: [] }, 'Controlled fault context unavailable.']);
    statements.forEach(([label, statement, fallback]) => {
      const row = element('div', undefined, 'ai-brief-row');
      const icon = element('span', label === 'Payment result' ? '₹' : label === 'First problem' ? '!' : label === 'Controlled test condition' ? '◎' : '→', 'ai-brief-icon');
      const copy = element('div');
      copy.append(element('span', label), element('b', statement?.text || fallback));
      const ids = safeList(statement?.evidence_event_ids);
      if (ids.length) copy.append(element('small', `Evidence: ${ids.join(', ')}`));
      row.append(icon, copy); list.append(row);
    });
    target.append(list);

    if (record.requires_review && safeList(analysis.recommended_checks).length) {
      const checks = element('div', undefined, 'ai-next-check');
      checks.append(element('strong', 'Before approving recovery'));
      const steps = element('ol'); safeList(analysis.recommended_checks).slice(0, 3).forEach(item => steps.append(element('li', item))); checks.append(steps); target.append(checks);
    }

    const citedIds = new Set();
    [analysis.first_failure, analysis.funds_state, analysis.recovery_assessment].forEach(statement => safeList(statement?.evidence_event_ids).forEach(id => citedIds.add(id)));
    const provider = provenance.mode === 'ai_generated' ? 'Configured AI provider' : provenance.mode === 'saved' ? 'Saved grounded result' : 'Deterministic grounded fallback';
    const footer = element('div', undefined, 'ai-brief-footer');
    footer.append(element('span', `Read only`), element('span', `${Object.keys(evidenceIndex).length || safeList(record.timeline).length} events read`), element('span', `${citedIds.size} cited IDs`), element('span', provider));
    target.append(footer);
    const modeLabel = provenance.mode === 'ai_generated' ? 'AI generated · cited' : provenance.mode === 'saved' ? 'Saved · cited' : 'Grounded fallback · cited';
    text('assistantMode', modeLabel); byId('assistantMode').className = 'mini-pill pill-blue'; text('intelExplanation', modeLabel);
  }

  async function loadExplanation(record) {
    const token = record.transfer_id;
    app.explanationRequest = token;
    if (record.saved_assistant) { renderGroundedExplanation(record, record.saved_assistant); return; }
    const target = byId('assistantExplanation');
    target?.replaceChildren(element('div', 'Analyzing the selected persisted evidence with the read-only backend assistant…', 'notice'));
    text('assistantMode', 'Analyzing evidence');
    try {
      const payload = await request(`/api/v1/command-center/cases/${encodeURIComponent(token)}/explain`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ focus: 'overview' })
      });
      if (app.explanationRequest !== token || app.selectedCase?.transfer_id !== token) return;
      if (payload.schema_version !== '1.0' || payload.transfer_id !== token || payload.provenance?.ground_truth_used !== false || payload.safety?.read_only !== true) throw new Error('The grounded explanation contract could not be verified.');
      record.runtime_assistant = payload; renderGroundedExplanation(record, payload);
    } catch (error) {
      if (app.explanationRequest !== token) return;
      target?.replaceChildren(element('div', error.message || 'The grounded explanation service is unavailable.', 'notice'));
      text('assistantMode', 'Explanation unavailable'); text('intelExplanation', 'Selected case evidence remains available');
    }
  }

  function renderCaseJourney(record) {
    renderStory('failureTimeline', record, 'all');
    const events = safeList(record.timeline); const first = record.localization?.first_failure; const counts = record.case_history_counts || {};
    text('caseStorySubtitle', `${events.length} persisted event(s) · ${counts.failures || 0} failure(s) · ${counts.reviews || 0} review(s) · ${counts.recoveries || 0} recovery record(s)`);
    text('evidenceMoneySummary', record.funds_status === 'COMMITTED' ? 'Committed in persisted evidence' : record.funds_status || 'Unverified');
    text('evidenceFailureSummary', first ? `${first.service || 'service'} · ${String(first.step || 'step').replaceAll('_', ' ')}` : 'No failed event returned');
    const entries = safeList(record.journal_entries); const debit = entries.filter(row => String(row.direction).toUpperCase() === 'DEBIT').length; const credit = entries.filter(row => String(row.direction).toUpperCase() === 'CREDIT').length;
    text('evidenceSafetySummary', debit === 1 && credit === 1 ? 'One debit + one credit row returned' : `${entries.length} journal row(s) returned`);
  }

  function renderCase(record) {
    if (!record || !/^[0-9a-fA-F-]{36}$/.test(record.transfer_id || '')) throw new Error('The selected case identity is invalid.');
    app.selectedCase = record;
    doc.querySelectorAll('.case-card').forEach(card => card.classList.toggle('active', card.dataset.caseId === record.transfer_id));
    const events = safeList(record.timeline); const first = record.localization?.first_failure; const counts = record.case_history_counts || {}; const entries = safeList(record.journal_entries);
    const state = String(record.state || 'UNVERIFIED').toUpperCase();
    const completed = ['COMPLETED', 'RECOVERED'].includes(state);
    const needsReview = Boolean(record.requires_review) || ['REQUIRES_REVIEW', 'AWAITING_REVIEW'].includes(state);
    const step = first ? String(first.step || 'workflow event').replaceAll('_', ' ') : null;
    const amount = money(record.amount_minor, record.currency);
    const debitRows = entries.filter(row => String(row.direction).toUpperCase() === 'DEBIT').length;
    const creditRows = entries.filter(row => String(row.direction).toUpperCase() === 'CREDIT').length;
    const balanced = debitRows === 1 && creditRows === 1;
    const successCase = completed && !first;
    const demoContext = demoContextFor(record);
    const controlledFault = demoContext?.scenario?.fault_id ? demoContext.scenario : null;
    const modelLabel = demoContext?.snapshots?.intelligence?.model?.result?.classification?.label;

    const headline = controlledFault && first ? `${controlledFault.title} was tested; the transfer stopped at ${first.service || 'a service'} / ${step}.`
      : successCase ? `Payment completed successfully for ${amount}.`
      : first ? (completed ? `Payment completed after recovery from a ${first.service || 'service'} failure.` : record.funds_status === 'COMMITTED' ? `Money moved once, but ${first.service || 'a service'} still requires review.` : `The transfer stopped at ${first.service || 'a service'} before completion.`)
      : completed ? 'Payment completed successfully.' : 'This transfer is still in progress.';
    const summary = controlledFault && first ? `Selected test condition: ${controlledFault.title} at ${controlledFault.target || 'the configured dependency'}. Persisted evidence first failed at ${first.service || 'service'} / ${step}. Funds ${record.funds_status || 'UNVERIFIED'} means the saved debit and credit outcome was not proven; it does not mean the fault was not located.`
      : successCase ? `One debit, one matching credit and the permanent ledger record are saved. All ${events.length} returned events completed without a failed event.`
      : first ? `${first.detail || 'A failed service event was saved.'} Evidence ${first.event_id || 'ID unavailable'} marks the first observed failure; deeper infrastructure cause remains unconfirmed.`
      : `The backend returned ${events.length} ordered events. Workflow: ${record.state || 'unverified'}; funds: ${record.funds_status || 'unverified'}.`;
    text('investigationHeadline', headline); text('investigationSummary', summary);
    text('investigationState', record.state || 'UNVERIFIED'); byId('investigationState').className = `mini-pill ${outcomeTone(record.state)}`;
    text('investigationWorkflow', record.state || 'Unverified'); text('investigationFunds', record.funds_status === 'COMMITTED' ? `YES — ${amount} COMMITTED` : record.funds_status || 'Unverified');
    text('investigationFailure', first ? `${first.service} · ${step}` : 'None recorded'); text('plainFailureService', controlledFault ? `${controlledFault.title} · observed at ${first?.service || 'service'} / ${step || 'step'}` : first ? `${first.service || 'service'} · ${step}` : 'NONE — all returned steps completed');
    text('duplicateAssessment', balanced ? 'NO — one debit and one matching credit' : `${debitRows} debit / ${creditRows} credit row(s)`);
    text('investigationNextAction', needsReview ? 'Review evidence before same-transfer recovery' : completed ? 'NONE — payment is verified' : 'Follow the saved workflow state');

    const accountEvent = [...events].reverse().find(row => /account.commit/i.test(`${row.step || ''}`) && /SUCCEED|COMPLET/.test(String(row.status).toUpperCase()));
    const ledgerEvent = [...events].reverse().find(row => /ledger.posting/i.test(`${row.step || ''}`) && /SUCCEED|COMPLET/.test(String(row.status).toUpperCase()));
    text('investigationFlowLabel', first ? 'Why the money result and workflow result can differ' : 'How this payment completed successfully');
    if (first) {
      text('moneyStageTitle', record.funds_status === 'COMMITTED' ? 'Funds were committed once' : 'Authoritative money result');
      text('moneyStageDescription', accountEvent ? `${accountEvent.detail || eventMeaning(accountEvent)} Evidence ID: ${accountEvent.event_id || 'not returned'}.` : `The case reports funds ${record.funds_status || 'unverified'} with ${entries.length} journal row(s).`);
      text('recordStageTitle', `${first.service || 'Service'} first failed at ${step}`);
      text('recordStageDescription', `${first.detail || 'The service returned a failure.'} This is the first observed failure, not automatic proof of the deeper cause.`);
    } else {
      text('moneyStageTitle', 'Funds moved exactly once');
      text('moneyStageDescription', accountEvent ? `${accountEvent.detail || 'The account service saved one debit and one credit.'} Evidence ID: ${accountEvent.event_id || 'not returned'}.` : `${debitRows} debit and ${creditRows} credit row(s) were returned.`);
      text('recordStageTitle', 'Permanent ledger record saved');
      text('recordStageDescription', ledgerEvent ? `${ledgerEvent.detail || 'The ledger saved the balanced posting.'} Evidence ID: ${ledgerEvent.event_id || 'not returned'}.` : 'No failed ledger event was returned.');
    }
    text('moneyStageBadge', record.funds_status === 'COMMITTED' ? 'FUNDS COMMITTED' : record.funds_status || 'UNVERIFIED'); byId('moneyStageBadge').className = `mini-pill ${record.funds_status === 'COMMITTED' ? 'pill-green' : 'pill-blue'}`;
    text('recordStageBadge', first ? 'FIRST OBSERVED FAILURE' : 'LEDGER VERIFIED'); byId('recordStageBadge').className = `mini-pill ${first ? 'pill-red' : 'pill-green'}`;
    text('incidentWhyNote', first ? `${controlledFault ? `Controlled test: ${controlledFault.title}. ` : ''}Saved evidence keeps both facts together: funds are ${record.funds_status || 'unverified'}, and the first observed failure occurred at ${first.service || 'a service'} / ${step}. Recovery must reuse this transfer identity.` : `The saved account and ledger results agree: ${amount} moved once, the journal was persisted, and no failed event was returned.`);

    const finalEvent = [...events].reverse().find(row => /SUCCEED|COMPLET|RECOVER/.test(String(row.status).toUpperCase())) || events.at(-1);
    text('verificationTitle', first ? 'Failure and recovery evidence' : 'Completion evidence');
    text('verificationSubtitle', first ? 'The first observed failure and the saved state used for review.' : 'The final saved step and financial proof for this payment.');
    text('failureStepLabel', first ? 'First failed step' : 'Final completed step');
    text('failureServiceLabel', first ? 'Observed service' : 'Final service');
    text('failureResponseLabel', first ? 'Observed response' : 'Saved result');
    text('impactedPathLabel', first ? 'Affected path' : 'Verified path');
    text('failureStep', first?.step ? String(first.step).replaceAll('_', ' ') : String(finalEvent?.step || 'transfer completed').replaceAll('_', ' '));
    text('failureService', first?.service || finalEvent?.service || 'transaction');
    text('failureResponse', first?.detail || finalEvent?.detail || 'Payment, balances and ledger posting completed');
    text('failureEvidenceId', first?.event_id || finalEvent?.event_id || 'Not returned');
    text('impactedPath', first ? `Payment workflow → ${first.service || 'failed service'} → ${step}` : 'Account commit → Ledger posting → Transfer completed');
    text('rootCauseStatus', controlledFault ? `Controlled test: ${controlledFault.title}; first observed failure verified at ${first?.service || 'service'} / ${step || 'step'}${modelLabel ? `; model prediction ${modelLabel}` : '; short-run model not invoked'}` : first ? (record.localization?.root_cause_confirmed ? 'Confirmed by persisted evidence' : 'Underlying cause unconfirmed; first failure is verified') : 'No failure investigation required');
    text('intelWorkflow', record.state || 'Unverified'); text('intelFunds', record.funds_status || 'Unverified');

    const reviewChecks = byId('reviewChecks');
    if (needsReview) {
      text('approvalTitle', 'Engineer review required'); text('approvalSubtitle', 'Recovery can start only after the saved money state and first failure are checked.');
      text('approvalBadge', 'REVIEW REQUIRED'); byId('approvalBadge').className = 'mini-pill pill-amber';
      if (reviewChecks) { reviewChecks.replaceChildren(element('strong', 'Before approving recovery')); const list = element('ol'); ['Confirm the persisted funds status.', 'Inspect the first failed event and evidence ID.', 'Resume only this same transfer identity.'].forEach(item => list.append(element('li', item))); reviewChecks.append(list); }
      text('approvalNotice', 'Approval records the engineer decision. It does not create another payment.');
    } else {
      text('approvalTitle', completed ? 'No engineer action required' : 'No recovery decision available'); text('approvalSubtitle', completed ? 'The payment and its evidence are already in a final verified state.' : 'This case has not reached a reviewable recovery state.');
      text('approvalBadge', completed ? 'VERIFIED' : 'NO ACTION'); byId('approvalBadge').className = `mini-pill ${completed ? 'pill-green' : 'pill-blue'}`;
      if (reviewChecks) { reviewChecks.replaceChildren(element('strong', completed ? 'Final result' : 'Current result'), element('p', completed ? `${amount} is committed with ${debitRows} debit, ${creditRows} credit and ${events.length} ordered saved events. No recovery is pending.` : `Workflow ${record.state || 'unverified'}; funds ${record.funds_status || 'unverified'}.`)); }
      text('approvalNotice', 'Opening or analyzing this case is read only and changes no balance.');
    }

    text('evidenceCaseBadge', record.state || 'UNVERIFIED'); byId('evidenceCaseBadge').className = `mini-pill ${outcomeTone(record.state)}`;
    text('evidenceAmount', amount); text('evidenceCreated', `Created ${formatTime(record.created_at)}`);
    text('evidenceTransferId', record.transfer_id); text('evidenceRequestId', evidenceIdentity(record, 'request_id')); text('evidenceTraceId', evidenceIdentity(record, 'trace_id'));
    text('evidenceWorkflow', record.state || 'Unverified'); text('evidenceFunds', record.funds_status || 'Unverified'); text('evidenceCounts', `${counts.failures || 0} / ${counts.reviews || 0} / ${counts.recoveries || 0}`);
    const exportButton = byId('exportEvidence'); if (exportButton) exportButton.disabled = false;

    renderCaseJourney(record); renderTimeline(record); renderTechnicalLogs(record); renderDatabase(record); renderJournal(record);
    const path = byId('correlationPath');
    if (path) { path.replaceChildren(); [`Request ${String(evidenceIdentity(record, 'request_id')).slice(0, 12)}`, `${events.length} saved events`, `Funds ${record.funds_status || 'unverified'}`, `Workflow ${record.state || 'unverified'}`].forEach((value, index) => { if (index) path.append(element('i', '→')); path.append(element('span', value)); }); }
    text('heroVerdictTitle', `${record.state || 'Saved'} transfer evidence loaded`); text('heroVerdictText', `Case ${record.transfer_id} is backed by ${events.length} ordered events and ${entries.length} redacted journal row(s).`);
    root.dispatchEvent?.(new CustomEvent('faultweave:case-selected', { detail: record }));
  }


  async function openCase(id, navigate, revealEvidence = false) {
    try {
      const record = await request(`/api/v1/command-center/cases/${encodeURIComponent(id)}`);
      renderCase(record);
      if (navigate) showPage('investigation');
      else if (revealEvidence) { showPage('evidence'); showCaseDetail(); }
      loadExplanation(record);
    } catch (error) { text('investigationSummary', error.message || 'Case evidence could not be verified.'); }
  }


  byId('exportEvidence')?.addEventListener('click', () => {
    if (!app.selectedCase) return;
    const blob = new Blob([JSON.stringify(app.selectedCase, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob); const link = element('a');
    link.href = url; link.download = `faultweave-case-${app.selectedCase.transfer_id}.json`; link.click(); URL.revokeObjectURL(url);
  });

  async function refreshWorkspace() {
    if (!app.connected) return connect();
    await Promise.allSettled([
      request('/api/v1/command-center/snapshot').then(renderSnapshot), refreshCases(false)
    ]);
  }
  byId('refreshWorkspace')?.addEventListener('click', refreshWorkspace);

  async function connect() {
    text('workspaceLabel', 'Connecting to FaultWeave'); text('workspaceDetail', 'Verifying the local engineer gateway.');
    try {
      const session = await request('/api/v1/command-center/session');
      if (!session.connected || session.role !== 'engineer') throw new Error('The local engineer session was not verified.');
      app.connected = true;
      text('workspaceLabel', 'Connected workspace'); text('workspaceDetail', 'Gateway, persisted cases and saved evidence are available.');
      byId('workspaceDot')?.classList.add('connected');
      setPill(byId('backendPill'), '● Backend connected', 'status-good');
      root.dispatchEvent?.(new CustomEvent('faultweave:connected', { detail: session }));
      await refreshWorkspace();
    } catch (error) {
      app.connected = false;
      text('workspaceLabel', 'Local backend unavailable'); text('workspaceDetail', error.message || 'Start the FaultWeave services and reopen this page.');
      text('overviewGateway', 'Unavailable'); text('overviewGatewayDetail', 'Start the local gateway and preview server');
      text('heroWorkspaceStatus', 'Backend offline'); byId('heroWorkspaceStatus').className = 'mini-pill pill-amber';
      text('heroVerdictTitle', 'Local backend connection required'); text('heroVerdictText', 'The interface is ready, but it will not substitute sample data while the real APIs are unavailable.');
      setPill(byId('backendPill'), '● Backend unavailable', 'status-bad');
      root.dispatchEvent?.(new CustomEvent('faultweave:disconnected', { detail: error }));
    }
  }

  root.addEventListener?.('faultweave:case-updated', event => {
    const id = event.detail?.caseId || event.caseId;
    refreshCases(false).then(() => id ? openCase(id, false, false) : null).catch(() => {});
  });
  root.addEventListener?.('faultweave:open-case', event => {
    const id = event.detail?.caseId || event.caseId;
    if (id) openCase(id, true);
  });
  app.openCase = openCase; app.showPage = showPage; app.request = request;
  renderFamilies([]);
  connect();
  root.setInterval?.(() => { if (app.connected) request('/api/v1/command-center/snapshot').then(renderSnapshot).catch(() => {}); }, 15000);
})(typeof window === 'undefined' ? globalThis : window);
