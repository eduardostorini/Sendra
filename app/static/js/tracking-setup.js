(() => {
  const host = document.getElementById('trk-host');
  const feedback = document.getElementById('trk-copy-feedback');
  function update() {
    const name = host.value.trim().toLowerCase().replace(/\.$/, '');
    host.setCustomValidity(name && /[\s/:?#@]/.test(name) ? 'Use apenas o subdomínio, como links.empresa.com.' : '');
    document.getElementById('trk-name').textContent = name || host.placeholder;
    feedback.textContent = '';
  }
  host.addEventListener('input', update);
  update();
  document.querySelectorAll('.trk [data-copy]').forEach(button => {
    button.addEventListener('click', async () => {
      const field = document.getElementById(button.dataset.copy);
      try {
        await navigator.clipboard.writeText(field.textContent);
        feedback.textContent = 'Copiado: ' + field.textContent;
      } catch {
        const range = document.createRange();
        range.selectNodeContents(field);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        feedback.textContent = 'Texto selecionado. Use a opção Copiar do dispositivo.';
      }
    });
  });
  document.querySelectorAll('.trk form').forEach(form => {
    form.addEventListener('submit', event => {
      if (form.hasAttribute('aria-busy')) return event.preventDefault();
      form.setAttribute('aria-busy', 'true');
      if (event.submitter) {
        event.submitter.dataset.original = event.submitter.innerHTML;
        event.submitter.textContent = event.submitter.name === 'reset' ? 'Salvando…' : 'Verificando…';
      }
    });
  });
  window.addEventListener('pageshow', () => {
    document.querySelectorAll('.trk form').forEach(form => form.removeAttribute('aria-busy'));
    document.querySelectorAll('.trk [data-original]').forEach(button => {
      button.innerHTML = button.dataset.original;
    });
    update();
  });
})();
