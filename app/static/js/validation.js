const validationBox = document.querySelector('[data-check-url]');

async function updateValidation() {
    try {
        const response = await fetch(validationBox.dataset.checkUrl, {cache: 'no-store'});
        if (response.status === 404) return;
        if (response.ok && !(await response.json()).checking) {
            location.reload();
            return;
        }
    } catch {
        validationBox.querySelector('p').textContent = 'Reconnecting to check progress…';
    }
    setTimeout(updateValidation, 1800);
}

setTimeout(updateValidation, 1200);
