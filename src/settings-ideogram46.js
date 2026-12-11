// settings-ideogram46.js — Ideogram 4.6 sampler preset (TurboTime / TurboTime 8 /
// Standard), resolved server-side in handler.py. Split of settings (LOC limit).

import { state, MODEL_IDEOGRAM46 } from './state.js';
import { on } from './events.js';

export const IDEOGRAM46_PRESETS = ['TurboTime', 'TurboTime8', 'Standard'];
const STORAGE_KEY = 'ideogram46_preset';

/** Apply a preset to state + the radio (no-op for unknown names). */
export function setIdeogram46Preset(preset) {
  if (!IDEOGRAM46_PRESETS.includes(preset)) return false;
  state.ideogram46.preset = preset;
  const radio = document.querySelector(`input[name="ideogram46_preset"][value="${preset}"]`);
  if (radio) radio.checked = true;
  return true;
}

export function initIdeogram46Preset() {
  const saved = localStorage.getItem(STORAGE_KEY);
  setIdeogram46Preset(saved);

  document.querySelectorAll('input[name="ideogram46_preset"]').forEach(radio => {
    radio.addEventListener('change', () => {
      if (setIdeogram46Preset(radio.value)) localStorage.setItem(STORAGE_KEY, radio.value);
    });
  });

  on('model:changed', ({ model }) => {
    if (model !== MODEL_IDEOGRAM46) return;
    // The radio group is hidden on other models, so a restore that ran while
    // away (gallery meta, session) may have left it out of sync with state.
    const radio = document.querySelector(`input[name="ideogram46_preset"][value="${state.ideogram46.preset}"]`);
    if (radio) radio.checked = true;
  });
}
