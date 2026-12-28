(() => {
    const panel = document.querySelector('#notifications');
    if (!panel) return;
    const bell = document.querySelector('#notification-bell');
    const list = document.querySelector('#notice-items');
    const status = document.querySelector('#notice-status');
    const markAll = document.querySelector('#notice-read');
    const key = 'sendra:notifications:' + panel.dataset.workspace;
    let items = [];
    let loading = false;

    function readIds() {
        try {
            return new Set(JSON.parse(localStorage.getItem(key) || '[]'));
        } catch {
            return new Set();
        }
    }
    let seen = readIds();
    function updateBadge() {
        let unread = 0;
        for (const row of list.children) {
            const fresh = !seen.has(row.dataset.id);
            if (fresh) unread++;
            row.classList.toggle('unread', fresh);
        }
        bell.classList.toggle('has-dot', unread > 0);
        bell.setAttribute('aria-label', unread ? 'Notifications (' + unread + ' unread)' : 'Notifications');
        markAll.disabled = !unread;
    }
    function markRead(ids) {
        for (const id of [...readIds(), ...ids]) seen.add(id);
        seen = new Set([...seen].slice(-100));
        try { localStorage.setItem(key, JSON.stringify([...seen])); } catch { /* Keep in memory. */ }
        updateBadge();
    }
    markAll.onclick = () => markRead(items.map(item => item.id));
    window.addEventListener('storage', event => {
        if (event.key === key) {
            seen = readIds();
            updateBadge();
        }
    });

    function render(events) {
        const rows = document.createDocumentFragment();
        for (const item of events) {
            const link = document.createElement('a');
            link.href = item.url;
            link.dataset.id = item.id;
            link.classList.toggle('failed', item.failed);
            link.onclick = () => markRead([item.id]);
            const title = document.createElement('b');
            title.textContent = item.title;
            const detail = document.createElement('span');
            detail.textContent = item.detail;
            const time = document.createElement('time');
            time.dateTime = item.timestamp;
            time.textContent = new Date(item.timestamp).toLocaleString();
            link.append(title, detail, time);
            rows.append(link);
        }
        items = events;
        list.replaceChildren(rows);
        updateBadge();
    }

    async function refresh() {
        if (loading || document.hidden) return;
        loading = true;
        try {
            const response = await fetch(panel.dataset.url, {cache:'no-store', signal:AbortSignal.timeout(10000)});
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (data.workspace !== panel.dataset.workspace) {
                render([]);
                status.hidden = false;
                status.textContent = 'Workspace changed. Reload this page.';
                return;
            }
            if (JSON.stringify(data.items) !== JSON.stringify(items)) render(data.items);
            status.hidden = items.length > 0;
            status.textContent = 'No notifications yet.';
        } catch {
            status.hidden = false;
            status.textContent = 'Unable to refresh notifications. Retrying…';
        } finally {
            loading = false;
        }
    }
    panel.addEventListener('toggle', () => { if (panel.matches(':popover-open')) refresh(); });
    document.addEventListener('visibilitychange', refresh);
    setInterval(refresh, 30000);
    refresh();
})();
