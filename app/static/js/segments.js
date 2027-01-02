(() => {
    const form = document.querySelector('.segment-editor');
    if (!form) {
        if (document.querySelector('[data-refresh]')) {
            setTimeout(() => {
                if (!document.activeElement.matches('input,select') && !document.querySelector('[form=merge-lists]:checked')) location.reload();
            }, 3500);
        }
        return;
    }
    const builder = document.querySelector('#builder');
    const manualHelp = document.querySelector('#manual-help');
    const save = document.querySelector('#save-segment');

    const {list, addRule} = window.segmentRules(builder);

    function setMode() {
        const dynamic = form.elements.mode.value === 'dynamic';
        builder.hidden = !dynamic;
        manualHelp.hidden = dynamic;
        if (dynamic && !list.children.length) addRule();
        save.textContent = dynamic ? 'Save and build' : 'Save list';
    }
    form.querySelectorAll('[name=mode]').forEach(input => input.onchange = setMode);
    form.onsubmit = event => {
        if (!builder.hidden && !list.children.length) {
            event.preventDefault();
            addRule();
            list.querySelector('[name=field]').focus();
        }
    };
    setMode();
    builder.querySelectorAll('input,select').forEach(el => el.disabled = builder.hidden);
    form.addEventListener('change', event => {
        if (event.target.name === 'mode') {
            builder.querySelectorAll('input,select').forEach(el => el.disabled = builder.hidden);
        }
    });
})();
