(() => {
    const root = document.querySelector('.wm');
    const code = document.querySelector('#wm-code');
    const install = document.querySelector('#wm-install');
    const feed = document.querySelector('#wm-live');
    const overview = document.querySelector('#wm-overview');
    let updated = Date.now();
    const error = document.querySelector('#wm-error');
    install.onclick = () => code.hidden = !code.hidden;
    code.addEventListener('click', async event => {
        const button = event.target.closest('button[data-copy]');
        if (!button) return;
        const snippet = document.getElementById(button.dataset.copy);
        const feedback = button.parentElement.querySelector('[role=status]');
        try {
            await navigator.clipboard.writeText(snippet.textContent);
            feedback.textContent = 'Copied';
        } catch {
            const range = document.createRange();
            range.selectNodeContents(snippet);
            window.getSelection().removeAllRanges();
            window.getSelection().addRange(range);
            feedback.textContent = 'Copy the selected code.';
        }
    });
    async function refresh() {
        if (!document.hidden) {
            try {
                const response = await fetch(root.dataset.live, {cache:'no-store', signal:AbortSignal.timeout(10000)});
                if (!response.ok || response.redirected) throw new Error();
                const html = await response.text();
                const firstVisit = html.trim() && install.hidden;
                if (firstVisit) {
                    install.hidden = false;
                    code.hidden = true;
                    document.querySelector('#wm-wait').hidden = true;
                }
                if (!window.getSelection().toString()) {
                    const focused = document.activeElement.closest('details')?.dataset.id;
                    const tag = document.activeElement.tagName;
                    const expanded = new Set([...feed.querySelectorAll('details[open]')].map(row => row.dataset.id));
                    feed.innerHTML = html;
                    for (const row of feed.querySelectorAll('details')) {
                        row.open = expanded.has(row.dataset.id);
                        if (row.dataset.id === focused) row.querySelector(tag)?.focus({preventScroll:true});
                    }
                }
                if (firstVisit || Date.now() - updated >= 60000) {
                    const summary = await fetch(overview.dataset.url, {cache:'no-store', signal:AbortSignal.timeout(10000)});
                    if (!summary.ok || summary.redirected) throw new Error();
                    overview.innerHTML = await summary.text();
                    updated = Date.now();
                }
                document.querySelector('#wm-active').textContent = feed.querySelector('[data-online]')?.dataset.online || '0';
                error.hidden = true;
            } catch {
                error.hidden = false;
            }
        }
        setTimeout(refresh, 3000);
    }
    setTimeout(refresh, 3000);
})();
