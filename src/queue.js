import { state } from './state.js';
import { emit, on } from './events.js';
import { showToast } from './toast.js';
import { logError } from './client-log.js';
import { runJob } from './backend.js';
import { renderQueue } from './queue-panel.js';
import { buildSnapshot, generationMeta } from './queue-snapshot.js';
import { ensurePresetUsable, checkSnapshot, getCapabilities, describePreset } from './moss-presets.js';
import { detectPromptFormat } from './prompt-convert.js';

let queue = [];
let isRunning = false;
let counter = 1;
// Double-click dedupe: identical prompt + settings inside the window submit once.
const ENQUEUE_DEBOUNCE_MS = 1800;
const QUEUED_FLASH_MS = 800;
let lastEnqueued = { key: null, at: 0 };
let queuedFlashTimer = null;

const panel = () => document.getElementById('queue-panel');
const statusEl = () => document.getElementById('generate-status');

/** Writes the generate status line; failures are coloured with --danger-text
 * and stick until dismissed (click) or replaced by the next generation. */
function setGenerateStatus(message, { error = false } = {}) {
    const el = statusEl();
    if (!el) return;
    el.textContent = message;
    el.dataset.error = error ? '1' : '';
    el.style.color = error ? 'var(--danger-text)' : '';
    el.title = error ? 'Click to dismiss' : '';
}

/** Rough step count from data the UI already exposes: the Ideogram speed
 * radio's value, the MOSS preset blurb, the 4.6 preset tooltip. Null when the
 * active recipe documents no steps — no estimate is invented. */
function estimateSteps(snapshot) {
    const model = snapshot.model || 'ideogram';
    let source;
    if (model === 'ideogram') {
        const steps = Number(document.querySelector('input[name="steps"]:checked')?.value);
        return Number.isFinite(steps) && steps > 0 ? steps : null;
    }
    if (model === 'moss') source = describePreset(snapshot.preset);
    else source = document.querySelector(`input[name="ideogram46_preset"][value="${snapshot.preset}"]`)?.title;
    const match = typeof source === 'string' ? source.match(/(\d+)[ -]steps?/i) : null;
    return match ? Number(match[1]) : null;
}

/** Brief visible acknowledgment that a job entered the queue: the Generate
 * button flips to "Queued…" and the status line carries the pending count
 * (plus the recipe's step estimate when one is documented). */
function acknowledgeEnqueued(job) {
    const btn = document.getElementById('btn-generate-image');
    if (btn) {
        btn.textContent = 'Queued…';
        clearTimeout(queuedFlashTimer);
        queuedFlashTimer = setTimeout(() => { btn.textContent = 'Generate'; }, QUEUED_FLASH_MS);
    }
    if (isRunning) return; // the live "Generating…" line must not be overwritten
    const steps = job.steps ? ` · ~${job.steps} steps` : '';
    setGenerateStatus(`Queued — 1 pending${steps}`);
}

/** True when the effective prompt has something to render: a non-empty
 * description/caption, elements/items, or plain text (a caption). Tests the
 * parsed values so the always-published skeleton JSON cannot slip through as
 * a paid blank generation. */
function hasPromptContent(jsonText) {
    let json;
    try { json = JSON.parse(jsonText); } catch { return true; }
    if (!json || typeof json !== 'object') return true;
    const described = typeof json.high_level_description === 'string' && json.high_level_description.trim();
    const captioned = typeof json.summary?.caption === 'string' && json.summary.caption.trim();
    const hasElements = (Array.isArray(json.compositional_deconstruction?.elements) && json.compositional_deconstruction.elements.length > 0)
        || (Array.isArray(json.items) && json.items.length > 0);
    return Boolean(described) || Boolean(captioned) || hasElements;
}

function makeJob(importJson, model) {
    // Resolve all model-specific fields together. Quality and Turbo are names
    // in both models, so name membership cannot select the intended recipe.
    const snapshot = { ...buildSnapshot(model || state.model), importJson };
    // Collections can submit a layout while the editor is in caption mode.
    if (snapshot.model === 'moss' && detectPromptFormat(importJson) !== 'caption') {
        snapshot.enhanceCaption = false;
    }
    return {
        id: counter++,
        snapshot,
        steps: estimateSteps(snapshot),
        status: 'queued',
        abort: new AbortController(),
    };
}

/** Ideogram 4.6 only has a Modal worker — refuse at enqueue with the fix,
 * rather than failing a queued job on a RunPod endpoint that cannot serve it. */
function backendSupportsModel(model) {
    const backend = localStorage.getItem('ideogram_backend') || 'runpod';
    if (model === 'ideogram46' && backend !== 'modal') {
        showToast('Ideogram 4.6 runs on the Modal backend only. Switch the backend toggle to Modal.', 'error', 5000);
        return false;
    }
    return true;
}

/** Guards the actual snapshot (its preset AND dimensions), not editor state. */
function snapshotGuard(job, { dispatch = false } = {}) {
    const verdict = checkSnapshot(job.snapshot);
    if (verdict.ok) return true;
    if (dispatch) {
        const backend = localStorage.getItem('ideogram_backend') || 'runpod';
        // Unknown capabilities during a refresh/failure are not an explicit
        // withdrawal of a recipe accepted at enqueue. Retain it for refresh.
        job.status = backend === 'modal' && getCapabilities() === null ? 'blocked' : 'failed';
        job.error = job.status === 'blocked'
            ? 'Waiting for backend capabilities; refresh backend settings to resume.'
            : verdict.message;
        if (job.status === 'failed') showToast(job.error, 'error', 5000);
        render();
        return false;
    }
    showToast(verdict.message, 'error', 5000);
    return false;
}

export function enqueue() {
    const prepared = { ok: true };
    emit('prompt:prepare', prepared);
    if (!prepared.ok) {
        showToast('The draft could not be applied. Fix the prompt before generating.', 'error');
        return;
    }
    const jsonText = document.getElementById('json-output').value;
    if (!jsonText.trim()) {
        const message = state.model === 'moss' && state.moss.promptMode === 'caption'
            ? 'Enter a MOSS caption before generating.'
            : 'Create a prompt first — draw boxes and fill the settings, or load JSON.';
        showToast(message, 'error');
        return;
    }
    // The skeleton published on every state:change parses as valid Ideogram
    // JSON but describes nothing — refuse it before it becomes a paid blank.
    if (!hasPromptContent(jsonText)) {
        showToast('Nothing to generate yet — describe the image or draw a box first.', 'error');
        return;
    }
    if (!ensurePresetUsable(state.model)) return;
    if (!backendSupportsModel(state.model)) return;
    const job = makeJob(jsonText);
    if (!snapshotGuard(job)) return;
    const key = JSON.stringify(job.snapshot);
    if (key === lastEnqueued.key && Date.now() - lastEnqueued.at < ENQUEUE_DEBOUNCE_MS) {
        showToast('Already queued — this exact prompt was just submitted.', 'info', 2000);
        return;
    }
    lastEnqueued = { key, at: Date.now() };
    queue.push(job);
    render();
    acknowledgeEnqueued(job);
    drain();
}

export function enqueueImportJson(importJson, { model } = {}) {
    if (!importJson || !importJson.trim()) return;
    if (!ensurePresetUsable(model || state.model)) return;
    if (!backendSupportsModel(model || state.model)) return;
    const job = makeJob(importJson, model);
    if (!snapshotGuard(job)) return;
    queue.push(job);
    render();
    drain();
}

export function removeJob(id) {
    const job = queue.find(j => j.id === id);
    if (!job) return;
    job.abort.abort();
    if (job.thumbUrl?.startsWith('blob:')) URL.revokeObjectURL(job.thumbUrl);
    queue = queue.filter(j => j.id !== id);
    render();
}

export function retryJob(id) {
    const job = queue.find(job => job.id === id);
    if (!job || job.status !== 'failed') return;
    if (!snapshotGuard(job)) return;
    job.abort = new AbortController();
    job.status = 'queued';
    delete job.error;
    delete job.elapsed;
    render();
    drain();
}

async function drain() {
    if (isRunning) return;
    isRunning = true;
    emit('runpod:loading');

    while (true) {
        const job = queue.find(j => j.status === 'queued');
        if (!job) break;
        // Capabilities may have changed since enqueue (backend switch, refresh):
        // re-validate the snapshot at dispatch, not just the editor's state.
        if (!snapshotGuard(job, { dispatch: true })) continue;
        job.status = 'running';
        render();
        try {
            const { dataUrl, imageUrl, seed: serverSeed, generation } = await runJob(job.snapshot, {
                onStatus: (elapsed) => {
                    if (job.abort.signal.aborted || job.status !== 'running') return;
                    job.elapsed = elapsed;
                    setGenerateStatus(`Generating... (${elapsed}s${job.steps ? ` · ~${job.steps} steps` : ''})`);
                    render();
                },
                signal: job.abort.signal,
            });
            // A canceled backend request may still resolve; never load its image.
            if (job.abort.signal.aborted) {
                if (imageUrl?.startsWith('blob:')) URL.revokeObjectURL(imageUrl);
                continue;
            }
            job.status = 'done';
            job.thumbUrl = imageUrl;
            const meta = generationMeta(job.snapshot, serverSeed, generation);
            job.serverSeed = serverSeed;
            emit('image:ready', { imageUrl, dataUrl, importJson: job.snapshot.importJson, loras: job.snapshot.loras, source: 'generation', meta });
        } catch (err) {
            if (job.abort.signal.aborted || err.name === 'AbortError') {
                queue = queue.filter(j => j !== job);
                render();
                continue;
            }
            job.status = 'failed';
            job.error = err.message;
            // Failure stays in the status line (in --danger-text) until the
            // user dismisses it or starts another job — it must not erase itself.
            setGenerateStatus('Error: ' + err.message, { error: true });
            showToast('Generation failed: ' + err.message, 'error');
            // The snackbar fades out — keep the failure in the server terminal too.
            logError(`Generation failed: ${err.message}`, {
                model: job.snapshot.model || 'ideogram',
                backend: job.snapshot.backend,
                seed: job.snapshot.seed,
            });
        }
        render();
    }

    isRunning = false;
    // A failure message outlives the drain loop until dismissed or replaced.
    if (statusEl() && statusEl().dataset.error !== '1') setGenerateStatus('');
    emit('runpod:done');
}

function render() {
    renderQueue(queue);
}

export function initQueue() {
    const el = panel();
    if (el && !el.dataset.bound) {
        el.dataset.bound = '1';
        el.addEventListener('click', (e) => {
            const btn = e.target.closest('.queue-remove');
            if (btn) removeJob(Number(btn.dataset.id));
            const retry = e.target.closest('.queue-retry');
            if (retry) retryJob(Number(retry.dataset.id));
        });
    }
    const status = statusEl();
    if (status && !status.dataset.dismissBound) {
        status.dataset.dismissBound = '1';
        status.addEventListener('click', () => {
            if (status.dataset.error === '1' && !isRunning) setGenerateStatus('');
        });
    }
    on('queue:enqueue', ({ importJson, model }) => enqueueImportJson(importJson, { model }));
    on('moss:capabilities-changed', ({ backend, known }) => {
        const current = localStorage.getItem('ideogram_backend') || 'runpod';
        if (backend !== current || (current === 'modal' && !known)) return;
        let resumed = false;
        for (const job of queue) {
            if (job.status !== 'blocked') continue;
            job.status = 'queued';
            delete job.error;
            resumed = true;
        }
        if (resumed) {
            render();
            drain();
        }
    });
    render();
}
