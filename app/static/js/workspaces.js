const workspaceForms = document.getElementById('workspace-forms');
workspaceForms.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target;
    const button = form.querySelector('button');
    if (button.disabled) return;
    const input = form.elements.namedItem('name');
    const output = workspaceForms.querySelector('output');
    const data = new FormData(form);
    button.disabled = true;
    input.readOnly = true;
    output.textContent = 'Saving…';
    try {
        const response = await fetch(form.action, {
            method: 'POST', body: data, headers: {Accept: 'application/json'}
        });
        if (!response.headers.get('content-type')?.includes('application/json')) {
            throw new Error('Refresh this page to check the workspace list before retrying.');
        }
        const result = await response.json();
        if (!response.ok) throw new Error(result.error);
        if (response.status === 201) {
            const row = workspaceForms.querySelector('template').content.firstElementChild.cloneNode(true);
            const fields = row.querySelector('form').elements;
            fields.workspace_id.value = result.id;
            fields.namedItem('name').value = result.name;
            row.querySelector('time').textContent = result.created;
            workspaceForms.querySelector('tbody').append(row);
            input.value = '';
        } else {
            input.value = result.name;
        }
        const choices = document.getElementById('workspace-choices');
        let option = Array.from(choices.children).find(button => button.value === result.id);
        if (!option) {
            option = document.createElement('button');
            option.type = 'submit';
            option.name = 'workspace_id';
            option.value = result.id;
            choices.append(option);
        }
        option.textContent = result.name;
        if (option.hasAttribute('aria-current')) {
            document.querySelector('.workspace-select b').textContent = result.name;
            document.querySelector('.workspace-select').title = result.name;
            document.querySelector('.workspace-icon').textContent = Array.from(result.name)[0];
            document.querySelector('.user-card small').textContent = result.name + ' · v0.1';
        }
        output.textContent = result.message;
    } catch (error) {
        output.textContent = error instanceof TypeError
            ? 'Connection interrupted. Refresh to check whether the workspace was saved.'
            : error.message;
    } finally {
        input.readOnly = false;
        button.disabled = false;
    }
});
