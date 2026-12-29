async function dripPost(url, payload) {
    const response = await fetch(url, {
        method:'POST',
        headers:{'Content-Type':'application/json','X-CSRFToken':document.querySelector('meta[name=csrf-token]').content},
        body:JSON.stringify(payload)
    });
    const result = await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(result.error || 'Reload the page and try again.');
    return result;
}

document.querySelector('.dr-table')?.addEventListener('click', async event => {
    const button = event.target.closest('button[data-url]');
    if (!button || button.disabled) return;
    const message = button.value === 'Paused' ? 'Messages in progress may finish.' : 'Pending emails will resume automatically.';
    if (!confirm(button.textContent+' “'+button.dataset.name+'”? '+message)) return;
    button.disabled = true;
    try {
        await dripPost(button.dataset.url, {revision:Number(button.dataset.revision), status:button.value});
        location.reload();
    } catch (error) {
        button.disabled = false;
        alert(error.message);
    }
});

function dripEditor() {
    const data = JSON.parse(document.querySelector('#drip-data').textContent);
    const endpoint = document.querySelector('#drip').dataset.url.replace(/\/$/, '');
    let nextKey = 0;
    const email = day => ({day, subject:'', body:'', key:++nextKey});
    const create = () => ({name:'', list_id:new URLSearchParams(location.search).get('prospect_list')||'', account_id:data.accounts[0]?.id ?? '', steps:[email(1)], status:'Draft'});
    return {
        ...data, item:create(), current:0, preview:false, busy:false,
        target:'body', dirty:false, notice:'',
        init() {
            const key = Number(new URLSearchParams(location.search).get('id'));
            const entry = this.items.find(item => item.id === key);
            if (entry) this.load(entry);
            this.icons();
        },
        icons() {
            this.$nextTick(() => window.lucide?.createIcons());
        },
        get activeStep() { return this.item.steps[this.current]; },
        previewSubject() {
            let index = this.current;
            while (index > 0 && !this.item.steps[index].subject.trim()) index--;
            const subject = this.renderText(this.item.steps[index].subject.trim());
            return index < this.current && subject && !/^re:/i.test(subject) ? 'Re: ' + subject : subject;
        },
        get account() {
            return this.accounts.find(a => a.id === Number(this.item.account_id)) ||
                {address:'', used:0, daily_limit:0};
        },
        get canEditContent() { return this.editable || this.item.status === 'Paused'; },
        get editable() { return this.item.status === 'Draft'; },
        get listName() {
            return this.lists.find(list => list.id === Number(this.item.list_id))?.name || 'Unavailable list';
        },
        load(entry) {
            this.current = 0;
            this.item = entry ? {...entry, steps:entry.steps.map(step => ({...step,key:++nextKey}))} : create();
            this.preview = this.dirty = false;
            this.notice = '';
            this.target = 'body';
            history.replaceState(null,'',endpoint+(entry?'?id='+entry.id:'?new=1'));
            this.icons();
        },
        openItem(select) {
            if (this.dirty && !confirm('Discard unsaved changes?')) {
                select.value = this.item.id || '';
                return;
            }
            this.load(this.items.find(item => item.id === Number(select.value)));
        },
        selectStep(index) {
            this.current = index;
            this.target = 'body';
        },
        appendStep() {
            if (this.item.steps.length >= 365 || this.item.steps.at(-1).day >= 3650) {
                this.notice = 'The sequence has reached its limit.';
                return;
            }
            this.item.steps.push(email(Number(this.item.steps.at(-1).day)+1));
            this.selectStep(this.item.steps.length-1);
            this.preview = false;
            this.dirty = true;
            this.icons();
            this.$nextTick(() => this.$refs.subject.focus());
        },
        removeStep(index) {
            this.current = Math.max(0,this.current - Number(index<=this.current));
            this.item.steps.splice(index,1);
            this.dirty = true;
        },
        showBody(key) {
            const field = this.$refs.body;
            if (field.dataset.step === String(key)) return;
            field.dataset.step = key;
            if (this.activeStep.body_html) field.innerHTML = this.activeStep.body_html;
            else field.innerText = this.activeStep.body;
        },
        syncBody() {
            const field = this.$refs.body;
            this.activeStep.body = field.innerText;
            this.activeStep.body_html = field.innerHTML;
            this.dirty = true;
        },
        formatBody(command, value = null) {
            if (!this.canEditContent || this.busy) return;
            this.$refs.body.focus();
            if (command === 'createLink') {
                value = prompt('Link URL', 'https://')?.trim();
                if (!value) return;
                if (!/^(https?:[/][/]|mailto:|tel:)\S+$/i.test(value)) {
                    this.notice = 'Use an HTTP, HTTPS, email or telephone link.';
                    return;
                }
                if (window.getSelection().isCollapsed) {
                    const link = document.createElement('a');
                    link.href = link.textContent = value;
                    command = 'insertHTML';
                    value = link.outerHTML;
                }
            } else if (command === 'h2' || command === 'p') {
                value = command;
                command = 'formatBlock';
            }
            document.execCommand(command, false, value);
            this.syncBody();
        },
        previewBody() {
            const field = this.$refs.sampleBody;
            if (!this.activeStep.body_html) {
                field.textContent = this.renderText(this.activeStep.body);
                return;
            }
            field.innerHTML = this.activeStep.body_html;
            const walker = document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
            while (walker.nextNode()) walker.currentNode.data = this.renderText(walker.currentNode.data);
        },
        insertToken(key) {
            if (this.target === 'body') return this.formatBody('insertText', '{'+key+'}');
            const field = this.$refs[this.target];
            field.setRangeText('{'+key+'}',field.selectionStart,field.selectionEnd,'end');
            field.dispatchEvent(new Event('input',{bubbles:true}));
            field.focus();
        },
        renderText(text) {
            return text.replace(/\{([a-zA-Z_][a-zA-Z_0-9]*)(?:\|([^{}\r\n]*))?\}/g, (token,key,fallback) => {
                const name = this.tokens.find(item => item === key.toLowerCase()) ||
                    Object.keys(this.sample).find(item => item.replaceAll('_','') === key.toLowerCase());
                return name ? this.sample[name] || fallback || '' : token;
            });
        },
        post(path, payload) { return dripPost(endpoint + path, payload); },
        async save() {
            if (!this.canEditContent || this.busy) return false;
            const invalid = this.item.steps.findIndex((step,i) => (i === 0 && !step.subject.trim()) || !step.body.trim()
                || !Number.isInteger(step.day) || step.day>3650 || (i ? step.day<=this.item.steps[i-1].day : step.day!==1));
            if (invalid>=0) {
                this.selectStep(invalid);
                this.preview = false;
                this.notice = 'Check the day and message for email '+(invalid+1)+'. Use increasing day numbers. The first email needs a subject.';
                return false;
            }
            this.preview = false;
            await this.$nextTick();
            if (!this.$refs.editor.reportValidity()) return false;
            this.busy = true;
            try {
                const entry = await this.post('',this.item);
                this.items = [entry,...this.items.filter(item=>item.id!==entry.id)];
                const selected = this.current;
                this.load(entry);
                this.current = selected;
                this.notice = this.editable ? 'Draft saved.' : 'Changes saved. Campaign remains paused.';
                return true;
            } catch (error) {
                this.notice = error.message;
                return false;
            } finally {
                this.busy = false;
            }
        },
        async review() {
            if (this.canEditContent && (!this.item.id || this.dirty) && !await this.save()) return;
            if (!this.account.smtp && !this.smtp && this.item.status!=='Active') {
                this.notice = 'Draft saved. Configure Postal API, Resend API, SendGrid API or SMTP_HOST before activating the sequence.';
                return;
            }
            if(this.item.status==='Draft'){
                const start=document.getElementById('drip-start');
                const impact=document.getElementById('drip-impact');
                if(start.dataset.sequence!==String(this.item.id)){
                    start.value='';
                    start.dataset.sequence=this.item.id;
                    impact.replaceChildren();
                }
                let generation=0;
                const inspect = async () => {
                    const id=++generation;
                    const box=document.getElementById('drip-impact');
                    const confirm=this.$refs.confirm.querySelector('.btn.primary');
                    confirm.disabled=true;
                    const data=await this.post('/'+this.item.id+'/status',{
                        revision:this.item.revision,status:'Active',preview:true,
                        start_at:start.value?new Date(start.value).toISOString():null,
                        pressure_plan:box.querySelector('select')?.value||'auto'
                    });
                    if(id!==generation)return;
                    window.sendraImpact(box,data.impact,inspect);
                    confirm.disabled=false;
                };
                start.oninput=()=>{this.$refs.confirm.querySelector('.btn.primary').disabled=true;};
                start.onchange=()=>inspect().catch(error=>{impact.textContent=error.message;});
                try{await inspect();}catch(err){this.notice=err.message;return;}
            }
            this.$refs.confirm.showModal();
        },
        async setStatus() {
            if (this.busy) return;
            this.busy = true;
            try {
                const updated = await this.post('/'+this.item.id+'/status',{
                    start_at:this.item.status==='Draft'&&document.getElementById('drip-start').value
                        ?new Date(document.getElementById('drip-start').value).toISOString():null,
                    pressure_plan:document.querySelector('#drip-impact select')?.value||'auto',
                    revision:this.item.revision, status:this.item.status==='Active'?'Paused':'Active'
                });
                if (updated.status === 'Active') {
                    location.replace(document.getElementById('drip-start')?.value
                        ? endpoint+'/queue?sequence='+this.item.id : endpoint);
                } else {
                    location.assign(endpoint+'?id='+this.item.id);
                }
            } catch (error) {
                this.notice = error.message;
                this.$refs.confirm.close();
                this.busy = false;
            }
        }
    };
}
