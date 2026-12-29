(() => {
    const panel = document.querySelector('.send-progress');
    const phase = panel.querySelector('#send-phase');
    const bar = panel.querySelector('progress');
    const format = new Intl.NumberFormat('pt-BR');
    const labels = {};
    for (const counter of panel.querySelectorAll('dd')) {
        labels[counter.dataset.state] = counter.previousElementSibling.textContent;
    }
    Object.assign(labels, {Sent:'Enviado', Failed:'Falhou', Cancelled:'Cancelado', Paused:'Pausado'});

    function display({counts, recipients}) {
        const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
        const pending = (counts.Queued || 0) + (counts.Sending || 0) + (counts.Paused || 0);
        const done = total - pending;
        bar.max = total;
        bar.value = done;
        const percent = pending ? Math.floor(done * 100 / total) : 100;
        panel.querySelector('#send-percent').textContent = percent + '%';
        panel.querySelector('#send-total').textContent = format.format(done) + ' de ' + format.format(total) + ' processados';
        for (const counter of panel.querySelectorAll('dd')) {
            counter.textContent = format.format(counts[counter.dataset.state] || 0);
        }
        if (counts.Sending) phase.textContent = 'Enviando e-mails';
        else if (counts.Queued) phase.textContent = 'Aguardando envio';
        else if (counts.Paused) phase.textContent = 'Envio pausado';
        else if (counts.Cancelled) phase.textContent = 'Envio cancelado';
        else if (counts.Failed) phase.textContent = 'Envio encerrado com falhas';
        else phase.textContent = 'Envio concluído';

        const rows = recipients.map(({email, status}) => {
            const row = document.createElement('li');
            const badge = document.createElement('b');
            badge.dataset.state = status;
            badge.textContent = labels[status] || status;
            row.append(document.createTextNode(email), badge);
            return row;
        });
        panel.querySelector('#send-recipients').replaceChildren(...rows);
        panel.querySelector('#send-update').textContent = 'Atualizado às ' + new Date().toLocaleTimeString('pt-BR');
        return pending > 0;
    }

    async function refresh() {
        let delay = 2000;
        try {
            const response = await fetch(panel.dataset.url, {cache:'no-store', signal:AbortSignal.timeout(15000)});
            if (response.redirected) {
                phase.textContent = 'Sessão expirada. Entre novamente para acompanhar.';
                return;
            }
            if (response.status === 404) {
                phase.textContent = 'Envio indisponível. Consulte a campanha.';
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (!display(data)) return;
            if (data.counts.Paused || document.hidden) delay = 10000;
        } catch {
            phase.textContent = 'Conexão interrompida. Tentando novamente…';
            delay = 5000;
        }
        setTimeout(refresh, delay);
    }
    refresh();
})();
