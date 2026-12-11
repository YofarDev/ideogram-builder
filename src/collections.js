// collections.js — Actions layer: bindings, init, file export/import, re-exports.
// Wires data (collections-data) to UI (collections-ui) and external events.

import { on, emit } from './events.js';
import { showToast } from './toast.js';
import { state } from './state.js';
import { appConfirm } from './confirm.js';
import { render } from './collections-ui.js';
import { bindCollectionFiles } from './collections-io.js';
import { saveEdit, cancelEdit, bindCollectionRename } from './collections-edit.js';
import { bindCollectionInteractions } from './collections-interactions.js';
import { detectPromptFormat } from './prompt-convert.js';
import {
  getAll, getActive, labelFor,
  load,
  createCollection, setActive, renameActive, deleteActive,
  addItem, removeItem, duplicateItem,
  resolveTokens, detectModel, missingTokens,
} from './collections-data.js';

export { getAll, getActive, labelFor, createCollection, setActive, renameActive, deleteActive, addItem, removeItem, duplicateItem };

export function generateItem(itemId) {
  const it = getActive()?.items.find(i => i.id === itemId);
  if (!it) return;
  const missing = missingTokens(itemId, it.importJson);
  if (missing.length) { showToast(`Fill the variables before generating: ${missing.join(', ')}.`, 'error'); return; }
  emit('queue:enqueue', { importJson: resolveTokens(itemId, it.importJson), model: detectModel(it) });
  showToast('Queued this prompt.', 'success');
}

export function loadItemToEditor(itemId) {
  const it = getActive()?.items.find(i => i.id === itemId);
  if (!it) return;
  const resolved = resolveTokens(itemId, it.importJson);
  const format = detectPromptFormat(resolved);
  if (format === 'empty' || (format === 'caption' && detectModel(it) !== 'moss')) {
    showToast('This prompt has no loadable structure.', 'error');
    return;
  }
  const out = document.getElementById('json-output');
  if (out) out.value = resolved;
  if (format === 'caption') emit('model:set', { model: 'moss', seed: false });
  // Ideogram 4 and 4.6 share the JSON format; loading an item follows its model.
  if (format === 'ideogram' && detectModel(it) !== state.model) {
    emit('model:set', { model: detectModel(it), seed: false });
  }
  emit('prompt:apply', { raw: resolved });
  if (it.imageUrl) emit('image:ready', { imageUrl: it.imageUrl, skipSave: true });
  document.getElementById('tab-btn-editor')?.click();
  emit('canvas:relayout');
}

export async function generateCollection() {
  const c = getActive();
  if (!c || c.items.length === 0) { showToast('Collection is empty.', 'error'); return false; }
  const missing = [...new Set(c.items.flatMap(item => missingTokens(item.id, item.importJson)))];
  if (missing.length) { showToast(`Fill the variables before generating: ${missing.join(', ')}.`, 'error'); return false; }
  const count = c.items.length;
  if (count > 1) {
    // Batch spends are confirmed up front: this starts N paid jobs at once.
    const backend = localStorage.getItem('ideogram_backend') === 'modal' ? 'Modal' : 'RunPod';
    const ok = await appConfirm(`Generate ${count} images? This starts ${count} jobs on ${backend}.`, {
      title: 'Generate collection',
      confirmLabel: `Generate ${count}`,
      danger: true,
    });
    if (!ok) return false;
  }
  c.items.forEach(i => emit('queue:enqueue', { importJson: resolveTokens(i.id, i.importJson), model: detectModel(i) }));
  showToast(`Queued ${count} jobs from "${c.name}".`, 'success');
  return true;
}

function bind() {
  const root = document.getElementById('collection-container');
  if (!root || root.dataset.bound) return;
  root.dataset.bound = '1';

  bindCollectionInteractions(root, { generateItem, loadItemToEditor, saveEdit, cancelEdit });

  bindCollectionRename();

  document.getElementById('btn-collection-delete')?.addEventListener('click', async () => {
    const c = getActive();
    if (!c) return;
    const name = c.name;
    const ok = await appConfirm(`Delete collection "${name}"? This cannot be undone.`, {
      title: 'Delete collection',
      confirmLabel: 'Delete',
      danger: true,
    });
    if (ok) {
      deleteActive();
      showToast(`Deleted "${name}".`, 'info');
    }
  });
  bindCollectionFiles(getActive);

  document.getElementById('btn-collection-paste-add')?.addEventListener('click', () => {
    const ta = document.getElementById('collection-paste');
    const c = addItem(ta.value);
    if (c) { ta.value = ''; showToast(`Added to "${c.name}".`, 'success'); }
    else showToast('Create a collection first.', 'error');
  });

  document.getElementById('btn-collection-generate')?.addEventListener('click', async () => {
    // The editor tab opens only after the batch is actually queued (a
    // cancelled confirm stays on the collection).
    if (await generateCollection()) document.getElementById('tab-btn-editor')?.click();
  });

  document.getElementById('btn-add-to-collection')?.addEventListener('click', () => {
    const json = document.getElementById('json-output')?.value;
    const c = addItem(json, null, state.model);
    if (c) showToast(`Added to "${c.name}".`, 'success');
    else showToast('Create a collection first.', 'error');
  });

  on('collection:add', ({ importJson, imageUrl, model }) => {
    const c = addItem(importJson, imageUrl, model);
    if (c) showToast(`Added to "${c.name}".`, 'success');
    else showToast('Create a collection first.', 'error');
  });
}

export function initCollections() {
  load();
  bind();
  on('collection:data-changed', render);
  render();
}
