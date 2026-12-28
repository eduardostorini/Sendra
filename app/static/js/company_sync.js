(() => {
    const card = document.getElementById('company-sync');
    const error = document.getElementById('sync-offline');
    async function refresh() {
        if (!document.hidden) {
            try {
                const response = await fetch(card.dataset.url, {cache: 'no-store', signal: AbortSignal.timeout(10000)});
                if (!response.ok || response.redirected) throw new Error();
                card.innerHTML = await response.text();
                const time = card.querySelector('time');
                if (time) time.textContent = new Date(time.dateTime).toLocaleString();
                error.hidden = true;
            } catch {
                error.hidden = false;
            }
        }
        setTimeout(refresh, 2000);
    }
    refresh();
})();
