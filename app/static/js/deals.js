(() => {
    const editor = document.querySelector('#deal-editor');
    const moveDialog = document.querySelector('#move-deal');
    const board = document.querySelector('.deal-board');
    const feedback = document.querySelector('#deal-feedback');
    let selected;
    let dragging;
    let noticeTimer;

    function announce(text, failed = false) {
        feedback.textContent = text;
        feedback.hidden = false;
        feedback.classList.toggle('error', failed);
        clearTimeout(noticeTimer);
        noticeTimer = setTimeout(() => { feedback.hidden = true; }, 4000);
    }

    document.querySelectorAll('[data-open]').forEach(button => {
        button.addEventListener('click', () => {
            const dialog = document.getElementById(button.dataset.open);
            if (dialog === moveDialog) {
                selected = button.closest('.deal-tile');
                dialog.querySelector('select').value = selected.closest('[data-stage]').dataset.stage;
            }
            if (dialog === editor && board) {
                editor.querySelector('[name=stage_id]').value = button.dataset.target || board.querySelector('[data-stage]').dataset.stage;
            }
            dialog.showModal();
            dialog.querySelector(button.hasAttribute('data-picker') ? '[data-find]' : 'input[name=name],select')?.focus();
        });
    });
    document.querySelectorAll('[data-close]').forEach(button => {
        button.onclick = () => button.closest('dialog').close();
    });

    for (const list of document.querySelectorAll('.stage-list')) {
        const add = list.nextElementSibling;
        add.onclick = () => {
            if (list.childElementCount >= 40) return announce('Use up to 40 stages.', true);
            list.append(document.querySelector('#stage-template').content.cloneNode(true));
            list.lastElementChild.querySelector('[name=stage_name]').focus();
        };
        list.onclick = event => {
            const button = event.target.closest('button');
            if (!button) return;
            const row = button.closest('.stage-item');
            if (button.hasAttribute('data-up') && row.previousElementSibling) row.previousElementSibling.before(row);
            if (button.hasAttribute('data-down') && row.nextElementSibling) row.nextElementSibling.after(row);
            if (button.hasAttribute('data-remove') && list.childElementCount > 1) row.remove();
        };
    }

    if (!editor) return;
    const search = editor.querySelector('[data-find]');
    const matches = editor.querySelector('.matches');
    const chosen = editor.querySelector('.chosen');
    let timer;
    let controller;
    chosen.onclick = event => {
        const button = event.target.closest('button');
        if (button) button.closest('span').remove();
    };
    function clearMatches() {
        clearTimeout(timer);
        controller?.abort();
        matches.hidden = true;
    }
    editor.addEventListener('close', clearMatches);
    search.onkeydown = event => {
        if (event.key === 'Enter') {
            event.preventDefault();
            if (!matches.hidden) matches.querySelector('button')?.click();
        }
    };
    search.oninput = () => {
        clearMatches();
        const term = search.value.trim();
        if (!term) return;
        matches.hidden = false;
        matches.textContent = 'Searching…';
        controller = new AbortController();
        const signal = controller.signal;
        timer = setTimeout(async () => {
            try {
                const response = await fetch(search.dataset.find + '?q=' + encodeURIComponent(term), {signal});
                if (!response.ok) throw new Error();
                const people = await response.json();
                if (signal.aborted) return;
                const ids = new Set([...chosen.querySelectorAll('input')].map(input => input.value));
                matches.replaceChildren();
                for (const person of people) {
                    if (ids.has(person.id)) continue;
                    const result = document.createElement('button');
                    result.type = 'button';
                    result.textContent = [...new Set([person.name,person.email,person.company].filter(Boolean))].join(' · ');
                    result.onclick = () => {
                        const chip = document.createElement('span');
                        const id = document.createElement('input');
                        id.type = 'hidden';
                        id.name = 'contact_ids';
                        id.value = person.id;
                        const remove = document.createElement('button');
                        remove.type = 'button';
                        remove.textContent = '×';
                        remove.setAttribute('aria-label', 'Unlink ' + person.name);
                        chip.append(id, person.name, remove);
                        chosen.append(chip);
                        search.value = '';
                        clearMatches();
                        search.focus();
                    };
                    matches.append(result);
                }
                if (!matches.childElementCount) matches.textContent = 'No other contacts found.';
            } catch (error) {
                if (error.name !== 'AbortError') matches.textContent = 'Search failed. Try again.';
            }
        }, 280);
    };
    if (!board) return;

    function updateTotals() {
        const totals = {open:0, won:0, lost:0};
        const format = cents => board.dataset.currency + ' ' +
            (cents / 100).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
        for (const lane of board.querySelectorAll('[data-stage]')) {
            const cards = lane.querySelectorAll('.deal-tile');
            const cents = Array.from(cards).reduce((sum, card) => sum + Math.round(Number(card.dataset.amount)*100), 0);
            lane.querySelector('.deal-count').textContent = cards.length;
            lane.querySelector('header strong').textContent = format(cents);
            totals[lane.dataset.kind] += cents;
        }
        for (const [key, amount] of Object.entries(totals)) {
            document.querySelector('.deal-totals .' + key + ' strong').textContent = format(amount);
        }
    }

    async function move(card, target) {
        if (card.closest('[data-stage]') === target || card.hasAttribute('aria-busy')) return;
        card.setAttribute('aria-busy', 'true');
        const data = new FormData();
        data.set('csrf_token', document.querySelector('meta[name=csrf-token]').content);
        data.set('stage_id', target.dataset.stage);
        data.set('revision', card.dataset.revision);
        try {
            const response = await fetch(card.dataset.move, {method:'POST', body:data, headers:{Accept:'application/json'}});
            if (response.status === 409) return announce('Deal changed elsewhere. Refresh to see the latest stage.', true);
            if (!response.ok) throw new Error();
            const result = await response.json();
            if (String(result.stage) !== target.dataset.stage) throw new Error();
            card.dataset.revision = result.revision;
            target.querySelector('.deal-stack').prepend(card);
            updateTotals();
            announce('Moved to ' + target.getAttribute('aria-label'));
        } catch {
            announce('Could not confirm the move. Refresh the board and try again.', true);
        } finally {
            card.removeAttribute('aria-busy');
        }
    }
    moveDialog.querySelector('form').onsubmit = event => {
        event.preventDefault();
        const destination = moveDialog.querySelector('select').value;
        moveDialog.close();
        move(selected, board.querySelector('[data-stage="' + destination + '"]'));
    };
    function highlight(lane) {
        board.querySelector('.drop-target')?.classList.remove('drop-target');
        if (lane && lane !== dragging?.closest('[data-stage]')) lane.classList.add('drop-target');
    }
    function endDrag() {
        dragging?.classList.remove('dragging');
        highlight(null);
        dragging = null;
    }
    board.addEventListener('click', event => {
        if (event.target.closest('button, a') || window.getSelection()?.toString()) return;
        event.target.closest('.deal-tile')?.querySelector('.tile-heading a').click();
    });
    board.ondragstart = event => {
        const card = event.target.closest('.deal-tile');
        if (!card || card.hasAttribute('aria-busy')) return event.preventDefault();
        dragging = card;
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', card.dataset.move);
        requestAnimationFrame(() => dragging?.classList.add('dragging'));
    };
    board.ondragend = endDrag;
    board.ondragover = event => {
        if (!dragging) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        highlight(event.target.closest('[data-stage]'));
        const rect = board.getBoundingClientRect();
        if (event.clientX > rect.right - 55) board.scrollLeft += 25;
        if (event.clientX < rect.left + 55) board.scrollLeft -= 25;
    };
    board.ondrop = event => {
        event.preventDefault();
        const lane = event.target.closest('[data-stage]');
        if (lane && dragging) move(dragging, lane);
        endDrag();
    };
    // On touch screens only the grip captures the gesture so the board remains scrollable.
    board.onpointerdown = event => {
        const grip = event.target.closest('.grip');
        if (!grip || event.pointerType === 'mouse') return;
        const card = grip.closest('.deal-tile');
        const start = event.clientX;
        grip.setPointerCapture(event.pointerId);
        let lane;
        grip.onpointermove = e => {
            if (!dragging && Math.abs(e.clientX - start) < 7) return;
            dragging = card;
            card.classList.add('dragging');
            const bounds = board.getBoundingClientRect();
            if (e.clientX > bounds.right - 45) board.scrollLeft += 18;
            if (e.clientX < bounds.left + 45) board.scrollLeft -= 18;
            lane = document.elementFromPoint(e.clientX, e.clientY)?.closest('[data-stage]');
            highlight(lane);
        };
        grip.onpointerup = () => {
            if (dragging && lane) move(card, lane);
            if (dragging) {
                grip.addEventListener('click', click => click.stopImmediatePropagation(), {once:true, capture:true});
            }
            grip.onpointermove = null;
            endDrag();
        };
        grip.onpointercancel = () => {
            grip.onpointermove = null;
            endDrag();
        };
    };
})();
