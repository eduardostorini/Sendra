(() => {
    const panel = document.querySelector('.send-progress');
    const phase = panel.querySelector('#send-phase');
    const bar = panel.querySelector('progress');
    const format = new Intl.NumberFormat('en-US');
    const labels = {};
    for (const counter of panel.querySelectorAll('dd')) {
        labels[counter.dataset.state] = counter.previousElementSibling.textContent;
    }
    Object.assign(labels, {Sent:'Sent', Failed:'Failed', Cancelled:'Canceled', Paused:'Paused'});

    function display({counts, recipients}) {
        const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
        const pending = (counts.Queued || 0) + (counts.Sending || 0) + (counts.Paused || 0);
        const done = total - pending;
        bar.max = total;
        bar.value = done;
        const percent = pending ? Math.floor(done * 100 / total) : 100;
        panel.querySelector('#send-percent').textContent = percent + '%';
        panel.querySelector('#send-total').textContent = format.format(done) + ' of ' + format.format(total) + ' processed';
        for (const counter of panel.querySelectorAll('dd')) {
            counter.textContent = format.format(counts[counter.dataset.state] || 0);
        }
        if (counts.Sending) phase.textContent = 'Sending emails';
        else if (counts.Queued) phase.textContent = 'Waiting to send';
        else if (counts.Paused) phase.textContent = 'Delivery paused';
        else if (counts.Cancelled) phase.textContent = 'Delivery canceled';
        else if (counts.Failed) phase.textContent = 'Delivery completed with errors';
        else phase.textContent = 'Delivery complete';

        const rows = recipients.map(({email, status}) => {
            const row = document.createElement('li');
            const badge = document.createElement('b');
            badge.dataset.state = status;
            badge.textContent = labels[status] || status;
            row.append(document.createTextNode(email), badge);
            return row;
        });
        panel.querySelector('#send-recipients').replaceChildren(...rows);
        panel.querySelector('#send-update').textContent = 'Updated at ' + new Date().toLocaleTimeString('en-US');
        return pending > 0;
    }

    async function refresh() {
        let delay = 2000;
        try {
            const response = await fetch(panel.dataset.url, {cache:'no-store', signal:AbortSignal.timeout(15000)});
            if (response.redirected) {
                phase.textContent = 'Your session expired. Sign in again to track delivery.';
                return;
            }
            if (response.status === 404) {
                phase.textContent = 'Delivery status is unavailable. Check the campaign.';
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (!display(data)) return;
            if (data.counts.Paused || document.hidden) delay = 10000;
        } catch {
            phase.textContent = 'Connection lost. Retrying…';
            delay = 5000;
        }
        setTimeout(refresh, delay);
    }
    refresh();
})();
