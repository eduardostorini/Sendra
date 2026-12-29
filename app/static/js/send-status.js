(() => {
'use strict';
const root = document.querySelector('#send-status');
const dripQueue = root.dataset.drip === '1';
const $ = id => document.getElementById(id);
const form = $('filters'), path = '/s/status/', zone = root.dataset.zone;
let page = 1, total = 0, source, chart, timer, controller, tick, paused = false;
let group = '', scope = '', all = false, selected = new Set(), rows = [], actionData;
const num = n => n == null ? '—' : Number(n).toLocaleString();
const date = value => value ? new Date(value).toLocaleString('en-GB',{timeZone:zone,day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}) : '—';
const seconds = value => value == null ? '—' : value > 60 ? Math.floor(value/60)+'m '+Math.floor(value%60)+'s' : Math.max(0,value).toFixed(1)+'s';
const elapsed = start => start ? seconds((Date.now()-Date.parse(start))/1000) : '—';
const eta = (amount,speed) => amount && speed ? date(Date.now()+60000*amount/speed) : '—';
const field = key => form.elements.namedItem(key);
const params = () => new URLSearchParams(new FormData(form));
const titles = {now:'Send now',cancel:'Cancel',pause:'Pause',resume:'Resume',retry:'Retry',schedule:'Reschedule'};
function el(tag,content,cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content != null) node.textContent = content;
    return node;
}
function badge(label) {
    const node = el('span',label,'sq-badge');
    node.dataset.state=label;
    return node;
}
function button(label,fn,cls='btn compact') {
    const b=el('button',label,cls);
    b.type='button';
    b.onclick=fn;
    return b;
}
function link(label,url) {
    const a=el('a',label);
    a.href=url;
    return a;
}
function note(message) {
    $('feedback').textContent=message;
    $('feedback').hidden=false;
    clearTimeout(tick);
    tick=setTimeout(()=>$('feedback').hidden=true,5000);
}
async function get(url,options={}) {
    const response=await fetch(url,{cache:'no-store',...options});
    if (response.redirected) throw new Error('Session expired. Reload the page.');
    const data=await response.json().catch(()=>null);
    if (!response.ok || !data) throw new Error(data?.error || 'Request failed. Check your filters or reconnect.');
    return data;
}
function stat(title,value,icon,hint,tone) {
    const box=el('article'), line=el('div',null,'sq-line');
    const symbol=el('i');
    symbol.dataset.lucide=icon;
    if(tone) symbol.style.color=tone;
    line.append(title,symbol);
    box.append(line,el('strong',value),el('small',hint));
    return box;
}
function drawStats(t) {
    $('stats').replaceChildren(
        stat('Scheduled',num(t.Scheduled||0),'calendar-clock','Future messages','#3578d4'),
        stat('Sent today',num(t.sent),'send','Accepted for sending','#169766'),
        stat('Waiting',num(t.Queued||0),'clock-3','Ready for pickup'),
        stat('Processing',num(t.Sending||0),'loader','Claimed by workers'),
        stat('Failed',num(t.Failed||0),'circle-alert','Current failures','#dc4256'),
        stat('Cancelled',num(t.Cancelled||0),'ban','Includes skipped contacts','#64748b'),
        stat('Emails / min',num(t.speed),'gauge','Last 60 seconds'),
        stat('Estimated finish',eta(t.backlog-(t.Paused||0),t.speed),'timer','At current pace · excludes pauses')
    );
}
function openGroup(row,record=false) {
    if(record){
        group=row.id;
        $('log-group').textContent=row.name+' ×';
        $('log-group').hidden=false;
        $('terminal').scrollIntoView({behavior:'smooth'});
        reconnect();
    } else {
        form.reset();
        field('group').value=row.id;
        $('schedules').scrollIntoView({behavior:'smooth'});
    }
}
function options(select,items) {
    const value=select.value;
    const choices=items.map(([id,name])=>new Option(name,id));
    if (value && !items.some(([id])=>id===value)) choices.push(new Option(value,value));
    select.replaceChildren(select.options[0],...choices);
    select.value=value;
}
function drawCards(items) {
    options(field('group'),items.map(r=>[r.id,r.name+' · #'+r.id]));
    for(const key of ['sender','server']){
        const names=Array.from(new Set(items.map(r=>r[key]).filter(Boolean))).sort();
        options(field(key),names.map(n=>[n,n]));
    }
    for(const kind of ['campaign','drip']){
        const pane=$(kind+'-cards'), cards=[];
        for(const r of items.filter(c=>c.kind===kind)){
            const counts=r.counts;
            const state=['Sending','Queued','Scheduled','Paused','Failed','Cancelled','Sent'].find(k=>counts[k]);
            const card=el('div',null,'sq-run'), top=el('div',null,'sq-between'), bar=el('progress');
            bar.max=100; bar.value=r.percent; bar.setAttribute('aria-label',r.name);
            top.append(el('b',r.name+' · '+r.percent+'%'),badge(state));
            card.append(top,bar,el('small',num(r.total)+' recipients · '+num(r.sent)+' sent · '+num(r.pending)+' pending · '+num(counts.Failed||0)+' failed'));
            if(kind==='drip') card.append(el('small','Step '+(r.step||r.steps)+' / '+r.steps+' · '+r.pending+' active · '+(counts.Scheduled||0)+' waiting · '+(counts.Sent||0)+' finished · Next '+date(r.next)));
            card.append(el('small','Start '+date(r.start)+' · '+elapsed(r.start)+' elapsed · '+r.speed+'/min · ETA '+eta(r.pending-(counts.Paused||0),r.speed)),
                        el('small',r.sender+' · '+r.server));
            const actions=el('div',null,'sq-line');
            for(const key of ['pause','resume','cancel']) {
                if ((key==='pause' && !(counts.Queued||counts.Scheduled)) || (key==='resume' && !counts.Paused) || (key==='cancel'&&!r.pending)) continue;
                actions.append(button(titles[key],()=>review(key,new URLSearchParams({group:r.id}))));
            }
            actions.append(button('Details',()=>openGroup(r),'sq-link'),button('Logs',()=>openGroup(r,true),'sq-link'));
            card.append(actions);cards.push(card);
        }
        pane.replaceChildren(...(cards.length?cards:[el('p','No campaigns with queued or recorded sends.','sq-empty')]));
    }
}
function drawHealth(h,t) {
    $('health').replaceChildren(...[
        ['Queue size',num(t.backlog)],['Workers',num(h.workers)],['Available slots',num(h.available)],
        ['Processed / min',num(t.speed)],['Avg. processing',seconds(h.processing)],['Avg. wait',seconds(h.waiting)],
        ['Waiting to retry',num(h.retries)],['Redis',h.redis?'Connected':'Offline']
    ].map(([title,value])=>{
        const card=el('article',title);card.append(el('strong',value));return card;
    }));
    $('servers').replaceChildren(...h.servers.map(server=>{
        const card=el('article'), stats=server.stats;
        card.append(el('b',server.server+' · '+server.sender));
        if (server.limit!=null) {
            const usage=el('progress');
            usage.max=server.limit;usage.value=server.used;
            card.append(usage,el('small',num(server.used)+' / '+num(server.limit)+' today · Next slot '+date(server.next)));
        }
        card.append(el('small',stats?stats.ok+' accepted · '+stats.failed+' failed · '+stats.pending+' pending':'No recent SMTP responses'));
        return card;
    }));
    if(!h.servers.length) $('servers').textContent='No sender activity.';
}
function drawChart(data,health) {
    const capacity=health.servers.reduce((sum,a)=>sum+(a.limit||0),0);
    const hourly=$('period').value==='today';
    const sets=['campaign','drip','sent'].map((key,i)=>({label:['Campaigns','Drip campaigns','Sent'][i],
        data:data.map(d=>d[key]),backgroundColor:['#ff762d','#9263e9','#23ae79'][i],stack:'total',borderRadius:3,maxBarThickness:52}));
    if(capacity && !hourly) sets.push({label:'Daily limit',type:'line',data:data.map(()=>capacity),
        borderColor:'#8995aa',borderDash:[5,4],pointRadius:0,borderWidth:2,stack:'capacity'});
    $('chart-note').textContent='Select a bar to filter schedules · '+(capacity?'Daily capacity: '+num(capacity):'No daily limit recorded')+' · '+zone;
    if(chart) chart.destroy();
    chart=new Chart($('volume'),{type:'bar',data:{labels:data.map(d=>d.label),datasets:sets},
      plugins:[{id:'overCapacity',beforeDatasetsDraw(c){
        if(!capacity||hourly)return;
        const {ctx,chartArea,scales}=c;
        const width=chartArea.width/data.length;
        data.forEach((d,i)=>{
            if(d.campaign+d.drip+d.sent<=capacity)return;
            ctx.fillStyle='#ef444422';ctx.fillRect(scales.x.getPixelForValue(i)-width/2,chartArea.top,width,chartArea.height);
        });
      }}],
      options:{animation:false,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
        scales:{x:{stacked:true,grid:{display:false},ticks:{maxTicksLimit:15}},y:{stacked:true,beginAtZero:true,ticks:{precision:0}}},
        plugins:{legend:{position:'bottom'},tooltip:{callbacks:{footer(points){
            const d=data[points[0].dataIndex],sum=d.campaign+d.drip+d.sent;
            return 'Total: '+num(sum)+(capacity&&!hourly&&sum>capacity?' · Over limit by '+num(sum-capacity):'');
        }}}},
        onClick(event,items){
            if(!items.length)return;
            const d=data[items[0].index];
            form.reset();
            scope=d;
            loadRows(true);
            $('schedules').scrollIntoView({behavior:'smooth'});
        }
      }});
}
function renderLogs(events) {
    if(paused)return;
    const box=$('events');
    const rows=events.map(e=>{
        const row=el('div',null,e.level);
        row.append('['+new Date(e.time).toLocaleTimeString()+'] ',el('b',e.level),document.createTextNode(e.text));
        return row;
    });
    box.replaceChildren(...rows);
    if(!rows.length)box.textContent='Waiting for queue events…';
    if($('autoscroll').checked)box.scrollTop=box.scrollHeight;
}
function streamParams() {
    return new URLSearchParams({period:$('period').value,from:$('from').value,to:$('to').value,
        search:$('search').value,level:$('level').value,log_group:group});
}
function reconnect() {
    if (dripQueue) return;
    source?.close();
    source=new EventSource(path+'stream?'+streamParams());
    source.addEventListener('change',()=>{if (!selected.size&&!all) loadRows(false);});
    source.addEventListener('snapshot', e=>{
        const data=JSON.parse(e.data);
        lastUpdate=Date.now();
        $('connection').textContent='Live';
        $('connection').className='live';
        $('updated').textContent=date(data.updated);
        $('health-time').textContent='Updated '+new Date(data.updated).toLocaleTimeString();
        drawStats(data.totals);drawCards(data.campaigns);drawHealth(data.health,data.totals);
        renderLogs(data.logs);
        if (!chart || JSON.stringify(lastData)!==JSON.stringify(data.chart) || lastLimit!==data.health.servers.map(s=>s.limit).join()){
            lastData=data.chart;lastLimit=data.health.servers.map(s=>s.limit).join();
            drawChart(data.chart,data.health);
        }
        if (!selected.size&&!all&&!document.querySelector('.sq-menu')) loadRows(false);
        window.lucide?.createIcons();
    });
    source.onerror=()=>{
        if(source.readyState===EventSource.CLOSED || Date.now()-lastUpdate>12000){
            $('connection').textContent='Reconnecting…';
            $('connection').className='offline';
            if(source.readyState===EventSource.CLOSED) setTimeout(reconnect,6000);
        }
    };
}
let lastData,lastLimit,lastUpdate=0;

function clearSelection(){
    selected.clear();all=false;
    $('check-all').checked=false;
    $('check-all').indeterminate=false;
    for(const box of $('jobs').querySelectorAll('input[type=checkbox]')) box.checked=false;
    updateSelection();
}
function updateSelection(){
    const amount=all?total:selected.size;
    $('bulk').hidden=!amount;
    $('selected').textContent=num(amount)+' selected';
    $('all-matches').hidden=all || amount===total;
    const checked=rows.filter(r=>selected.has(r.key)).length;
    $('check-all').checked=!!rows.length&&(all||checked===rows.length);
    $('check-all').indeterminate=!all&&checked>0&&checked<rows.length;
}
function chooseRow(row,checked){
    if(all){
        all=false;
        selected=new Set(rows.map(item=>item.key));
    }
    if(checked) selected.add(row.key); else selected.delete(row.key);
    updateSelection();
}
function td(content,extra=''){
    const box=el('td');
    if(typeof content==='string'){
        const text=el('span',content,'sq-cut');
        text.title=content;
        box.append(text);
    }else box.append(content);
    if(extra)box.append(el('small',extra));
    return box;
}
function detail(row,preview=false){
    const dialog=$('inspect');
    $('detail').textContent='Loading…';
    dialog.showModal();
    htmx.ajax('GET',path+'detail?'+new URLSearchParams({key:row.key,preview:preview?'1':''}),{target:'#detail',swap:'innerHTML'})
        .catch(()=>$('detail').textContent='Unable to open this record.');
}
function toggleMenu(btn,row) {
    const existing=root.querySelector('.sq-menu');
    existing?.remove();
    if(existing?.origin===btn)return;
    const menu=el('div',null,'sq-menu');
    menu.origin=btn;
    const target=new URLSearchParams({ids:row.key});
    menu.append(button('Details & history',()=>detail(row),''),button('Preview email',()=>detail(row,true),''),
        link('View contact','/s/contacts/'+encodeURIComponent(row.person)),link('View campaign',row.url));
    if(['Scheduled','Queued','Paused','Failed'].includes(row.state)){
        const choices={Scheduled:['now','schedule','pause'],Queued:['now','schedule','pause'],Paused:['resume','schedule'],Failed:['retry']};
        for(const action of [...choices[row.state],'cancel']){
            menu.append(button(titles[action],()=>review(action,target),''));
        }
    }
    root.append(menu);
    const box=btn.getBoundingClientRect();
    menu.style.left=Math.max(8,box.right-menu.offsetWidth)+'px';
    menu.style.top=Math.max(10,Math.min(box.bottom+4,innerHeight-menu.offsetHeight-8))+'px';
    menu.querySelector('button').focus();
}
document.addEventListener('click',e=>{
    if(!e.target.closest('.sq-more'))root.querySelector('.sq-menu')?.remove();
});
document.addEventListener('keydown',e=>{if(e.key==='Escape')root.querySelector('.sq-menu')?.remove();});
document.addEventListener('scroll',e=>{if(!e.target.closest?.('.sq-menu'))root.querySelector('.sq-menu')?.remove();},true);
function countdown(){
    for(const cell of $('jobs').querySelectorAll('[data-due]')){
        const gap=(Date.parse(cell.dataset.due)-Date.now())/1000;
        cell.textContent=gap>0?seconds(gap):'Due now';
    }
}
function drawRows(result){
    ({rows,total,page}=result);
    const nodes=rows.map(row=>{
        const tr=el('tr'), box=el('input'), wait=td('—');
        box.type='checkbox';box.checked=all||selected.has(row.key);
        box.setAttribute('aria-label','Select '+row.email);
        box.onchange=()=>chooseRow(row,box.checked);
        const person=td(row.person_name||row.email,row.person_name?row.email:'');
        if(dripQueue){
            const profileLink=link('', '/s/contacts/'+encodeURIComponent(row.person));
            profileLink.className='drip-recipient';
            profileLink.title='View contact profile';
            profileLink.append(...person.childNodes);
            person.append(profileLink);
        }
        const saturationLink=document.createElement('a');
        saturationLink.className='sat-mark';
        saturationLink.dataset.pressure=row.key.split(':').at(-1);
        saturationLink.href='/s/saturation/contacts?person='+encodeURIComponent(saturationLink.dataset.pressure);
        saturationLink.textContent='Saturation';
        person.append(saturationLink);
        const receipt={accepted:'Destination accepted',hard:'Hard bounce',soft:'Soft bounce',rejected:'Rejected',sent:'SMTP accepted'};
        const state=td(badge(row.state),receipt[row.receipt]||row.reason||'');
        const clocked=['Queued','Scheduled'].includes(row.state);
        const slot=clocked && Date.parse(row.next_slot)>Date.now() && Date.parse(row.next_slot)>Date.parse(row.scheduled);
        if(clocked && row.scheduled)wait.dataset.due=slot?row.next_slot:row.scheduled;
        const timing=td(date(row.scheduled),slot?'Sender slot · '+date(row.next_slot):'');
        const more=button('•••',()=>toggleMenu(more,row),'btn sq-more');
        more.setAttribute('aria-label','Actions for '+row.email);
        tr.append(td(box),person,td(row.subject||'—',row.key),td(link(row.name,row.url)),
            td(row.kind==='drip'?'Drip Campaign':'Campaign'),td(row.kind==='drip'?row.step+' / '+row.steps:'—'),
            td(row.sender),td(row.server),timing,wait,state,td(num(row.attempts)),td(more));
        return tr;
    });
    if(!nodes.length){
        const empty=td('No messages match these filters.');
        empty.colSpan=13;nodes.push(el('tr'));nodes[0].append(empty);
    }
    $('jobs').replaceChildren(...nodes);
    $('matched').textContent='· '+num(total);
    $('page').textContent=page+' / '+Math.max(1,Math.ceil(total/25));
    $('prev').disabled=page===1;$('next').disabled=page*25>=total;
    const current=[];
    for(const [key,value] of filters())if(value) current.push(key+' = '+value);
    $('summary').textContent=current.join(' · ');
    countdown();updateSelection();
}
function filters(){
    const data=params();
    if(dripQueue)data.set("kind","drip");
    if(scope){data.set('start',scope.start);data.set('end',scope.end);}
    return data;
}
async function loadRows(reset){
    if(reset){page=1;clearSelection();}
    controller?.abort();
    controller=new AbortController();
    const p=filters();p.set('page',page);
    try{
        const result=await get(path+'rows?'+p,{signal:controller.signal});
        drawRows(result);
        if(dripQueue){
            const counts=result.counts||{};
            const cards=[
                ['Scheduled',counts.Scheduled,'calendar-clock','Upcoming steps','#3578d4'],
                ['Ready',counts.Queued,'timer','Awaiting a sender','#ec610d'],
                ['Sending',counts.Sending,'send','In progress','#178858'],
                ['On hold',(counts.Paused||0)+(counts.Failed||0),'pause',num(counts.Paused||0)+' paused · '+num(counts.Failed||0)+' failed','#b2730c']
            ];
            $('stats').replaceChildren(...cards.map(([label,count,icon,hint,tone])=>{
                return stat(label,count||0,icon,hint,tone);
            }));
            $('connection').textContent='Live';
            $('connection').className='live';
            $('updated').textContent='Updated '+new Date().toLocaleTimeString();
            window.lucide?.createIcons();
        }
    }
    catch(e){if(e.name!=='AbortError'){note(e.message);if(dripQueue)$('connection').textContent='Reconnecting…';}}
}
function selection(){
    if(all){const p=filters();p.set('all','yes');return p;}
    return new URLSearchParams({ids:[...selected].join(',')});
}
function saveSelection(){
    if(!selected.size&&!all) return;
    location.href=path+'export?'+selection();
}
function invalidation(){
    clearSelection();page=1;controller?.abort();
    clearTimeout(timer);timer=setTimeout(()=>loadRows(true),300);
}
form.oninput=event=>{
    if(!event.target.name)return;
    if(['start','end','date'].includes(event.target.name))scope='';
    invalidation();
};
form.onreset=()=>{scope='';invalidation();};
$('prev').onclick=()=>{page--;loadRows(false);};
$('next').onclick=()=>{page++;loadRows(false);};
$('check-all').onchange=e=>{
    if(!e.target.checked && all){clearSelection();return;}
    for(const r of rows)if(e.target.checked)selected.add(r.key);else selected.delete(r.key);
    for(const box of $('jobs').querySelectorAll('input'))box.checked=e.target.checked;
    updateSelection();
};
$('all-matches').onclick=()=>{all=true;updateSelection();};
$('export').onclick=()=>{location.href=path+'export?'+filters();};
$('export-selected').onclick=saveSelection;
for(const btn of root.querySelectorAll('[data-action]'))btn.onclick=()=>review(btn.dataset.action,selection());
const token=document.querySelector('meta[name="csrf-token"]').content;
async function requestAction(confirm=false){
    const {action,body}=actionData;
    if(action==='schedule'){
        if(!$('when').value) return;
        body.set('when',$('when').value);
    }
    const data=new URLSearchParams(body);
    if(confirm)data.set('confirm','yes');
    const selectedTime = data.get('when');
    $('apply').disabled=true;
    try{
        const result=await get(path+'actions/'+action,{method:'POST',headers:{'X-CSRFToken':token},body:data});
        if(body!==actionData.body || selectedTime!==body.get("when"))return;
        if(confirm){
            $('confirm').close();
            note(num(result.affected)+' messages updated');
            clearSelection();loadRows(false);reconnect();
        }else{
            $('affected').textContent=num(result.count)+' eligible messages will be affected.';
            body.set('expected',result.count);
            $('apply').disabled=!result.count;
        }
    }catch(error){$('affected').textContent=error.message;}
}
function review(action,body){
    actionData={action,body};
    $('new-time').hidden=action!=='schedule';
    $('question').textContent=titles[action]+'?';
    $('affected').textContent=action==='schedule'?'Select a date and time.':'Counting eligible messages…';
    $('apply').disabled=true;
    $('when').value='';
    $('confirm').showModal();
    if(action!=='schedule')requestAction();
}
$('when').oninput=()=>requestAction();
$('apply').onclick=()=>requestAction(true);
const storeKey=(dripQueue?'sendra.drip.filters.':'sendra.status.filters.')+root.dataset.workspace;
const saved=()=>JSON.parse(localStorage.getItem(storeKey)||'{}');
function presets(){
    $('presets').replaceChildren(new Option('Select a filter',''),...Object.keys(saved()).map(n=>new Option(n,n)));
}
$('save-filter').onclick=()=>{
    const name=prompt('Filter name')?.trim();
    if(!name)return;
    const data=saved();data[name]=Object.fromEntries(filters());
    localStorage.setItem(storeKey,JSON.stringify(data));presets();$('presets').value=name;
};
$('remove-filter').onclick=()=>{
    const data=saved();delete data[$('presets').value];localStorage.setItem(storeKey,JSON.stringify(data));presets();
};
$('presets').onchange=()=>{
    const data=saved()[$('presets').value];if(!data)return;
    scope='';
    for(const [key,value] of Object.entries(data))if(field(key)?.name)field(key).value=dripQueue?value:value.slice(0,16);
    loadRows(true);
};
if(!dripQueue){
$('period').onchange=()=>{
    $('from').hidden=$('to').hidden=$('period').value!=='custom';
    lastData=null;reconnect();
};
$('from').onchange=$('to').onchange=()=>{
    if($('from').value && $('to').value && $('from').value<=$('to').value)reconnect();
};
$('level').onchange=reconnect;
$('search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(reconnect,300);};
let searchTimer;
$('log-group').onclick=()=>{group='';$('log-group').hidden=true;reconnect();};
$('expand').onclick=()=>document.fullscreenElement?document.exitFullscreen():$('terminal').requestFullscreen();
$('hold').onclick=()=>{paused=!paused;$('hold').textContent=paused?'Resume':'Pause';if(!paused)reconnect();};
$('copy').onclick=async()=>{
    try{await navigator.clipboard.writeText($('events').innerText);note('Logs copied');}
    catch{note('Clipboard unavailable.');}
};
$('download').onclick=()=>{location.href=path+'export?logs=1&'+streamParams();};
} else {
    const toolbar=$('dr-queue-bar');
    toolbar.oninput=event=>{
        if(event.target.name==='date')scope='';
        invalidation();
    };
    setInterval(()=>{
        if(!document.hidden&&!selected.size&&!all&&!root.querySelector('.sq-menu,dialog[open]'))
            loadRows(false);
    },12000);
}
$('refresh').onclick=()=>{reconnect();loadRows(false);};
presets();
setInterval(countdown,1000);
loadRows(true);
reconnect();
})();
