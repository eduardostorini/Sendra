(() => {
    const form = document.getElementById('mb-form');
    const field = name => form.elements.namedItem(name);
    const source = field('signature');
    const editor = document.getElementById('mb-visual');
    const toggle = document.getElementById('mb-html');
    const result = document.getElementById('mb-result');
    const feedback = (message, error=false) => {
        result.textContent = message;
        result.classList.toggle('mb-error',error);
    };
    function sync() {
        if (source.hidden) source.value = editor.innerHTML;
    }
    form.addEventListener('submit', sync);

    async function post(url, data) {
        const response = await fetch(url,{method:'POST',body:data,signal:AbortSignal.timeout(45000)});
        const body = await response.json().catch(()=>({}));
        if (!response.ok || response.redirected) throw new Error(body.error || 'Atualize a página e tente novamente.');
        return body;
    }
    const imap = document.getElementById('mb-imap');
    imap.onclick = async () => {
        const label = document.getElementById('mb-imap-result');
        const data = new FormData();
        for (const [key,value] of new FormData(form)) {
            if (key.startsWith('imap_') || ['account_id','csrf_token'].includes(key)) data.set(key,value);
        }
        imap.disabled = true;
        label.textContent = 'Verificando…';
        try {
            label.textContent = (await post(imap.dataset.url,data)).message;
        } catch (error) {
            label.textContent = error.message;
        } finally {
            imap.disabled = false;
        }
    };
    const provider = field('provider');
    const methods = { smtp: 'SMTP', sendgrid: 'SendGrid API', resend: 'Resend API', postal: 'Postal API' };
    const copy = document.getElementById('mb-copy-webhook');
    if (copy) {
        copy.onclick = async () => {
            const input = document.getElementById('mb-webhook');
            const status = document.getElementById('mb-copy-status');
            try {
                await navigator.clipboard.writeText(input.value);
                status.textContent = 'Link copiado.';
            } catch {
                input.select();
                status.textContent = 'Link selecionado. Copie com Ctrl+C ou Cmd+C.';
            }
        };
    }
    function chooseProvider() {
        for (const method of Object.keys(methods)) {
            const box = document.getElementById('mb-'+method);
            box.hidden = box.disabled = method !== provider.value;
        }
        document.getElementById('mb-provider-label').textContent = methods[provider.value];
        feedback('');
    }
    provider.onchange = chooseProvider;
    chooseProvider();
    const test = document.getElementById('mb-test');
    test.onclick = async () => {
        sync();
        const destination = field('test_recipient');
        destination.required = true;
        const fields = ['sender', 'address', 'reply_to', 'test_recipient'];
        if (provider.value === 'postal') fields.push('postal_host');
        if (provider.value !== 'smtp') fields.push(provider.value + '_api_key');
        else fields.push('smtp_host','smtp_port','smtp_username');
        const valid = fields.every(key => field(key).reportValidity());
        destination.required = false;
        if (!valid) return;
        const data = new FormData(form);
        for (const key of [...data.keys()]) if (key.startsWith('imap_')) data.delete(key);
        test.disabled = true;
        feedback('Testando ' + methods[provider.value] + '…');
        try {
            feedback((await post(form.dataset.test, data)).message);
        } catch (error) {
            feedback(error.message,true);
        } finally {
            test.disabled = false;
        }
    };
    function command(action, value=null) {
        editor.focus();
        document.execCommand(action,false,value);
    }
    editor.addEventListener('paste', event => {
        event.preventDefault();
        command('insertText',event.clipboardData.getData('text/plain'));
    });
    editor.ondrop = event => event.preventDefault();
    document.querySelectorAll('[data-command]').forEach(btn => {
        btn.onmousedown = event => event.preventDefault();
        btn.onclick = () => {
            const action = btn.dataset.command;
            if (action === 'createLink') {
                const link = prompt('Endereço do link','https://');
                if (link && /^(https?:\/\/|mailto:|tel:)/i.test(link)) command(action,link);
            } else if (['blockquote','code'].includes(action)) {
                command('formatBlock', action === 'code' ? 'pre' : action);
            } else command(action);
        };
    });
    const block = document.getElementById('mb-block');
    block.onchange = () => command('formatBlock',block.value);
    toggle.onclick = async () => {
        if (source.hidden) sync();
        else {
            const data = new FormData();
            data.set('csrf_token',field('csrf_token').value);
            data.set('signature',source.value);
            toggle.disabled = true;
            try {
                editor.innerHTML = (await post(form.dataset.clean,data)).html;
            } catch (err) {
                alert(err.message);
                return;
            } finally {
                toggle.disabled = false;
            }
        }
        source.hidden = !source.hidden;
        editor.hidden = !source.hidden;
        toggle.setAttribute('aria-pressed', String(!source.hidden));
        document.querySelectorAll('[data-command],#mb-block').forEach(el=>el.disabled=!source.hidden);
        (source.hidden ? editor : source).focus();
    };
    const variables = document.getElementById('mb-vars');
    variables.onchange = () => {
        if (!variables.value) return;
        const token = '{'+variables.value+'}';
        if (source.hidden) command('insertText',token);
        else source.setRangeText(token,source.selectionStart,source.selectionEnd,'end');
        variables.value = '';
    };
    function preview() {
        const phrase = field('unsubscribe').value.trim();
        const preview = document.getElementById('mb-preview');
        const match = /descadastrar-se/i.exec(phrase);
        const link = document.createElement('span');
        link.textContent = match ? match[0] : 'Descadastrar-se';
        preview.replaceChildren(match ? phrase.slice(0,match.index) : phrase+' ', link,
            match ? phrase.slice(match.index+match[0].length) : '');
    }
    field('unsubscribe').oninput = preview;
    preview();
})();
