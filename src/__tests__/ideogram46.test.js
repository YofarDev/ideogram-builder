import { describe, it, expect, beforeEach, vi } from 'vitest'
import { state, MODEL_IDEOGRAM, MODEL_IDEOGRAM46, MODEL_MOSS, modelLabel } from '../state.js'
import { resetAllListeners, on } from '../events.js'

vi.mock('../toast.js', () => ({ showToast: vi.fn() }))
vi.mock('../client-log.js', () => ({ logError: vi.fn() }))
vi.mock('../backend.js', () => ({ runJob: vi.fn(async () => ({ dataUrl: '', imageUrl: '' })), currentBackend: () => 'modal' }))

const DOM_HTML = `
  <div>
    <input type="radio" id="model-ideogram" name="model" value="ideogram" checked>
    <input type="radio" id="model-ideogram46" name="model" value="ideogram46">
    <input type="radio" id="model-moss" name="model" value="moss">
    <input type="radio" id="ideogram46_preset_turbotime" name="ideogram46_preset" value="TurboTime" checked>
    <input type="radio" id="ideogram46_preset_turbotime8" name="ideogram46_preset" value="TurboTime8">
    <input type="radio" id="ideogram46_preset_standard" name="ideogram46_preset" value="Standard">
    <input type="radio" name="steps" data-preset="Default" checked>
    <textarea id="json-output">{"high_level_description":"a fox"}</textarea>
  </div>
`

beforeEach(() => {
  document.body.innerHTML = DOM_HTML
  delete document.body.dataset.model
  state.model = MODEL_IDEOGRAM
  state.preset = 'Default'
  state.ideogram46.preset = 'TurboTime'
  state.loras = []
  localStorage.clear()
  resetAllListeners()
})

async function loadFresh(path) {
  return import(`${path}?t=${Math.random()}`)
}

describe('ideogram46 model switch', () => {
  it('is a third workspace that keeps the Ideogram editor', async () => {
    const mod = await import('../model.js')
    const events = []
    on('model:changed', (p) => events.push(p))
    mod.setModel(MODEL_IDEOGRAM46)
    expect(state.model).toBe('ideogram46')
    expect(document.body.dataset.model).toBe('ideogram46')
    expect(document.getElementById('model-ideogram46').checked).toBe(true)
    expect(events).toEqual([{ model: 'ideogram46', previous: 'ideogram', seed: true }])
    expect(mod.setModel('nope')).toBeUndefined()
    expect(state.model).toBe('ideogram46')
  })

  it('restores ideogram46 from localStorage on init', async () => {
    localStorage.setItem('ideogram_model', 'ideogram46')
    const mod = await loadFresh('../model.js')
    mod.initModel()
    expect(state.model).toBe(MODEL_IDEOGRAM46)
  })
})

describe('ideogram46 preset', () => {
  it('persists and rejects unknown names', async () => {
    localStorage.setItem('ideogram46_preset', 'Standard')
    const mod = await loadFresh('../settings-ideogram46.js')
    mod.initIdeogram46Preset()
    expect(state.ideogram46.preset).toBe('Standard')
    expect(document.getElementById('ideogram46_preset_standard').checked).toBe(true)
    expect(mod.setIdeogram46Preset('Quality')).toBe(false)
    expect(state.ideogram46.preset).toBe('Standard')

    const eight = document.getElementById('ideogram46_preset_turbotime8')
    eight.checked = true
    eight.dispatchEvent(new Event('change'))
    expect(state.ideogram46.preset).toBe('TurboTime8')
    expect(localStorage.getItem('ideogram46_preset')).toBe('TurboTime8')
  })

  it('is the snapshot preset, without touching the Ideogram-4 quality state', async () => {
    state.model = MODEL_IDEOGRAM46
    state.ideogram46.preset = 'Standard'
    const { buildSnapshot } = await import('../queue-snapshot.js')
    const snap = buildSnapshot()
    expect(snap).toMatchObject({ model: 'ideogram46', preset: 'Standard', cfg: null, negativePrompt: '' })
    expect(state.preset).toBe('Default')
    // Ideogram 4 snapshots are untouched.
    expect(buildSnapshot(MODEL_IDEOGRAM).preset).toBe('Default')
    expect(buildSnapshot(MODEL_MOSS).preset).toBe('Fast')
  })
})

describe('ideogram46 backends', () => {
  const snapshot = {
    importJson: '{}', model: MODEL_IDEOGRAM46, preset: 'TurboTime',
    width: 1024, height: 1024, workflow: 'turbo', turboStrength: 0.8,
    loras: [], seed: -1, negativePrompt: '', promptFormat: 'layout', enhanceCaption: false, cfg: null,
  }

  it('Modal submits with model + preset', async () => {
    localStorage.setItem('ideogram_backend', 'modal')
    const bodies = []
    const mod = await loadFresh('../modal.js')
    vi.stubGlobal('fetch', vi.fn(async (url, opts) => {
      if (url === '/api/config') return { ok: true, json: async () => ({ modal: { endpoint_url: 'https://m.example/generate', auth_token: 't' } }) }
      if (url.endsWith('/generate')) { bodies.push(JSON.parse(opts.body)); return { ok: true, status: 200, json: async () => ({ call_id: 'c1' }) } }
      return { ok: true, status: 200, json: async () => ({ status: 'completed', result: { images: [] } }) }
    }))
    await mod.runJob(snapshot).catch(() => {})
    expect(bodies[0]).toMatchObject({ model: 'ideogram46', preset: 'TurboTime', seed: -1 })
    vi.unstubAllGlobals()
  })

  it('RunPod refuses before any request, naming the fix', async () => {
    const mod = await loadFresh('../runpod.js')
    vi.stubGlobal('fetch', vi.fn())
    await expect(mod.runJob(snapshot)).rejects.toThrow(/Modal backend only/)
    expect(fetch).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })

  it('enqueue is refused on the RunPod backend and queued on Modal', async () => {
    const { showToast } = await import('../toast.js')
    const { runJob } = await import('../backend.js')
    const mod = await loadFresh('../queue.js')
    state.model = MODEL_IDEOGRAM46
    localStorage.setItem('ideogram_backend', 'runpod')
    mod.enqueue()
    expect(showToast).toHaveBeenLastCalledWith(expect.stringContaining('Modal backend only'), 'error', 5000)
    expect(runJob).not.toHaveBeenCalled()
    localStorage.setItem('ideogram_backend', 'modal')
    await mod.enqueue()
    expect(runJob).toHaveBeenCalledTimes(1)
    expect(runJob.mock.calls[0][0]).toMatchObject({ model: 'ideogram46', preset: 'TurboTime' })
  })
})

describe('ideogram46 records', () => {
  it('labels the model everywhere', () => {
    expect([MODEL_IDEOGRAM, MODEL_IDEOGRAM46, MODEL_MOSS, undefined].map(modelLabel))
      .toEqual(['Ideogram', 'Ideogram 4.6', 'MOSS', 'Ideogram'])
  })

  it('keeps a 4.6 collection item on 4.6 (same JSON format as Ideogram 4)', async () => {
    const rec = await import('../collections-records.js')
    const json = '{"high_level_description":"a fox"}'
    const item = rec.normalizeItem({ importJson: json, model: 'ideogram46' }, 'a')
    expect(item.model).toBe('ideogram46')
    expect(rec.detectModel(item)).toBe('ideogram46')
    // Legacy items without a model stay on Ideogram 4.
    expect(rec.detectModel(rec.normalizeItem({ importJson: json }, 'b'))).toBe('ideogram')
  })

  it('gallery restore switches model and preset, not the Ideogram-4 quality state', async () => {
    const meta = await loadFresh('../gallery-meta.js')
    const sets = []
    on('model:set', (p) => { sets.push(p); state.model = p.model })
    meta.restoreMeta({ model: 'ideogram46', preset: 'TurboTime8', seed: 4 })
    expect(sets).toEqual([{ model: 'ideogram46', seed: false }])
    expect(state.ideogram46.preset).toBe('TurboTime8')
    expect(localStorage.getItem('ideogram46_preset')).toBe('TurboTime8')
    expect(state.preset).toBe('Default')
    expect(document.getElementById('ideogram46_preset_turbotime8').checked).toBe(true)
  })
})
