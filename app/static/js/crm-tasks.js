(() => {
    const taskEditor = document.querySelector('#task-editor');
    if (taskEditor) {
        taskEditor.querySelectorAll('[data-close]').forEach(button => {
            button.onclick = () => taskEditor.close();
        });
        const form = taskEditor.querySelector('form');
        const due = form.elements.due_date;
        function openTask(card) {
            due.querySelector('[data-current]')?.remove();
            form.reset();
            form.setAttribute('action', card ? card.querySelector('form').getAttribute('action') : form.dataset.create);
            taskEditor.querySelector('h2').textContent = card ? 'Edit task' : 'Add task';
            if (card) {
                form.elements.body.value = card.querySelector('.deal-text').textContent;
                const date = card.dataset.due;
                if (![...due.options].some(option => option.value === date)) {
                    const current = new Option('Current date: ' + date.split('-').reverse().join('/'), date);
                    current.dataset.current = '';
                    due.prepend(current);
                }
                due.value = date;
            }
            taskEditor.showModal();
            form.elements.body.focus();
        }
        document.querySelector('[data-task-new]').onclick = () => openTask(null);
        document.querySelectorAll('[data-task-edit]').forEach(button => {
            button.onclick = () => openTask(button.closest('.deal-task'));
        });
    }
})();
