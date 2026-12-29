(() => {
    const connection = document.getElementById('monitor-connection');
    const results = document.getElementById('monitor-results');
    const filters = document.getElementById('check-filters');
    const status = filters.elements.status;
    const choices = document.getElementById('status-options');
    const options = [...choices.children];
    const start = results.querySelector('.start-checks');
    const button = start.querySelector('button');
    let highlighted;

    function syncButton() {
        const dirty = status.value !== start.elements.status.value || filters.elements.q.value.trim() !== start.elements.q.value;
        button.disabled = dirty || !Number(button.value);
        button.title = dirty ? 'Apply your filters with Search first' : '';
    }
    function closeOptions() {
        choices.hidden = true;
        status.setAttribute('aria-expanded', 'false');
        status.removeAttribute('aria-activedescendant');
        highlighted = null;
    }
    function highlight(option) {
        highlighted = option;
        for (const item of options) item.setAttribute('aria-selected', item === highlighted);
        if (option) {
            status.setAttribute('aria-activedescendant', option.id);
            option.scrollIntoView({block:'nearest'});
        }
    }
    function showOptions(term) {
        choices.hidden = false;
        status.setAttribute('aria-expanded', 'true');
        for (const item of options) item.hidden = !item.textContent.toLowerCase().includes(term);
        highlight(options.find(item => !item.hidden && item.dataset.value.toLowerCase() === term)
            || options.find(item => !item.hidden));
    }
    function choose(item) {
        status.value = item.dataset.value;
        closeOptions();
        filters.requestSubmit();
    }
    status.onfocus = () => status.select();
    status.onclick = () => showOptions('');
    status.oninput = () => {
        status.setCustomValidity('');
        showOptions(status.value.trim().toLowerCase());
    };
    status.onblur = closeOptions;
    choices.onmousedown = event => event.preventDefault();
    choices.onclick = event => {
        const item = event.target.closest('[role=option]');
        if (item) choose(item);
    };
    status.onkeydown = event => {
        if (event.key === 'Escape') {
            event.preventDefault();
            closeOptions();
        } else if (event.key === 'Enter' && !choices.hidden && highlighted) {
            event.preventDefault();
            choose(highlighted);
        } else if (['ArrowUp', 'ArrowDown'].includes(event.key)) {
            event.preventDefault();
            if (choices.hidden) return showOptions('');
            const visible = options.filter(item => !item.hidden);
            if (!visible.length) return;
            const delta = event.key === 'ArrowDown' ? 1 : -1;
            highlight(visible[(visible.indexOf(highlighted) + delta + visible.length) % visible.length]);
        }
    };
    filters.oninput = syncButton;
    filters.onsubmit = event => {
        const term = status.value.trim().toLowerCase();
        const match = options.find(item => item.dataset.value.toLowerCase() === term)
            || options.find(item => item.textContent.toLowerCase().includes(term));
        if (match) {
            status.value = match.dataset.value;
        } else {
            event.preventDefault();
            status.setCustomValidity('Choose a status from the list.');
            status.reportValidity();
        }
    };
    start.onsubmit = () => {
        clearTimeout(timer);
        button.textContent = 'Queuing…';
        start.style.pointerEvents = 'none';
    };
    let timer;
    let loading = false;

    async function refresh() {
        clearTimeout(timer);
        if (document.hidden || loading) return;
        loading = true;
        try {
            const response = await fetch(location.href, {
                headers: {'X-Validation-Refresh': '1'},
                cache: 'no-store',
                signal: AbortSignal.timeout(10000)
            });
            if (!response.ok) throw new Error();
            const snapshot = new DOMParser().parseFromString(await response.text(), 'text/html');
            if (!snapshot.querySelector('.check-panel')) throw new Error();
            // Keep the search field, focus and horizontal scroll position intact.
            for (const selector of ['.validation-progress', '.check-stats', 'header h2', 'header p', 'tbody', 'footer']) {
                const current = results.querySelector(selector);
                const next = snapshot.querySelector(selector);
                if (!current.isEqualNode(next)) current.replaceWith(next);
            }
            const updated = snapshot.querySelector('.start-checks button');
            button.value = updated.value;
            button.textContent = updated.textContent;
            syncButton();
            connection.textContent = 'Live';
            connection.classList.remove('offline');
        } catch {
            connection.textContent = 'Reconnecting…';
            connection.classList.add('offline');
        } finally {
            loading = false;
            if (!document.hidden) timer = setTimeout(refresh, 3000);
        }
    }
    document.addEventListener('visibilitychange', refresh);
    timer = setTimeout(refresh, 3000);
})();
