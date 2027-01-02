async function dripPost(url, payload, signal, progress) {
    const response = await fetch(url, {
        method:'POST',signal,
        headers:{'Content-Type':'application/json','X-CSRFToken':document.querySelector('meta[name=csrf-token]').content},
        body:JSON.stringify(payload)
    });
    if (response.ok && progress) {
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = '';
        while (true) {
            const {value,done} = await reader.read();
            if (done) break;
            buffer += value;
            const lines = buffer.split('\n');
            buffer = lines.pop();
            for (const line of lines) {
                signal.throwIfAborted();
                const step = JSON.parse(line);
                if (step.review) return step;
                progress(step);
            }
        }
        throw new Error('Review interrupted. Please try again.');
    }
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
    let countTimer, countRequest, reviewRequest, poll;
    const prospect = Number(new URLSearchParams(location.search).get('prospect_list'));
    const create = () => ({name:'', calendar_id:'', one_per_company:false, stop_conversion:false, stop_on_reply:true, track_opens:true, track_clicks:true, list_ids:prospect?[prospect]:[], exclude_ids:[], account_id:data.accounts[0]?.id ?? '', steps:[email(1)], status:'Draft'});
    return {
        ...data, item:create(), current:0, preview:false, busy:false,
        target:'body', dirty:false, notice:'',
        audienceLabel:'Add a recipient list to get started.', counting:false, countReady:false,
        reviewToken:'', reviewLabel:'',
        init() {
            const key = Number(new URLSearchParams(location.search).get('id'));
            const entry = this.items.find(item => item.id === key);
            if (entry) this.load(entry); else this.countAudience();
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
        get calendarHours() {
            if (!this.item.calendar_id) return 'Every day · 24 hours';
            const cal=this.calendars.find(c=>c.id===Number(this.item.calendar_id));
            if (!cal) return 'Calendar unavailable';
            const days=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
            return cal.name+' · '+Object.entries(cal.windows).map(([day,ranges])=>
                days[day]+' '+ranges.map(range=>range.join('–')).join(', ')).join(' · ');
        },
        get canEditContent() { return this.editable || this.item.status === 'Paused'; },
        get editable() { return this.item.status === 'Draft'; },
        listLabel(id) { return this.lists.find(list=>list.id===id)?.name || 'Unavailable list #'+id; },
        get listName() { return this.item.list_ids.map(id=>this.listLabel(id)).join(', '); },
        get enrolled() { return Object.values(this.stats[this.item.id] || {}).reduce((n,x)=>n+x,0); },
        get finished() {
            const row = this.stats[this.item.id] || {};
            return this.enrolled - (row.Pending||0) - (row.Sending||0) - (row.Paused||0);
        },
        addList(field,select) {
            const key=Number(select.value);
            select.value='';
            if (!key || this.item[field].includes(key)) return;
            this.item[field].push(key);
            this.dirty=true;
            this.countAudience();
        },
        removeList(field,id) {
            this.item[field]=this.item[field].filter(key=>key!==id);
            this.dirty=true;
            this.countAudience();
        },
        summary(data) {
            const fmt = n=>n.toLocaleString('en-US');
            return fmt(data.new+data.continuing)+' eligible contacts'+(this.item.status==='Paused'
                ? ' · '+fmt(data.continuing)+' continuing · '+fmt(data.new)+' new' : '')
                +(data.company_skipped ? ' · '+fmt(data.company_skipped)+' skipped by company limit' : '');
        },
        countAudience() {
            clearTimeout(countTimer);
            countRequest?.abort();
            this.countReady=this.counting=false;
            if (!this.canEditContent || !this.item.list_ids.length) {
                this.audienceLabel='Add at least one recipient list.';
                return;
            }
            this.counting=true;
            this.audienceLabel='Counting unique recipients…';
            countTimer=setTimeout(async ()=>{
                const request=countRequest=new AbortController();
                try {
                    const {id,list_ids,exclude_ids,one_per_company}=this.item;
                    const result=await dripPost(endpoint+'/audience',{id,list_ids,exclude_ids,one_per_company},request.signal);
                    if (!request.signal.aborted) {
                        this.audienceLabel=this.summary(result);
                        this.countReady=true;
                    }
                } catch(err) {
                    if (!request.signal.aborted) this.audienceLabel=err.message;
                } finally {
                    if (!request.signal.aborted) this.counting=false;
                }
            },300);
        },
        watchProgress() {
            clearInterval(poll);
            if (this.item.status!=='Active') return;
            const key=this.item.id;
            poll=setInterval(async ()=>{
                if (document.hidden) return;
                try {
                    const response=await fetch(endpoint+'/'+key+'/progress',{cache:'no-store'});
                    if (!response.ok || response.redirected) return;
                    const result=await response.json();
                    if (key!==this.item.id) return;
                    this.stats[key]=result.counts;
                    if (result.status!=='Active') {
                        clearInterval(poll);
                        this.notice='Campaign status changed. Reload to view the latest version.';
                    }
                } catch {}
            },5000);
        },
        load(entry) {
            this.current = 0;
            this.item = entry ? {...entry, calendar_id:entry.calendar_id || '', list_ids:[...entry.list_ids], exclude_ids:[...entry.exclude_ids], steps:entry.steps.map(step => ({...step,key:++nextKey}))} : create();
            this.preview = this.dirty = false;
            this.countAudience();
            this.watchProgress();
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
            if (!this.item.list_ids.length) {
                this.notice='Select at least one recipient list.';
                return false;
            }
            this.item.list_id=this.item.list_ids[0];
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
                const entry = await this.post('',{...this.item,calendar_id:Number(this.item.calendar_id)||null});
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
            this.reviewToken='';
            this.$refs.confirm.showModal();
            if (!this.canEditContent) return;
            const start=document.getElementById('drip-start');
            const box=document.getElementById('drip-impact');
            const meter=document.getElementById('dr-review-meter');
            start.value='';
            box.replaceChildren();
            const inspect=async ()=>{
                this.cancelReview();
                const request=reviewRequest=new AbortController();
                meter.removeAttribute('value');
                this.reviewLabel='Reviewing recipients…';
                try {
                    const data=await dripPost(endpoint+'/'+this.item.id+'/status',{
                        revision:this.item.revision,status:'Active',preview:true,live:true,
                        start_at:start.value?new Date(start.value).toISOString():null,
                        pressure_plan:box.querySelector('select')?.value||'auto'
                    },request.signal,step=>{
                        meter.max=step.total||1;
                        meter.value=step.processed;
                        this.reviewLabel=step.processed.toLocaleString('en-US')+' of '+step.total.toLocaleString('en-US')+' new contacts reviewed';
                    });
                    if (request.signal.aborted) return;
                    meter.max=meter.value=1;
                    this.reviewLabel=this.summary(data);
                    if (data.impact.total) window.sendraImpact(box,data.impact,inspect);
                    else box.replaceChildren();
                    if (data.new+data.continuing) this.reviewToken=data.review;
                } catch(error) {
                    if (!request.signal.aborted) {
                        this.reviewLabel=error.message;
                        meter.value=0;
                    }
                }
            };
            start.oninput=()=>this.cancelReview();
            start.onchange=inspect;
            await inspect();
        },
        cancelReview() {
            reviewRequest?.abort();
            this.reviewToken='';
        },
        async setStatus() {
            if (this.busy || (this.canEditContent && !this.reviewToken)) return;
            this.busy = true;
            try {
                const updated = await this.post('/'+this.item.id+'/status',{
                    review:this.reviewToken,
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

document.querySelectorAll('.dr-library button[data-results]').forEach(button => {
    const panel = document.getElementById(button.getAttribute('aria-controls'));
    const cell = panel.cells[0];
    button.addEventListener('click', async () => {
        const expand = panel.hidden;
        panel.hidden = !expand;
        button.setAttribute('aria-expanded', String(expand));
        button.firstElementChild.textContent = expand ? '▾' : '▸';
        if (!expand || cell.hasAttribute('aria-busy')) return;
        cell.setAttribute('aria-busy', 'true');
        cell.textContent = 'Loading email results…';
        try {
            const response = await fetch(button.dataset.results, {redirect: 'error'});
            if (!response.ok) throw new Error();
            cell.innerHTML = await response.text();
        } catch {
            cell.textContent = 'Could not load results. Close and reopen to retry.';
        } finally {
            cell.removeAttribute('aria-busy');
        }
    });
});
