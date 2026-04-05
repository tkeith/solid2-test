(() => {
  document.querySelectorAll('[data-char-input]').forEach((field) => {
    const counter = field.closest('form')?.querySelector('[data-char-count]');
    if (!counter) return;
    const sync = () => {
      counter.textContent = `${field.value.length} / ${field.maxLength || 280}`;
      counter.classList.toggle('over', field.maxLength && field.value.length > field.maxLength);
    };
    field.addEventListener('input', sync);
    sync();
  });

  document.querySelectorAll('[data-copy-url]').forEach((button) => {
    button.addEventListener('click', async () => {
      const url = button.dataset.copyUrl;
      try {
        await navigator.clipboard.writeText(url);
        const original = button.textContent;
        button.textContent = 'Copied!';
        setTimeout(() => { button.textContent = original; }, 1200);
      } catch (_err) {
        window.prompt('Copy this URL:', url);
      }
    });
  });
})();
