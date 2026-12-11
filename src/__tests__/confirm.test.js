import { describe, it, expect, beforeEach } from 'vitest'
import { appConfirm } from '../confirm.js'

beforeEach(() => {
  document.body.innerHTML = ''
})

describe('appConfirm', () => {
  it('builds the contract DOM and resolves true on the confirm button', async () => {
    const pending = appConfirm('Delete "cat"? This cannot be undone.', {
      title: 'Delete box', confirmLabel: 'Delete', danger: true,
    })
    const overlay = document.querySelector('.confirm-overlay')
    expect(overlay.getAttribute('role')).toBe('presentation')
    const card = overlay.querySelector('.confirm-card')
    expect(card.getAttribute('role')).toBe('dialog')
    expect(card.getAttribute('aria-modal')).toBe('true')
    expect(card.getAttribute('aria-labelledby')).toBe('confirm-title')
    expect(document.getElementById('confirm-title').textContent).toBe('Delete box')
    expect(document.querySelector('.confirm-message').textContent).toBe('Delete "cat"? This cannot be undone.')
    const [cancel, confirm] = document.querySelectorAll('.confirm-actions button')
    expect(cancel.className).toBe('btn btn-secondary')
    expect(cancel.textContent).toBe('Cancel')
    expect(confirm.className).toBe('btn btn-danger')
    expect(confirm.textContent).toBe('Delete')
    confirm.click()
    await expect(pending).resolves.toBe(true)
    expect(document.querySelector('.confirm-overlay')).toBeNull()
  })

  it('uses the primary confirm button unless danger is requested', async () => {
    const pending = appConfirm('Proceed?')
    const [, confirm] = document.querySelectorAll('.confirm-actions button')
    expect(confirm.className).toBe('btn btn-primary')
    expect(confirm.textContent).toBe('Confirm')
    confirm.click()
    await expect(pending).resolves.toBe(true)
  })

  it('moves focus to the confirm button and restores it on close', async () => {
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()
    const pending = appConfirm('Sure?', { confirmLabel: 'Yes' })
    expect(document.activeElement).toBe(document.querySelector('.confirm-actions .btn-primary'))
    document.querySelector('.confirm-actions .btn-secondary').click()
    await pending
    expect(document.activeElement).toBe(trigger)
  })

  it('Escape cancels and Tab stays trapped between the two buttons', async () => {
    const pending = appConfirm('Sure?')
    const [cancel, confirm] = document.querySelectorAll('.confirm-actions button')
    confirm.focus()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab' }))
    expect(document.activeElement).toBe(cancel)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true }))
    expect(document.activeElement).toBe(confirm)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await expect(pending).resolves.toBe(false)
    expect(document.querySelector('.confirm-overlay')).toBeNull()
  })

  it('a scrim click cancels, a card click does not', async () => {
    const pending = appConfirm('Sure?')
    document.querySelector('.confirm-card').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(document.querySelector('.confirm-overlay')).not.toBeNull()
    document.querySelector('.confirm-overlay').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await expect(pending).resolves.toBe(false)
  })
})
