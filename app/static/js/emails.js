(() => {
    const $ = selector => document.querySelector(selector);
    const all = selector => [...document.querySelectorAll(selector)];
    const root = $('#builder');
    const {message, blocks, fonts} = JSON.parse($('#mail-data').textContent);
    const csrf = document.querySelector('meta[name=csrf-token]').content;
    const canvas = $('#canvas');
    const dialog = $('#mail-preview');
    const state = $('#save-state');
    let selected = -1;
    let refreshAudience;
    let dirty = false;
    let saving = false;
    let changes = 0;
    let recipient = '';
    let pendingFiles = [];
    let removed = [];
    let timer;
    let generation = 0;
    let lastField;
    const undo = [];
    const redo = [];
    const labels = {
        padding:'Side padding', paper:'Email background', background:'Background', ink:'Text color',
        accent:'Accent color', align:'Alignment', size:'Font size', space:'Vertical padding',
        label:'Label', body:'Description', text:'Text', author:'Author', url:'Link URL',
        link:'Image link', alt:'Alternative text', left_title:'Left title', left:'Left column',
        right_title:'Right title', right:'Right column', height:'Height', radius:'Corner radius',
        font:'Font family', width:'Width', color:'Color'
    };

    function el(tag, text, parent) {
        const node = document.createElement(tag);
        node.textContent = text;
        parent.append(node);
        return node;
    }

    function error(message = '') {
        const box = dialog.open ? $('#preview-error') : $('#builder-error');
        box.hidden = !message;
        box.textContent = message;
    }

    async function send(url, body) {
        const response = await fetch(url, {method:'POST', body, headers:{'X-CSRFToken':csrf}});
        if (!response.headers.get('content-type')?.includes('application/json')) {
            throw new Error(response.status === 413 ? 'Files exceed the upload limit.' : 'Could not process this request. Check your connection and retry.');
        }
        const data = await response.json();
        if (!response.ok) throw new Error(data.error);
        return data;
    }

    function changed() {
        dirty = true;
        changes++;
        state.textContent = 'Unsaved changes';
    }

    function checkpoint(field) {
        if (!field || field !== lastField) {
            undo.push(structuredClone(message.design));
            if (undo.length > 30) undo.shift();
            redo.length = 0;
        }
        lastField = field;
        $('#undo').disabled = !undo.length;
        $('#redo').disabled = !redo.length;
    }

    function restore(source, target) {
        if (!source.length) return;
        target.push(message.design);
        message.design = source.pop();
        lastField = null;
        $('#undo').disabled = !undo.length;
        $('#redo').disabled = !redo.length;
        makeFields($('#theme-fields'), message.design.theme);
        changed();
        selectBlock(-1);
        render();
    }

    $('#undo').onclick = () => restore(undo, redo);
    $('#redo').onclick = () => restore(redo, undo);
    window.addEventListener('beforeunload', e => {
        if (dirty) {
            e.preventDefault();
            e.returnValue = '';
        }
    });
    for (const field of all('#builder [name]')) {
        field.oninput = () => {
            message[field.name] = field.type === 'checkbox' ? field.checked : field.value;
            changed();
            if (field.name === 'preheader') schedule();
        };
    }
    const senderAccount = $('#sender-account');
    if (senderAccount) {
        const name = $('#email-from_name');
        const address = $('#email-from_address');
        senderAccount.onchange = () => {
            if (!senderAccount.value) return;
            name.value = senderAccount.selectedOptions[0].dataset.sender;
            address.value = senderAccount.value;
            const reply = $('#email-reply_to');
            reply.value = senderAccount.selectedOptions[0].dataset.reply || '';
            message.reply_to = reply.value;
            Object.assign(message, {from_name:name.value, from_address:address.value});
            changed();
        };
        for (const field of [name, address]) {
            field.addEventListener('input', () => { senderAccount.value = ''; });
        }
    }
    function tab(name) {
        for (const pane of all('.mail-pane')) pane.hidden = pane.id !== name;
        for (const button of all('[data-tab]')) {
            button.setAttribute('aria-pressed', button.dataset.tab === (name === 'properties' ? 'blocks' : name));
        }
        $('.mail-inspector').scrollTop = 0;
    }
    for (const button of all('[data-tab]')) {
        button.onclick = () => {
            if (matchMedia('(max-width:890px)').matches) $('.mail-inspector').scrollIntoView({block:'start'});
            if (button.dataset.tab === 'blocks') selectBlock(-1);
            else tab(button.dataset.tab);
        };
    }
    for (const button of all('[data-width]')) {
        button.onclick = () => {
            for (const item of all('[data-width]')) item.setAttribute('aria-pressed', item.dataset.width === button.dataset.width);
            root.classList.toggle('phone-mode', button.dataset.width === 'mobile');
        };
    }

    function markSelection() {
        const doc = canvas.contentDocument;
        doc?.querySelector('.selected')?.classList.remove('selected');
        doc?.querySelector('[data-block="' + selected + '"]')?.classList.add('selected');
    }
    function selectBlock(index) {
        selected = index;
        markSelection();
        if (index < 0) {
            tab('blocks');
            return;
        }
        const item = message.design.blocks[index];
        tab('properties');
        $('#block-title').textContent = item.kind;
        $('[data-action=up]').disabled = !index;
        $('[data-action=down]').disabled = index === message.design.blocks.length - 1;
        makeFields($('#property-fields'), item);
        $('.mail-inspector').scrollTop = 0;
        if (matchMedia('(max-width:890px)').matches) $('.mail-inspector').scrollIntoView({block:'start'});
    }
    $('#back-blocks').onclick = $('#unselect').onclick = () => selectBlock(-1);

    function editLayout(position, addition, remove = false) {
        const list = message.design.blocks;
        if (addition && list.length >= 80) return error('Use up to 80 blocks.');
        checkpoint();
        if (remove) list.splice(position, 1);
        else if (addition) list.splice(position, 0, structuredClone(addition));
        else list.splice(position, 0, list.splice(selected, 1)[0]);
        changed();
        selectBlock(remove ? -1 : position);
        render(true);
    }
    for (const button of all('[data-action]')) {
        button.onclick = () => {
            switch (button.dataset.action) {
                case 'up': editLayout(selected - 1); break;
                case 'down': editLayout(selected + 1); break;
                case 'copy': editLayout(selected + 1, message.design.blocks[selected]); break;
                case 'remove': editLayout(selected, null, true); break;
            }
        };
    }

    let drag;
    function draggable(node, data) {
        node.draggable = true;
        node.ondragstart = event => {
            drag = data;
            event.dataTransfer.effectAllowed = data.kind ? 'copy' : 'move';
            event.dataTransfer.setData('text/plain', data.kind || String(data.index));
        };
        node.ondragend = () => { drag = null; };
    }
    function drop(position) {
        if (!drag) return;
        if (drag.kind) editLayout(position, blocks[drag.kind]);
        else {
            const destination = position > drag.index ? position - 1 : position;
            if (destination !== drag.index) {
                selected = drag.index;
                editLayout(destination);
            }
        }
        drag = null;
    }
    function allowDrop(area, selector, key) {
        let position;
        const clear = () => area.querySelector('.drop-before,.drop-after')?.classList.remove('drop-before','drop-after');
        area.ondragover = event => {
            if (!drag) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = drag.kind ? 'copy' : 'move';
            clear();
            const target = event.target.closest(selector);
            position = message.design.blocks.length;
            if (target) {
                const rect = target.getBoundingClientRect();
                const after = event.clientY > rect.top + rect.height / 2;
                position = Number(target.dataset[key]) + Number(after);
                target.classList.add(after ? 'drop-after' : 'drop-before');
            }
        };
        area.ondragleave = clear;
        area.ondrop = event => {
            event.preventDefault();
            clear();
            drop(position ?? message.design.blocks.length);
        };
    }
    for (const button of all('[data-kind]')) {
        const kind = button.dataset.kind;
        button.onclick = () => editLayout(message.design.blocks.length, blocks[kind]);
        draggable(button, {kind});
    }
    $('#add-empty').onclick = () => selectBlock(-1);
    const order = $('#block-order');
    allowDrop(order, '[data-index]', 'index');
    function renderOrder() {
        order.replaceChildren();
        message.design.blocks.forEach((block, index) => {
            const button = el('button', '⠿   ' + block.kind, order);
            button.dataset.index = index;
            button.onclick = () => {
                selectBlock(index);
                canvas.contentDocument?.querySelector('.selected')?.scrollIntoView({block:'nearest'});
            };
            draggable(button, {index});
        });
        $('#add-empty').hidden = message.design.blocks.length !== 0;
    }

    function schedule() {
        clearTimeout(timer);
        generation++;
        timer = setTimeout(() => render(), 230);
    }
    async function render(scroll = false) {
        clearTimeout(timer);
        const current = ++generation;
        const preview = dialog.open;
        const frame = preview ? $('#preview-body') : canvas;
        if (!preview) renderOrder();
        try {
            const data = preview ? {...message, contact:recipient} : {
                design:message.design, preheader:message.preheader, editing:true
            };
            const result = await send(root.dataset.preview, new Blob([JSON.stringify(data)], {type:'application/json'}));
            if (current !== generation) return;
            error(result.problem);
            if (preview) {
                $('#preview-to').textContent = recipient ? 'To: ' + lookup.value : 'Sample contact';
                $('#preview-subject').textContent = result.subject || '(No subject)';
                $('#preview-preheader').textContent = result.preheader;
                $('#preview-from').textContent = result.sender || [message.from_name,message.from_address].filter(Boolean).join(' ');
            }
            const y = preview ? 0 : canvas.contentWindow.scrollY;
            frame.onload = () => {
                if (preview) return;
                const doc = canvas.contentDocument;
                doc.onclick = event => {
                    event.preventDefault();
                    const cell = event.target.closest('[data-block]');
                    if (cell) selectBlock(Number(cell.dataset.block));
                };
                doc.ondblclick = () => $('#property-fields textarea, #property-fields input')?.focus();
                allowDrop(doc, '[data-block]', 'block');
                markSelection();
                canvas.contentWindow.scrollTo(0, y);
                if (scroll) doc.querySelector('.selected')?.scrollIntoView({block:'nearest'});
            };
            frame.srcdoc = result.html;
        } catch (err) {
            if (current === generation) error(err.message);
        }
    }

    const picker = $('#variable-dialog');
    const variable = $('#variable-key');
    const fallback = $('#variable-fallback');
    const insert = $('#variable-insert');
    const warning = $('#variable-error');
    let target;

    function updateVariable() {
        const {field, start, end} = target;
        const text = fallback.value.trim();
        const token = '{' + variable.value + (text ? '|' + text : '') + '}';
        $('#variable-example').textContent = token;
        const length = field.value.length - (end - start) + token.length;
        const limit = field.maxLength > 0 ? field.maxLength : 12000;
        warning.hidden = length <= limit;
        warning.textContent = warning.hidden ? '' : 'This field allows up to ' + limit + ' characters.';
        insert.disabled = !warning.hidden;
        return token;
    }

    function openVariable(field) {
        let start = field.selectionStart;
        let end = field.selectionEnd;
        variable.selectedIndex = 0;
        fallback.value = field.value.slice(start,end).replace(/[\r\n]+/g,' ');
        insert.textContent = 'Insert variable';
        // Reopen a token under the cursor to edit its fallback in place.
        for (const match of field.value.matchAll(/\{([a-z_][a-z_0-9]*)(?:\|([^{}\r\n]*))?\}/gi)) {
            const next = match.index + match[0].length;
            const name = match[1].toLowerCase();
            const key = [...variable.options].some(option => option.value === name) ? name : name.replaceAll('_','');
            if (start < match.index || end > next) continue;
            if (![...variable.options].some(option => option.value === key)) continue;
            start = match.index;
            end = next;
            variable.value = key;
            fallback.value = match[2] || '';
            insert.textContent = 'Update variable';
            break;
        }
        target = {field,start,end};
        updateVariable();
        picker.showModal();
        fallback.focus();
        fallback.select();
    }
    variable.onchange = fallback.oninput = updateVariable;
    $('#variable-close').onclick = $('#variable-cancel').onclick = () => picker.close();
    $('#insert-variable').onsubmit = event => {
        event.preventDefault();
        const {field,start,end} = target;
        const token = updateVariable();
        if (insert.disabled) return;
        picker.close();
        field.setRangeText(token, start, end, 'end');
        field.focus();
        field.dispatchEvent(new Event('input', {bubbles:true}));
    };
    for (const button of all('[data-personalize]')) {
        button.onclick = () => openVariable($('#email-' + button.dataset.personalize));
    }

    function tokenButton(field, container) {
        const button = el('button','{ } Personalize',container);
        button.type = 'button';
        button.className = 'insert-token';
        button.setAttribute('aria-haspopup','dialog');
        button.onclick = () => openVariable(field);
    }

    function formatControls(field, label) {
        const tools = el('div','',label);
        tools.className = 'mail-actions format-tools';
        const apply = (prefix, suffix = '', sample = '') => {
            const start = field.selectionStart, end = field.selectionEnd;
            const text = field.value.slice(start,end) || sample;
            field.setRangeText(prefix + text + suffix, start, end, 'end');
            field.focus();
            field.dispatchEvent(new Event('input'));
        };
        for (const [name, marker] of [['Bold','**'],['Italic','*'],['Underline','__']]) {
            const button = el('button', name[0],tools);
            button.title = name;
            button.onclick = () => apply(marker,marker,'text');
        }
        tokenButton(field, tools);
    }
    function makeFields(container, item) {
        container.replaceChildren();
        const defaults = item.kind ? blocks[item.kind] : item;
        const contentKeys = ['text','body','label','url','alt','link','left_title','left','right_title','right','author'];
        const fields = [...new Set([...contentKeys.filter(key => Object.hasOwn(item,key)), ...Object.keys(defaults)])];
        for (const key of fields) {
            if (key === 'kind') continue;
            const image = item.kind === 'image' && key === 'url';
            const label = el('label', image ? 'Image URL' : labels[key],container);
            const value = item[key];
            const multiline = ['text','left','right','body'].includes(key);
            const select = key === 'align' || key === 'font';
            const field = el(select ? 'select' : multiline ? 'textarea' : 'input','',label);
            field.dataset.field = key;
            field.id = container.id + '-' + key;
            label.htmlFor = field.id;
            if (select) {
                const list = key === 'align' ? ['left','center','right'] : fonts;
                for (const name of list) field.add(new Option(name,name));
            } else if (typeof value === 'number') {
                field.type = 'number';
                label.firstChild.textContent += key === 'width' && item.kind ? ' (%)' : ' (px)';
                field.step = '1';
            } else if (['ink','paper','background','accent','color'].includes(key)) {
                field.type = 'color';
            } else if (multiline) {
                field.rows = key === 'text' && item.kind === 'text' ? 6 : 3;
                formatControls(field,label);
            } else if (['label','author','left_title','right_title'].includes(key)) {
                tokenButton(field,label);
            }
            const embedded = image && value.startsWith('data:');
            field.value = embedded ? '' : value;
            if (image) field.placeholder = embedded ? 'Uploaded image' : 'https://…';
            field.oninput = () => {
                checkpoint(field);
                item[key] = field.type === 'number' ? Number(field.value) : field.value;
                changed();
                schedule();
            };
            if (image) {
                const upload = el('label','Upload image · 2 MB max',container);
                upload.className = 'mail-upload';
                const picker = el('input','',upload);
                picker.type = 'file';
                picker.hidden = true;
                picker.accept = 'image/png,image/jpeg,image/gif,image/webp';
                picker.onchange = () => {
                    const file = picker.files[0];
                    if (!file) return;
                    if (file.size > 2 * 1024 * 1024) return error('Choose an image up to 2 MB.');
                    const reader = new FileReader();
                    reader.onload = () => {
                        if (!message.design.blocks.includes(item)) return;
                        checkpoint();
                        item.url = reader.result;
                        field.value = '';
                        field.placeholder = 'Uploaded image';
                        changed();
                        render();
                    };
                    reader.onerror = () => error('Could not read image.');
                    reader.readAsDataURL(file);
                };
            }
        }
    }

    function listFiles() {
        const list = $('#file-list');
        list.replaceChildren();
        const saved = message.attachments.filter(item => !removed.includes(item.id));
        const attachments = [...saved,...pendingFiles];
        $('#file-count').textContent = attachments.length;
        for (const file of attachments) {
            const item = el('div','',list);
            const title = el(file.url ? 'a' : 'span', file.name, item);
            if (file.url) title.href = file.url;
            el('small', Math.ceil(file.size / 1024) + ' KB', item);
            const remove = el('button','×',item);
            remove.title = 'Remove ' + file.name;
            remove.onclick = () => {
                if (file.id) removed.push(file.id);
                else pendingFiles = pendingFiles.filter(f => f !== file);
                changed();
                listFiles();
            };
        }
    }
    $('#files').onchange = event => {
        const added = [...event.target.files];
        event.target.value = '';
        const files = [...message.attachments.filter(item => !removed.includes(item.id)), ...pendingFiles, ...added];
        if (files.length > 10 || files.reduce((sum, f) => sum + f.size,0) > 20 * 1024 * 1024) {
            return error('Attach up to 10 files totaling 20 MB.');
        }
        pendingFiles.push(...added);
        changed();
        listFiles();
    };

    function listHeaders() {
        const list = $('#header-list');
        list.replaceChildren();
        for (const row of message.headers) {
            const item = el('div','',list);
            for (const key of ['name','value']) {
                const input = el('input','',item);
                input.placeholder = key === 'name' ? 'X-Name' : 'Value';
                input.setAttribute('aria-label','Header ' + key);
                input.value = row[key];
                input.oninput = () => {row[key] = input.value; changed();};
            }
            const remove = el('button','×',item);
            remove.title = 'Remove header';
            remove.onclick = () => {
                message.headers = message.headers.filter(header => header !== row);
                changed();
                listHeaders();
            };
        }
    }
    $('#add-header').onclick = () => {
        if (message.headers.length >= 30) return error('Use up to 30 headers.');
        message.headers.push({name:'X-',value:''});
        listHeaders();
        $('#header-list > :last-child input').focus();
        changed();
    };

    async function save() {
        if (saving) return;
        saving = true;
        const snapshot = changes;
        const body = new FormData();
        body.append('message', new Blob([JSON.stringify(message)], {type:'application/json'}), 'design.json');
        for (const file of pendingFiles) body.append('attachments',file);
        for (const id of removed) body.append('remove',id);
        state.textContent = 'Saving…';
        $('#save').disabled = true;
        $('#settings').inert = true;
        try {
            const result = await send(root.dataset.save,body);
            history.replaceState(null,'',result.url);
            root.dataset.save = result.save;
            message.revision = result.revision;
            message.attachments = result.attachments;
            removed = [];
            pendingFiles = [];
            listFiles();
            dirty = snapshot !== changes;
            refreshAudience?.();
            state.textContent = dirty ? 'Unsaved changes' : 'Saved';
            error();
            return result;
        } catch (err) {
            state.textContent = 'Save failed';
            if (!dialog.open) tab('settings');
            error(err.message);
        } finally {
            saving = false;
            $('#save').disabled = false;
            $('#settings').inert = false;
        }
    }
    $('#save').onclick = save;
    if ($('#send-test')) {
        const modal = $('#campaign-test');
        const address = $('#test-address');
        const status = $('#test-status');
        const confirm = $('#confirm-test');
        const close = $('#close-test');
        $('#send-test').onclick = async () => {
            if (saving || confirm.disabled) return;
            if ((dirty || !message.revision) && (!await save() || dirty)) return;
            status.textContent = '';
            close.textContent = 'Cancel';
            modal.showModal();
        };
        close.onclick = () => modal.close();
        modal.oncancel = event => {
            if (address.disabled) event.preventDefault();
        };
        $('#test-form').onsubmit = async event => {
            event.preventDefault();
            if (confirm.disabled) return;
            const body = new FormData();
            body.set('email', address.value);
            body.set('revision', message.revision);
            address.disabled = close.disabled = confirm.disabled = true;
            status.classList.remove('error');
            status.textContent = 'Sending…';
            try {
                const result = await send(root.dataset.save.replace(/\/save$/, '/send-test'), body);
                status.textContent = 'Test email sent to ' + result.sent + '.';
                close.textContent = 'Close';
            } catch (err) {
                status.classList.add('error');
                status.textContent = err.message;
            } finally {
                address.disabled = close.disabled = confirm.disabled = false;
            }
        };
    }
    if ($('#send-list')) {
        const modal = $('#campaign-send');
        const panel = $('#campaign-audience');
        const toggle = $('#toggle-audience');
        const fields = $('#audience-fields');
        const reviewTotal = $('#review-total');
        const audienceError = $('#audience-error');
        function expand(open) {
            fields.hidden = !open;
            toggle.setAttribute('aria-expanded', String(open));
            toggle.textContent = open ? 'Collapse' : 'Expand';
        }
        toggle.onclick = () => expand(fields.hidden);
        function editAudience() {
            if (modal.open) modal.close();
            expand(true);
            panel.scrollIntoView({block:'center',behavior:'smooth'});
            (all.checked ? all : list).focus({preventScroll:true});
        }
        $('#edit-recipients').onclick = editAudience;
        const list = $('#campaign-list');
        const group = $('#send-group');
        const schedule = $('#send-at');
        const rate = $('#send-rate');
        const confirm = $('#confirm-send');
        const count = $('#campaign-count');
        const problem = $('#campaign-problem');
        let confirmation;
        let requestId = 0;
        let sending = false;

        const all = $('#use-workspace');
        const chosen = new Set();
        const excluded = new Set();
        const excludeList = $('#exclude-list');
        const meter = $('#audience-progress');
        const note = $('#audience-note');
        const impact = $('#mail-impact');
        const fmt = n => n.toLocaleString('en-US');
        let controller, timer;
        function addList(picker = list, selected = chosen, container = "#chosen-lists") {
            if (!picker.value) return;
            const option = picker.selectedOptions[0];
            selected.add(option.value);
            option.disabled = true;
            picker.value = '';
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.textContent = option.textContent + '  ×';
            chip.ariaLabel = 'Remove ' + option.textContent;
            chip.onclick = () => {
                if (sending) return;
                selected.delete(option.value);
                option.disabled = false;
                chip.remove();
                review();
            };
            $(container).append(chip);
        }
        async function listRequest(token, signal) {
            const body = new FormData();
            body.set('scope',all.checked ? 'workspace' : 'lists');
            for (const id of excluded) body.append('exclude_segment',id);
            if (!all.checked) for (const id of chosen) body.append('segment',id);
            body.set('pressure_plan',impact.querySelector('select')?.value||'auto');
            body.set('send_group',group.value);
            if (rate.value) body.set('per_minute', String(rate.valueAsNumber));
            if (schedule.value) body.set('schedule',schedule.value);
            body.set('revision',message.revision);
            const url = root.dataset.save.replace(/\/save$/, '/send-list');
            if (token) {
                body.set('confirmation',token);
                return send(url,body);
            }
            body.set('live','1');
            const response = await fetch(url,{method:'POST',body,signal,headers:{'X-CSRFToken':csrf}});
            if (!response.ok) throw new Error((await response.json()).error);
            const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
            let buffer = '';
            while (true) {
                const {done,value} = await reader.read();
                if (done) break;
                buffer += value;
                const lines = buffer.split('\n');
                buffer = lines.pop();
                for (const line of lines) {
                    signal.throwIfAborted();
                    const step = JSON.parse(line);
                    if (step.confirmation) return step;
                    meter.max = step.total || 1;
                    meter.value = step.processed;
                    count.textContent = fmt(step.processed)+' of '+fmt(step.total)+' reviewed · '+fmt(step.planned)+' planned';
                    if (modal.open) reviewTotal.textContent = count.textContent;
                }
            }
            throw new Error('The count was interrupted. Update your selection to try again.');
        }

        $('#send-list').onclick = async () => {
            if (saving || sending) return;
            if (!all.checked && !chosen.size) {
                editAudience();
                audienceError.textContent = 'Choose a list or select Entire workspace before reviewing.';
                return;
            }
            if (dirty || !message.revision) {
                if (!await save() || dirty) return;
            }
            $('#campaign-subject').textContent = message.subject || '(No subject)';
            modal.showModal();
            review();
        };
        function review() {
            if (sending) return;
            const id = ++requestId;
            controller?.abort();
            clearTimeout(timer);
            confirmation = '';
            confirm.disabled = true;
            confirm.textContent = 'Send campaign';
            problem.textContent = note.textContent = audienceError.textContent = '';
            reviewTotal.textContent = 'Checking recipients…';
            $('#workspace-info').hidden = !all.checked;
            $('#include-label').hidden = all.checked;
            impact.hidden = true;
            $('#campaign-lists').hidden = all.checked;
            if (!all.checked && !chosen.size) {
                meter.value = 0;
                count.textContent = 'Add a list to count recipients.';
                return;
            }
            if (!message.revision) {
                meter.value = 0;
                count.textContent = 'Save the draft to count recipients.';
                return;
            }
            meter.removeAttribute('value');
            count.textContent = 'Finding unique contacts…';
            timer = setTimeout(async () => {
                controller = new AbortController();
                try {
                    const data = await listRequest(null,controller.signal);
                    if (id !== requestId) return;
                    meter.max = meter.value = 1;
                    count.textContent = fmt(data.planned)+(data.planned===1?' recipient':' recipients')+(data.planned===data.count?'':' · '+fmt(data.count)+' reviewed');
                    note.textContent = (all.checked ? 'Entire workspace' : chosen.size+(chosen.size===1?' list':' lists'))+
                        ' · '+fmt(data.group_skipped)+' duplicate or reserved addresses skipped.';
                    if (excluded.size) note.textContent += ' Excluded by list: '+fmt(data.list_excluded)+'.';
                    if (message.include_unsubscribed) note.textContent += ' The option to include unsubscribed contacts is enabled.';
                    if (message.bcc) note.textContent += ' Bcc on every email: '+message.bcc;
                    if (!modal.open) return;
                    reviewTotal.textContent = count.textContent;
                    const scope = all.checked ? 'Entire workspace' : chosen.size+(chosen.size===1?' selected list':' selected lists');
                    el('p',scope+(excluded.size?' · '+excluded.size+(excluded.size===1?' excluded list':' excluded lists'):''),reviewTotal);
                    const warnings = [message.include_unsubscribed && 'Includes unsubscribed contacts.',
                                      message.bcc && 'Bcc on every email: '+message.bcc].filter(Boolean);
                    if (warnings.length) el('p',warnings.join(' '),reviewTotal);
                    problem.textContent = data.problem;
                    impact.hidden = false;
                    window.sendraImpact(impact,data.impact,review);
                    confirmation = data.confirmation;
                    confirm.disabled = !visibleRate.validity.valid || !rate.validity.valid || !!data.problem || !data.planned;
                    confirm.textContent = (schedule.value ? 'Schedule for ' : 'Send to ')+fmt(data.planned);
                } catch (err) {
                    if (id !== requestId) return;
                    meter.value = 0;
                    count.textContent = 'Could not count recipients.';
                    if (modal.open) {
                        reviewTotal.textContent = count.textContent;
                        problem.textContent = err.message;
                    } else audienceError.textContent = err.message;
                }
            },250);
        }
        list.onchange = () => { addList(); review(); };
        excludeList.onchange = () => { addList(excludeList, excluded, '#excluded-lists'); review(); };
        const visibleRate = $('#audience-rate');
        visibleRate.oninput = rate.oninput = event => {
            const source = event.target;
            const target = source === rate ? visibleRate : rate;
            target.value = source.value;
            if (source.validity.badInput) {
                ++requestId;
                controller?.abort();
                clearTimeout(timer);
                confirmation = '';
                confirm.disabled = true;
                $('#audience-rate-help').textContent = $('#send-rate-help').textContent = 'Enter a whole number from 1 to 1,000.';
                return;
            }
            $('#audience-rate-help').textContent = $('#send-rate-help').textContent = !rate.validity.valid ? 'Enter a whole number from 1 to 1,000.' :
                rate.value ? 'One email every ' + Number((60/rate.valueAsNumber).toFixed(3)) + ' seconds or slower. Daily limits still apply.' :
                'Space out this send. Leave blank to use the existing sending limits.';
            review();
        };
        schedule.oninput = group.onchange = all.onchange = $('#use-lists').onchange = review;
        $('#cancel-send').onclick = () => modal.close();
        modal.onclose = () => {
            ++requestId;
            clearTimeout(timer);
            controller?.abort();
            if (!confirmation) review();
        };
        if (!panel.hidden) {
            refreshAudience = review;
            addList();
            review();
        }
        modal.oncancel = event => { if (sending) event.preventDefault(); };
        confirm.onclick = async () => {
            if (!confirmation || sending) return;
            if (dirty || saving) {
                problem.textContent = 'Reopen the Send campaign dialog to review your changes.';
                confirm.disabled = true;
                return;
            }
            sending = true;
            $('#edit-recipients').disabled = true;
            modal.querySelectorAll('[name=audience-mode],#mail-impact select').forEach(el => el.disabled = true);
            confirm.disabled = visibleRate.disabled = rate.disabled = schedule.disabled = group.disabled = excludeList.disabled = list.disabled = $('#cancel-send').disabled = true;
            try {
                const result = await listRequest(confirmation);
                const progress = new URL(root.dataset.save, location.origin);
                progress.pathname = progress.pathname.replace(/\/save$/, '/progress');
                progress.searchParams.set('batch', result.batch);
                location.assign(progress);
            } catch (err) {
                problem.textContent = err.message;
                count.textContent = '';
                list.value = '';
            } finally {
                sending = false;
                $('#edit-recipients').disabled = false;
                modal.querySelectorAll('[name=audience-mode],#mail-impact select').forEach(el => el.disabled = false);
                visibleRate.disabled = rate.disabled = schedule.disabled = false;
                group.disabled = group.hasAttribute('data-locked');
                excludeList.disabled = list.disabled = $('#cancel-send').disabled = false;
                confirmation = '';
            }
        };
    }
    document.addEventListener('keydown', event => {
        if ((event.ctrlKey || event.metaKey) && event.key === 's') {
            event.preventDefault();
            if ($('#campaign-send')?.open || $('#campaign-test')?.open) return;
            save();
        }
    });
    $('#preview').onclick = () => { dialog.showModal(); render(); };
    $('#close-preview').onclick = () => dialog.close();
    dialog.onclose = () => render();
    const recipients = $('#recipient-options');
    const lookup = $('#recipient');
    let searchTimer;
    lookup.oninput = () => {
        recipient = '';
        recipients.hidden = true;
        clearTimeout(searchTimer);
        const term = lookup.value.trim();
        render();
        if (!term) return;
        searchTimer = setTimeout(async () => {
            try {
                const response = await fetch(root.dataset.lookup + '?q=' + encodeURIComponent(term));
                if (!response.ok) throw new Error();
                const people = await response.json();
                if (term !== lookup.value.trim()) return;
                recipients.replaceChildren();
                recipients.hidden = false;
                if (!people.length) recipients.textContent = 'No contacts found';
                for (const person of people) {
                    const button = el('button', person.name + ' · ' + person.email,recipients);
                    button.onclick = () => {
                        recipient = person.id;
                        lookup.value = person.email;
                        recipients.hidden = true;
                        render();
                    };
                }
            } catch { error('Could not load matching contacts.'); }
        },240);
    };
    dialog.onclick = event => {
        if (!event.target.closest('.recipient-search')) recipients.hidden = true;
    };
    for (const button of all('[data-export]')) {
        button.onclick = async () => {
            const kind = button.dataset.export;
            button.disabled = true;
            try {
                const saved = await save();
                if (!saved || dirty) return;
                const url = saved.export.replace(/html$/,kind) + '?contact=' + encodeURIComponent(recipient);
                const response = await fetch(url);
                if (!response.ok) throw new Error((await response.json()).error);
                const link = document.createElement('a');
                link.href = URL.createObjectURL(await response.blob());
                link.download = message.internal_name + '.' + kind;
                link.click();
                setTimeout(() => URL.revokeObjectURL(link.href),30000);
            } catch (err) {
                error(err.message);
            } finally {
                button.disabled = false;
            }
        };
    }

    listFiles();
    listHeaders();
    makeFields($('#theme-fields'),message.design.theme);
    render();
})();
