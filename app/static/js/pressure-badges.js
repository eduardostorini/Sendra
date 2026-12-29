(() => {
    const base='/s/saturation';
    const csrf = () => document.querySelector('meta[name="csrf-token"]').content;
    function meter(value){
        const n=Number(value);
        return 'Saturation '+n+'%';
    }
    async function badges(){
        const nodes=[...document.querySelectorAll('[data-pressure]:not([data-scored])')];
        if(!nodes.length)return;
        const query=new URLSearchParams();
        nodes.forEach(x=>query.append('id',x.dataset.pressure));
        const response=await fetch(base+'/data/lookup?'+query);
        if(!response.ok)return;
        const values=await response.json();
        for (const x of nodes) {
            if(!Object.hasOwn(values,x.dataset.pressure)) continue;
            const n=values[x.dataset.pressure];
            x.dataset.scored='1';
            x.textContent=meter(n);
            x.style.color=n<30?'#16815e':n<60?'#be8a0a':n<80?'#f45a05':n<100?'#cf343b':'#202430';
        }
    }
    const draw=()=>badges().catch(()=>{});
    document.addEventListener('htmx:afterSwap',draw);
    draw();
    let pending;
    const monitor=new MutationObserver(records=>{
        if(!records.some(x=>[...x.addedNodes].some(n=>n.nodeType===1)))return;
        clearTimeout(pending);
        pending=setTimeout(draw,220);
    });
    monitor.observe(document.body,{subtree:true,childList:true});
    window.sendraImpact=(box,report,refresh)=>{
        if(!box || !report)return;
        const selected=box.querySelector('select')?.value||'auto';
        box.replaceChildren();
        const put=(tag,label,parent=box)=>{
            const el=document.createElement(tag);
            el.textContent=label;
            parent.append(el);
            return el;
        };
        put('b','Saturation · '+report.percent+'% available · '+report.total+' contacts');
        put('p',['available','resting','saturated','company','blocked'].map(k=>k+' '+(report.counts[k]||0)).join(' · '));
        const plan=put('select','');
        plan.setAttribute('aria-label','Saturation strategy');
        for(const [k,v] of Object.entries({auto:'Workspace · '+report.mode, available:'Available only', delay:'Reschedule unavailable',spread:'Spread over 7 days'})){
            put('option',v,plan).value=k;
        }
        plan.value=selected;
        plan.onchange=()=>Promise.resolve(refresh()).catch(e=>alert(e.message));
        const max=Math.max(1,...Object.values(report.forecast));
        const bars=put('div','');
        bars.style.cssText='max-height:96px;overflow:auto;margin:10px 0';
        for(const [date,n] of Object.entries(report.forecast)){
            const line=put('div',date+' · '+n,bars);
            line.style.cssText='font-size:12px;margin:3px 0;border-bottom:5px solid #ff6a18;width:'+Math.max(32,n*100/max)+'%';
        }
        if(report.reasons.length){
            const details=put('details','');
            put('summary','Review holds & blocks',details);
            details.style.cssText='max-height:145px;overflow:auto';
            for(const [email,reason,stamp] of report.reasons){
                put('p',email+' · '+reason+(stamp?' · '+new Date(stamp).toLocaleString():''),details);
            }
            if(report.export_url)put('a','Export blocked contacts',details).href=report.export_url;
        }
    };
})();