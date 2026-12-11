// confirm.js — In-app replacement for window.confirm: appConfirm() → Promise<boolean>.
// The markup below is the styling contract with index.html (.confirm-overlay,
// .confirm-card, .confirm-title, .confirm-message, .confirm-actions); this
// module injects no styles of its own.

export function appConfirm(message, { title = 'Confirm', confirmLabel = 'Confirm', cancelLabel = 'Cancel', danger = false } = {}) {
  return new Promise((resolve) => {
    const confirmClass = danger ? 'btn btn-danger' : 'btn btn-primary';
    const overlay = document.createElement('div');
    overlay.className = 'confirm-overlay';
    overlay.setAttribute('role', 'presentation');
    overlay.innerHTML = `
      <div class="confirm-card" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
        <h2 class="confirm-title" id="confirm-title"></h2>
        <p class="confirm-message"></p>
        <div class="confirm-actions">
          <button class="btn btn-secondary"></button>
          <button class="${confirmClass}"></button>
        </div>
      </div>`;
    overlay.querySelector('.confirm-title').textContent = title;
    overlay.querySelector('.confirm-message').textContent = message;
    const [cancelBtn, confirmBtn] = overlay.querySelectorAll('.confirm-actions button');
    cancelBtn.textContent = cancelLabel;
    confirmBtn.textContent = confirmLabel;

    const previouslyFocused = document.activeElement;
    const close = (result) => {
      document.removeEventListener('keydown', onKeydown, true);
      overlay.remove();
      if (previouslyFocused && previouslyFocused.isConnected) previouslyFocused.focus();
      resolve(result);
    };
    function onKeydown(e) {
      // Captured so the dialog owns Escape/Tab while open (canvas gestures,
      // queue panel) — stopping propagation keeps those handlers out.
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        close(false);
      } else if (e.key === 'Tab') {
        e.preventDefault();
        const buttons = [cancelBtn, confirmBtn];
        const index = buttons.indexOf(document.activeElement);
        const next = e.shiftKey
          ? buttons[(index - 1 + buttons.length) % buttons.length]
          : buttons[(index + 1) % buttons.length];
        next.focus();
      }
    }
    cancelBtn.addEventListener('click', () => close(false));
    confirmBtn.addEventListener('click', () => close(true));
    // Clicks on the scrim (not the card) cancel, same as Escape.
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(false); });
    document.addEventListener('keydown', onKeydown, true);
    document.body.appendChild(overlay);
    confirmBtn.focus();
  });
}
