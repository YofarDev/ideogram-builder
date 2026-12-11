// app.js — Entry point: imports all modules, wires button handlers, calls init()

import { initCanvas, initCanvasEvents, deleteSelectedBox, setPreviewMode } from './canvas.js';
import { initPalette } from './palette.js';
import { initJsonBuilder } from './json-builder.js';
import { initJsonConvert } from './json-convert.js';
import { enqueue, initQueue } from './queue.js';
import { initImport } from './png-import.js';
import { initModel } from './model.js';
import { initSettings } from './settings.js';
import { initModalAccounts } from './modal-accounts.js';
import { initSettingsMoss } from './settings-moss.js';
import { initAIEnhancer } from './ai-enhancer.js';
import { initGallery } from './gallery.js';
import { initLayers } from './layers.js';
import { initVision } from './vision.js';
import { initAudit } from './audit.js';
import { initLora } from './lora.js';
import { initLoraAdd } from './lora-add.js';
import { initStylePresets } from './style-presets.js';
import { initCollections } from './collections.js';
import { initSession } from './session.js';
import { showToast } from './toast.js';
import { emit, on } from './events.js';

// Initialize all modules
initModel();
initSettings();
initModalAccounts();
initSettingsMoss();
initAIEnhancer();
initPalette();
initJsonBuilder();
initJsonConvert();
initCanvasEvents();
initLayers();
initImport();
initGallery();
initVision();
initAudit();
initLora();
initLoraAdd();
initStylePresets();
initQueue();
initCollections();

// Wire button handlers (no inline onclick in HTML)
document.getElementById('btn-generate-image').addEventListener('click', () => enqueue());
// Delete-box button (Box Properties header) shares the Delete/Backspace chord's
// path; enabled only while a box is selected.
const deleteBoxBtn = document.getElementById('btn-delete-box');
if (deleteBoxBtn) {
  deleteBoxBtn.disabled = true;
  on('box:selected', ({ id }) => { deleteBoxBtn.disabled = !id; });
  deleteBoxBtn.addEventListener('click', async () => {
    const hadFocus = deleteBoxBtn.contains(document.activeElement);
    const deleted = await deleteSelectedBox();
    // Disabling the button drops focus after a deletion — land it somewhere useful.
    if (hadFocus && deleted) document.getElementById('btn-add-layer')?.focus();
  });
}
document.getElementById('btn-config').addEventListener('click', () => fetch('/api/open-config'));

// Import state for reset confirmation
import { state } from './state.js';

// Initial render
initCanvas();
// Restore saved session (settings, content, boxes, UI) — must run after initCanvas
// because restore dispatches change/click events and rebuilds boxes on the canvas.
initSession();

// Preview toggle — a real toggle: aria-pressed states it, the icon flips to
// eye-off while boxes are hidden, and the label names the action.
const previewBtn = document.getElementById('btn-preview');
const EYE_ICON = '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>';
const EYE_OFF_ICON = '<path d="m3 3 18 18M10.6 5.1C17.7 4.2 22 12 22 12a20 20 0 0 1-3.1 3.8M6.4 6.4A21 21 0 0 0 2 12s3.5 7 10 7a12 12 0 0 0 5.6-1.4"/>';
function renderPreviewButton(enabled) {
  previewBtn.classList.toggle('active', enabled);
  previewBtn.setAttribute('aria-pressed', String(enabled));
  previewBtn.setAttribute('aria-label', enabled ? 'Show boxes — exit preview' : 'Hide boxes — preview the image');
  if (previewBtn.dataset.preview !== String(enabled)) {
    previewBtn.dataset.preview = String(enabled);
    previewBtn.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${enabled ? EYE_OFF_ICON : EYE_ICON}</svg>`;
  }
}
renderPreviewButton(state.ui.previewMode);
previewBtn.addEventListener('click', () => {
  const enabled = !state.ui.previewMode;
  setPreviewMode(enabled);
  renderPreviewButton(enabled);
});

on('canvas:reset', () => {
  if (state.ui.previewMode) {
    setPreviewMode(false);
    renderPreviewButton(false);
  }
});

// Collapsible cards — every .card-toggle toggles its nearest .collapsible card.
// All cards start expanded; collapsed card ids persist across reloads.
const COLLAPSED_KEY = 'ideogram_collapsed_cards';
let collapsedCards;
try { collapsedCards = new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY)) || []); }
catch { collapsedCards = new Set(); }
document.querySelectorAll('.card-toggle').forEach((btn) => {
  const card = btn.closest('.collapsible');
  if (!card) return;
  const setCollapsed = (collapsed) => {
    card.classList.toggle('collapsed', collapsed);
    btn.setAttribute('aria-expanded', String(!collapsed));
  };
  if (collapsedCards.has(card.id)) setCollapsed(true);
  btn.addEventListener('click', () => {
    const collapsed = !card.classList.contains('collapsed');
    setCollapsed(collapsed);
    if (!card.id) return;
    collapsedCards[collapsed ? 'add' : 'delete'](card.id);
    try { localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...collapsedCards])); } catch { /* storage blocked */ }
  });
});

// Cmd/Ctrl+Enter queues a generation from anywhere in the Editor. The JSON
// pane claims the chord first (Apply) and marks the event handled.
window.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || e.defaultPrevented || e.repeat) return;
  const generate = document.getElementById('btn-generate-image');
  if (!generate.offsetParent || generate.disabled) return;
  e.preventDefault();
  generate.click();
});

// Queue dropdown — toggled by the Queue button next to Generate; closes on
// outside click or Escape. The panel floats over the canvas (see .queue-panel CSS).
const queueBtn = document.getElementById('btn-queue');
const queuePanel = document.getElementById('queue-panel');
function setQueueOpen(open) {
  if (!open && queuePanel.contains(document.activeElement)) queueBtn.focus();
  queuePanel.hidden = !open;
  queueBtn.setAttribute('aria-expanded', String(open));
}
queueBtn.addEventListener('click', (e) => {
  e.stopPropagation();
  setQueueOpen(queuePanel.hidden);
});
document.addEventListener('click', (e) => {
  if (!queuePanel.hidden && !queuePanel.contains(e.target) && e.target !== queueBtn) {
    setQueueOpen(false);
  }
});
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !queuePanel.hidden) setQueueOpen(false);
});

// Help dropdown — same contract as the queue panel above.
const helpBtn = document.getElementById('btn-help');
const helpPopover = document.getElementById('help-popover');
function setHelpOpen(open) {
  if (!open && helpPopover.contains(document.activeElement)) helpBtn.focus();
  helpPopover.hidden = !open;
  helpBtn.setAttribute('aria-expanded', String(open));
}
helpBtn.addEventListener('click', (e) => {
  e.stopPropagation();
  setHelpOpen(helpPopover.hidden);
});
document.addEventListener('click', (e) => {
  if (!helpPopover.hidden && !helpPopover.contains(e.target) && e.target !== helpBtn) {
    setHelpOpen(false);
  }
});
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !helpPopover.hidden) setHelpOpen(false);
});

window.addEventListener('resize', () => emit('canvas:relayout'));
