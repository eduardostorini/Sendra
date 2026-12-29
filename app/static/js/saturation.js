(() => {
    const root = document.querySelector('#pressure');
    if (!root) return;
    const base = '/s/saturation';
    const tab = root.dataset.tab;
    const $ = sel => root.querySelector(sel);
    const $$ = sel => [...root.querySelectorAll(sel)];
    const config = JSON.parse($('#rules-data').textContent);
    const settings = config.settings;
    const tones = ['#20956b','#d49a0c','#f76014','#db3645','#464552'];
    const labels = value => String(value ?? '—').replaceAll('_',' ');
    const date = stamp => stamp ? new Date(stamp).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'}) : '—';
    const charts = new Map();
    const actions = new Map();
    let seq = 0, page = 1, tick = 0;
    const escape = val => String(val ?? '—').replace(/[&<>"']/g, x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
    const option = (k,v=k) => '<option value="'+escape(k)+'">'+escape(labels(v))+'</option>';
    const options = arr => arr.map(x=>option(x)).join('');
    function button(text,callback,style='') {
        const id = ++seq;
        actions.set(id,callback);
        return '<button type="button" class="'+style+'" data-click="'+id+'">'+escape(text)+'</button>';
    }
    function message(t='') { $('#pressure-message').textContent=t; }
    async function api(path, body) {
        const response = await fetch(base+path,body===undefined ? {} : {
            method:'POST', headers:{'X-CSRFToken':document.querySelector('meta[name="csrf-token"]').content,
            'Content-Type':'application/json'},body:JSON.stringify(body)});
        const data = await response.json().catch(()=>({error:'Request failed ('+response.status+')'}));
        if (!response.ok) throw new Error(data.error || 'Refresh the page and try again.');
        return data;
    }
    function table(headers, rows) {
        return '<table><thead><tr>'+headers.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>'+
            (rows.length ? rows.map(row=>'<tr>'+row.map(value=>'<td>'+value+'</td>').join('')+'</tr>').join(''):
            '<tr><td colspan="'+headers.length+'">No matching records.</td></tr>')+'</tbody></table>';
    }
    function score(value,id) {
        const level = settings.thresholds.findLastIndex(t=>value>=t);
        const label = value+'% · '+config.levels[level];
        return '<button type="button" class="meter" style="--tone:'+tones[level]+';--value:'+value+'%" '+
            (id?'data-person="'+escape(id)+'"':'disabled')+'>'+escape(label)+'<i></i></button>';
    }
    function chart(id, values, type='bar', filter) {
        const canvas = $('#'+id+' canvas');
        if (!canvas || !window.Chart) return;
        charts.get(id)?.destroy();
        const names=Object.keys(values);
        const line = type==='line';
        const level = id==='plot-levels';
        charts.set(id,new Chart(canvas,{type,data:{labels:names,datasets:[{
            data:Object.values(values),backgroundColor:level?tones:line?'#fe65131a':'#ff823f',
            tension:.28,pointRadius:2,fill:line,borderRadius:5,borderColor:line?'#fa5800':'transparent',borderWidth:line?2:0}]},
            options:{responsive:true,maintainAspectRatio:false,animation:false,
                onClick:(_,entries)=>{
                    if(!filter||!entries.length) return;
                    const i=entries[0].index;
                    location.href=base+'/contacts?'+filter+'='+encodeURIComponent(level?i:names[i]);
                },plugins:{legend:{display:level,position:'right'},tooltip:{enabled:true}},
                scales:level?{}:{x:{grid:{display:false},ticks:{maxRotation:0,maxTicksLimit:7,callback(index){
                    return names[index]?.slice(0,16);
                }}},y:{beginAtZero:true,grid:{color:'#8997a31a'}}}}}));
    }
    function dashboard(data) {
        const cards={total:'Monitored contacts',available:'Available',watch:'Attention',paused:'Paused',
            suspended:'Suspended',companies:'Saturated companies',prevented:'Prevented today',
            moved:'Rescheduled',tomorrow:'Available in 24h',mean:'Average saturation'};
        $('#stats').innerHTML=Object.entries(cards).map(([k,v],i)=>'<div style="--tone:'+
            (tones[i-1]||'#f76615')+'"><small>'+v+'</small><b>'+(data.stats[k]||0).toLocaleString()+
            (k==='mean'?'%':'')+'</b></div>').join('');
        chart('plot-trend',data.trend,'line');
        chart('plot-levels',Object.fromEntries(config.levels.map((x,i)=>[x,data.levels[i]])),'doughnut','level');
        for (const [key,values] of Object.entries(data.series)) chart('plot-'+key,values,'bar',key==='volume'?'q':key);
        chart('plot-forecast',data.forecast,'line');
        const max=Math.max(1,...Object.values(data.heat));
        const hours=Array.from({length:24},(_,h)=>h);
        $('#plot-heat').innerHTML='<div class="heat"><span></span>'+hours.map(h=>'<span>'+(h%4?'':h+'h')+'</span>').join('')+
            ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map((day,i)=>'<span>'+day+'</span>'+hours.map(h=>{
                const n=data.heat[i+'-'+h]||0;
                return '<i title="'+day+' '+h+'h · '+n+'" style="background:rgba(247,95,15,'+(.06+.94*n/max)+')"></i>';
            }).join('')).join('')+'</div>';
        $('#weekly').innerHTML=table(['Period','Sent','Prevented','Redistributed','Response','Conversion','Unsubscribe'],
            data.weeks.map((w,i)=>[i?'Previous week':'Last 7 days',w.sent||0,w.avoided||0,w.moved||0,
                ...['replies_rate','conversion_rate','unsubscribe_rate'].map(k=>w[k]==null?'—':w[k]+'%')]));
    }
    const contactLink = row => '<button class="link" type="button" data-person="'+escape(row.id)+'">'+
        escape(row.name)+'</button><small>'+escape(row.email)+'</small>';
    const entry = row => [date(row.time),button(row.person,()=>profile(row.person),'link'),escape(row.state),
        escape(row.kind),escape(row.campaign),escape(row.channel),escape(row.seller),
        escape(row.detail?.reason||row.detail?.mode||row.detail?.operator),date(row.due)];
    function renderTable(data) {
        $('#total').textContent = data.total.toLocaleString()+' results';
        $('#prev').disabled = page<=1;
        $('#next').disabled = page*30>=data.total;
        $('#number').textContent = 'Page '+page+' of '+Math.max(1,Math.ceil(data.total/30));
        const rows = data.rows;
        if (tab==='contacts') {
            $('#grid').innerHTML=table(['<input type="checkbox" id="all" aria-label="Select page">','Contact','Company','Saturation','7d','Last contact','Next allowed','Owner',''],
            rows.map(x=>['<input type="checkbox" value="'+escape(x.id)+'" class="pick">',contactLink(x),escape(x.employer||x.company),
                score(x.score,x.id),x.week,date(x.last),x.blocked?'Blocked':x.due?date(x.due):'Now',escape(x.owner),
                button('History',()=>profile(x.id))]));
            $('#all').onchange=e=>$$('.pick').forEach(c=>c.checked=e.target.checked);
        } else if(tab==='companies') {
            $('#grid').innerHTML=table(['Company','Employees · 7d','Sends · 7d','Sellers','Campaigns','Negative replies','Last send','Saturation'],
            rows.map(([company,staff,n,owners,campaigns,negative,last,pct])=>['<a href="'+base+'/contacts?company='+encodeURIComponent(company)+'">'+escape(company)+'</a>',
                staff,n,owners,campaigns,negative,date(last),score(pct)]));
        } else if(tab==='history') {
            $('#grid').innerHTML=table(['Date','Contact','Decision','Type','Campaign','Channel','Seller','Reason','Next slot'],
                rows.map(x=>entry(x)));
        } else {
            const conflict=tab==='conflicts';
            $('#grid').innerHTML=table(['Contact','Company','Campaign','Channel',...(conflict?['Other campaign','Interval','Next 48h','Priority']:[]),
                'Original','Suggested','Reason','Now / predicted','Remaining','Actions'],rows.map(x=>[
                contactLink(x),escape(x.company),escape(x.campaign),x.channel,...(conflict?[escape(x.other),x.gap+'h',
                    x.campaigns+' campaigns · '+x.count+' emails',escape(config.kinds[x.priority])]:[]),
                date(x.original),date(x.due),escape(x.reason),score(x.score,x.id)+' → '+x.predicted+'%',
                '<time data-count="'+escape(x.due)+'"></time>',
                (conflict?button('Resolve',()=>manage('resolve',[x.id]))+button('Pause',()=>manage('pause',[x.id],x.key)):'')+
                button('Reschedule',()=>manage('schedule',[x.id],x.key,x.due))+
                button('Cancel',()=>manage('cancel',[x.id],x.key))+
                '<a target="_blank" rel="noopener" href="/s/status/detail?preview=1&key='+encodeURIComponent(x.key)+'">View message</a>']));
        }
    }
    function countdown(){
        $$('[data-count]').forEach(el=>{
            const m=Math.ceil((Date.parse(el.dataset.count)-Date.now())/60000);
            el.textContent=m>0?Math.floor(m/60)+'h '+m%60+'m':'Due';
        });
    }
    async function manage(action,ids,key=null,due=null) {
        if (!action||!ids.length) throw new Error('Select contacts and an action.');
        let value='';
        if(['schedule','hold','suspend'].includes(action)) {
            const stamp=prompt('Date and time in your local time zone',new Date(
                +(due?new Date(due):new Date(Date.now()+86400000))-new Date().getTimezoneOffset()*60000).toISOString().slice(0,16));
            if(!stamp) return;
            value=new Date(stamp).toISOString();
        }
        if(action==='owner'||config.channels[action]){
            value=prompt('Seller email or name','');
            if(value===null) return;
        }
        if(!confirm(labels(action)+' · '+ids.length+' contact(s)?')) return;
        const result=await api('/manage',{ids,key,action,value,nonce:crypto.randomUUID()});
        message(result.message||'Updated '+result.updated+' contacts.');
        if($('#profile').open) await profile(ids[0]);
        await load();
    }
    const percentage = x=>x==null?'—':x+'%';
    async function profile(key){
        const data=await api('/data/person/'+encodeURIComponent(key));
        const advice=data.advice;
        const actions=['hold','suspend','resume','schedule','cancel','owner','suppression','stop','spam','unsubscribe',
            ...Object.keys(config.channels),...config.responses];
        $('#person').innerHTML='<h2>'+escape(data.name)+'</h2><p>'+escape(data.email)+'</p>'+score(data.score)+
            '<p>'+escape(data.reason||'Available')+' · '+(data.blocked?'Blocked':data.due?date(data.due):'Now')+'</p>'+
            '<div class="line"><a href="/s/contacts/'+encodeURIComponent(data.id)+'">Contact profile</a>'+
            '<select id="contact-action">'+options(actions)+'</select><button id="action-go">Apply</button></div>'+
            '<p>Channel actions record a CRM interaction. Requested replies and internal notifications are tracked separately.</p>'+
            '<h3>Pressure over 30 days</h3><div class="plot" id="past"><canvas></canvas></div>'+
            '<h3>Next 7 days · scheduled activity</h3><div class="plot" id="future"><canvas></canvas></div>'+
            '<h3>Estimated recommendation · '+escape(advice.confidence)+' confidence</h3>'+
            '<p>Estimated from '+advice.sample+' sends · replies '+percentage(advice.reply)+' · opt-outs '+percentage(advice.unsubscribe)+
            ' · conversion '+percentage(advice.conversion)+'</p>'+
            (advice.best?'<p>Best observed window · '+escape(advice.best[0])+' · '+advice.best[1]+'h · '+advice.best[2]+' days apart</p>':'')+
            '<p>'+escape(data.name)+' received '+data.week+' contacts in 7 days. '+(data.blocked?'Stop outreach.':
                advice.wait_days?'Wait '+advice.wait_days+' days before contacting again.':'')+'</p>'+
            (advice.losing?'<b>Interest declining · last three attempts unanswered</b>':'')+
            '<p>Projected peak '+Math.max(...data.forecast)+'% · '+(data.blocked?'Do not contact':data.due?'Wait until '+date(data.due):'Available now')+'</p>'+
            '<h3>Score breakdown</h3>'+data.pieces.map(x=>'<article>'+date(x.time)+' · '+escape(Object.entries(x.points).map(([a,b])=>labels(a)+' '+b).join(' / '))+
                ' × '+Math.round(x.weight*100)+'% <b>'+x.contribution+'</b></article>').join('')+
            '<h3>Commercial pressure</h3>'+ data.future.map(x=>'<article>'+date(x.when)+' · '+escape(x.name)+' · '+x.status+'</article>').join('')+
            data.history.map(x=>'<article><small>'+date(x.time)+'</small><br>'+escape([x.kind,x.state,x.campaign,x.seller,x.detail.reason].filter(Boolean).join(' · '))+'</article>').join('');
        if(!$('#profile').open) $('#profile').showModal();
        $('#action-go').onclick=()=>manage($('#contact-action').value,[key]).catch(e=>alert(e.message));
        chart('past',data.past,'line');
        chart('future',Object.fromEntries(data.forecast.map((n,i)=>['Day '+(i+1),n])),'line');
    }
    async function load(){
        if(tab==='rules')return;
        const search = new URLSearchParams(new FormData($('#filters')));
        for(const k of [...search.keys()])if(!search.get(k))search.delete(k);
        if($('#export'))$('#export').href=base+'/export?'+search;
        search.set('page',page);
        const rev=++tick;
        const data=await api('/data/'+tab+'?'+search);
        if(rev!==tick)return;
        if(tab==='overview') dashboard(data);else renderTable(data);
        $('#live').textContent='Live · '+new Date().toLocaleTimeString();
        countdown();
    }
    const safeLoad=()=>load().catch(e=>{message(e.message);$('#live').textContent='Retrying';});
    const policy=body=>api('/policy',body);
    $('#pilot').onchange=async e=>{
        const mode=e.target.value;
        if(confirm('Change autopilot to '+mode+' for this workspace?')){
            try{await policy({mode});settings.mode=mode;message('Autopilot updated.');return;}
            catch(err){message(err.message);}
        }
        e.target.value=settings.mode;
    };
    root.addEventListener('click',e=>{
        const el=e.target.closest('[data-person],[data-click]');
        if(!el)return;
        e.preventDefault();
        Promise.resolve(el.dataset.person?profile(el.dataset.person):actions.get(+el.dataset.click)?.()).catch(err=>message(err.message));
    });
    $('#dismiss').onclick=()=>$('#profile').close();
    if(tab==='rules'){
        function add(type,key='',value='',limits={}){
            const row=document.createElement('div');
            row.className='line';
            row.innerHTML=(type==='scopes'?'<select>'+options(['campaign','channel','segment','seller','company','stage','kind'])+'</select>':'')+
                '<input required placeholder="'+(type==='sizes'?'Size':'Exact key')+'">'+
                (type==='priorities'?'<select>'+options(config.kinds)+'</select>':
                    '<select>'+options(Object.keys(settings.limits))+'</select><input type="number" min="1" required>')+
                '<button type="button">Remove</button>';
            if(type==='scopes')row.firstChild.value=key||'campaign';
            row.querySelector('input').value=value;
            if(type==='priorities')row.querySelector('select').value=key||config.kinds[0];
            else {
                const field=Object.keys(limits)[0]||'day';
                row.querySelector('input[type=number]').previousSibling.value=field;
                row.querySelector('input[type=number]').value=limits[field]||1;
            }
            row.lastChild.onclick=()=>row.remove();
            $('#'+type).append(row);
        }
        for(const rule of settings.rules)for(const [k,v] of Object.entries(rule.limits)) add('scopes',rule.field,rule.value,{[k]:v});
        for(const [size,limits] of Object.entries(settings.sizes))for(const [k,v] of Object.entries(limits)) add('sizes','',size,{[k]:v});
        for(const [key,kind] of Object.entries(settings.priorities)) add('priorities',kind,key);
        $('#new-rule').onclick=()=>add('scopes');
        $('#new-size').onclick=()=>add('sizes');
        $('#new-priority').onclick=()=>add('priorities');
        $('#rules').onsubmit=async e=>{
            e.preventDefault();
            const data=structuredClone(settings);
            for(const field of $$('[data-section]')){
                const key=field.dataset.key,section=field.dataset.section;
                if(section==='weights')data.weights[key][1]=+field.value;
                else data[section][key]=+field.value;
            }
            data.rules=$$('#scopes .line').map(row=>({field:row.children[0].value,value:row.children[1].value,
                limits:{[row.children[2].value]:+row.children[3].value}}));
            data.sizes=Object.create(null);
            for(const row of $$('#sizes .line')){
                const [size,field,limit]=row.children;
                (data.sizes[size.value]??={})[field.value]=+limit.value;
            }
            data.priorities=Object.fromEntries($$('#priorities .line').map(r=>[r.children[0].value,r.children[1].value]));
            try{await policy(data);message('Saturation rules saved.');}catch(err){message(err.message);}
            root.scrollIntoView();
        };
        $('#live').textContent='Workspace rules';
    }else{
        if($('#apply'))$('#apply').onclick=()=>manage($('#bulk').value,$$('.select-row:checked,.pick:checked').map(c=>c.value)).catch(e=>message(e.message));
        let timer;
        const params=new URLSearchParams(location.search);
        for(const [k,v] of params)if($('#filters').elements.namedItem(k))$('#filters').elements.namedItem(k).value=v;
        $('#filters').onsubmit=e=>e.preventDefault();
        $('#filters').oninput=$('#filters').onreset=()=>{page=1;clearTimeout(timer);timer=setTimeout(safeLoad,300);};
        if($('#next')){
            $('#prev').onclick=()=>{page--;safeLoad();};
            $('#next').onclick=()=>{page++;safeLoad();};
        }
        let seen;
        const stream=new EventSource(base+'/live/events');
        stream.onmessage=e=>{
            if(seen!==undefined&&seen!==e.data&&!$('.pick:checked')&&!$('#profile').open)safeLoad();
            seen=e.data;
        };
        stream.onerror=()=>$('#live').textContent='Reconnecting';
        window.addEventListener('pagehide',()=>stream.close());
        setInterval(countdown,30000);
        setInterval(()=>{if(!document.hidden&&!$('.pick:checked')&&!$('#profile').open)safeLoad();},60000);
        safeLoad();
    }
    const id=new URLSearchParams(location.search).get('person');
    if(id)profile(id).catch(e=>message(e.message));
})();