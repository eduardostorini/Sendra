(() => {
    const form = document.querySelector('#contact-lifecycle');
    const select = form.elements.lifecycle_status;
    const feedback = form.querySelector('[role=status]');
    let previous = select.value;
    let timer;

    function showActivity(result) {
        const timeline = document.querySelector('.timeline');
        if (!timeline || !result.description) return;
        const entry = document.createElement('article');
        const icon = document.createElement('span');
        icon.className = 'timeline-icon';
        icon.textContent = '↻';
        const details = document.createElement('div');
        const title = document.createElement('b');
        title.textContent = result.description;
        const time = document.createElement('p');
        time.textContent = 'Sendra Web · ' + result.timestamp;
        details.append(title, time);
        entry.append(icon, details);
        timeline.querySelector('.empty-mini')?.remove();
        timeline.prepend(entry);
    }

    select.addEventListener('change', async () => {
        if (select.disabled || previous === select.value) return;
        const data = new FormData(form);
        select.disabled = true;
        clearTimeout(timer);
        feedback.removeAttribute('data-error');
        feedback.textContent = 'Saving…';
        try {
            const response = await fetch(form.action, {
                method: 'POST', body: data, headers: {Accept: 'application/json'}
            });
            if (!response.ok) throw new Error();
            const result = await response.json();
            previous = result.status;
            select.className = 'status status-' + previous.toLowerCase().replaceAll(' ', '-');
            feedback.textContent = 'Status saved';
            timer = setTimeout(() => { feedback.textContent = ''; }, 3000);
            showActivity(result);
        } catch {
            select.value = previous;
            feedback.setAttribute('data-error', '');
            feedback.textContent = 'Could not confirm the change. Reload to check the saved status.';
        } finally {
            select.disabled = false;
        }
    });
})();
