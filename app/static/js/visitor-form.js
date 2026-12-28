const form = document.querySelector('form');
if (form) {
    if (window.parent !== window) {
        window.addEventListener('message', event => {
            if (event.source !== window.parent || event.data?.type !== 'sendra:visitor') return;
            for (const [name, value] of Object.entries({
                _site: event.data.site, _visitor: event.data.visitor, _origin: event.origin
            })) {
                if (typeof value !== 'string') continue;
                const input = form.elements.namedItem(name) || document.createElement('input');
                input.type = 'hidden';
                input.name = name;
                input.value = value;
                form.append(input);
            }
        });
        window.parent.postMessage({type:'sendra:form-ready'}, '*');
    }
    const pages = Array.from(form.querySelectorAll('fieldset'));
    const back = document.querySelector('#back');
    const send = document.querySelector('#send');
    const label = send.textContent;
    let page = 0;
    function show(index) {
        page = index;
        pages.forEach((group, i) => group.hidden = i !== page);
        back.hidden = page === 0;
        send.textContent = page < pages.length - 1 ? 'Next' : label;
        form.querySelector('footer span').textContent = pages.length > 1 ? (page + 1) + ' / ' + pages.length : '';
    }
    for (const group of form.querySelectorAll('[data-required="required"]')) {
        const first = group.querySelector('input[type=checkbox]');
        if (!first) continue;
        const update = () => first.required = !group.querySelector(':checked');
        group.addEventListener('change', update);
        update();
    }
    form.noValidate = true;
    show(0);
    back.onclick = () => show(page - 1);
    form.onsubmit = event => {
        for (let i = 0; i <= page; i++) {
            const invalid = pages[i].querySelector(':invalid');
            if (invalid) {
                event.preventDefault();
                show(i);
                invalid.reportValidity();
                return;
            }
        }
        if (page < pages.length - 1) {
            event.preventDefault();
            show(page + 1);
            window.scrollTo(0, 0);
        } else send.disabled = true;
    };
    window.addEventListener('pageshow', () => send.disabled = false);
}
