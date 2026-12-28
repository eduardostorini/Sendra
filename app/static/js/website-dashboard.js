(() => {
    const root = document.querySelector('.wm');
    const code = document.querySelector('#wm-code');
    const install = document.querySelector('#wm-install');
    const feed = document.querySelector('#wm-live');
    const error = document.querySelector('#wm-error');
    install.onclick = () => code.hidden = !code.hidden;
    document.querySelector('#wm-copy').onclick = async () => {
        const snippet = document.querySelector('#wm-snippet');
        const feedback = document.querySelector('#wm-feedback');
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
    };
    async function refresh() {
        if (!document.hidden) {
            try {
                const response = await fetch(root.dataset.live, {cache:'no-store', signal:AbortSignal.timeout(10000)});
                if (!response.ok || response.redirected) throw new Error();
                const html = await response.text();
                if (html.trim() && install.hidden) {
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
                error.hidden = true;
            } catch {
                error.hidden = false;
            }
        }
        setTimeout(refresh, 3000);
    }
    setTimeout(refresh, 3000);
})();
