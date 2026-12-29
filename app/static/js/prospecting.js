(() => {
'use strict';
const $ = id => document.getElementById(id), root = $('prospecting'), panel = $('panel'), modal = $('pr-dialog');
const D = JSON.parse($('prospect-data').textContent), base='/s/prospecting/', api=base+'api/';
const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const val = id => $(id)?.value.trim() || '', on = id => !!$(id)?.checked;
const selected = id => [...($(id)?.selectedOptions || [])].map(x=>x.value);
const split = s => s.split(/[,;\n]/).map(x=>x.trim()).filter(Boolean);
const num = n => n==null?'—':Number(n).toLocaleString('pt-BR'), date = s => s?new Date(s).toLocaleString('pt-BR'):'—';
const can = grant => D.grants.includes(grant), entries=Object.entries;
const icon = name => '<i data-lucide="'+name+'"></i>';
const draw = () => window.lucide?.createIcons();
const row = html => '<div class="pr-row">'+html+'</div>';
const box = html => '<div class="pr-box">'+html+'</div>';
const badge = (s,style='') => '<span class="pr-badge '+style+'">'+esc(s)+'</span>';
const btn = (action,label,img='',value='',style='',disabled=false) => '<button type="button" class="'+style+'" data-do="'+action+'" data-v="'+esc(value)+'" '+(disabled?'disabled':'')+' title="'+esc(label)+'">'+(img?icon(img):'')+esc(label)+'</button>';
const options = (arr,v) => arr.map(x=>'<option value="'+esc(x.id)+'" '+([].concat(v).map(String).includes(String(x.id))?'selected':'')+'>'+esc(x.name)+'</option>').join('');
const field = (id,label,value='',type='text',extra='') => '<label>'+esc(label)+'<input id="'+id+'" type="'+type+'" value="'+esc(value)+'" '+extra+'></label>';
const check = (id,label,checked=false,extra='') => '<label class="pr-check"><input type="checkbox" id="'+id+'" '+(checked?'checked ':'')+extra+'>'+esc(label)+'</label>';
const select = (id,label,items,value='',extra='') => '<label>'+esc(label)+'<select id="'+id+'" '+extra+'>'+options(Array.isArray(items)?items:entries(items).map(([id,name])=>({id,name})),value)+'</select></label>';
const table = (heads,body) => '<div class="pr-scroll"><table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+body.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const empty = (title,msg='',action='') => '<div class="pr-empty">'+icon('scan-search')+'<h3>'+esc(title)+'</h3><p>'+esc(msg)+'</p>'+action+'</div>';
const cards = items => '<div class="pr-grid">'+items.map(([label,n])=>box('<small>'+esc(label)+'</small><strong>'+esc(n)+'</strong>')).join('')+'</div>';
const metrics = (obj,labels) => cards(entries(labels).map(([k,l])=>[l,num(obj[k]??0)]));
const go = tab => base+tab;
const link = (href,title) => '<a href="'+esc(href)+'">'+esc(title)+'</a>';
const getKind = t => t==='company'?'companies':'people';
let timer,stream,watching,confirmQuote,viewRun,rows=[],kind=D.tab==='companies'?'company':'person',filter={},group='',sort='',reverse=false,page=1,total=0;
let account=D.config;
const prefix='prospect:'+D.workspace+':'+D.user+':'+account.revision+':';
const memory=k=>JSON.parse(sessionStorage.getItem(prefix+k)||'null');
const remember=(k,v)=>sessionStorage.setItem(prefix+k,JSON.stringify(v));
let chosen=new Set(memory(kind)||[]);
function notice(msg,error=false){
 clearTimeout(timer);
 const alert=$('pr-alert');
 (modal.open?modal:root).appendChild(alert);
 alert.textContent=msg;
 $('pr-alert').className=error?'bad':'ok';
 timer=setTimeout(()=>$('pr-alert').className='',6400);
}
async function request(path,data,method,download=false){
 const form=data instanceof FormData;
 const response=await fetch(path.startsWith('/')?path:api+path,{method:method||(data?'POST':'GET'),headers:{
 'X-CSRFToken':document.querySelector('meta[name="csrf-token"]').content,...(form?{}:{'Content-Type':'application/json'})},
 body:form?data:JSON.stringify(data)});
 if(response.ok && download)return response.blob();
 const result=await response.json().catch(()=>null);
 if(!response.ok || result===null)throw Error(result?.error||({403:'Acesso restrito ou integração desativada.',404:'Registro indisponível.',409:'Este registro mudou. Atualize a página.',413:'Arquivo muito grande.'}[response.status]||'Falha na operação. Tente novamente.'));
 return result;
}
function balance(c){
 account={...account,...c};
 $('balance').innerHTML=(account.enabled?badge(num(account.remaining)+' créditos','orange')+btn('sync','Atualizar saldo','refresh-cw'):'')+(can('manage')&&D.tab!=='settings'?link('/s/settings/integrations/prospeo','Configurar'):'');
 $('warning').innerHTML=account.state==='offline'?box('Prospeo temporariamente indisponível. Tente atualizar o saldo.'):account.enabled&&account.remaining===0?box('Saldo esgotado. Operações pagas estão bloqueadas.'):'';
 draw();
}
function close(){stream?.close();watching=null;root.appendChild($('pr-alert'));modal.close()}
function dialog(title,html,drawer=false){
 stream?.close();watching=null;
 root.appendChild($('pr-alert'));
 modal.className=drawer?'pr-drawer':'';
 modal.innerHTML='<header class="pr-head"><h2>'+esc(title)+'</h2>'+btn('close','Fechar','x','','plain')+'</header><div class="pr-body">'+html+'</div>';
 if(!modal.open)modal.showModal();
 modal.scrollTop=0;draw();
}
modal.addEventListener('cancel',()=>{stream?.close();watching=null});
function config(){
 const states={connected:'Conectada',disconnected:'Desconectada',disabled:'Desativada',invalid:'Chave inválida',offline:'Indisponível'};
 const team=D.members.filter(x=>x.id!==D.owner);
 panel.innerHTML=box('<h2>Integração com a Prospeo</h2><p>Conecte a conta para pesquisar pessoas e empresas neste workspace.</p>'+
 field('secret','API Key','','password','autocomplete="new-password" placeholder="'+(account.configured?'Chave salva • preencha para substituir':'Cole sua chave da Prospeo')+'"')+
 row(link('https://app.prospeo.io/api','Obter API Key')+check('enabled','Ativar integração',account.enabled||!account.configured))+
 row(btn('test','Testar conexão','plug')+btn('save','Salvar configurações','save','','primary')+(account.configured?btn('disconnect','Desconectar','unlink'):''))
 +'<div id="tested"></div>')+
 cards([['Conexão',states[account.state]||account.state],['Plano',account.plan||'—'],['Disponíveis',num(account.remaining)],['Utilizados',num(account.used)],['Renovação',date(account.renewal)],['Última sincronização',date(account.synced)]])+
 (team.length&&account.configured?box('<h2>Permissões por usuário</h2>'+table(['Nome',...Object.values(D.scopes).map(esc)],team.map(m=>[esc(m.name),...Object.keys(D.scopes).map(s=>check('scope-'+m.id+'-'+s,'',D.access[m.id]?.includes(s),'aria-label="'+esc(m.name+' '+D.scopes[s])+'"'))]))+btn('rights','Salvar permissões','save')):'');
}
async function configure(action){
 if(action==='save'&&account.enabled&&!on('enabled')){
 if(!confirm('Desativar a integração e cancelar tarefas pendentes e agendamentos?'))return;
 action='disable';
 }
 if(action==='disconnect'&&!confirm('Desconectar a Prospeo e cancelar trabalhos pendentes e agendamentos desta integração?'))return;
 const access={};
 if(action==='permissions')for(const m of D.members)if(m.id!==D.owner)access[m.id]=Object.keys(D.scopes).filter(s=>on('scope-'+m.id+'-'+s));
 const result=await request(location.pathname,{action,revision:account.revision,enabled:on('enabled'),key:['save','test'].includes(action)?val('secret'):'',access});
 if(action==='test'){
 const a=result.account||result.config;
 $('tested').textContent='Conexão validada · '+a.plan+' · '+num(a.remaining)+' créditos';
 }else location.reload();
}
function chart(name,data){
 const list=entries(data),max=Math.max(1,...Object.values(data));
 return box('<h3>'+esc(name)+'</h3>'+(list.length?'<div class="pr-chart">'+list.map(([k,n])=>'<div title="'+esc(k)+'"><span>'+esc(k)+'</span><meter min="0" max="'+max+'" value="'+Number(n)+'"></meter><b>'+num(n)+'</b></div>').join('')+'</div>':'<p>Sem dados no período.</p>'));
}
async function credits(){
 const days=val('days')||30,user=val('member');
 const v=await request('overview?days='+days+'&user='+encodeURIComponent(user));
 balance(v.account);
 const s=v.stats;
 panel.innerHTML=row(select('days','Período',{7:'7 dias',30:'30 dias',90:'90 dias',365:'1 ano'},days)+(can('manage')?select('member','Responsável',[{id:'',name:'Equipe'},...D.members],user):'')+btn('credits','Aplicar','sliders-horizontal')+link(go('people'),'Pesquisar pessoas →'))+
 cards([['Saldo',num(account.remaining)],['Créditos consumidos',num(s.spent||0)],['Créditos por lead',num(s.cost)]])+
 chart('Créditos por dia',v.charts.credits)+
 box('<h2>Últimos débitos</h2>'+table(['Data','Responsável','Operação','Volume','Créditos'],v.rows.map(r=>[
 date(r.stamp),esc(D.members.find(m=>m.id===r.user)?.name),esc(r.action),num(r.count),num(r.cost)])));
 draw();
}

function filterPanel(){
 const internal=filter.internal||{}, allowed=kind==='person';
 function term(k){
 const t=filter[k]||{},suggest=D.suggest[k];
 return '<details '+(filter[k]?'open':'')+'><summary>'+esc(D.fields[k]?.[0]||'Identificador da empresa')+'</summary>'+
 ['include','exclude'].map((mode,i)=>field(k+'-'+mode,i?'Excluir':'Incluir',(t[mode]||[]).join(', '),'text','placeholder="Separe por vírgula" '+(suggest?'list="'+k+'-'+mode+'-options" data-suggest="'+esc(suggest)+'"':''))
 +'<datalist id="'+k+'-'+mode+'-options"></datalist>').join('')+'</details>';
 }
 const person=['title','name','location','department','seniority','past'];
 const range=(k,title,t)=>'<details '+(t?'open':'')+'><summary>'+esc(title)+'</summary>'+row(field(k+'-min','Mínimo',t?.min,k==='revenue'?'text':'number')+field(k+'-max','Máximo',t?.max,k==='revenue'?'text':'number'))+'</details>';
 return '<aside class="pr-box" id="filters">'+row('<h3>Filtros</h3>'+btn('clear','Limpar','eraser','','plain'))+
 (allowed?'<h4>Pessoa</h4>'+person.filter(k=>D.fields[k]).map(term).join('')+select('email','E-mail',{'':'Qualquer',VERIFIED:'Verificado'},filter.email)+select('mobile','Celular',{'':'Qualquer',VERIFIED:'Verificado',UNAVAILABLE:'Indisponível'},filter.mobile)+field('people_per_org','Máximo por empresa',filter.people_per_org,'number','min="1"'):'')+
 '<h4>Empresa</h4>'+Object.keys(D.fields).filter(k=>!person.includes(k)).map(term).join('')+(filter.ids?term('ids'):'')+
 field('similar','Semelhantes ao domínio',filter.similar)+entries(D.ranges).filter(([k])=>allowed||k!=='months').map(([k,v])=>range(k,v[0],filter[k])).join('')+
 '<h4>Sendra · por página recebida</h4>'+entries(D.local).map(([k,l])=>select('local-'+k,l,{'':'Todos',yes:'Sim',no:'Não'},internal[k])).join('')+
 range('pressure','Saturação comercial · 0 a 100',internal.pressure&&{min:internal.pressure[0],max:internal.pressure[1]})+
 select('local-lists','Listas e segmentos',D.segments,internal.lists,'multiple')+'<small>Os filtros locais podem reduzir os resultados de cada página cobrada.</small></aside>';
}
function collect(){
 const f={},local={};
 for(const k of [...Object.keys(D.fields),'ids']){
 const include=split(val(k+'-include')),exclude=split(val(k+'-exclude'));
 if(include.length||exclude.length)f[k]={include,exclude};
 }
 for(const k of Object.keys(D.ranges)){
 const min=val(k+'-min'),max=val(k+'-max');
 if(min||max)f[k]={min,max};
 }
 for(const k of ['email','mobile','similar','people_per_org'])if(val(k))f[k]=val(k);
 for(const k of Object.keys(D.local))if(val('local-'+k))local[k]=val('local-'+k);
 if(val('pressure-min')||val('pressure-max'))local.pressure=[Number(val('pressure-min')),Number(val('pressure-max')||100)];
 if(selected('local-lists').length)local.lists=selected('local-lists').map(Number);
 if(Object.keys(local).length)f.internal=local;
 return f;
}
function find(){
 panel.innerHTML=box(row('<input id="prompt" aria-label="Descreva o público" placeholder="Ex. CEOs de tecnologia em São Paulo, 20 a 500 funcionários, ainda sem abordagem">'+btn('interpret','Interpretar com IA local','sparkles')))+
 row('<span id="backgroundJob"></span>'+btn('toggle','Filtros','sliders-horizontal')+check('refresh','Ignorar cache')+btn('search','Pesquisar','search',1,'primary'))+
 '<div class="pr-layout" id="layout">'+filterPanel()+'<section class="pr-box pr-results" id="results">'+empty('Monte sua pesquisa','Inclua pelo menos um filtro da Prospeo. Você poderá revisar o custo antes de pesquisar.')+'</section></div>';
 draw();
}
function openFilters(f,type=kind){
 if(type!==kind||!['people','companies'].includes(D.tab)){
 remember('load',{f,type});location.assign(go(getKind(type)));return;
 }
 filter=f;
 $('filters').outerHTML=filterPanel();
 $('layout').classList.remove('collapsed');draw();
}
const labels={created:'Criados',updated:'Atualizados',duplicate:'Duplicados',blocked:'Bloqueados',conflict:'Conflitos',error:'Erros',skipped:'Ignorados',missing:'Sem correspondência',enriched:'Enriquecidos',emails:'E-mails',phones:'Telefones',invalid:'Inválidos',available:'Disponíveis',page:'Página'};
const states={queued:'Na fila',running:'Em andamento',paused:'Pausado',completed:'Concluído',failed:'Falha',cancelled:'Cancelado',review:'Revisar consumo'};
const pager=(action,n,end)=>row(
 btn(action,'Anterior','chevron-left',n-1,'',n<=1)+badge(num(n)+' / '+num(Math.max(1,end)))+
 btn(action,'Próxima','chevron-right',Number(n)+1,'',n>=end));
async function quote(data){
 const result=await request('estimate',data);
 confirmQuote=result;
 const q=result.stats;
 dialog(data.operation==='search'?'Confirmar pesquisa · página '+(data.page||1):data.operation==='import'?'Confirmar importação':'Confirmar enriquecimento',
 metrics(q,{selected:'Selecionados',cached:'Já disponíveis',required:'Exigem consulta',blocked:'Bloqueados',duplicate:'Duplicados',conflict:'Conflitos',invalid:'Inválidos'})+
 cards([['Créditos estimados',num(result.amount)],['Disponíveis',num(result.remaining)],['Saldo mínimo',num(result.after)]])+
 '<p>'+num(result.eligible)+(data.operation==='search'?' página. Os filtros locais são aplicados após a busca.':' registros elegíveis.')+' A cobrança fica limitada ao valor confirmado.</p>'+
 (result.enough?'':badge('Saldo insuficiente','danger'))+row(btn('close','Cancelar')+btn('approve','Confirmar · até '+num(result.amount)+' créditos','check','','primary',!result.enough)));
}
function monitor(id){
 dialog('Acompanhar processamento','<div id="live"></div><div class="pr-log" id="logs" aria-live="polite"></div>');
 watching=id;
 let cursor=0,log=$('logs');
 function paint(j){
 if(watching!==id)return;
 if(j.config)balance(j.config);
 const controls=({running:['pause','cancel'],queued:['pause','cancel'],paused:['resume','cancel'],failed:['resume','cancel']})[j.state]||[];
 $('live').innerHTML=row(badge(states[j.state])+esc(j.title)+' · '+num(j.progress)+'%')+
 '<progress max="100" value="'+Number(j.progress)+'"></progress>'+
 cards([['Total',num(j.total)],['Processados',num(j.done)],['Restantes',num(j.remaining)],['Consumo',num(j.spent)+' / '+num(j.cap)],['Por segundo',num(j.speed)],['Decorridos',num(j.elapsed)+'s'],['Restam',j.eta==null?'—':num(j.eta)+'s']])+
 metrics({...j.stats,...Object.fromEntries(['duplicate','blocked','conflict'].map(k=>[k,(j.stats[k]||0)+(j.quote[k]||0)]))},Object.fromEntries(entries(labels).filter(([k])=>j.stats[k]||j.quote[k])))+
 '<p>'+esc(j.message)+'</p>'+row(controls.map(a=>btn(a,{pause:'Pausar',resume:'Continuar',cancel:'Cancelar'}[a],'',id)).join('')+
 (j.final?btn('close','Fechar')+(j.state==='completed'&&!j.filters?btn('open','Ver resultados','table',id,'primary'):'')+
 (j.target?link(j.target,'Revisar rascunho'):'')+
 ((!j.filters&&(j.stats.error||j.state==='failed'||j.state==='cancelled'))?btn('retry','Reprocessar pendências','rotate-ccw',id):''):btn('background','Executar em segundo plano','minimize-2')));
 for(const x of j.logs||[])log.insertAdjacentHTML('afterbegin','<div>'+esc(labels[x.state]||x.state)+' '+(x.person?link('/s/contacts/'+encodeURIComponent(x.person),'Contato'):'')+' '+esc(x.reason)+'</div>');
 while(log.children.length>250)log.lastChild.remove();
 cursor=j.cursor||cursor;
 if(j.final){
 if($('backgroundJob'))$('backgroundJob').replaceChildren();
 stream?.close();
 if(j.state==='completed'&&j.filters&&D.tab===getKind(j.kind)){
 close();loadRows(j.id,1).catch(e=>notice(e.message,true));
 }else if(j.operation==='enrich'&&j.state==='completed'&&viewRun){
 close();loadRows(viewRun.id,page).catch(e=>notice(e.message,true));
 }else if(viewRun&&!j.filters)loadRows(viewRun.id,page).catch(e=>notice(e.message,true));
 }
 draw();
 }
 async function poll(){
 if(watching!==id)return;
 try{const j=await request('jobs/'+id+'?after='+cursor);paint(j);if(!j.final&&watching===id)setTimeout(poll,2000)}
 catch(e){notice(e.message,true)}
 }
 if(!window.EventSource)return poll();
 stream=new EventSource(api+'jobs/'+id+'/events');
 stream.onmessage=e=>paint(JSON.parse(e.data));
 const source=stream;
 source.onerror=()=>{source.close();if(watching===id&&stream===source)poll()};
}

function toolbar(){
 const count=chosen.size;
 $('pr-tray').innerHTML=count?badge(num(count)+' selecionados')+btn('reset','Limpar','x')+
 (kind==='company'?btn('people','Encontrar pessoas','users','','primary'):
 (can('import')?btn('import','Adicionar à lista','list-plus','','primary')+btn('new','Criar lista','plus'):'')+
 (can('spend')?btn('email','Revelar e-mail','mail')+btn('mobile','Telefone','phone')+btn('both','Ambos','contact'):'')+
 (can('import')?btn('tags','Tags','tag')+btn('crm','CRM','user-plus')+btn('campaign','Campanha','send')+btn('drip','Drip Campaign','workflow'):''))
 + (can('spend')?btn('full','Enriquecer','sparkles'):'')+(can('export')?btn('csv','CSV','download')+btn('xlsx','XLSX','download'):''):'';
 remember(kind,[...chosen]);draw();
}
const headings={name:'Nome',title:'Cargo',company:'Empresa',email:'E-mail',phone:'Telefone',place:'Localização',industry:'Indústria',staff:'Funcionários',domain:'Domínio',website:'Site',linkedin:'LinkedIn',score:'Saturação',lists:'Listas',year:'Fundação',revenue:'Receita',seniority:'Senioridade',department:'Departamento',email_status:'Status do e-mail'};
function cols(){
 return memory('columns-'+kind)||(kind==='person'?['name','title','company','email','phone','place','lists']:['name','industry','staff','place','website','lists']);
}
function ext(href,name){
 return /^https?:\/\//i.test(href||'')?'<a href="'+esc(href)+'" target="_blank" rel="noopener noreferrer">'+esc(name)+'</a>':'';
}
function face(src,name){
 return /^https:\/\//i.test(src||'')?'<img loading="lazy" alt="" referrerpolicy="no-referrer" src="'+esc(src)+'">':'<span class="pr-face">'+esc(name?.[0]||'·')+'</span>';
}
function showCell(r,k){
 if(k==='name')return row(face(kind==='person'?r.photo:r.logo,r.name)+'<div>'+btn('details',r.name||r.domain||r.email||'Ver perfil','',r.key,'plain')+
 row((r.registered?badge('CRM','good'):'')+(r.blocked?badge(r.conflict?'Conflito':'Bloqueado','danger'):'')+(r.enriched?badge('Enriquecido'):'')+ext(r.linkedin,'LinkedIn'))+'</div>');
 if(k==='company')return row(face(r.logo,r.company)+ext(r.website,r.company||r.domain))||esc(r.company);
 if(k==='website'||k==='linkedin')return ext(r[k],k==='linkedin'?'LinkedIn':r.domain||r[k])||'—';
 if(k==='email'||k==='phone')return esc(r[k])||(!r.blocked&&can('spend')?btn(k==='email'?'email':'mobile','Revelar',k==='email'?'mail':'phone',r.key,'tiny'):'—');
 if(k==='lists')return (r.lists||[]).map(n=>badge(D.segments.find(x=>x.id===n)?.name||n)).join(' ')||'—';
 if(k==='score')return r.registered?badge(r.score+'/100',r.score>=70?'danger':'good'):'—';
 return esc(r[k]||'—');
}
let visible=[];
function renderRows(){
 const box=$('results');
 const search=viewRun.operation==='search',meta=viewRun.stats;
 const count=meta.total||0,colsNow=cols();
 visible=rows.filter(r=>!group||(group==='new'?!r.registered:r[group]));
 if(sort)visible.sort((a,b)=>String(a[sort]??'').localeCompare(String(b[sort]??''),'pt-BR',{numeric:true})*(reverse?-1:1));
 box.innerHTML=row('<h3>'+num(search?count:total)+' resultados</h3>'+badge(num(visible.length)+' nesta página')+btn('columns','Colunas','columns-3'))+
 row(entries({'':'Todos',new:'Novos',registered:'Cadastrados',enriched:'Enriquecidos'}).map(([k,l])=>btn('group',l,'',k,group===k?'active':'plain')).join(''))+
 (visible.length?table(['<input type="checkbox" id="allRows" aria-label="Selecionar página" '+(visible.every(r=>chosen.has(r.key))?'checked':'')+'>',...colsNow.map(k=>btn('sort',headings[k],sort===k?(reverse?'arrow-down':'arrow-up'):'arrow-up-down',k,'plain')+'<span class="pr-resize" data-resize="'+k+'"></span>'),'Ações'],
 visible.map(r=>['<input type="checkbox" aria-label="Selecionar '+esc(r.name)+'" data-key="'+esc(r.key)+'" '+(chosen.has(r.key)?'checked':'')+'>',...colsNow.map(k=>showCell(r,k)),
 row((kind==='company'?btn('people','Ver pessoas','users',r.key):can('import')?btn('import','Salvar na lista','list-plus',r.key):'')+btn('details','Detalhes','panel-right',r.key))])):empty('Nenhum resultado nesta página','Revise os filtros locais ou consulte a próxima página.'))+
 (search?pager('next',Number(meta.page),Number(meta.pages)):pager('localpage',page,Math.ceil(total/25)))+
 '<small>Seleção mantida entre páginas. Resultados disponíveis por 24 horas. Ordenação e abas aplicadas à página atual.</small>';
 const widths=memory('widths')||{};
 box.querySelectorAll('[data-resize]').forEach(el=>{if(widths[el.dataset.resize])el.parentNode.style.minWidth=widths[el.dataset.resize]+'px'});
 toolbar();
}
async function loadRows(id,n){
 const data=await request('jobs/'+id+'/results?page='+n),j=data.job;
 if(D.tab!==getKind(j.kind)){
 remember('result',id);location.assign(go(getKind(j.kind)));return;
 }
 kind=j.kind;chosen=new Set(memory(kind)||[]);
 viewRun=j;page=n;total=data.total;rows=data.rows.map(r=>({...r,place:[r.city,r.state,r.country].filter(Boolean).join(', ')}));
 if(j.filters&&$('filters'))openFilters(j.filters);
 if(!$('results'))panel.innerHTML='<div id="results" class="pr-box"></div>';
 renderRows();
}
async function details(key){
 const {row:r,extra}=await request('details',{kind,keys:[key]});
 const attrs={title:'Cargo',department:'Departamento',seniority:'Senioridade',company:'Empresa',legal:'Razão social',domain:'Domínio',industry:'Segmento',staff:'Funcionários',revenue:'Faturamento',year:'Fundação',technology:'Tecnologias',city:'Cidade',state:'Estado',country:'País',email:'E-mail',phone:'Telefone',email_status:'Status',description:'Descrição',score:'Saturação',lists:'Listas'};
 dialog(r.name||r.company||r.domain||'Perfil',row(face(r.photo||r.logo,r.name)+ext(r.website,'Site')+ext(r.linkedin,'LinkedIn')+(r.local_id?link('/s/contacts/'+r.local_id,'Perfil do contato'):'')+(r.blocked?badge('Bloqueado','danger'):''))+
 '<dl>'+entries(attrs).filter(([k])=>r[k]!=null&&String(r[k])).map(([k,v])=>'<dt>'+esc(v)+'</dt><dd>'+(k==='lists'?showCell(r,k):esc(Array.isArray(r[k])?r[k].map(x=>x.name||x).join(', '):r[k]))+'</dd>').join('')+'</dl>'+
 (kind==='person'?row((can('spend')&&!r.blocked?btn('email','Revelar e-mail','mail',key)+btn('mobile','Revelar telefone','phone',key)+btn('full','Enriquecer','sparkles',key):'')+(can('import')&&!r.blocked?btn('import','Adicionar à lista','plus',key,'primary'):'')):
 btn('people','Encontrar pessoas desta empresa','users',key,'primary')+'<h3>Contatos no CRM · '+num(extra.count)+'</h3>'+extra.contacts.map(c=>link('/s/contacts/'+c.id,c.name)).join('<br>')+
 '<h3>Relacionamento</h3>'+extra.history.map(h=>'<p>'+date(h.date)+' · '+esc(h.source)+'<br>'+esc(h.text)+'</p>').join('')),true);
}
async function people(keys){
 const companies=await Promise.all(keys.map(async k=>rows.find(r=>r.key===k)||(await request('details',{kind,keys:[k]})).row));
 const filters={};
 for(const c of companies){
 const key=c.org?'ids':c.domain?'domain':'company';
 const value=c.org||c.domain||c.company||c.name;
 if(value)(filters[key]??={include:[]}).include.push(value);
 }
 if(!Object.keys(filters).length)throw Error('Empresas sem identificação disponível.');
 close();openFilters(filters,'person');
}
function destination(mode){
 const opts=[{id:'',name:'Selecione um rascunho'}];
 return field('listFilter','Pesquisar listas')+
 select('dest','Listas manuais · seleção múltipla',D.segments.filter(s=>!s.dynamic),[],'multiple size="5"')+
 '<details '+(mode==='new'?'open':'')+'><summary>Criar nova lista</summary>'+field('newList','Nome da lista')+field('description','Descrição')+'</details>'+
 field('tags','Tags separadas por vírgula','','text','list="pro-tags"')+'<datalist id="pro-tags">'+options((D.tags||[]).map(name=>({name,id:name})))+'</datalist>'+
 (mode==='campaign'?select('campaign','Campanha em rascunho',[...opts,...D.campaigns])+'<p>Uma lista será criada para revisão no editor da campanha.</p>':'')+
 (mode==='drip'?select('drip','Drip Campaign em rascunho',[...opts,...D.drips])+'<p>Os contatos serão associados à lista manual do rascunho.</p>':'')+
 select('existing','Quando já existe no CRM',{merge:'Reutilizar contato sem duplicar',skip:'Ignorar contato'})+
 check('fill','Preencher campos vazios',true)+check('associate','Associar à empresa',true)+check('verified','Somente e-mails verificados')+
 check('overwrite','Substituir os dados preenchidos')+
 '<p>O Sendra ignora vínculos repetidos, bloqueios globais, descadastros e bounces. Contatos novos precisam de e-mail. Revise as campanhas antes de iniciar o envio.</p>';
}
function destinations(){
 const overwrite=on('overwrite');
 if(overwrite&&!confirm('Autorizar a substituição dos valores atuais pelos dados retornados?'))throw Error('Substituição cancelada.');
 return {lists:selected('dest').map(Number),new_list:val('newList'),description:val('description'),tags:split(val('tags')),campaign:val('campaign'),drip:val('drip'),existing:val('existing'),fill:on('fill'),associate:on('associate'),verified:on('verified'),overwrite,replace_confirmed:overwrite};
}
let operationKeys=[],mode='';
function add(keys,action){
 operationKeys=keys;mode=action;
 dialog('Adicionar ao Sendra · '+num(keys.length),destination(mode)+(can('spend')?row(check('revealEmail','Revelar e-mails antes de importar',keys.some(k=>!rows.find(r=>r.key===k)?.email))+check('revealMobile','Revelar telefones')):'')+
 btn('planImport','Revisar importação','arrow-right','','primary'));
}
function reset(){
 chosen.clear();toolbar();
 if(viewRun)renderRows();
}
async function act(a,v){
 const keys=v?[v]:[...chosen];
 const payload={keys,kind};
 switch(a){
 case 'close':close();break;
 case 'sync':balance(await request('sync',{}));if(D.tab==='settings')config();notice('Saldo atualizado.');break;
 case 'save':await configure('save');break;
 case 'test':case 'disconnect':await configure(a);break;
 case 'rights':await configure('permissions');break;
 case 'credits':await credits();break;
 case 'toggle':$('layout').classList.toggle('collapsed');break;
 case 'clear':openFilters({});$('prompt').value='';break;
 case 'interpret':{
 const {filters}=await request('interpret',{text:val('prompt'),kind});
 if(!Object.keys(filters).length||Object.keys(filters).length===1&&filters.internal&&!Object.keys(filters.internal).length)throw Error('Detalhe o cargo, a empresa ou a região.');
 openFilters(filters);
 notice('Revise os filtros preenchidos antes de pesquisar.');break;
 }
 case 'next':case 'search':{
 const filters=a==='next'?viewRun.filters:collect();
 await quote({operation:'search',kind,filters,page:Number(v),refresh:on('refresh')});break;
 }
 case 'approve':{
 const j=await request('confirm',{token:confirmQuote.token,max_cost:confirmQuote.amount,approved:true});
 if(['import','update'].includes(j.operation))reset();
 monitor(j.id);break;
 }
 case 'background':{
 const id=watching;
 close();
 $('backgroundJob').innerHTML=btn('monitor','Acompanhar processamento','activity',id);
 draw();break;
 }
 case 'monitor':monitor(v);break;
 case 'pause':case 'resume':case 'cancel':
 if(a==='cancel'&&!confirm('Cancelar os lotes restantes? Os registros concluídos e créditos utilizados serão mantidos.'))return;
 await request('jobs/'+v+'/'+a,{});monitor(v);break;
 case 'retry':{
 const j=await request('jobs/'+v);
 await quote({retry:v,kind:j.kind,operation:j.operation,reveal:j.reveal||(j.operation==='import'?'':'full'),lists:j.lists});break;
 }
 case 'open':case 'localpage':
 close();await loadRows(a==='open'?v:viewRun.id,a==='open'?1:Number(v));break;
 case 'group':group=v;renderRows();break;
 case 'sort':reverse=sort===v&&!reverse;sort=v;renderRows();break;
 case 'columns':dialog('Colunas visíveis',entries(headings).map(([k,l])=>check('col-'+k,l,cols().includes(k),k==='name'?'disabled':'')).join('')+btn('storeColumns','Aplicar','check','','primary'));break;
 case 'storeColumns':remember('columns-'+kind,Object.keys(headings).filter(k=>on('col-'+k)));close();renderRows();break;
 case 'reset':reset();break;
 case 'details':await details(v);break;
 case 'people':await people(keys);break;
 case 'email':case 'mobile':case 'both':case 'full':await quote({...payload,operation:'enrich',reveal:a});break;
 case 'import':case 'new':case 'tags':case 'crm':case 'campaign':case 'drip':add(keys,a);break;
 case 'planImport':{
 if(mode==='new'&&!val('newList')||mode==='tags'&&!val('tags')||mode==='campaign'&&!val('campaign')||mode==='drip'&&!val('drip')||mode==='import'&&!val('dest')&&!val('newList'))throw Error('Informe o destino selecionado.');
 const reveal=on('revealMobile')?(on('revealEmail')?'both':'mobile'):on('revealEmail')?'email':'';
 await quote({keys:operationKeys,kind,operation:'import',...destinations(),reveal});break;
 }
 case 'csv':case 'xlsx':{
 const blob=await request('export',{...payload,format:a},'POST',true);
 const anchor=document.createElement('a');anchor.href=URL.createObjectURL(blob);anchor.download='prospeo.'+a;anchor.click();
 setTimeout(()=>URL.revokeObjectURL(anchor.href),1000);break;
 }
 }
}
root.addEventListener('click',async e=>{
 const b=e.target.closest('[data-do]');
 if(!b||b.disabled)return;
 b.disabled=true;
 try{await act(b.dataset.do,b.dataset.v)}
 catch(error){notice(error.message,true)}
 finally{b.disabled=false;draw()}
});
root.addEventListener('change',e=>{
 const el=e.target;
 if(el.id==='allRows'||el.dataset.key){
 for(const r of visible)if(el.id==='allRows'||r.key===el.dataset.key)el.checked?chosen.add(r.key):chosen.delete(r.key);
 renderRows();
 }
});
let delay;
root.addEventListener('input',e=>{
 const el=e.target;
 if(el.id==='listFilter')for(const item of $('dest').options)item.hidden=!item.text.toLowerCase().includes(val('listFilter').toLowerCase());
 if(!el.dataset.suggest)return;
 clearTimeout(delay);
 const text=val(el.id),q=text.split(',').at(-1).trim();
 if(q.length<2)return;
 delay=setTimeout(async()=>{
 try{
 const values=await request('suggestions?field='+encodeURIComponent(el.dataset.suggest)+'&q='+encodeURIComponent(q));
 if(el.isConnected&&text===val(el.id))$(el.id+'-options').innerHTML=options(values.filter(Boolean).map(x=>({id:text.slice(0,-q.length)+x,name:x})));
 }catch(error){notice(error.message,true)}
 },450);
});
root.addEventListener('pointerdown',event=>{
 const grip=event.target.closest('[data-resize]');
 if(!grip)return;
 event.preventDefault();
 const cell=grip.parentElement,x=event.clientX,w=cell.offsetWidth;
 grip.setPointerCapture(event.pointerId);
 grip.onpointermove=e=>cell.style.minWidth=Math.max(90,Math.min(800,w+e.clientX-x))+'px';
 grip.onlostpointercapture=()=>{grip.onpointermove=null;remember('widths',{...memory('widths'),[grip.dataset.resize]:cell.offsetWidth})};
});
async function init(){
 balance(D.config);
 if(D.tab==='settings')config();
 else if(D.tab==='credits')await credits();
 else{
 const saved=memory('load'),id=memory('result');
 remember('load',null);remember('result',null);
 if(saved?.type===kind){filter=saved.f;}
 find();toolbar();
 if(id)await loadRows(id,1);
 }
 draw();
}
init().catch(e=>{panel.innerHTML=empty('Falha ao abrir a página',e.message);notice(e.message,true)});
})();