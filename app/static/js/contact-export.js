(() => {
    const results = document.querySelector('#contacts-table, #company-results');
    const companies = results.id === 'company-results';
    const plural = companies ? 'companies' : 'contacts';
    const singular = companies ? 'company' : 'contact';
    const field = companies ? 'company_ids' : 'contact_ids';
    const selector = '[name=' + field + ']';
    const start = document.querySelector('[data-export-start]');
    const box = document.querySelector('#contact-export');
    const bar = box.querySelector('progress');
    const title = box.querySelector('strong');
    const status = box.querySelector('output');
    const cancel = box.querySelector('button');
    const number = n => n.toLocaleString('en-US');
    let controller;

    function selection(all = false) {
        const button = results.querySelector('[data-export-selected]');
        if (!button) return;
        const toolbar = button.closest('.contact-bulk-actions');
        const toggle = toolbar.querySelector('[data-export-all]');
        if (!toggle) return;
        const checked = results.querySelectorAll(selector + ':checked').length;
        const total = Number(button.dataset.total);
        toolbar.classList.toggle('export-all', all);
        toolbar.querySelector('[data-selection-count]').textContent = number(all ? total : checked);
        toggle.hidden = checked !== results.querySelectorAll(selector).length;
        toggle.textContent = all ? 'Select this page only' : 'Select all ' + number(total) + ' filtered ' + plural + ' for export?';
    }

    results.addEventListener('change', event => {
        if (event.target.matches('[data-select-page], ' + selector)) selection();
    });
    window.addEventListener('pageshow', () => selection());
    results.addEventListener('click', event => {
        const toggle = event.target.closest('[data-export-all]');
        if (toggle) selection(!toggle.closest('.export-all'));
        if (event.target.closest('[data-export-selected]')) download();
    });
    start.addEventListener('click', download);
    cancel.onclick = () => controller ? controller.abort() : box.hidden = true;

    async function download() {
        if (controller) return;
        const button = results.querySelector('[data-export-selected]');
        if (!button || !Number(button.dataset.total) || results.getAttribute('aria-busy') === 'true') {
            alert(button && Number(button.dataset.total) ? 'Please wait for the filters to finish updating.' : 'No ' + plural + ' to export.');
            return;
        }
        const ids = results.querySelectorAll(selector + ':checked');
        const selected = ids.length && !button.closest('.export-all');
        const body = new URLSearchParams({scope: selected ? 'selected' : 'filtered'});
        if (selected) ids.forEach(input => body.append(field, input.value));
        controller = new AbortController();
        box.hidden = false;
        title.textContent = 'Exporting ' + plural;
        cancel.textContent = 'Cancel';
        status.textContent = 'Preparing CSV...';
        bar.removeAttribute('value');
        try {
            const response = await fetch(start.dataset.url + '?' + button.dataset.query, {
                method: 'POST', body, signal: controller.signal,
                headers: {'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content}
            });
            if (!response.ok || !response.headers.get('Content-Type')?.includes('application/x-ndjson')) throw Error();
            const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
            const parts = ['\uFEFF'];
            let buffer = '', total = 0, count = 0, complete = false;
            while (true) {
                const {value, done} = await reader.read();
                if (done) break;
                const lines = (buffer + value).split('\n');
                buffer = lines.pop();
                for (const line of lines) {
                    const chunk = JSON.parse(line);
                    parts.push(chunk.csv);
                    total = chunk.total ?? total;
                    count = chunk.count ?? count;
                    complete = chunk.done === true;
                    bar.max = Math.max(total, count, 1);
                    bar.value = count;
                    status.textContent = number(count) + ' of ' + number(total) + ' ' + plural + ' (' +
                        Math.floor(100 * bar.position) + '%)';
                }
            }
            if (!complete || buffer) throw Error();
            const link = document.createElement('a');
            link.href = URL.createObjectURL(new Blob(parts, {type:'text/csv;charset=utf-8'}));
            link.download = 'sendra-' + plural + '.csv';
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 60000);
            title.textContent = 'CSV ready';
            status.textContent = number(count) + ' ' + (count === 1 ? singular : plural) + ' exported. Download started.';
            bar.value = bar.max;
        } catch (error) {
            title.textContent = controller.signal.aborted ? 'Export cancelled' : 'Export failed';
            status.textContent = 'No file downloaded. You can try again.';
            bar.value = 0;
        } finally {
            controller = null;
            cancel.textContent = 'Close';
        }
    }
})();
