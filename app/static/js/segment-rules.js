// Shared by the dynamic list editor and automation property filters.
window.segmentRules = function segmentRules(builder, rules) {
    const config = JSON.parse(document.getElementById('segment-data').textContent);
    const list = builder.querySelector('#rule-list');
    const add = builder.querySelector('#add-rule');

    function refreshButtons() {
        add.disabled = list.children.length >= 20;
        const onlyRule = list.children.length === 1 && builder.id === 'flow-config';
        list.querySelectorAll('.rule button').forEach(button => {
            button.disabled = onlyRule;
            button.title = onlyRule ? 'Keep at least one filter' : 'Remove filter';
        });
    }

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
            refreshButtons();
            if (!list.children.length) add.focus();
        };
        list.append(node);
        refreshButtons();
    }
    (rules || config.rules).forEach(addRule);
    add.onclick = () => addRule();
    return {list, addRule};
};
