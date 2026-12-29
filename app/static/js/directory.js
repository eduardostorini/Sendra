(() => {
    const form = document.querySelector('.directory-form');
    const panel = form.querySelector('#column-panel');
    const toggle = form.querySelector('[aria-controls="column-panel"]');
    const feedback = form.querySelector('.directory-feedback');
    const results = document.querySelector('[data-results]');

    function updateSelection(togglePage = false) {
        const selection = results.querySelector('[data-contact-selection]');
        if (!selection) return;
        const selectPage = selection.querySelector('[data-select-page]');
        const boxes = selection.querySelectorAll('input[name="contact_ids"], input[name="company_ids"]');
        let count = 0;
        for (const box of boxes) {
            if (togglePage) box.checked = selectPage.checked;
            if (box.checked) count++;
        }
        selectPage.checked = count > 0 && count === boxes.length;
        selectPage.indeterminate = count > 0 && count < boxes.length;
        selection.querySelector('[data-selection-count]').textContent = count || '';
        selection.querySelector('.contact-bulk-actions').hidden = count === 0;
    }

    results.addEventListener('change', event => {
        if (event.target.matches('[data-select-page], input[name="contact_ids"], input[name="company_ids"]')) {
            updateSelection(event.target.matches('[data-select-page]'));
        }
    });
    window.addEventListener('pageshow', () => updateSelection());
    const inputs = Array.from(panel.querySelectorAll('input'));
    const quick = Array.from(results.querySelectorAll('[data-column]'));
    const options = document.createElement('div');
    options.id = 'column-options';
    options.setAttribute('role', 'listbox');
    options.hidden = true;
    document.body.append(options);
    let focused;
    let highlighted = -1;
    let searchTimer;
    let hintTimer;
    let searchRequest;
    let hintRequest;

    function parameters() {
        const params = new URLSearchParams(new FormData(form));
        for (const [key, value] of [...params]) {
            if (!value.trim()) params.delete(key);
        }
        return params;
    }

    const collapse = panel.querySelector('.filter-heading button');
    function setPanel(open) {
        panel.hidden = !open;
        toggle.setAttribute('aria-expanded', String(open));
    }
    if (collapse) {
        const preference = localStorage.getItem('sendra.contactFilters');
        setPanel(preference ? preference === 'open' : matchMedia('(min-width: 1100px)').matches);
        collapse.onclick = () => {
            toggle.click();
            toggle.focus();
        };
    }
    toggle.onclick = () => {
        setPanel(panel.hidden);
        if (collapse) localStorage.setItem('sendra.contactFilters', panel.hidden ? 'closed' : 'open');
        if (!panel.hidden) inputs[0].focus();
    };

    function closeOptions() {
        clearTimeout(hintTimer);
        hintRequest?.abort();
        focused?.setAttribute('aria-expanded', 'false');
        focused?.removeAttribute('aria-activedescendant');
        focused = null;
        options.hidden = true;
    }

    function positionOptions() {
        if (!focused) return;
        const rect = focused.getBoundingClientRect();
        const width = Math.min(innerWidth - 20, Math.max(rect.width, 255));
        const above = innerHeight - rect.bottom < 180 && rect.top > innerHeight - rect.bottom;
        options.style.width = width + 'px';
        options.style.left = Math.max(10, Math.min(rect.left, innerWidth - width - 10)) + 'px';
        options.style.top = above ? 'auto' : rect.bottom + 5 + 'px';
        options.style.bottom = above ? innerHeight - rect.top + 5 + 'px' : 'auto';
        options.style.maxHeight = Math.min(260, (above ? rect.top : innerHeight - rect.bottom) - 12) + 'px';
    }

    function renderOptions(values, message) {
        options.replaceChildren();
        highlighted = -1;
        focused.removeAttribute('aria-activedescendant');
        if (!values.length) {
            const status = document.createElement('div');
            status.setAttribute('role', 'status');
            status.textContent = message;
            options.append(status);
        }
        values.forEach((value, index) => {
            const item = document.createElement('div');
            item.id = 'column-option-' + index;
            item.setAttribute('role', 'option');
            item.setAttribute('aria-selected', 'false');
            item.textContent = value;
            options.append(item);
        });
        options.hidden = false;
        focused.setAttribute('aria-expanded', 'true');
        positionOptions();
    }

    async function suggest(input) {
        hintRequest = new AbortController();
        const params = parameters();
        params.set('field', input.dataset.column || input.name);
        try {
            const response = await fetch(form.dataset.suggestions + '?' + params, {signal: hintRequest.signal});
            if (!response.ok) throw new Error();
            const values = await response.json();
            if (focused === input && !hintRequest.signal.aborted) renderOptions(values, 'No matching values');
        } catch (error) {
            if (error.name !== 'AbortError' && focused === input) renderOptions([], 'Suggestions unavailable. Type to filter.');
        }
    }

    function queueHints(input) {
        closeOptions();
        focused = input;
        renderOptions([], 'Loading suggestions…');
        hintTimer = setTimeout(() => suggest(input), 180);
    }

    async function refresh() {
        const url = location.pathname + '?' + parameters();
        const controller = new AbortController();
        searchRequest = controller;
        results.setAttribute('aria-busy', 'true');
        feedback.textContent = 'Updating…';
        try {
            const response = await fetch(url, {signal: controller.signal});
            if (!response.ok) throw new Error();
            const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
            const next = doc.querySelector('[data-results]');
            if (!next) throw new Error();
            if (quick.length) {
                // Preserve the search inputs, focus and caret across table updates.
                results.querySelector('tbody').replaceWith(next.querySelector('tbody'));
                if (results.id === 'company-results') {
                    results.querySelector('.contact-bulk-actions').replaceWith(next.querySelector('.contact-bulk-actions'));
                    results.querySelector('[data-select-page]').disabled = !results.querySelector('tbody tr');
                }
                const headers = next.querySelectorAll('.sort-link');
                results.querySelectorAll('.sort-link').forEach((link, i) => {
                    const replacement = headers[i];
                    link.closest('th').setAttribute('aria-sort', replacement.closest('th').getAttribute('aria-sort'));
                    link.replaceWith(replacement);
                });
                results.querySelector(':scope > :is(.pagination,.empty-state)')?.remove();
                results.append(next.querySelector(':scope > :is(.pagination,.empty-state)'));
            } else {
                results.replaceChildren(...next.childNodes);
            }
            updateSelection();
            panel.querySelector('a').href = doc.querySelector('#column-panel a').href;
            window.lucide?.createIcons();
            history.replaceState(null, '', url);
            feedback.textContent = '';
        } catch (error) {
            if (error.name !== 'AbortError') feedback.textContent = 'Could not update results. Try Refresh.';
        } finally {
            if (controller === searchRequest) results.removeAttribute('aria-busy');
        }
    }

    function choose(item) {
        const input = focused;
        const field = input.dataset.column || input.name;
        input.value = item.textContent;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        if (field === 'industry') form.elements.industry_exact.value = '1';
        closeOptions();
        form.requestSubmit();
    }

    options.onmousedown = event => event.preventDefault();
    options.onclick = event => {
        if (focused && event.target.matches('[role=option]')) choose(event.target);
    };
    window.addEventListener('resize', positionOptions);
    document.addEventListener('scroll', positionOptions, true);

    for (const input of [...inputs, ...quick]) {
        const field = input.dataset.column || input.name;
        const other = input.dataset.column ? form.elements[field] : quick.find(el => el.dataset.column === field);
        input.removeAttribute('list');
        input.setAttribute('role', 'combobox');
        input.setAttribute('aria-controls', options.id);
        input.setAttribute('aria-autocomplete', 'list');
        input.setAttribute('aria-expanded', 'false');
        input.onfocus = () => queueHints(input);
        input.onblur = closeOptions;
        input.onclick = () => { if (!focused) queueHints(input); };
        input.oninput = () => {
            if (other) other.value = input.value;
            if (field === 'industry') form.elements.industry_exact.value = '';
            if (other && input.dataset.column) other.dispatchEvent(new Event('input', {bubbles: true}));
            if (document.activeElement === input) queueHints(input);
        };
        input.onkeydown = event => {
            if (event.key === 'Escape' && focused) {
                event.preventDefault();
                closeOptions();
            } else if (event.key === 'Enter') {
                event.preventDefault();
                if (focused && highlighted >= 0) choose(options.children[highlighted]);
                else {
                    closeOptions();
                    form.requestSubmit();
                }
            } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                if (!focused) return queueHints(input);
                const items = options.querySelectorAll('[role=option]');
                if (!items.length) return;
                if (highlighted >= 0) items[highlighted].setAttribute('aria-selected', 'false');
                const step = event.key === 'ArrowDown' ? 1 : -1;
                highlighted = (highlighted + step + items.length) % items.length;
                const item = items[highlighted];
                item.setAttribute('aria-selected', 'true');
                input.setAttribute('aria-activedescendant', item.id);
                item.scrollIntoView({block:'nearest'});
            }
        };
        if (input.dataset.column) {
            const button = input.nextElementSibling;
            button.onmousedown = event => event.preventDefault();
            button.onclick = () => {
                if (focused === input) return closeOptions();
                input.focus();
                if (!focused) queueHints(input);
            };
        }
    }
    form.oninput = event => {
        clearTimeout(searchTimer);
        searchRequest?.abort();
        const count = Array.from(panel.querySelectorAll('input,select')).filter(input => input.value.trim()).length;
        form.querySelector('#filter-count').textContent = count || '';
        searchTimer = setTimeout(refresh, event.target.matches('select') ? 0 : 450);
    };
    form.onsubmit = event => {
        event.preventDefault();
        clearTimeout(searchTimer);
        searchRequest?.abort();
        refresh();
    };
})();
