(() => {
    const form = document.querySelector('.segment-editor');
    if (!form) {
        if (document.querySelector('[data-refresh]')) {
            setTimeout(() => {
                if (!document.activeElement.matches('input,select')) location.reload();
            }, 3500);
        }
        return;
    }
    const config = JSON.parse(document.getElementById('segment-data').textContent);
    const list = document.querySelector('#rule-list');
    const add = document.querySelector('#add-rule');
    const builder = document.querySelector('#builder');
    const manualHelp = document.querySelector('#manual-help');
    const save = document.querySelector('#save-segment');

    function addRule(rule = {}) {
        const node = document.querySelector('#segment-rule').content.cloneNode(true);
        const row = node.querySelector('.rule');
        const field = row.querySelector('[name=field]');
        const operator = row.querySelector('[name=operator]');
        const target = row.querySelector('.rule-value');
        field.value = rule.field || 'country';

        function showValue(value = '') {
            const type = config.kinds[field.value];
            const unary = ['is empty','is not empty','is true','is false'].includes(operator.value);
            const input = document.createElement(type === 'segment' ? 'select' : 'input');
            input.name = 'value';
            input.setAttribute('aria-label', 'Filter value');
            if (type === 'segment') {
                input.add(new Option('Select a manual list', ''));
                for (const [id, label] of Object.entries(config.sources)) input.add(new Option(label, id));
            } else {
                input.type = unary ? 'hidden' : type === 'date' ? 'date' : type === 'number' ? 'number' : 'text';
                input.step = 'any';
                input.maxLength = 500;
                input.placeholder = 'Enter value';
            }
            input.required = !unary;
            input.value = unary ? '' : value;
            target.replaceChildren(input);
        }
        function showOperators() {
            const operators = config.operators[config.kinds[field.value]];
            operator.replaceChildren(...operators.map(op => new Option(op, op)));
        }
        showOperators();
        if (rule.operator) operator.value = rule.operator;
        showValue(rule.value);
        field.onchange = () => {
            showOperators();
            showValue();
        };
        operator.onchange = () => showValue(target.firstChild.value);
        row.querySelector('button').onclick = () => {
            row.remove();
            add.disabled = false;
            if (!list.children.length) add.focus();
        };
        list.append(node);
        add.disabled = list.children.length >= 20;
    }

    function setMode() {
        const dynamic = form.elements.mode.value === 'dynamic';
        builder.hidden = !dynamic;
        manualHelp.hidden = dynamic;
        if (dynamic && !list.children.length) addRule();
        save.textContent = dynamic ? 'Save and build' : 'Save list';
    }
    config.rules.forEach(addRule);
    add.onclick = () => addRule();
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
