(() => {
    const $ = selector => document.querySelector(selector);
    const root = $('#flow');
    const view = $('#flow-view');
    const world = $('#flow-world');
    const nodes = $('#flow-nodes');
    const wires = $('#flow-wires');
    const panel = $('#flow-settings');
    const library = $('#flow-library');
    const title = $('#flow-title');
    const sources = JSON.parse($('#flow-sources').textContent);
    const activate = $('#flow-activate');
    const save = $('#flow-save');
    const params = new URLSearchParams(location.search);
    const listPage = $('#automation-list');
    const csrf = () => $('meta[name=csrf-token]').content;
    async function manageAutomation(event) {
        const control = event.target.closest('[data-action]');
        if (!control) return;
        const row = control.closest('[data-automation-id]');
        const action = control.dataset.action;
        let body = {revision:Number(row.dataset.revision)};
        if (action === 'rename') {
            const current = row.querySelector('.automation-name').textContent.trim();
            const name = prompt('Automation name', current);
            if (name === null || name.trim() === current) return;
            body.name = name;
        }
        if (action === 'cancel' && !confirm('Cancel this automation? New contacts will no longer enter it. Its history will be preserved.')) return;
        control.disabled = true;
        try {
            await api('/'+row.dataset.automationId+'/'+action, {method:'POST', body:JSON.stringify(body),
                headers:{'Content-Type':'application/json','X-CSRFToken':csrf()}});
            location.reload();
        } catch (error) {
            control.disabled = false;
            alert(error.message);
        }
    }
    if (listPage) {
        listPage.onclick = manageAutomation;
        return;
    }
    // Refresh execution counts without replacing the graph or unsaved edits.
    setInterval(async ()=>{
        if (document.hidden || !record.enabled || library.disabled) return;
        const current=record;
        try {
            const latest=await api('/'+current.id);
            if (record!==current || library.disabled) return;
            if (latest.revision!==current.revision) return note('Automation changed in another tab. Reload to see the latest version.');
            Object.assign(record,latest);
            showStatus();
        } catch (error) {
            note(error.message);
        }
    },60000);
    function showStatus() {
        const live = !!record.enabled;
        activate.textContent = live ? 'Pause' : 'Activate';
        activate.classList.toggle('live',live);
        save.hidden = live;
        const status = $('#flow-state');
        status.classList.toggle('live',live);
        status.textContent = live ? 'Active' : dirty ? 'Unsaved' : record.checked ? 'Paused' : record.id ? 'Saved' : 'Draft';
        $('#flow-progress').textContent = record.checked ?
            '· Last check '+new Date(record.checked).toLocaleString()+' · '+record.completed+' completed · '+
            record.waiting+' waiting · '+record.failed+' failed' : live ? '· Awaiting first check' : '';
    }
    const groups = {
        start: ['Start with', '#ef641b'],
        email: ['Communication', '#466dea'],
        logic: ['Flow control', '#8852cb'],
        crm: ['Contacts & companies', '#11967a'],
        deals: ['Deals', '#bf6e18'],
        tools: ['Integrations & tracking', '#44718e']
    };
    const field = (label, type='text') => ({label,type});
    const list = field('Contact list', 'list');
    const form = field('Form', 'form');
    const campaign = field('Campaign', 'campaign');
    const user = field('User email', 'email');
    const tag = field('Tag', 'tag');
    const stage = field('Stage', 'stage');
    const amount = field('Amount', 'number');
    const link = field('URL', 'url');
    const period = [field('Duration','positive'), field('Unit',['Minutes','Hours','Days','Weeks'])];
    const catalog = {};
    function block(group, key, label, icon, fields=[], branches=false) {
        catalog[key] = {group, key, label, icon, fields, branches};
    }
    block('start','list','Contact list','list-checks',[list]);
    block('start','form','Form submission','clipboard-list',[form]);
    block('start','properties','Contact matches filters','list-filter');
    block('email','send','Send email to contact','mail',[campaign]);
    block('email','notify','Send email to user','mail-check',[campaign,user]);
    block('email','results','Send form results','file-output',[user,field('Subject'),field('Message','textarea')]);
    block('email','alert','Notify owner','bell',[field('Message','textarea')]);
    block('logic','delay','Wait','timer',period);
    block('logic','date','Wait until date','calendar-clock',[field('Date and time','datetime-local')]);
    block('logic','condition','If / else','git-branch',[field('Contact field'),field('Operator',['Equals','Contains','Greater than','Less than']),field('Value')],true);
    block('logic','member','In list','layers',[list],true);
    block('logic','tagged','Has tag','tag',[tag],true);
    block('logic','score','Points reached','gauge',[amount],true);
    block('logic','opened','Email opened','mail-open',[campaign,...period],true);
    block('logic','clicked','Link clicked','mouse-pointer-click',[link,...period],true);
    block('logic','submitted','Form submitted','file-check',[form,...period],true);
    block('logic','visited','Page visited','globe',[link,...period],true);
    block('logic','end','End automation','flag');
    block('crm','filter','Property filter','list-filter',[],true);
    block('crm','join','Add to list','list-plus',[list]);
    block('crm','leave','Remove from list','list-minus',[list]);
    block('crm','addTag','Add tag','tag',[tag]);
    block('crm','removeTag','Remove tag','tags',[tag]);
    block('crm','points','Adjust contact points','gauge',[amount]);
    block('crm','company','Adjust company score','building-2',[amount]);
    block('crm','update','Update contact','user-pen',[field('Field'),field('New value')]);
    block('crm','owner','Assign owner','user-round-check',[user]);
    block('crm','subscribe','Remove from do not contact list','user-check');
    block('crm','unsubscribe','Add to do not contact list','user-minus');
    block('crm','note','Add note','notebook-pen',[field('Note','textarea')]);
    block('deals','create','Create deal','handshake',[field('Deal name'),stage,amount]);
    block('deals','move','Move deal to stage','milestone',[stage]);
    block('deals','task','Create task','square-check',[field('Task'),user]);
    block('tools','utm','Record UTM tags','badge-percent');
    block('tools','asset','Download an asset','download',[link]);
    block('tools','post','Post results to another form','send',[link]);
    block('tools','integration','Push contact to integration','plug-zap',[field('Integration')]);
    block('tools','webhook','Send webhook','webhook',[link,field('Method',['POST','PUT','PATCH'])]);

    function make(tag, parent, cls='', value='') {
        const el = document.createElement(tag);
        el.className = cls;
        el.textContent = value;
        parent.append(el);
        return el;
    }
    function icon(parent, name) {
        make('i',parent).dataset.lucide = name;
    }
    function button(parent, label, fn, cls='') {
        const el = make('button',parent,cls,label);
        el.type = 'button';
        el.onclick = fn;
        return el;
    }
    function refreshIcons() { window.lucide?.createIcons(); }
    const width = 238;
    const height = 88;
    const fresh = () => ({nodes:[{id:1,kind:'start',x:0,y:0,values:[]}],edges:[]});
    let graph = fresh();
    let record = {};
    let zoom = 1, panX = 0, panY = 0;
    let pending = null, gesture = null, dirty = false;
    const past = [], future = [];
    const node = id => graph.nodes.find(n=>n.id===id);
    const spec = n => catalog[n.kind];
    const outputs = n => n.kind==='end' ? [] : spec(n)?.branches ? ['Yes','No'] : ['Next'];
    const connection = (id,port) => graph.edges.find(e=>e.from===id && e.port===port);
    const snapshot = () => JSON.stringify(graph);
    function markDirty() {
        dirty = true;
        $('#flow-state').textContent = record.enabled ? 'Active · Unsaved edits' : 'Unsaved';
    }
    function change(before=snapshot()) {
        past.push(before);
        if (past.length>80) past.shift();
        future.length=0;
        markDirty();
    }
    function restore(stack,other) {
        if (!stack.length) return;
        other.push(snapshot());
        graph=JSON.parse(stack.pop());
        resetSelection();
        markDirty();
        render();
    }
    function note(message) {
        const el = $('#flow-note');
        el.hidden = !message;
        el.textContent = message;
    }
    function resetSelection() {
        panel.hidden = true;
        pending = null;
        note('');
    }
    function palette() {
        const catalogBox = $('#flow-catalog');
        catalogBox.replaceChildren();
        const search = $('#flow-search').value.toLowerCase().trim();
        for (const [key,[name,color]] of Object.entries(groups)) {
            const matches = Object.values(catalog).filter(b=>b.group===key && b.label.toLowerCase().includes(search));
            if (!matches.length) continue;
            const box = make('details',catalogBox);
            box.open = true;
            const heading = make('summary',box,'',name);
            icon(heading,'chevron-down');
            for (const item of matches) {
                const btn = button(box,'',()=>add(item.key),'flow-block');
                btn.dataset.kind=item.key;
                btn.style.setProperty('--tone',color);
                icon(make('span',btn,'flow-symbol'),item.icon);
                make('span',btn,'',item.label);
                icon(btn,'grip-vertical');
            }
        }
        if (!catalogBox.childElementCount) make('p',catalogBox,'','No matching blocks');
        refreshIcons();
    }
    function point(event) {
        const rect = world.getBoundingClientRect();
        return {x:(event.clientX-rect.left)/zoom, y:(event.clientY-rect.top)/zoom};
    }
    function transform() {
        world.style.transform = `translate(${panX}px,${panY}px) scale(${zoom})`;
        view.style.backgroundPosition = panX+'px '+panY+'px';
        view.style.backgroundSize = (20*zoom)+'px '+(20*zoom)+'px';
        $('#flow-percent').textContent = Math.round(zoom*100)+'%';
    }
    function fit() {
        const left = Math.min(...graph.nodes.map(n=>n.x));
        const right = Math.max(...graph.nodes.map(n=>n.x+width));
        const top = Math.min(...graph.nodes.map(n=>n.y));
        const bottom = Math.max(...graph.nodes.map(n=>n.y+height+30));
        zoom = Math.min(1, (view.clientWidth-48)/(right-left), (view.clientHeight-90)/(bottom-top));
        zoom = Math.max(.2,zoom);
        panX = (view.clientWidth-(left+right)*zoom)/2;
        panY = Math.min(100,(view.clientHeight-(bottom-top)*zoom)/2)-top*zoom;
        transform();
    }
    function scale(value) {
        const prior=zoom;
        zoom=Math.max(.2,Math.min(2,value));
        panX=view.clientWidth/2+(panX-view.clientWidth/2)*zoom/prior;
        panY=view.clientHeight/2+(panY-view.clientHeight/2)*zoom/prior;
        transform();
    }
    function output(n,port) {
        return {x:n.x+width*(port==='Next'?.5:port==='Yes'?.25:.75),y:n.y+height};
    }
    function wire(start,end,edge) {
        const bend=Math.max(40,Math.abs(end.y-start.y)/2);
        const path=document.createElementNS('http://www.w3.org/2000/svg','path');
        path.setAttribute('d',`M${start.x} ${start.y} C${start.x} ${start.y+bend} ${end.x} ${end.y-bend} ${end.x} ${end.y}`);
        if (edge) {
            path.setAttribute('class',edge.port);
            path.onclick=()=>{
                change();
                graph.edges=graph.edges.filter(e=>e!==edge);
                resetSelection();
                render();
            };
            const hint=document.createElementNS(path.namespaceURI,'title');
            hint.textContent='Click to disconnect';
            path.append(hint);
        }
        wires.append(path);
    }
    function lines() {
        wires.replaceChildren();
        for (const edge of graph.edges) {
            const target=node(edge.to);
            wire(output(node(edge.from),edge.port),{x:target.x+width/2,y:target.y},edge);
        }
    }
    const hasFilters = n => n.kind==='properties' || n.kind==='filter';
    const filterLabels = Object.fromEntries([...$('#segment-rule').content.querySelectorAll('option')]
        .map(option=>[option.value,option.textContent]));
    function rulesFor(n) {
        return n.values[1] ? JSON.parse(n.values[1]) : [];
    }
    function summary(n) {
        if (hasFilters(n)) {
            const rules=rulesFor(n);
            if (!rules.length) return 'Configure filters';
            const first=rules[0];
            const extra=rules.length>1 ? '+'+(rules.length-1)+(n.values[0]==='any'?' OR':' AND')+' · ' : '';
            return extra+[filterLabels[first.field],first.operator,first.value].filter(Boolean).join(' ');
        }
        const item = spec(n);
        return item.fields.map(({type},i)=>{
            const options=sources[type];
            if (Array.isArray(type)) return n.values[i];
            return options ? options.find(([id])=>id===n.values[i])?.[1] : n.values[i];
        }).filter(Boolean).join(' · ');
    }
    function render() {
        $('.flow-hint').hidden=graph.nodes.length>1;
        nodes.replaceChildren();
        for (const n of graph.nodes) {
            const card = make('article',nodes,'flow-node');
            card.dataset.id=n.id;
            card.style.left=n.x+'px';
            card.style.top=n.y+'px';
            if (n.kind==='start') {
                card.classList.add('choose-start');
                make('strong',card,'','How do contacts enter?');
                const row=make('div',card);
                for (const key of ['list','form','properties']) {
                    const btn=button(row,'',()=>add(key),'btn');
                    icon(btn,catalog[key].icon);
                    make('span',btn,'',({list:'List',form:'Form',properties:'Filter'})[key]);
                }
                continue;
            }
            const item=spec(n);
            card.style.setProperty('--tone',groups[item.group][1]);
            if (n.id!==1) {
                const input=button(card,'',()=>connect(n.id),'flow-input');
                input.title='Connect here';
            }
            const body=button(card,'',()=>pending && n.id!==1 ? connect(n.id) : configure(n),'flow-node-body');
            icon(make('span',body,'flow-symbol'),item.icon);
            const copy=make('span',body);
            body.title=item.label+' · '+summary(n);
            make('small',copy,'',item.group==='start'?'Trigger':item.label);
            make('strong',copy,'',summary(n) || (item.fields.length?'Configure '+item.label.toLowerCase():item.label));
            icon(body,'grip-vertical');
            for (const port of outputs(n)) {
                const start=output(n,port);
                const btn=button(card,port==='Next'?'+':port,()=>startLink(n.id,port),'flow-port '+port);
                btn.dataset.port=port;
                btn.title='Drag to another block or click to add a step';
                btn.style.left=(start.x-n.x)+'px';
                btn.classList.toggle('armed',pending?.from===n.id && pending.port===port);
                if (connection(n.id,port) && port==='Next') btn.textContent='';
            }
        }
        lines();
        $('#flow-undo').disabled=!past.length;
        $('#flow-redo').disabled=!future.length;
        refreshIcons();
    }
    function startLink(from,port) {
        resetSelection();
        if (node(from).kind==='start') return;
        pending={from,port};
        note('Choose a block or connect to an input. Esc cancels.');
        render();
    }
    function connect(to) {
        if (!pending) return note('Start from an output point.');
        const {from,port}=pending;
        const stack=[to], seen=new Set();
        while (stack.length) {
            const current=stack.pop();
            if (current===from || to===1) return note('Choose a later step to avoid a loop.');
            if (seen.has(current)) continue;
            seen.add(current);
            for (const edge of graph.edges) if (edge.from===current) stack.push(edge.to);
        }
        change();
        graph.edges=graph.edges.filter(edge=>edge.from!==from || edge.port!==port);
        graph.edges.push({from,port,to});
        resetSelection();
        render();
    }
    function add(kind,position) {
        const first=node(1);
        if (kind==='filter' && first.kind==='start') kind='properties';
        const item=catalog[kind];
        if (item.group==='start') {
            change();
            Object.assign(first,{kind,values:[]},position || {});
            resetSelection();
            render();
            configure(first);
            return;
        }
        if (first.kind==='start') {
            note('Choose a list, form or filter to start.');
            return;
        }
        const prev=graph.nodes.at(-1);
        if (!pending && !position) {
            const port=outputs(prev).find(key=>!connection(prev.id,key));
            if (port) pending={from:prev.id,port};
        }
        if (!position) {
            const source=pending ? node(pending.from) : prev;
            const offset=pending?.port==='Yes'?-144:pending?.port==='No'?144:0;
            position={x:source.x+offset,y:source.y+175};
            while (graph.nodes.some(n=>Math.abs(n.x-position.x)<width && Math.abs(n.y-position.y)<135)) position.x+=270;
        }
        change();
        const id=Math.max(...graph.nodes.map(n=>n.id))+1;
        const n={id,kind,...position,values:[]};
        graph.nodes.push(n);
        if (pending && !connection(pending.from,pending.port)) graph.edges.push({...pending,to:id});
        resetSelection();
        render();
        if (position.y*zoom+panY+145>view.clientHeight || position.x*zoom+panX<0 ||
            (position.x+width)*zoom+panX>view.clientWidth) fit();
        if (item.fields.length || hasFilters(n)) configure(n);
    }
    function configure(n) {
        resetSelection();
        const item=spec(n);
        const box=$('#flow-config');
        box.replaceChildren();
        $('#flow-label').textContent=item.label;
        panel.classList.toggle('has-filters',hasFilters(n));
        panel.hidden=false;
        if (hasFilters(n)) {
            make('p',box,'flow-filter-help',n.kind==='properties'
                ? 'Enroll matching contacts now and check for new matches every 15 minutes. Each contact enters once.'
                : 'Matching contacts follow Yes. All others follow No.');
            box.append($('#flow-filter-editor').content.cloneNode(true));
            box.elements.match.value=n.values[0] || 'all';
            const rules=rulesFor(n);
            window.segmentRules(box,rules.length ? rules : [{}]);
        }
        const inputs=item.fields.map(({label,type},index)=>{
            const wrap=make('label',box,'',label);
            const options=Array.isArray(type) ? type.map(v=>[v,v]) : sources[type];
            let input;
            if (options) {
                input=make('select',wrap);
                input.add(new Option('Select…',''));
                for (const [id,name] of options) input.add(new Option(name,id));
                if (!options.length) {
                    const a=make('a',wrap,'','Create '+label.toLowerCase());
                    a.href=({form:'/s/forms',list:'/s/segments',campaign:'/s/campaigns',stage:'/s/deals',tag:'/s/contacts'})[type];
                    a.target='_blank';
                }
            } else {
                input=make(type==='textarea'?'textarea':'input',wrap);
                input.type=type==='positive'?'number':type;
                if (type==='positive') input.min=1;
            }
            input.required=true;
            input.value=n.values[index] || '';
            return input;
        });
        const actions=make('div',box,'flow-tools');
        const remove=button(actions,n.id===1?'Change trigger':'Remove',()=>{
            change();
            if(n.id===1) Object.assign(n,{kind:'start',values:[]});
            else graph.nodes=graph.nodes.filter(item=>item!==n);
            if (n.id!==1) graph.edges=graph.edges.filter(e=>e.from!==n.id && e.to!==n.id);
            resetSelection();
            render();
        },'btn');
        remove.style.color='#d54835';
        make('button',actions,'btn primary','Done');
        box.onsubmit=event=>{
            event.preventDefault();
            if (hasFilters(n)) {
                const missing=[...box.querySelectorAll('[name=value][required]')].find(el=>!el.value.trim());
                if (missing) {
                    missing.focus();
                    return note('Enter a value for each filter.');
                }
            }
            change();
            if (hasFilters(n)) {
                const filters=[...box.querySelectorAll('.rule')].map(row=>({
                    field:row.querySelector('[name=field]').value,
                    operator:row.querySelector('[name=operator]').value,
                    value:row.querySelector('[name=value]').value.trim()
                }));
                n.values=[box.elements.match.value,JSON.stringify(filters)];
            } else {
                n.values=inputs.map(el=>el.value.trim());
            }
            resetSelection();
            render();
        };
        if (hasFilters(n)) box.querySelector('[name=field]').focus();
        else if (inputs.length) inputs[0].focus();
    }
    function validate() {
        if(node(1).kind==='start') return 'Select a list, form or filter.';
        const reached=new Set([1]);
        for (const id of reached) {
            const n=node(id);
            const invalid=spec(n).fields.some(({type},index)=>{
                const value=n.values[index];
                return !value || (sources[type] && !sources[type].some(([key])=>key===value));
            });
            if (invalid || (hasFilters(n) && !rulesFor(n).length)) {
                configure(n);
                return 'Complete the block settings.';
            }
            for (const port of outputs(n)) {
                const edge=connection(id,port);
                if (edge) reached.add(edge.to);
                else if (spec(n).branches || id===1) return 'Connect the '+port+' output of '+spec(n).label+'.';
            }
        }
        if (reached.size!==graph.nodes.length) return 'Connect every block before testing.';
        return '';
    }
    function simulate() {
        resetSelection();
        const problem=validate();
        if (problem) return note(problem);
        const modal=$('#flow-run'), steps=modal.querySelector('ol'), choices=modal.querySelector('.flow-tools');
        steps.replaceChildren();
        function visit(id) {
            const n=node(id);
            choices.replaceChildren();
            const row=make('li',steps,'',spec(n).label);
            make('small',row,'',summary(n));
            if (spec(n).branches) {
                for (const port of outputs(n)) button(choices,port,()=>visit(connection(id,port).to),'btn');
            } else {
                const next=connection(id,'Next');
                if (next) return visit(next.to);
                make('b',choices,'','Flow complete');
            }
            modal.scrollTop=modal.scrollHeight;
        }
        modal.showModal();
        visit(1);
    }
    root.addEventListener('pointerdown',event=>{
        if (event.button!==0) return;
        const block=event.target.closest('.flow-block');
        const card=event.target.closest('.flow-node');
        const port=event.target.closest('.flow-port');
        const n=card && node(Number(card.dataset.id));
        const base={x:event.clientX,y:event.clientY};
        if (block) gesture={...base,kind:block.dataset.kind};
        else if (port) gesture={...base,from:n.id,port:port.dataset.port};
        else if (card && !event.target.closest('.flow-input,.choose-start button')) {
            gesture={...base,n,left:n.x,top:n.y,card,before:snapshot()};
        } else if ([view,world,wires,nodes].includes(event.target)) {
            gesture={...base,panX,panY};
        }
    });
    document.addEventListener('pointermove',event=>{
        const g=gesture;
        if (!g) return;
        const dx=event.clientX-g.x, dy=event.clientY-g.y;
        if (!g.moving && Math.hypot(dx,dy)<5) return;
        if (!g.moving) {
            g.moving=true;
            panel.hidden=true;
            if (g.kind) g.ghost=make('div',document.body,'flow-ghost',catalog[g.kind].label);
        }
        if (g.kind) {
            g.ghost.style.left=event.clientX+'px';
            g.ghost.style.top=event.clientY+'px';
        } else if (g.from) {
            lines();
            wire(output(node(g.from),g.port),point(event));
        } else if (g.n) {
            g.n.x=Math.round(g.left+dx/zoom);
            g.n.y=Math.round(g.top+dy/zoom);
            g.card.style.left=g.n.x+'px';
            g.card.style.top=g.n.y+'px';
            lines();
        } else {
            panX=g.panX+dx;
            panY=g.panY+dy;
            transform();
        }
    });
    function release(event) {
        const g=gesture;
        gesture=null;
        if (!g?.moving) return;
        g.ghost?.remove();
        const stop=click=>{
            if (!click.detail) return;
            click.preventDefault();
            click.stopPropagation();
        };
        document.addEventListener('click',stop,{capture:true,once:true});
        setTimeout(()=>document.removeEventListener('click',stop,true),0);
        const target=document.elementFromPoint(event.clientX,event.clientY);
        if (g.kind && view.contains(target)) {
            const port=target.closest('.flow-port');
            if (port) startLink(Number(port.closest('.flow-node').dataset.id),port.dataset.port);
            const pos=point(event);
            add(g.kind,{x:Math.round(pos.x-width/2),y:Math.round(pos.y-height/2)});
        } else if (g.from) {
            const card=target?.closest('.flow-node');
            startLink(g.from,g.port);
            if (card) connect(Number(card.dataset.id));
        } else if (g.n) {
            change(g.before);
            render();
        }
    }
    document.addEventListener('pointerup',release);
    document.addEventListener('pointercancel',()=>{
        gesture?.ghost?.remove();
        if (gesture?.before) graph=JSON.parse(gesture.before);
        gesture=null;
        render();
    });
    document.addEventListener('keydown',event=>{
        if (event.key==='Escape') {
            resetSelection();
            render();
        }
    });
    async function api(path,options) {
        const response=await fetch(root.dataset.url+path,options);
        if (!response.ok) {
            const data=await response.json().catch(()=>({}));
            throw new Error(data.error || 'Request failed. Reload and try again.');
        }
        return response.json();
    }
    title.oninput=markDirty;
    library.onchange=async ()=>{
        if (dirty && !confirm('Discard unsaved changes?')) {
            library.value=record.id || '';
            return;
        }
        try {
            record=library.value ? await api('/'+library.value) : {};
            graph=record.graph || fresh();
            const removed = new Set(graph.nodes.filter(n => n.kind === 'sms').map(n => n.id));
            if (removed.size) {
                graph.nodes = graph.nodes.filter(n => !removed.has(n.id));
                graph.edges = graph.edges.filter(e => !removed.has(e.from) && !removed.has(e.to));
            }
            title.value=record.name || '';
            history.replaceState(null,'',root.dataset.url+(record.id?'?draft='+record.id:'?new=1'));
            dirty=false;
            past.length=future.length=0;
            showStatus();
            resetSelection();
            render();
            fit();
            if (removed.size) {
                markDirty();
                note('A discontinued action was removed. Review the connections before saving.');
            }
        } catch (err) {
            library.value=record.id || '';
            note(err.message);
        }
    };
    save.onclick=()=>persist(false);
    activate.onclick=async ()=>{
        if (!record.enabled) return persist(true);
        activate.disabled=library.disabled=true;
        try {
            Object.assign(record,await api('/'+record.id+'/pause',{method:'POST',
                body:JSON.stringify({revision:record.revision}),headers:{
                    'Content-Type':'application/json','X-CSRFToken':$('meta[name=csrf-token]').content
                }}));
            library.selectedOptions[0].textContent=record.name;
            showStatus();
            note('');
        } catch (err) {
            note(err.message);
        } finally {
            activate.disabled=library.disabled=false;
        }
    };
    async function persist(enabled) {
        if (!panel.hidden) {
            const form=$('#flow-config');
            if (!form.reportValidity()) return;
            form.requestSubmit();
            if (!panel.hidden) return;
        }
        if (!title.value.trim()) {
            title.focus();
            return note('Enter an automation name.');
        }
        if (enabled) {
            const issue=validate();
            if (issue) return note(issue);
            const audience=node(1).kind==='properties' ? 'existing and future contacts matching the property filters'
                : node(1).kind==='list'?'existing and new list members':'new submissions from identified contacts';
            if (!confirm('Activate this automation for '+audience+'? Each contact runs once. Checks run every 15 minutes.')) return;
        }
        const payload=JSON.stringify({id:record.id,revision:record.revision,name:title.value,graph,enabled});
        const original=snapshot();
        const name=title.value;
        activate.disabled=save.disabled=library.disabled=true;
        try {
            record=await api('',{method:'POST',body:payload,headers:{
                'Content-Type':'application/json','X-CSRFToken':$('meta[name=csrf-token]').content
            }});
            record.name=name;
            let option=Array.from(library.options).find(o=>o.value===String(record.id));
            if (!option) {
                option=new Option(name,record.id);
                library.add(option,1);
            }
            option.textContent=name+(record.enabled?' · Active':'');
            library.value=record.id;
            history.replaceState(null,'',root.dataset.url+'?draft='+record.id);
            dirty=original!==snapshot() || name!==title.value;
            showStatus();
            note('');
        } catch (err) {
            note(err.message);
        } finally {
            activate.disabled=save.disabled=library.disabled=false;
        }
    };
    $('#flow-search').oninput=palette;
    $('#flow-close').onclick=resetSelection;
    $('#flow-test').onclick=simulate;
    $('#flow-end').onclick=()=>$('#flow-run').close();
    $('#flow-undo').onclick=()=>restore(past,future);
    $('#flow-redo').onclick=()=>restore(future,past);
    $('#flow-in').onclick=()=>scale(zoom+.1);
    $('#flow-out').onclick=()=>scale(zoom-.1);
    $('#flow-percent').onclick=()=>scale(1);
    $('#flow-fit').onclick=fit;
    view.onwheel=event=>{
        event.preventDefault();
        if (event.ctrlKey) scale(zoom-Math.sign(event.deltaY)*.1);
        else {
            panX-=event.deltaX;
            panY-=event.deltaY;
            transform();
        }
    };
    palette();
    render();
    fit();
    const draftId=params.get('draft');
    if (draftId && Array.from(library.options).some(opt=>opt.value===draftId)) {
        library.value=draftId;
        library.onchange();
    }
})();
