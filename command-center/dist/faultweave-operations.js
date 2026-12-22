/* FaultWeave one-click live demonstration. Backend evidence is replayed in saved order. */
const FAULTWEAVE_DEMO_SENDERS = ['Dhanush R S', 'Aditi Sharma', 'Rahul Mehta', 'Priya Nair', 'Arjun Rao', 'Kavya Singh'];
const FAULTWEAVE_DEMO_RECIPIENTS = ['Ananya Rao', 'Vikram Joshi', 'Meera Iyer', 'Rohan Das', 'Nisha Kulkarni', 'Aarav Patel'];
const FAULTWEAVE_DEMO_AMOUNTS = ['10', '25', '49.50', '75', '100', '250', '499', '1000', '1250', '2500'];
const FAULTWEAVE_DEMO_METHODS = ['UPI', 'DEBIT_CARD', 'NET_BANKING'];

function faultweaveRandomDemoPayment(random = Math.random) {
  const pick = values => values[Math.min(values.length - 1, Math.floor(Math.max(0, Math.min(0.999999, Number(random()))) * values.length))];
  let senderName = pick(FAULTWEAVE_DEMO_SENDERS);
  let recipientName = pick(FAULTWEAVE_DEMO_RECIPIENTS);
  if (senderName.split(' ')[0] === recipientName.split(' ')[0]) recipientName = FAULTWEAVE_DEMO_RECIPIENTS[(FAULTWEAVE_DEMO_RECIPIENTS.indexOf(recipientName) + 1) % FAULTWEAVE_DEMO_RECIPIENTS.length];
  return { senderName, recipientName, senderAccount: 'FW-DEMO-001', recipientAccount: '', amount: pick(FAULTWEAVE_DEMO_AMOUNTS), method: pick(FAULTWEAVE_DEMO_METHODS) };
}

if (typeof module !== 'undefined' && module.exports) module.exports = { faultweaveRandomDemoPayment };

(function (root) {
  'use strict';
  if (!root.document) return;
  const doc = root.document;
  const byId = id => doc.getElementById(id);
  if (!byId('guidedAction')) return;
  const endpoint = '/api/v1/demo/sessions';
  const app = root.FaultWeaveApp = root.FaultWeaveApp || {};
  const BASE_NODE_COPY = {
    customer: 'Waiting for a guided run', gateway: 'Request and trace identity', auth: 'Identity and engineer role',
    transaction: 'Protected workflow coordinator', payment: 'Account and ledger orchestration',
    account: 'Atomic debit and credit', ledger: 'Permanent journal record', postgres: 'Workflow and financial proof'
  };
  const delayMs = Number.isFinite(root.FAULTWEAVE_PLAYBACK_MS) ? Math.max(0, root.FAULTWEAVE_PLAYBACK_MS) : 2200;
  let connected = Boolean(app.connected);
  let busy = false;
  let current = null;
  let scenarios = [];
  let controlEventCount = 0;

  function element(tag, value, className) { const node = doc.createElement(tag); if (value !== undefined) node.textContent = String(value); if (className) node.className = className; return node; }
  function wait(ms = delayMs) { if (!ms || typeof root.setTimeout !== 'function') return Promise.resolve(); return new Promise(resolve => root.setTimeout(resolve, ms)); }
  function safeRows(value) { return Array.isArray(value) ? value : []; }
  function notice(value, tone) { const node = byId('guidedNotice'); if (!node) return; node.textContent = value; node.className = `notice ${tone || ''}`.trim(); }
  function narrate(kicker, title, text, progress, tone) {
    if (byId('runNarrationKicker')) byId('runNarrationKicker').textContent = kicker;
    if (byId('runNarrationTitle')) byId('runNarrationTitle').textContent = title;
    if (byId('runNarrationText')) byId('runNarrationText').textContent = text;
    if (byId('runNarrationProgress')) byId('runNarrationProgress').textContent = progress;
    const panel = byId('runNarration'); if (panel) panel.className = `run-narration ${tone || 'ready'}`;
  }
  function statusTone(status) {
    const value = String(status || '').toUpperCase();
    if (['FAILED', 'ERROR', 'BLOCKED', 'REJECTED'].some(x => value.includes(x))) return 'event-bad';
    if (['REVIEW', 'WAIT', 'PENDING', 'STARTED', 'RUNNING', 'READY'].some(x => value.includes(x))) return 'event-waiting';
    if (['SUCCEEDED', 'SUCCESS', 'VERIFIED', 'COMPLETED', 'RECOVERED', 'APPROVED'].some(x => value.includes(x))) return 'event-good';
    return 'event-info';
  }
  function pillTone(status) { const tone = statusTone(status); return tone === 'event-bad' ? 'pill-red' : tone === 'event-waiting' ? 'pill-amber' : tone === 'event-good' ? 'pill-green' : 'pill-blue'; }
  function whyEventMatters(row) {
    const words = `${row.service || ''} ${row.step || ''} ${row.action || ''} ${row.detail || ''}`.toLowerCase();
    const failed = statusTone(row.status) === 'event-bad';
    if (/transfer.received|customer|payment.submitted/.test(words)) return 'The instruction was accepted under one stable transfer identity. This step alone makes no claim that money moved.';
    if (/gateway|request.accepted/.test(words)) return 'The request and trace identifiers connect every later service event to this exact demonstration.';
    if (/auth|identity|token/.test(words)) return 'Identity and authorization were checked before the protected banking workflow continued.';
    if (/payment.execution/.test(words) && /start|request/.test(words)) return 'The coordinator requested one payment execution using the saved transfer identity and duplicate protection.';
    if (/payment.received/.test(words)) return 'Payment durably accepted the instruction before asking the account and ledger services to persist their results.';
    if (/account.commit/.test(words) && /start|request/.test(words)) return 'Payment requested the debit and credit as one protected account operation.';
    if (/ledger.posting/.test(words) && /start|request/.test(words)) return 'The workflow requested the permanent journal record for the same transfer.';
    if (/ledger|journal|posting|financial.record/.test(words)) return failed ? 'This is the earliest returned failure when no earlier failed event exists; permanent financial proof was not confirmed here.' : 'The permanent balanced journal for this transfer was saved or verified.';
    if (/account|debit|credit|fund/.test(words)) return failed ? 'The protected balance operation did not return success; the saved funds status decides whether money moved.' : 'The saved account result is authoritative evidence for the debit and credit outcome.';
    if (/review|approv/.test(words)) return 'The workflow paused at a human decision gate. Approval records permission; it does not create another payment.';
    if (/recover|resume|repair/.test(words)) return 'The approved original transfer continued with the same identity, so recovery did not create a second payment.';
    if (/payment.completed|transfer.completed/.test(words)) return 'The workflow recorded its final result only after the saved balance and journal evidence agreed.';
    return failed ? 'This returned failure must be read with the saved money state and the events immediately around it.' : 'This persisted event records a real step in the selected transfer workflow.';
  }
  async function api(path, payload) {
    const response = await root.fetch(path, { method: payload === undefined ? 'GET' : 'POST', headers: payload === undefined ? { Accept: 'application/json' } : { Accept: 'application/json', 'Content-Type': 'application/json' }, body: payload === undefined ? undefined : JSON.stringify(payload), credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
    let answer; try { answer = await response.json(); } catch { throw new Error('The backend returned an invalid response.'); }
    if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : `Backend action failed (${response.status}).`); return answer;
  }
  function amountMinor() {
    const value = byId('demoAmount').value.trim(); if (!/^\d+(?:\.\d{1,2})?$/.test(value)) throw new Error('Enter an INR amount with at most two decimal places.');
    const [whole, fraction = ''] = value.split('.'); const minor = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
    if (!Number.isSafeInteger(minor) || minor <= 0 || minor > 100000000) throw new Error('Amount must be between ₹0.01 and ₹10,00,000.'); return minor;
  }
  function selectedScenario() { return scenarios.find(row => row.scenario_id === byId('demoScenario').value); }
  function setSelectedMethod(method) { app.selectedMethod = method; doc.querySelectorAll('.method').forEach(node => node.classList.toggle('active', node.dataset.method === method)); }
  function evidenceFrom(session) { const snapshots = session?.snapshots || {}; return snapshots.evidence_after_recovery || snapshots.latest_evidence || snapshots.evidence_after_execution || null; }
  function setFormLocked(locked) { ['demoSenderName', 'demoRecipientName', 'demoRecipientAccount', 'demoAmount', 'demoScenario'].forEach(id => { const node = byId(id); if (node) node.disabled = locked; }); doc.querySelectorAll('.method').forEach(node => { node.disabled = locked; }); if (byId('randomizeDemo')) byId('randomizeDemo').disabled = locked; }
  function isTerminalSession(session) { return Boolean(session && ['RECOVERED', 'COMPLETED'].includes(session.state)); }

  function topologyNodes() { return Array.from(doc.querySelectorAll('.topo-node')); }
  function topologyEdges() { return Array.from(doc.querySelectorAll('.topo-edge')); }
  function resetTopology() {
    topologyNodes().forEach(node => { node.classList.remove('active', 'success', 'failed', 'waiting', 'recovered'); const detail = node.querySelector?.('small'); if (detail) detail.textContent = BASE_NODE_COPY[node.dataset.service] || 'Waiting for evidence'; });
    topologyEdges().forEach(edge => edge.classList.remove('active', 'success', 'failed', 'waiting', 'recovered'));
  }
  function nodeFor(service) { return topologyNodes().find(node => node.dataset.service === service); }
  function syncEdges() { topologyEdges().forEach(edge => { edge.classList.remove('active', 'success', 'failed', 'waiting', 'recovered'); const target = nodeFor(edge.dataset.to); if (!target) return; for (const tone of ['failed', 'waiting', 'recovered', 'success', 'active']) if (target.classList.contains(tone)) { edge.classList.add(tone); break; } }); }
  function setNode(service, tone, detail) { const node = nodeFor(service); if (!node) return; node.classList.remove('active', 'success', 'failed', 'waiting', 'recovered'); if (tone) node.classList.add(tone); const copy = node.querySelector?.('small'); if (copy && detail) copy.textContent = detail; syncEdges(); }
  function serviceFor(row) {
    const words = `${row?.service || ''} ${row?.step || ''} ${row?.action || ''}`.toLowerCase();
    if (/postgres|database|evidence.final/.test(words)) return 'postgres'; if (/ledger|journal|posting|financial.record/.test(words)) return 'ledger';
    if (/account|debit|credit|fund/.test(words)) return 'account'; if (/payment/.test(words)) return 'payment';
    if (/transaction|transfer|workflow|review|recover|approv/.test(words)) return 'transaction'; if (/auth|identity|token/.test(words)) return 'auth';
    if (/gateway|request/.test(words)) return 'gateway'; if (/customer|submit/.test(words)) return 'customer'; return 'transaction';
  }
  function toneForRow(row) { const tone = statusTone(row?.status); return tone === 'event-bad' ? 'failed' : tone === 'event-waiting' ? 'waiting' : tone === 'event-good' ? 'success' : 'active'; }
  async function animateControlStage(service, title, text) {
    setNode(service, 'active', title); narrate('VERIFIED WORKFLOW STEP', title, text, 'RUNNING', 'active');
    await wait(delayMs); setNode(service, 'success', title); appendControlEvent(service, title, text);
  }

  function clearFeed(message) { const feed = byId('liveFeed'); feed.replaceChildren(); controlEventCount = 0; byId('eventCount').textContent = '0 steps'; if (message) feed.append(element('div', message, 'notice')); }
  function publicRunId(value) { const token = String(value || '').replace(/^demo-/i, '').replace(/-(?:execute|recover)-\d+$/i, ''); return token ? `FW-RUN-${token.toUpperCase()}` : 'FW-RUN-PENDING'; }
  function publicRequestId(value) { const token = String(value || '').replace(/^demo-/i, '').replace(/-execute-/i, '-E').replace(/-recover-/i, '-R'); return token ? `FW-REQ-${token.toUpperCase()}` : null; }
  function eventMetadata(row) { return [['request', publicRequestId(row.request_id)], ['trace', row.trace_id], ['transfer', row.transfer_id], ['evidence', row.event_id]].filter(([, value]) => value); }
  function displayService(row) { const service = serviceFor(row); return ({ customer:'Customer', gateway:'API Gateway', auth:'Authentication', transaction:'Transaction', payment:'Payment', account:'Account', ledger:'Ledger', postgres:'PostgreSQL' })[service] || row.service || 'Workflow'; }
  function buildEvent(row, index) {
    const item = element('article', undefined, `feed-event ${statusTone(row.status)}`); const marker = element('span', index + 1, 'feed-marker');
    const service = element('div', undefined, 'feed-service'); service.append(element('b', displayService(row)), element('small', row.timestamp ? new Date(row.timestamp).toLocaleString() : 'Verified during this run'));
    const copy = element('div', undefined, 'feed-copy'); copy.append(element('strong', String(row.step || row.action || 'workflow event').replaceAll('_', ' ')));
    const happened = element('div', undefined, 'event-explanation'); happened.append(element('b', 'What happened: '), element('span', row.detail || 'No saved detail was returned.'));
    const meaning = element('div', undefined, 'feed-meaning'); meaning.append(element('b', 'Why it matters: '), element('span', whyEventMatters(row))); copy.append(happened, meaning);
    const metadata = eventMetadata(row); if (metadata.length) { const ids = element('div', undefined, 'feed-evidence'); metadata.forEach(([label, value]) => ids.append(element('span', `${label}: ${value}`, 'evidence-chip'))); copy.append(ids); }
    const result = element('span', row.status || 'OBSERVED', `mini-pill ${pillTone(row.status)} feed-result`); item.append(marker, service, copy, result); return item;
  }
  function appendControlEvent(service, title, detail) {
    const row = { service, step: title, status: 'VERIFIED', detail, timestamp: new Date().toISOString(), control_step: true };
    const feed = byId('liveFeed'); if (feed.querySelector?.('.notice')) feed.replaceChildren();
    feed.append(buildEvent(row, controlEventCount)); controlEventCount += 1; byId('eventCount').textContent = `${controlEventCount} verified step${controlEventCount === 1 ? '' : 's'}`;
  }
  function rowsFrom(session) { const evidenceRows = safeRows(evidenceFrom(session)?.timeline); return evidenceRows.length ? evidenceRows : safeRows(session?.events); }
  function renderEvents(session) { const feed = byId('liveFeed'); const rows = rowsFrom(session); feed.replaceChildren(); byId('eventCount').textContent = `${rows.length} event${rows.length === 1 ? '' : 's'}`; if (!rows.length) { feed.append(element('div', 'The saved session contains no persisted workflow events.', 'notice')); return; } rows.forEach((row, index) => feed.append(buildEvent(row, index))); }
  async function replayEvidence(session, preserveSetup = false) {
    const rows = rowsFrom(session); const feed = byId('liveFeed'); if (!preserveSetup) { feed.replaceChildren(); controlEventCount = 0; } const total = controlEventCount + rows.length; byId('eventCount').textContent = `${controlEventCount} of ${total} steps`;
    if (!rows.length) { clearFeed('The backend returned no persisted workflow events for this session.'); return; }
    for (let index = 0; index < rows.length; index += 1) {
      const row = rows[index]; const service = serviceFor(row); const label = String(row.step || row.action || 'workflow event').replaceAll('_', ' ');
      const ordinal = controlEventCount + index + 1;
      setNode(service, 'active', `${label} · ${row.status || 'observed'}`); narrate(`SAVED EVENT ${index + 1} OF ${rows.length}`, label, whyEventMatters(row), `${ordinal}/${total}`, 'active'); await wait(Math.min(delayMs, 500));
      setNode(service, toneForRow(row), `${label} · ${row.status || 'observed'}`); feed.append(buildEvent(row, ordinal - 1)); byId('eventCount').textContent = `${ordinal} of ${total} steps`; await wait(delayMs);
    }
  }

  function renderScenario() {
    const selected = selectedScenario(); const focus = byId('scenarioFocus'); focus?.classList.remove('controlled', 'blind');
    if (!selected && byId('demoScenario').value === 'BLIND_RANDOM') { focus?.classList.add('blind'); byId('scenarioIcon').textContent = '?'; byId('scenarioTitle').textContent = 'Sealed random challenge'; byId('scenarioDescription').textContent = 'The backend commits to an accepted scenario before the workload. Its identity stays sealed until evidence analysis is complete.'; byId('scenarioTarget').textContent = 'Hidden until verified reveal'; byId('scenarioEvidence').textContent = 'Workload window, saved case, commitment and comparison'; byId('scenarioBadge').textContent = 'Research workflow'; return; }
    if (selected?.fault_id) focus?.classList.add('controlled'); byId('scenarioIcon').textContent = selected?.fault_id ? '!' : '✓'; byId('scenarioTitle').textContent = selected?.title || 'Select a backend scenario'; byId('scenarioDescription').textContent = selected?.summary || 'Scenario details are supplied by the real gateway.'; byId('scenarioTarget').textContent = selected?.target || (selected?.fault_id ? 'Backend-defined dependency' : 'No fault target'); byId('scenarioEvidence').textContent = selected ? `${selected.expected_step || 'complete transfer'} · expected funds ${selected.expected_funds_status || 'verified by evidence'}` : 'Saved service timeline'; byId('scenarioBadge').textContent = selected?.fault_id ? 'Controlled fault' : 'Normal transfer';
  }
  async function updateIntegrity(session) {
    const target = byId('runIntegrity'); if (!target || !session) return;
    if (!root.crypto?.subtle || typeof TextEncoder === 'undefined') { target.textContent = 'SHA-256 unavailable in this browser'; return; }
    const evidence = evidenceFrom(session); const canonical = JSON.stringify({ session: session.session_id, transfer: session.transfer_id || null, state: evidence?.state || session.state, funds: evidence?.funds_status || null, evidence_ids: safeRows(evidence?.timeline).map(row => row.event_id).filter(Boolean) });
    const bytes = await root.crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical));
    target.textContent = Array.from(new Uint8Array(bytes), value => value.toString(16).padStart(2, '0')).join('');
  }
  function renderOutputs(session) {
    const evidence = evidenceFrom(session); const firstFailure = safeRows(evidence?.timeline).find(row => statusTone(row.status) === 'event-bad');
    const modelLabel = session?.snapshots?.intelligence?.model?.result?.classification?.label;
    const selectedFault = session?.scenario?.fault_id ? session.scenario.title : null;
    byId('liveBadge').textContent = session.state || 'SAVED'; byId('liveStatusTitle').textContent = session.scenario?.title || (session.mode === 'BLIND_RANDOM' ? 'Sealed challenge' : 'Saved workflow');
    byId('liveStatusText').textContent = `${publicRunId(session.session_id)} · ${session.state || 'unverified'}${session.transfer_id ? ` · transfer ${session.transfer_id}` : ''}${evidence?.funds_status ? ` · funds ${evidence.funds_status}` : ''}`;
    byId('outputState').textContent = evidence?.state || session.state || 'UNVERIFIED'; byId('outputFunds').textContent = evidence?.funds_status || 'NOT DETERMINED';
    byId('outputOrigin').textContent = firstFailure ? `${firstFailure.service || 'service'} · ${String(firstFailure.step || 'step').replaceAll('_', ' ')}` : 'NO FAILED EVENT RETURNED';
    byId('outputAI').textContent = modelLabel ? `MODEL: ${modelLabel}` : selectedFault ? `CONTROLLED TEST: ${selectedFault}` : 'NO CONTROLLED FAULT; SHORT RUN MODEL NOT INVOKED';
    byId('reviewButton').disabled = !session.transfer_id; updateIntegrity(session).catch(() => {});
  }
  function setPrimaryAction() {
    const button = byId('guidedAction'); const decision = byId('decisionControls'); const decisionButton = byId('decisionAction'); decision.hidden = true; decisionButton.disabled = true;
    if (byId('newWorkflow')) byId('newWorkflow').disabled = busy || !connected;
    if (!connected) { button.textContent = 'Waiting for local backend'; button.disabled = true; button.dataset.action = 'wait'; return; }
    if (busy) { button.textContent = 'Running real workflow…'; button.disabled = true; button.dataset.action = 'running'; return; }
    if (current?.state === 'AWAITING_REVIEW') { button.textContent = 'Open investigation and approval'; button.disabled = false; button.dataset.action = 'investigate'; decision.hidden = false; decisionButton.disabled = false; decisionButton.textContent = 'Approve same-transfer recovery'; return; }
    if (current?.state === 'APPROVED') { button.textContent = 'Open approved investigation'; button.disabled = false; button.dataset.action = 'investigate'; decision.hidden = false; decisionButton.disabled = false; decisionButton.textContent = 'Recover same transfer and verify'; return; }
    if (isTerminalSession(current)) { button.textContent = 'Open complete case evidence'; button.disabled = false; button.dataset.action = 'evidence'; return; }
    button.textContent = 'Run guided live workflow'; button.disabled = false; button.dataset.action = 'run';
  }
  function renderSession(session, options = {}) {
    if (!session || !/^demo-[a-zA-Z0-9]+$/.test(session.session_id || '')) throw new Error('The backend returned an invalid saved session identity.'); current = session; app.demoSession = session;
    const scenarioId = session.scenario?.scenario_id; if (scenarioId && Array.from(byId('demoScenario').children || []).some(option => option.value === scenarioId)) byId('demoScenario').value = scenarioId;
    renderScenario(); setFormLocked(!isTerminalSession(session)); if (!options.preserveFeed) renderEvents(session); renderOutputs(session);
    if (evidenceFrom(session)) setNode('postgres', 'success', 'Case evidence persisted and verified');
    setPrimaryAction();
    if (session.analysis_status === 'READY') { const needsReview = session.state === 'AWAITING_REVIEW'; narrate(needsReview ? 'ENGINEER REVIEW REQUIRED' : 'WORKFLOW VERIFIED', needsReview ? 'The backend stopped safely at the approval gate.' : 'The transfer and persisted evidence are complete.', needsReview ? 'Open Investigation to inspect the first failure, money state, and grounded explanation before approving recovery.' : 'Open the complete case to inspect the ordered story, technical logs, database rows, and money proof.', needsReview ? 'REVIEW' : 'COMPLETE', needsReview ? 'waiting' : 'success'); }
  }
  function resetTerminalDraft() {
    if (!isTerminalSession(current)) return; current = null; app.demoSession = null; resetTopology(); clearFeed('Run the guided workflow to see each persisted event appear in exact order.'); byId('liveBadge').textContent = 'Ready'; setPrimaryAction(); narrate('READY FOR ONE-CLICK DEMONSTRATION', 'Configure the payment and choose a scenario.', 'One click runs the real workflow. Each returned backend event will appear below in exact saved order.', 'READY', 'ready'); notice('New payment details are ready. No backend action has run for this new demonstration.', '');
  }
  function startNewWorkflow() {
    if (busy) return;
    current = null; app.demoSession = null; setFormLocked(false); resetTopology(); clearFeed('Run a workflow to watch every verified setup step and saved service event appear in order.');
    byId('liveBadge').textContent = 'Ready'; byId('outputState').textContent = 'NOT STARTED'; byId('outputFunds').textContent = 'NOT DETERMINED'; byId('outputOrigin').textContent = 'NONE SELECTED'; byId('outputAI').textContent = 'NO CONTROLLED FAULT'; byId('runIntegrity').textContent = 'AVAILABLE AFTER A VERIFIED RUN';
    byId('reviewButton').disabled = true; setPrimaryAction(); narrate('READY FOR A NEW WORKFLOW', 'Choose a scenario and run another verified transfer.', 'The previous case remains saved in Case evidence. This reset changes only the live demonstration workspace.', 'READY', 'ready'); notice('Ready for a new workflow. The previous run remains saved for inspection.', '');
  }
  function randomizePayment() {
    if (current && !isTerminalSession(current)) { notice('Finish or inspect the current saved session before creating another payment.', 'error'); return; } resetTerminalDraft(); const payment = faultweaveRandomDemoPayment();
    byId('demoSenderName').value = payment.senderName; byId('demoRecipientName').value = payment.recipientName; byId('demoSenderAccount').value = payment.senderAccount; byId('demoRecipientAccount').value = payment.recipientAccount; byId('demoAmount').value = payment.amount; setSelectedMethod(payment.method);
    const methodLabel = { UPI: 'UPI', DEBIT_CARD: 'Debit card', NET_BANKING: 'Net banking' }[payment.method] || payment.method; notice(`Random demo payment prepared: ${payment.senderName} to ${payment.recipientName} · ₹${payment.amount} · ${methodLabel}. Nothing has been submitted.`, '');
  }
  function createPayload() {
    const selection = byId('demoScenario').value; if (!selection) throw new Error('Select a backend scenario.'); const destination = byId('demoRecipientAccount').value.trim();
    const payload = { mode: selection === 'BLIND_RANDOM' ? 'BLIND_RANDOM' : 'CONTROLLED', scenario_id: selection === 'BLIND_RANDOM' ? null : selection, source_account_number: byId('demoSenderAccount').value.trim(), amount_minor: amountMinor(), currency: 'INR', sender_name: byId('demoSenderName').value.trim() || 'Command Center sender', recipient_name: byId('demoRecipientName').value.trim() || 'Command Center recipient', payment_channel: app.selectedMethod || 'UPI', purpose: 'FaultWeave guided local demonstration' };
    if (destination) payload.destination_account_number = destination; return payload;
  }
  async function runGuidedWorkflow() {
    if (busy || !connected) return; let payload; try { payload = createPayload(); } catch (error) { notice(error.message, 'error'); return; }
    const selected = selectedScenario(); const controlledFault = Boolean(selected?.fault_id); const blind = payload.mode === 'BLIND_RANDOM';
    if ((controlledFault || blind) && !root.confirm(`Run this isolated ${blind ? 'sealed challenge' : 'controlled fault'} from preparation through saved evidence analysis? Recovery will still require a separate engineer approval.`)) return;
    busy = true; current = null; setFormLocked(true); setPrimaryAction(); resetTopology(); clearFeed(); byId('liveBadge').textContent = 'RUNNING'; notice('One guided run is active. The payment executes once; returned evidence will be replayed below in saved order.', '');
    try {
      await animateControlStage('customer', 'Payment instruction configured', 'The customer details and selected scenario are ready for one isolated backend session.');
      setNode('gateway', 'active', 'Creating protected demonstration session'); narrate('REAL BACKEND WORKFLOW', 'API Gateway is creating the protected session.', 'The request is sent to the scoped demonstration API with one source account and one transfer amount.', 'CONNECTING', 'active');
      let answer = await api(endpoint, payload); current = answer.session || answer; app.demoSession = current; setNode('gateway', 'success', `${publicRunId(current.session_id)} created`); appendControlEvent('gateway', 'Run identity created', 'The gateway created a scoped run identity and saved the requested payment configuration.');
      await animateControlStage('auth', 'Engineer session verified', 'The local gateway accepted the authenticated engineer session for this isolated demonstration.'); await animateControlStage('transaction', 'Protected workflow prepared', 'The backend saved the session identity before any transfer or controlled fault action.');
      if (current.mode === 'BLIND_RANDOM') { setNode('transaction', 'active', 'Running sealed challenge workload'); narrate('SEALED RESEARCH CHALLENGE', 'The committed scenario workload is running.', 'The scenario remains hidden until the saved evidence is analyzed and revealed.', 'RUNNING', 'active'); answer = await api(`${endpoint}/${current.session_id}/run`, {}); }
      else {
        if (current.scenario?.fault_id) { narrate('ISOLATED FAULT CONTROL', 'Enabling the selected session-scoped fault.', 'Only this prepared demonstration session is armed. Recovery remains behind engineer approval.', 'ARMING', 'waiting'); answer = await api(`${endpoint}/${current.session_id}/arm`, {}); current = answer.session || answer; const targetText = String(current.scenario?.target || '').toLowerCase(); const target = ['ledger', 'account', 'payment', 'transaction', 'auth', 'gateway'].find(name => targetText.includes(name)) || 'payment'; setNode(target, 'waiting', 'Selected isolated fault armed'); await wait(delayMs); }
        narrate('REAL BACKEND WORKFLOW', 'Executing the payment exactly once.', 'The transaction coordinator now runs the selected transfer and persists the service evidence.', 'EXECUTING', 'active'); answer = await api(`${endpoint}/${current.session_id}/execute`, {});
      }
      current = answer.session || answer; app.demoSession = current; await replayEvidence(current, true);
      narrate('EVIDENCE ANALYSIS', 'Building the grounded investigation.', 'FaultWeave is reading the saved timeline and persisted money state for this exact transfer.', 'ANALYZING', 'active'); answer = await api(`${endpoint}/${current.session_id}/analyze`, {}); current = answer.session || answer;
      if (current.mode === 'BLIND_RANDOM' && !current.challenge?.revealed_at) { narrate('SEALED SCENARIO', 'Revealing and verifying the committed scenario.', 'The reveal is compared with the pre-run commitment after evidence analysis.', 'VERIFYING', 'active'); answer = await api(`${endpoint}/${current.session_id}/reveal`, {}); current = answer.session || answer; }
      app.demoSession = current; renderSession(current, { preserveFeed: true });
      if (current.transfer_id) root.dispatchEvent?.(new CustomEvent('faultweave:case-updated', { detail: { caseId: current.transfer_id } }));
      await listSessions(false).catch(() => []);
      notice(current.state === 'AWAITING_REVIEW' ? 'The real workflow stopped safely at engineer review. Inspect the investigation before approval.' : 'The guided workflow completed. Every visible event came from the saved backend session.', '');
    } catch (error) { narrate('RUN INTERRUPTED', 'The backend did not complete this guided run.', error.message || 'The action failed.', 'STOPPED', 'failure'); notice(`${error.message || 'The action failed.'} Any saved session will be reloaded before another run.`, 'error'); if (current?.session_id) await loadSession(current.session_id).catch(() => {}); }
    finally { busy = false; setFormLocked(current && !isTerminalSession(current)); setPrimaryAction(); }
  }
  async function listSessions(loadLatest) { const answer = await api(endpoint + '?limit=25'); const rows = safeRows(answer.items).filter(row => /^demo-[a-zA-Z0-9]+$/.test(row.session_id || '')); app.demoSessions = rows; if (loadLatest && rows[0]?.session_id) await loadSession(rows[0].session_id, true); return rows; }
  async function loadSession(id, replay = false) { if (!/^demo-[a-zA-Z0-9]+$/.test(id || '')) throw new Error('The saved session ID is invalid.'); const session = await api(`${endpoint}/${id}`); if (replay) { resetTopology(); await replayEvidence(session); renderSession(session, { preserveFeed: true }); } else renderSession(session); }
  async function initialize() {
    if (busy) return;
    try { const session = await api('/api/v1/command-center/session'); if (!session.connected) throw new Error('The local engineer session is unavailable.'); connected = true; const answer = await api('/api/v1/demo/scenarios'); scenarios = safeRows(answer.items); const select = byId('demoScenario'); select.replaceChildren(); scenarios.forEach(row => { const option = element('option', row.title || row.scenario_id); option.value = row.scenario_id; if (row.recommended && !select.value) option.selected = true; select.append(option); }); const blind = element('option', 'Sealed random challenge'); blind.value = 'BLIND_RANDOM'; select.append(blind); renderScenario(); setPrimaryAction(); setFormLocked(false); await listSessions(false).catch(() => []); setPrimaryAction(); narrate('READY FOR ONE-CLICK DEMONSTRATION', 'Configure the payment and choose a scenario.', 'One click runs the real workflow. Each returned backend event will appear below in exact saved order.', 'READY', 'ready'); notice('Ready. One click prepares the session, runs the selected workflow once, replays its saved evidence, and builds the investigation.', ''); }
    catch (error) { connected = false; setPrimaryAction(); notice(error.message || 'The real workflow controls are unavailable.', 'error'); }
  }
  function openInvestigation() { if (current?.transfer_id) { root.dispatchEvent?.(new CustomEvent('faultweave:open-case', { detail: { caseId: current.transfer_id } })); app.showPage?.('investigation'); } }
  function openEvidence() { if (current?.transfer_id) { root.dispatchEvent?.(new CustomEvent('faultweave:open-case', { detail: { caseId: current.transfer_id } })); app.showPage?.('evidence'); } }
  async function mutateReviewed(command, payload, confirmation) {
    if (!current || busy || !root.confirm(confirmation)) return; busy = true; setPrimaryAction();
    try { const answer = await api(`${endpoint}/${current.session_id}/${command}`, payload); current = answer.session || answer; if (command === 'recover') { resetTopology(); await replayEvidence(current); } renderSession(current, { preserveFeed: command === 'recover' }); }
    catch (error) { notice(error.message || 'The reviewed action failed.', 'error'); } finally { busy = false; setPrimaryAction(); }
  }
  byId('demoScenario').addEventListener('change', () => { resetTerminalDraft(); renderScenario(); });
  byId('randomizeDemo').addEventListener('click', randomizePayment);
  byId('newWorkflow').addEventListener('click', startNewWorkflow);
  byId('guidedAction').addEventListener('click', () => { if (busy) return; if (current?.state === 'AWAITING_REVIEW' || current?.state === 'APPROVED') return openInvestigation(); if (isTerminalSession(current)) return openEvidence(); runGuidedWorkflow(); });
  byId('loadLatestSession').addEventListener('click', async () => { if (busy || !connected) return; busy = true; setPrimaryAction(); try { const rows = await listSessions(true); if (!rows.length) notice('No saved workflow session exists yet.', ''); } catch (error) { notice(error.message || 'Saved sessions could not be loaded.', 'error'); } finally { busy = false; setPrimaryAction(); } });
  byId('reviewButton').addEventListener('click', openInvestigation);
  byId('decisionAction').addEventListener('click', () => { if (!current) return; if (current.state === 'APPROVED') return mutateReviewed('recover', {}, 'Resume only this approved transfer and verify balances and journal records?'); if (current.state !== 'AWAITING_REVIEW' || current.analysis_status !== 'READY') return; const note = byId('reviewNote').value.trim(); if (note.length < 10) { notice('Write a review note of at least 10 characters before approval.', 'error'); return; } mutateReviewed('approve', { note }, 'Approve recovery for this same reviewed transfer? Approval does not itself move funds.'); });
  root.addEventListener?.('faultweave:connected', () => { connected = true; initialize(); }); root.addEventListener?.('faultweave:disconnected', () => { connected = false; current = null; setPrimaryAction(); });
  resetTopology(); setPrimaryAction(); if (app.connected) initialize();
})(typeof window === 'undefined' ? globalThis : window);
