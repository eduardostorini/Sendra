(() => {
    const root = document.getElementById("dv");
    if (!root) return;
    const $ = selector => root.querySelector(selector);
    const all = selector => [...root.querySelectorAll(selector)];
    const data = JSON.parse($("#dv-data").textContent);
    const nav=$(".dv-nav"), switcher=$(".dv-nav-toggle");
    if(nav && switcher){
        root.classList.add("is-ready");
        switcher.onclick=()=>switcher.setAttribute("aria-expanded",String(nav.classList.toggle("expanded")));
    }
    root.setAttribute("aria-busy","false");
    const captions={lat:"Latitude aproximada",lon:"Longitude aproximada",asn:"ASN",org:"Organização",
        domains:"Domínios relacionados",servers:"Servidores SMTP",confirmed:"Respostas confirmadas",
        hostname:"Hostname",region:"Estado",cidr:"Bloco CIDR",first_seen:"Primeira análise no período",
        origin:"Origem",location_source:"Fonte geográfica",tracking:"Rastreamento",return_path:"Return-Path",
        monitored_since:"Monitorado desde",tracking_domain:"Rastreamento",ip_addresses:"IPs de envio"};
    const base = "/s/deliverability";
    const colors = ["#f97316","#14b8a6","#e04a57","#6366f1","#eab308","#0284c7","#94a3b8"];
    const labels = {pass:"Aprovado",fail:"Falha",warn:"Atenção",unknown:"Indisponível",soft:"Temporário",
        hard:"Permanente",rejected:"Recusado",accepted:"Aceito",sent:"Enviado"};
    const empty = "—";
    const date = v => v ? new Date(v).toLocaleString("pt-BR",{timeZone:"UTC",dateStyle:"short",timeStyle:"short"}) : empty;
    const txt = value => value == null || value === "" ? empty : typeof value==="object" ? JSON.stringify(value) : String(value);
    function el(tag, value, cls) {
        const node = document.createElement(tag);
        if (value!=null) node.textContent = txt(value);
        if (cls) node.className = cls;
        return node;
    }
    const badge = (key,value) => el("span",value || labels[key] || empty,"dv-badge "+(labels[key]?key:"unknown"));
    const button = (title,fn) => {
        const b=el("button",title,"dv-link");
        b.type="button";
        b.onclick=event=>{event.stopPropagation();fn();};
        return b;
    };
    const toast = message => {
        const box=$("#dv-toast");
        box.textContent=message;
        box.hidden=false;
        setTimeout(()=>box.hidden=true,4500);
    };
    const filters=$(".dv-filters");
    const dates=()=>{
        filters.querySelectorAll('input[type=date]').forEach(field=>{
            field.hidden=filters.elements.days.value!=="custom";
            field.required=!field.hidden;
            field.disabled=field.hidden;
        });
    };
    filters.elements.days.onchange=dates;
    dates();
    filters.onsubmit=()=>root.classList.add("waiting");
    const editor=$("#dv-form"), panel=$("#dv-detail"), detail=panel.querySelector(".dv-stack");
    const form=editor.querySelector("form");
    all("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
    function changeType(){
        editor.querySelectorAll("[data-kinds]").forEach(node=>{
            node.hidden=!node.dataset.kinds.split(" ").includes(form.elements.kind.value);
            node.querySelectorAll("input,select").forEach(f=>f.disabled=node.hidden);
        });
    }
    form.elements.kind.onchange=changeType;
    function edit(row) {
        panel.close();
        form.reset();
        const fields=form.elements;
        const kind = row?.kind || ({ips:"ip",smtp:"smtp"}[root.dataset.page]||"domain");
        editor.querySelector("h2").textContent=row?"Editar ativo":"Adicionar ativo";
        fields.kind.value=kind;
        fields.name.readOnly=!!row;
        fields.id.value=row?.id||"";
        fields.name.value=row?.name||"";
        for(const [key,val] of Object.entries(row?.options||{})){
            if(!fields[key])continue;
            if(fields[key].type==="checkbox")fields[key].checked=val;
            else fields[key].value=val;
        }
        changeType();
        editor.showModal();
    }
    all("[data-add]").forEach(b=>b.onclick=()=>edit());
    function tools(row) {
        if (!row) return document.createTextNode(empty);
        const box=$("#dv-tools").content.cloneNode(true);
        box.querySelectorAll("form").forEach(f=>{
            const field=el("input");
            field.type="hidden";field.name="id";field.value=row.id;
            f.append(field);
        });
        if(box.querySelector("[data-edit]"))box.querySelector("[data-edit]").onclick=()=>edit(row);
        return box;
    }
    async function scan(id) {
        const area=$("#dv-progress");
        const bar=area.querySelector("progress");
        area.hidden=false;
        area.scrollIntoView({block:"nearest",behavior:"smooth"});
        area.querySelector("h3").textContent="Aguardando verificação…";
        try{
            if(!id){
                const fields = new FormData($(".dv-scan"));
                const response=await fetch(base+"/action/scan",{method:"POST",body:fields});
                if(!response.ok)throw Error();
                id=(await response.json()).id;
            }
            root.dataset.run=id;
            const stream=new EventSource(base+"/progress/"+id);
            stream.onmessage=evt=>{
                const update=JSON.parse(evt.data);
                const percent=update.total?Math.round(update.done/update.total*100):update.finished?100:0;
                bar.value=percent;
                area.querySelector("h3").textContent=update.status+" · "+percent+"%";
                area.querySelector("small").textContent=update.done+" de "+update.total+" · "+update.elapsed+"s";
                const log=area.querySelector("pre");
                log.textContent=update.log.join("\n");
                log.scrollTop=log.scrollHeight;
                if(update.finished){
                    stream.close();
                    root.dataset.run="";
                    if(update.status==="Concluída" || update.status==="Concluida")setTimeout(()=>location.reload(),950);
                }
            };
            stream.onerror=()=>area.querySelector("small").textContent="Reconectando ao monitor…";
        }catch{
            area.querySelector("h3").textContent="Não foi possível iniciar. Atualize a página e tente novamente.";
        }
    }
    root.addEventListener("submit",event=>{
        if(!event.target.matches(".dv-scan"))return;
        event.preventDefault();
        panel.close();
        const id=event.target.elements.id?.value;
        if(id)$(".dv-scan").append(Object.assign(el("input"),{name:"id",value:id,type:"hidden"}));
        scan(root.dataset.run);
    });
    if(root.dataset.run)scan(root.dataset.run);
    function drawer(title) {
        panel.querySelector("h2").textContent=title;
        detail.replaceChildren();
        if(!panel.open)panel.showModal();
        panel.scrollTop=0;
    }
    function line(key,value,container=detail){
        const row=el("div",null,"dv-line");
        row.append(el("b",captions[key]||key),el("span",value));
        container.append(row);
    }
    function reveal(object) {
        Object.entries(object).forEach(([k,v])=>line(k,v));
    }
    function inspect(check) {
        const card=el("section",null,"dv-panel");
        card.append(badge(check.state),el("h3",check.key),el("pre",check.value));
        line("Esperado",check.expected,card);
        line("Impacto",check.impact,card);
        card.append(el("p",check.action));
        if(check.source){
            line("Gravidade",check.severity||empty,card);
            line("Escopo",check.scope||empty,card);
            if(check.codes)line("Retorno",check.codes.join(", "),card);
            if(check.category)line("Causa",check.category,card);
            if(check.removal && check.removal.startsWith("https://")){
                const remove=el("a","Orientação para remoção ↗","dv-link");
                remove.href=check.removal;remove.target="_blank";remove.rel="noopener noreferrer";
                card.append(remove);
            }
        }
        if(check.selector)line("Seletor",check.selector,card);
        if(check.source){
            line("Fonte",check.source,card);
            if(check.listed_since)line("Tempo em lista",Math.floor((Date.now()-Date.parse(check.listed_since))/3600000)+" h",card);
        }
        if(check.record){
            card.append(el("pre",check.record),button("Copiar registro",async()=>{
                try{await navigator.clipboard.writeText(check.record);toast("Registro copiado.");}
                catch{window.prompt("Copie o registro",check.record);}
            }));
        }
        if(check.url && check.url.startsWith("https://")){
            const a=el("a","Consultar o provedor ↗");
            a.href=check.url;a.target="_blank";a.rel="noopener noreferrer";
            card.append(a);
        }
        if(check.source){
            for(const [field,label] of Object.entries({scope:"Escopo",category:"Categoria",severity:"Severidade",listed_since:"Primeira detecção",cleared:"Saída",previous_listing:"Entrada anterior",codes:"Códigos DNS"})){
                if(check[field])line(label,field.includes("since") || field==="cleared" || field==="previous_listing" ? date(check[field]):check[field],card);
            }
            if(check.removal && check.removal.startsWith("https://")){
                const link=el("a","Solicitar revisão ↗","dv-btn");
                link.href=check.removal;link.rel="noopener noreferrer";link.target="_blank";card.append(link);
            }
        }
        detail.append(card);
    }
    const getRow=id=>data.rows.find(r=>r.id===id);
    function openAsset(row){
        if(!row)return;
        drawer(row.name);
        detail.append(tools(row));
        line("Primeiro cadastro",date(row.created));
        line("Última verificação",date(row.checked));
        line("Score",txt(row.score.points)+" · "+row.score.label);
        line("Cobertura",row.score.coverage+"%");
        if(!row.checks.length)detail.append(el("p","Clique em Verificar novamente para consultar os registros."));
        for(const [key,v] of Object.entries({...row.options,...row.info,...row.stats})){
            line(({selectors:"Seletores",server:"Servidor",domain:"Domínio",ip:"IP",ips:"IPs resolvidos",port:"Porta",
                authorized:"SMTP autorizado",country:"País",org:"Organização",city:"Cidade",region:"Estado",
                sent:"Envios",accepted:"Aceitos",hard:"Permanentes",soft:"Temporários",spam:"Reclamações",
                bounce_rate:"Bounces (%)",delivery_rate:"Aceite (%)",spam_rate:"Spam (%)"})[key]||captions[key]||key,v);
        }
        const history=data.scores.filter(t=>t[3][row.name]!=null);
        if(history.length){
            const section=el("section",null,"dv-panel");
            section.append(el("h3","Histórico de reputação"));
            for(const t of history.slice(-15).reverse())line(date(t[0]),t[3][row.name]+"/100",section);
            detail.append(section);
        }
        if(row.kind==="ip"){
            const known=row.checks.filter(c=>c.source&&["pass","fail"].includes(c.state));
            const listings=known.filter(c=>c.state==="fail").length;
            line("Listas com bloqueio",known.length ? listings+" / "+known.length:"Sem consulta válida");
            if(!row.info.country)detail.append(el("p","Configure GeoLite2 ou IPinfo e verifique o IP para obter a localização."));
            line("Taxa de aceite",row.stats.delivery_rate==null?empty:row.stats.delivery_rate+"%");
            line("Taxa de reclamação",row.stats.spam_rate==null?empty:row.stats.spam_rate+"%");
        }
        row.checks.forEach(inspect);
    }
    function showCheck(c) {
        drawer(c.name);
        const affected=getRow(c.asset);
        if(affected && c.key){
            const issue=data.health.issues.find(item=>item.name.startsWith(affected.name+" · ")&&item.key===c.key);
            if(issue)line("Pontos recuperáveis","+"+issue.gain+" pts");
        }
        inspect(c);
        const a=getRow(c.asset);
        if(a)detail.append(tools(a));
    }
    const explain=$("#dv-explain");
    if(explain)explain.onclick=()=>{
        drawer("Composição do score");
        line("Cobertura",data.health.coverage+"%");
        detail.append(el("p","Cada verificação aprovada recebe o peso integral. Avisos recebem metade. Dados ausentes ficam fora da cobertura e não somam pontos."));
        data.health.issues.forEach(item=>line(item.name+" · "+item.key,"+"+item.gain+" pts"));
        if(!data.health.issues.length)detail.append(el("p","Nenhuma perda quantificada. Confira a cobertura das verificações."));
    };
    const value=v=>v instanceof Node?v.textContent:txt(v);
    const collator=new Intl.Collator("pt-BR",{numeric:true,sensitivity:"base"});
    function table(key,records,click,filter=1) {
        const container=$('[data-grid="'+key+'"]');
        if(!container)return;
        const head=container.querySelectorAll("th button");
        const input=container.querySelector("input[type=search]"), select=container.querySelector("select");
        const body=container.querySelector("tbody"),footer=container.querySelector("footer");
        const pages=footer.querySelectorAll("button");
        const initial=container.querySelector(".dv-empty");
        let page=0, order=-1, sign=1;
        const size=10;
        const indexed=records.map((row,i)=>({i, cells:row, values:row.map(value)}));
        const choices=new Set(indexed.map(r=>r.values[filter]));
        select.hidden=choices.size<2 || choices.size>120;
        if(!select.hidden)for(const v of choices)select.add(new Option(v,v));
        function draw(){
            const term=input.value.toLowerCase().trim();
            const items=indexed.filter(r=>(!select.value || r.values[filter]===select.value) &&
                (!term || r.values.some(v=>v.toLowerCase().includes(term))));
            if(order>=0)items.sort((a,b)=>sign*collator.compare(a.values[order],b.values[order]));
            body.replaceChildren();
            for(const row of items.slice(page*size,page*size+size)){
                const tr=body.insertRow();
                if(click){
                    tr.tabIndex=0;
                    tr.dataset.click="1";
                    tr.onclick=()=>click(row.i);
                    tr.onkeydown=e=>{if(e.key==="Enter"&&e.target===tr)tr.click();};
                }
                for(const item of row.cells){
                    const cell=tr.insertCell();
                    cell.title=value(item);
                    cell.append(item instanceof Node?item:txt(item));
                }
            }
            initial.hidden=!!items.length;
            if(records.length)initial.textContent="Nenhum resultado para os filtros aplicados.";
            footer.hidden=!items.length;
            footer.querySelector("small").textContent=(page*size+1)+"–"+Math.min(page*size+size,items.length)+" de "+items.length;
            pages[0].disabled=page===0;pages[1].disabled=(page+1)*size>=items.length;
        }
        pages[0].onclick=()=>{page--;draw();};pages[1].onclick=()=>{page++;draw();};
        head.forEach((th,i)=>th.onclick=()=>{
            sign=i===order?-sign:1;order=i;page=0;
            head.forEach((b,j)=>b.querySelector("span").textContent=i!==j?"↕":sign===1?"↑":"↓");draw();
        });
        select.onchange=input.oninput=()=>{page=0;draw();};
        draw();
    }
    const group=kind=>data.rows.filter(r=>r.kind===kind);
    const domains=group("domain"), ips=group("ip"), smtp=group("smtp");
    const mark=(row,k)=>badge(row.states[k]);
    const name=a=>button(a.name,()=>openAsset(a));
    const result=a=>{
        const chip=badge("unknown",txt(a.score.points));
        if(a.score.points!=null){
            chip.style.color=a.score.color;
            chip.style.background="color-mix(in srgb,"+a.score.color+" 11%,transparent)";
        }
        chip.title=a.score.label+" · Cobertura "+a.score.coverage+"%";
        return chip;
    };
    const percent=n=>Number.isFinite(n)?n.toLocaleString("pt-BR",{maximumFractionDigits:4})+"%":empty;
    const listData=data.checks.filter(c=>c.source);
    const inventory=(key,assets,fn)=>table(key,assets.map(fn),i=>openAsset(assets[i]));
    inventory("domain",domains,a=>[name(a),...["SPF","DKIM","DMARC","MX","PTR","TLS"].map(k=>mark(a,k)),result(a),date(a.checked)]);
    function flag(code){
        if(!/^[A-Z]{2}$/.test(code))return "";
        return [...code].map(c=>String.fromCodePoint(127397+c.charCodeAt(0))).join("")+" ";
    }
    inventory("ip",ips,a=>{
        const known=a.checks.filter(c=>c.source&&["pass","fail"].includes(c.state));
        const listed=known.filter(c=>c.state==="fail").length;
        return [name(a),a.info.country?flag(a.info.code)+a.info.country:empty,a.info.org,mark(a,"PTR"),
            known.length?badge(listed?"fail":"pass",listed+"/"+known.length):badge("unknown"),result(a),
            a.stats.sent||0,percent(a.stats.bounce_rate),percent(a.stats.delivery_rate),percent(a.stats.spam_rate),
            a.info.asn,a.info.cidr,a.options.server,date(a.checked)];
    });
    inventory("smtp",smtp,a=>[name(a),a.options.port,mark(a,"SMTP"),mark(a,"TLS"),a.info.ips?.join(", "),result(a),a.stats.sent||0,date(a.checked)]);
    table("dns",data.checks.map(c=>[c.name,c.key,badge(c.state),c.value,c.expected,button("Ver detalhes",()=>showCheck(c))]),i=>showCheck(data.checks[i]),2);
    table("lists",listData.map(c=>[c.name,c.source,badge(c.state),c.severity||empty,c.value,date(c.checked),date(c.listed_since),
        c.scope,button("Detalhes",()=>showCheck(c))]),i=>showCheck(listData[i]),2);
    const openMovement=e=>{
        drawer(e.subject);
        line("Fonte",e.data.source);
        line("Escopo",e.data.scope);
        line("Motivo",e.data.cause);
        line("Primeira detecção",date(e.data.detected));
        line("Remoção",date(e.data.cleared));
        if(e.data.cleared&&e.data.detected)line("Duração em horas",Math.max(0,Math.round((Date.parse(e.data.cleared)-Date.parse(e.data.detected))/36000)/100));
        const target=getRow(e.data.asset);
        if(target)detail.append(button("Ver ativo",()=>openAsset(target)));
    };
    const movements=data.records.filter(r=>r.kind==="Blacklist");
    table("list-history",movements.map(e=>[date(e.time),e.subject,e.data.source,e.data.movement,
        e.data.cause,button("Ver ocorrência",()=>openRecord(e))]),i=>openMovement(movements[i]),3);
    const priority=c=>c.priority || (c.state==="fail"?"Alta":"Média");
    table("issues",data.issues.map(c=>[badge(c.state,priority(c)),c.name,c.key,[ c.impact, c.fix ].filter(Boolean).join(" · "),button("Como resolver",()=>showCheck(c)),c.asset?tools(getRow(c.asset)):button("Recalcular",()=>scan())]),i=>showCheck(data.issues[i]),0);
    table("top",data.issues.slice(0,8).map(c=>[badge(c.state,priority(c)),c.name,c.key,button("Ver solução",()=>showCheck(c))]),i=>showCheck(data.issues[i]),0);
    table("providers",data.providers);table("servers",data.servers);
    const diagnostics=data.errors.map(row=>{
        const [cause,count,state,ip,domain,provider,campaign,server,response,recommendation]=row;
        const code=String(response||"").match(/\b[245]\d\d(?:[- ]+[245]\.\d{1,3}\.\d{1,3})?\b/)?.[0];
        const severity=state==="hard"?"Alta":state==="soft"?"Média":"Verificar";
        return [code,cause,count,labels[state]||state,ip,domain,provider,campaign,server,response,recommendation,severity];
    });
    table("errors",diagnostics,i=>{
        drawer(diagnostics[i][1]);
        const keys=["Código","Causa","Ocorrências","Tipo","IP de saída","Domínio","Provedor","Campanha","Servidor SMTP","Resposta original","Recomendação","Gravidade"];
        keys.forEach((key,j)=>line(key,diagnostics[i][j]));
    },1);
    const records=k=>data.records.filter(e=>e.kind===k);
    const inbox=records("Inbox"), reports=records("DMARC"), alerts=records("Alerta");
    const placement=inbox.filter(e=>e.data.sent && !["Aguardando","Erro IMAP","Acesso revogado","Falha de envio"].includes(e.data.folder));
    const byTime=e=>date(e.time);
    table("postmaster",records("Postmaster").map(({data:r})=>[r.date,r.domain,...["spam","spf","dkim","dmarc"].map(k=>percent(r[k]))]));
    table("network-report",records("SNDS").map(({data:r})=>[r.date,r.ip,r.volume,r.complaints,r.reputation]));
    const openRecord=e=>{drawer(e.subject);line("Data",byTime(e));reveal(e.data);};
    table("inbox",inbox.map(e=>[byTime(e),e.data.provider,e.subject,e.data.domain,e.data.ip,e.data.server,
        e.data.submission || (e.data.sent?"Enviado ao provedor":empty),e.data.folder]),i=>openRecord(inbox[i]),7);
    const utc=v=>v?date(Number(v)*1000):empty;
    table("dmarc",reports.map(({data:r})=>[r.provider,r.domain,r.ip,r.count,r.spf,r.dkim,r.action,utc(r.begin),utc(r.end),r.report]),i=>openRecord(reports[i]),1);
    const ack=e=>e.active?button("Resolver",async()=>{
        const form=new FormData($(".dv-scan")); form.set("id",e.id);
        const response=await fetch(base+"/action/ack",{method:"POST",body:form});
        if(response.ok)location.reload();else toast("Não foi possível concluir.");
    }):"Resolvido";
    table("latest",alerts.filter(e=>e.active).map(e=>[byTime(e),e.subject,ack(e)]),i=>openRecord(alerts.filter(e=>e.active)[i]));
    for(const [key,events] of [["alerts",alerts],["history",data.records]]){
        table(key,events.map(e=>[byTime(e),e.kind,e.subject,JSON.stringify(e.data),e.kind==="Alerta"?ack(e):button("Abrir",()=>openRecord(e))]),i=>openRecord(events[i]));
    }
    table("runs",(data.runs||[]).map(r=>[date(r.created),r.status,r.done+"/"+r.total,r.elapsed+"s",r.log.join(" · ")]),i=>{drawer("Registro da análise");detail.append(el("pre",data.runs[i].log.join("\n")));});
    const map=$("#dv-map");
    if(map && window.L && ips.some(a=>Number.isFinite(a.info.lat)&&Number.isFinite(a.info.lon))){
        map.replaceChildren();
        const world=L.map(map,{scrollWheelZoom:false}).setView([17,0],1);
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:18,attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'}).addTo(world);
        const markers=L.markerClusterGroup?L.markerClusterGroup({iconCreateFunction:c=>L.divIcon({className:"dv-map-pin",html:String(c.getChildCount()),iconSize:[30,30]})}):L.layerGroup();
        for(const row of ips){
            const info=row.info;
            if(!Number.isFinite(info.lat)||!Number.isFinite(info.lon))continue;
            const tip=el("div");
            tip.append(el("strong",row.name),el("p",[info.city,info.country,info.org].filter(Boolean).join(" · ")),el("p","Score "+txt(row.score.points)+" · "+(row.stats.sent||0)+" envios · "+(labels[row.states.Blacklists]||"Sem consulta")));
            tip.append(el("p","Aceite "+percent(row.stats.delivery_rate)+" · Bounces "+percent(row.stats.bounce_rate)),
                       el("p","IP de saída · "+(info.asn||"ASN indisponível")));
            const tone=!row.checks.length?"#94a3b8":row.checks.some(c=>c.state==="fail")?"#dc2626":
                row.checks.every(c=>c.state==="unknown")?"#94a3b8":row.checks.some(c=>c.state!=="pass")?"#ca8a04":"#16a34a";
            const pin=L.divIcon({className:"dv-map-pin",html:'<span style="background:'+tone+';width:16px;height:16px;border-radius:50%"></span>',iconSize:[20,20]});
            markers.addLayer(L.marker([info.lat,info.lon],{icon:pin}).bindPopup(tip));
        }
        markers.addTo(world);
    }
    const countBy=(arr,fn,amount=()=>1)=>{
        const result=Object.create(null);
        for(const item of arr){
            const key=fn(item);
            if(key!=null)result[key]=(result[key]||0)+Number(amount(item));
        }
        return result;
    };
    if(!window.echarts){
        all('.dv-chart').forEach(div=>div.textContent="Não foi possível carregar os gráficos. Recarregue a página.");
        return;
    }
    const axisColor=getComputedStyle(root).getPropertyValue("--muted")||"#64748b";
    function render(node,options){
        if(!node)return;
        node.replaceChildren();
        const chart=echarts.init(node,null,{renderer:"canvas"});
        chart.setOption({color:colors,textStyle:{fontFamily:"Inter",color:axisColor,fontSize:11},
            animationDuration:380,tooltip:{trigger:"axis",confine:true,renderMode:"richText"},...options});
        new ResizeObserver(()=>chart.resize()).observe(node);
    }
    const lines=(id,names,values,style="line")=>{
        if(!values.length)return;
        const columns=names.map((name,i)=>({name,type:style,data:values.map(v=>v[i+1]),connectNulls:false,
            showSymbol:values.length<15,smooth:.18,barMaxWidth:30,
            itemStyle:{borderRadius:4},lineStyle:{width:2},areaStyle:i===0&&style==="line"?{opacity:.08}:undefined}))
            .filter(s=>s.data.some(v=>v!=null));
        if(!columns.length)return;
        render($("#dv-"+id),{legend:{type:"scroll",bottom:0,icon:"circle",itemWidth:8,itemHeight:8,textStyle:{color:axisColor}},
            grid:{left:8,right:16,bottom:40,top:22,containLabel:true},yAxis:{type:"value",splitLine:{lineStyle:{color:"#94a3b829",type:"dashed"}}},
            xAxis:{type:"category",boundaryGap:style==="bar",axisLine:{show:false},axisTick:{show:false},data:values.map(v=>v[0])},series:columns});
    };
    function pie(id,obj){
        const points=Object.entries(obj).filter(([,n])=>n>0).map(([name,value])=>({value,name}));
        if(!points.length)return;
        render($("#dv-"+id),{legend:{bottom:3,type:"scroll",icon:"circle",textStyle:{color:axisColor}},
            tooltip:{trigger:"item",renderMode:"richText",formatter:"{b} · {c} ({d}%)"},
            series:[{type:"pie",radius:["45%","73%"],center:["50%","43%"],label:{show:false},data:points,
                     emphasis:{label:{show:true,position:"center",formatter:"{d}%"}}}]});
    }
    all(".spark").forEach((node,i)=>{
        const card=data.cards[i], values=card.trend||[];
        if(values.length<2)return;
        render(node,{grid:{top:3,left:2,bottom:2,right:3},xAxis:{show:false,type:"category",boundaryGap:false},
            yAxis:{show:false,scale:true},series:[{type:"line",symbol:"none",smooth:true,data:values,areaStyle:{opacity:.1}}]});
    });
    lines("volume",["Tentativas","Aceitos","Recusados","Hard bounce","Soft bounce","Spam"],data.timeline);
    lines("spam",["Reclamações"],data.timeline.filter(t=>t[6]!=null).map(t=>[t[0],t[6]]));
    lines("scores",["Score interno","Listagens"],data.scores.map(t=>[date(t[0]),t[1],t[2]]));
    const names=data.rows.filter(r=>r.kind==="ip" || r.kind==="domain").map(r=>r.name);
    lines("assets",names,data.scores.map(t=>[date(t[0]),...names.map(n=>t[3][n])]));
    const bySource=Object.create(null);
    for(const item of data.listings||[]){
        const day=date(item.checked).split(",")[0];
        bySource[day] ||= new Map();
        bySource[day].set(item.source+" · "+item.asset,item.state);
    }
    lines("listing-trend",["Em lista","Sem listagem","Indisponíveis"],Object.entries(bySource).map(([day,results])=>
        [day,...["fail","pass","unknown"].map(st=>[...results.values()].filter(v=>v===st).length)]),"bar");
    lines("providers",["Enviados","Aceitos","Bounces"],data.providers.map(t=>t.slice(0,4)),"bar");
    lines("servers",["Enviados","Aceitos","Bounces"],data.servers.map(t=>t.slice(0,4)),"bar");
    const breakdown=(id,obj)=>lines(id,["Quantidade"],Object.entries(obj),"bar");
    breakdown("hours",data.hours);
    breakdown("blocked",countBy(listData.filter(c=>c.state==="fail"),c=>getRow(c.asset)?.options.server));
    pie("lists",countBy(listData,c=>labels[c.state]));
    pie("countries",countBy(ips,a=>a.info.country));
    pie("reasons",data.reasons);
    pie("inbox",countBy(placement,e=>e.data.folder));
    pie("dns",countBy(data.issues,c=>c.key));
    pie("auth",countBy(domains.filter(a=>a.checks.length),a=>["SPF","DKIM","DMARC"].every(k=>a.states[k]==="pass")?"Autenticado":"Requer revisão"));
    pie("policy",countBy(reports,e=>e.data.action,e=>e.data.count));
    const authRows=["spf","dkim"].map(k=>[k.toUpperCase(),...["pass","fail"].map(state=>reports.reduce((sum,e)=>sum+(e.data[k]===state?e.data.count:0),0))]);
    if(reports.length)lines("authReport",["Passou","Falhou"],authRows,"bar");
    if(data.heat.length){
        render($("#dv-heat"),{grid:{top:10,bottom:40,left:34,right:14},
            xAxis:{type:"category",data:Array.from({length:24},(_,i)=>i+"h")},
            yAxis:{type:"category",data:["Seg","Ter","Qua","Qui","Sex","Sáb","Dom"]},
            visualMap:{min:0,max:Math.max(...data.heat.map(t=>t[2])),show:false,inRange:{color:["#ffedd5","#f97316","#c2410c"]}},
            series:[{type:"heatmap",data:data.heat}],tooltip:{trigger:"item",renderMode:"richText"}});
    }
})();
