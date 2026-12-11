// model.js — Workspace switch between Ideogram 4, Ideogram 4.6 and MOSS-Image.
// Owns #model-toggle; other modules request switches via the `model:set` event
// (no sibling feature imports).

import { state, MODEL_IDEOGRAM, MODEL_MOSS, MODEL_IDEOGRAM46 } from './state.js';
import { on, emit } from './events.js';

/**
 * Switch the active model. Updates state, the body attribute, the radio,
 * localStorage, and emits `model:changed { model, previous, seed }` (unless
 * silent). `seed: false` (from a paste-driven switch) tells listeners like the
 * D4 global-field seeding to leave the fields alone — the pasted content
 * overwrites them anyway.
 */
export function setModel(model, { silent, seed = true } = {}) {
  if (![MODEL_IDEOGRAM, MODEL_IDEOGRAM46, MODEL_MOSS].includes(model)) return;
  const previous = state.model;
  state.model = model;
  document.body.dataset.model = model;
  const radio = document.querySelector(`input[name="model"][value="${model}"]`);
  if (radio) radio.checked = true;
  localStorage.setItem('ideogram_model', model);
  if (!silent && model !== previous) {
    emit('model:changed', { model, previous, seed });
  }
}

export function initModel() {
  on('model:set', ({ model, seed }) => setModel(model, { seed }));

  document.querySelectorAll('input[name="model"]').forEach((radio) => {
    radio.addEventListener('change', () => setModel(radio.value));
  });

  const saved = localStorage.getItem('ideogram_model');
  const initial = [MODEL_MOSS, MODEL_IDEOGRAM46].includes(saved) ? saved : MODEL_IDEOGRAM;
  setModel(initial, { silent: true });
}
