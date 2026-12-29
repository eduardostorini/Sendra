(() => {
  const $ = id => document.getElementById('wa'+id);
  const base = '/s/whatsapp/'+document.getElementById('wa').dataset.space+'/';
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const esc = x => String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const icon = name => '<i data-lucide="'+name+'"></i>';
  const icons = () => window.lucide?.createIcons();
  const digits = s => String(s||'').replace(/\D/g,'');
  const number = x => x.phone || x.number || (/@(c.us|s.whatsapp.net)$/.test(x.id)?x.id.split('@')[0]:'');
  const title = x => {
    const name=x.name||x.pushName;
    if(number(x)&&/^[+\d\s().∙•·⋅-]+$/u.test(name||'')&&/[∙•·⋅]/u.test(name))return '+'+digits(number(x));
    return name||number(x)||x.id;
  };
  let destination=JSON.parse(document.getElementById('wa').dataset.destination||'null');
  async function openDestination(){
    if(!destination||peer)return;
    const target=destination;
    destination=null;
    const match=entries.find(x=>!x.isGroup&&digits(number(x))===target.phone);
    const session=token;
    try{
      const id=match?.id||(await api('resolve',{phone:target.phone})).id;
      if(!peer&&token===session)openChat({...match,id,phone:target.phone,name:target.name,crmUrl:target.url});
    }catch(e){
      if(!peer&&token===session)notice(e.message);
    }
  }
  const time = t => t? new Date(t*1000).toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'}):'';
  const chat=$('Chat'), modal=$('Modal'), body=$('Body'), log=$('Log');
  let token='', peer=null, tab='chats', entries=[], messages=[], reply='', limit=80, toastId, sending=false;
  let stateBusy=false, listSeq=0, msgSeq=0, lastRead='', objectUrl, filterTimer;
  const drafts=new Map();
  function notice(text){
    if(modal.open){
      let error=body.querySelector('.waError');
      if(!error){error=document.createElement('p');error.className='waError';body.append(error)}
      error.textContent=text;return;
    }
    $('Notice').textContent=text;$('Notice').hidden=false;
    clearTimeout(toastId);toastId=setTimeout(()=>$('Notice').hidden=true,5500);
  }
  function show(name,html){
    $('Title').textContent=name;body.innerHTML=html;
    if(!modal.open)modal.showModal();icons();
  }
  $('Close').onclick=()=>modal.close();
  function cleanup(){

    if(objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl=null;
  }
  modal.onclose=()=>{cleanup();body.replaceChildren()};
  async function api(action,data={}){
    const form=data instanceof FormData;
    const r=await fetch(base+(action==='state'?'':token+'/')+action,{method:'POST',
      headers:{'X-CSRFToken':csrf,...(form?{}:{'Content-Type':'application/json'})},
      body:form?data:JSON.stringify(data)});
    if(r.redirected){location.reload();throw Error('Sessão expirada')}
    const value=await r.json().catch(()=>null);
    if(!r.ok||!value){
      if(r.status===409)sync();
      throw Error(value?.error|| (r.status===413?'Arquivo muito grande.':'Falha na solicitação ('+r.status+'). Atualize a página.'));
    }
    return value;
  }
  function reset(){
    portraitObserver.disconnect();portraits.clear();$('Portrait').replaceChildren();
    cancelRecording();clearPhotos();expand(false);
    token='';peer=null;messages=[];entries=[];reply='';drafts.clear();listSeq++;msgSeq++;
    $('List').replaceChildren();log.replaceChildren();$('Text').value='';$('Find').value='';
    $('Thread').hidden=true;$('Welcome').hidden=false;chat.hidden=true;chat.classList.remove('inside');
    $('Pair').hidden=false;modal.close();cleanup();
  }
  async function sync(){
    if(stateBusy)return;
    stateBusy=true;
    try{
      const s=await api('state');
      if(s.status==='ready'){
        if(token!==s.token){
          reset();token=s.token;
          $('Pair').hidden=true;chat.hidden=false;fitChat();$('Qr').hidden=true;$('Qr').removeAttribute('src');
          $('Me').textContent=s.name||'WhatsApp';$('Phone').textContent=s.phone?'+'+digits(s.phone):'Conectado';
          switchTab('chats');
        }
      }else{
        if(token)reset();
        $('Qr').hidden=!s.qr;
        if(s.qr&&$('Qr').src!==s.qr)$('Qr').src=s.qr;
        $('Retry').hidden=!['action_required','failed'].includes(s.status);
        $('State').textContent=s.qr?'Escaneie para conectar':s.status==='authenticating'?'Sincronizando conversas…':
          !$('Retry').hidden?'Não foi possível conectar.':'Preparando QR Code…';
      }
    }catch(e){
      if(!token){$('Qr').hidden=true;$('State').textContent=e.message;$('Retry').hidden=false}
      else notice(e.message);
    }finally{stateBusy=false}
  }
  $('Retry').onclick=sync;
  $('Exit').onclick=async()=>{
    if(!confirm('Desconectar o WhatsApp deste espaço de trabalho para todos os membros?'))return;
    try{await api('logout');reset();sync()}catch(e){notice(e.message)}
  };
  const portraits=new Map();
  let portraitBusy=false, portraitTimer;
  function avatar(x){
    const initials=title(x).trim().split(/\s+/).slice(0,2).map(w=>w[0]).join('').toUpperCase();
    const id=/@(c\.us|s\.whatsapp\.net|lid|g\.us)$/.test(x.id)?x.id:'';
    return '<span class="waAvatar" data-avatar="'+esc(id)+'">'+esc(initials)+'</span>';
  }
  function paintPortrait(el,url){
    if(!url||el.querySelector('img'))return;
    const img=new Image();
    img.referrerPolicy='no-referrer';
    img.alt='';
    img.hidden=true;
    img.onload=()=>{
      img.hidden=false;
      if($('Portrait').contains(img))$('Portrait').disabled=false;
    };
    img.onerror=()=>{
      img.remove();
      if(portraits.get(el.dataset.avatar)?.url===url)
        portraits.set(el.dataset.avatar,{expires:Date.now()+120000});
    };
    el.append(img);
    img.src=url;
  }
  function schedulePortraits(){
    clearTimeout(portraitTimer);
    portraitTimer=setTimeout(fetchPortraits,200);
  }
  const portraitObserver=new IntersectionObserver(schedulePortraits,{root:$('List')});
  function observePortraits(){
    portraitObserver.disconnect();
    for(const el of $('List').querySelectorAll('[data-avatar]')){
      const cached=portraits.get(el.dataset.avatar);
      if(cached?.expires>Date.now())paintPortrait(el,cached.url);
      else portraitObserver.observe(el);
    }
    schedulePortraits();
  }
  async function fetchPortraits(){
    if(portraitBusy||!token||document.hidden)return;
    const ids=new Set();
    const box=$('List').getBoundingClientRect();
    for(const el of chat.querySelectorAll('#waPortrait [data-avatar],#waList [data-avatar]')){
      if(!el.dataset.avatar||!el.offsetWidth)continue;
      const rect=el.getBoundingClientRect();
      if(!$('Portrait').contains(el)&&(rect.bottom<box.top||rect.top>box.bottom))continue;
      const cached=portraits.get(el.dataset.avatar);
      if(cached?.expires>Date.now())paintPortrait(el,cached.url);
      else ids.add(el.dataset.avatar);
    }
    if(!ids.size)return;
    const current=token, first=peer?.id;
    const batch=[...ids].sort((a,b)=>Number(b===first)-Number(a===first)).slice(0,5);
    portraitBusy=true;
    try{
      const {pictures}=await api('avatars',{ids:batch});
      if(current!==token)return;
      for(const id of batch){
        const url=pictures?.[id];
        portraits.set(id,{url,expires:Date.now()+(url?900000:180000)});
      }
    }catch{
      if(current===token)for(const id of batch)portraits.set(id,{expires:Date.now()+60000});
    }finally{
      portraitBusy=false;
      schedulePortraits();
    }
  }
  $('Portrait').onclick=()=>{
    const img=$('Portrait').querySelector('img');
    if(img)show(title(peer),'<img class="waFullPhoto" referrerpolicy="no-referrer" alt="Foto de perfil" src="'+esc(img.src)+'">');
  };

  function row(x,i){
    const name=title(x), info=x.lastMessage||x.lastMessageType||number(x)||x.company||'';
    return '<button class="waRow '+(peer?.id===x.id?'sel':'')+'" data-row="'+i+'">'+avatar(x)+'<div class="waGrow"><b>'+esc(name)+'</b><small>'+esc(info)+'</small></div><div><small>'+time(x.timestamp)+'</small>'+(x.unreadCount?'<em>'+esc(x.unreadCount)+'</em>':'')+'</div></button>';
  }
  function renderList(){
    const term=$('Find').value.toLowerCase().trim();
    const html=entries.map((x,i)=> tab==='directory'||[title(x),number(x),x.lastMessage].join(' ').toLowerCase().includes(term)?row(x,i):'').join('');
    $('List').innerHTML=html||'<p>Nenhum resultado. Use o botão de nova conversa.</p>';
    observePortraits();
  }
  async function list(){
    const n=++listSeq, items=[];
    try{
      do{
        const res=await api(tab,{q:$('Find').value,offset:items.length});
        if(n!==listSeq)return;
        items.push(...res.items);
        if(res.items.length<1000||tab==='directory')break;
      }while(true);
      entries=items.filter(x=>x.id!=='status@broadcast');
      if(tab==='chats')entries.sort((a,b)=>b.timestamp-a.timestamp);
      renderList();
      if(tab==='chats')await openDestination();
    }catch(e){if(n===listSeq)notice(e.message)}
  }
  function switchTab(next){
    tab=next;$('Find').value='';entries=[];$('List').innerHTML='<p>Carregando…</p>';
    document.querySelectorAll('#wa [data-tab]').forEach(b=>b.classList.toggle('sel',b.dataset.tab===tab));list();
  }
  document.querySelectorAll('#wa [data-tab]').forEach(b=>b.onclick=()=>switchTab(b.dataset.tab));
  $('Find').oninput=()=>{
    clearTimeout(filterTimer);
    if(tab==='directory')filterTimer=setTimeout(list,350);else renderList();
  };
  $('List').onclick=e=>{
    const el=e.target.closest('[data-row]');if(!el)return;
    const x=entries[el.dataset.row];
    if(tab==='directory')newChat(x.phone,x.name);else openChat(x);
  };
  function newChat(phone='',name=''){
    show('Nova conversa','<form><label>Número com código do país e DDD<input type="tel" required placeholder="+55 11 99999-9999" id="waNum" value="'+esc(phone)+'"></label><button class="waPrimary">Abrir conversa</button></form>');
    $('Num').focus();
    body.querySelector('form').onsubmit=e=>{
      e.preventDefault();const p=digits($('Num').value);
      if(!/^[1-9]\d{7,14}$/.test(p))return notice('Informe o número internacional completo.');
      modal.close();openChat({id:p+'@c.us',name:name||'+'+p,phone:p});
    };
  }
  $('New').onclick=$('Begin').onclick=()=>newChat();
  function openChat(x){
    if(sending)return;
    cancelRecording();clearPhotos();
    if(peer)drafts.set(peer.id,$('Text').value);
    peer=x;messages=[];limit=80;lastRead='';setReply(null);
    $('Text').value=drafts.get(x.id)||'';$('Text').oninput();
    $('Query').value='';$('Query').hidden=true;
    chat.classList.add('inside');$('Welcome').hidden=true;$('Thread').hidden=false;
    $('Portrait').disabled=true;$('Portrait').innerHTML=avatar(x);
    $('Peer').innerHTML='<b>'+esc(title(x))+'</b><small>'+esc(number(x)|| (x.isGroup?'Grupo':''))+'</small>';
    $('CRM').hidden=true;$('Link').hidden=x.isGroup||/@(g.us|newsletter|broadcast)$/.test(x.id);
    if(x.crmUrl){
      $('CRM').href=x.crmUrl;$('CRM').textContent='Abrir na Sendra ↗';$('CRM').hidden=false;
    }else if(!$('Link').hidden)lookupCRM(x);
    log.innerHTML='<p>Carregando mensagens…</p>';renderList();history(true);
  }
  $('Back').onclick=()=>{cancelRecording();expand(false);chat.classList.remove('inside')};
  async function lookupCRM(x){
    try{
      const res=await api('crm',{chatId:x.id,phone:number(x)});
      if(peer!==x)return;
      x.candidates=res.contacts||[];
      const a=$('CRM');a.hidden=!res.contact;
      if(res.contact){a.href=res.contact.url;a.textContent=res.contact.name+' ↗';a.title='Abrir contato na Sendra'}
      else if(x.candidates.length)notice('Há vários contatos com este número. Escolha o cadastro para vincular.');
    }catch(e){notice(e.message)}
  }
  $('Link').onclick=()=>{
    const x=peer;
    show('Vincular à Sendra','<input id="waCrmQ" placeholder="Nome, empresa, telefone ou e-mail"><div id="waMatches"></div>');
    let results=x.candidates||[],timer;
    function render(){
      if($('Matches'))$('Matches').innerHTML=results.map(row).join('')||'<p>Busque um contato da Sendra para vincular.</p>';
    }
    render();$('CrmQ').focus();
    $('CrmQ').oninput=e=>{
      const q=e.target.value.trim();clearTimeout(timer);
      timer=setTimeout(async()=>{
        try{results=q?(await api('crm',{chatId:x.id,q})).contacts:x.candidates||[];render()}catch(err){notice(err.message)}
      },350);
    };
    $('Matches').onclick=async e=>{
      const el=e.target.closest('[data-row]');if(!el)return;
      const person=results[el.dataset.row];
      if(!confirm('Vincular esta conversa a '+person.name+'?'))return;
      try{await api('crm',{chatId:x.id,link:person.id});modal.close();lookupCRM(x)}catch(err){notice(err.message)}
    };
  };
  const viewport=window.visualViewport;
  function fitChat(){
    if(chat.hidden)return;
    const height=viewport?.height||window.innerHeight;
    const top=viewport?.offsetTop||0;
    chat.style.setProperty('--wa-top',top+'px');
    chat.style.setProperty('--wa-screen',height+'px');
    const y=document.getElementById('wa').getBoundingClientRect().top;
    chat.style.setProperty('--chat-height',Math.max(0,height-Math.max(0,y-top)-(innerWidth>1000?8:0))+'px');
  }
  function expand(full){
    const bottom=log.scrollHeight-log.scrollTop-log.clientHeight<80;
    chat.classList.toggle('expanded',full);
    $('Expand').innerHTML=icon(full?'minimize-2':'maximize-2');
    $('Expand').setAttribute('aria-pressed',String(full));
    $('Expand').title=full?'Restaurar conversa':'Expandir conversa';
    $('Expand').setAttribute('aria-label',$('Expand').title);
    icons();fitChat();
    if(bottom)log.scrollTop=log.scrollHeight;
  }
  $('Expand').onclick=()=>expand(!chat.classList.contains('expanded'));
  window.addEventListener('resize',fitChat);
  viewport?.addEventListener('resize',fitChat);
  viewport?.addEventListener('scroll',fitChat);
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!modal.open&&chat.classList.contains('expanded'))expand(false);
  });

  const previews=new Map(), pendingPhotos=new Map(), failedPhotos=new Set();
  let loadingPhoto=false, photoQueue=[];
  function clearPhotos(){
    watcher.disconnect();photoQueue=[];
    for(const url of previews.values())URL.revokeObjectURL(url);
    previews.clear();pendingPhotos.clear();failedPhotos.clear();
  }
  function rememberPhoto(id,file){
    if(previews.has(id))URL.revokeObjectURL(previews.get(id));
    const src=URL.createObjectURL(file);
    previews.set(id,src);
    while(previews.size>36){
      const first=previews.keys().next().value;
      URL.revokeObjectURL(previews.get(first));previews.delete(first);
    }
    return src;
  }
  function justSent(result,data){
    if(!(data instanceof FormData))return;
    const files=data.getAll('file'), receipts=result.messages||[result];
    receipts.forEach((r,i)=>{
      const id=r.messageId, f=files[i];
      if(!id||!f||!/^image\/(png|jpeg|webp|gif|avif)$/i.test(f.type))return;
      rememberPhoto(id,f);
      pendingPhotos.set(id,{id,fromMe:true,type:'image',timestamp:r.timestamp||Math.floor(Date.now()/1000),
        body:i?'':data.get('caption')||'',media:{filename:f.name}});
    });
    if(pendingPhotos.size){
      messages=messages.filter(m=>!pendingPhotos.has(m.id)).concat([...pendingPhotos.values()]);
      renderLog(true);
    }
  }
  const watcher=new IntersectionObserver(changes=>{
    for(const c of changes){
      const img=c.target;
      if(!c.isIntersecting){photoQueue=photoQueue.filter(x=>x!==img);continue}
      if(!img.hasAttribute('src')&&!photoQueue.includes(img))photoQueue.push(img);
    }
    pumpPhotos();
  },{root:log,rootMargin:'100px'});
  async function pumpPhotos(){
    if(loadingPhoto)return;
    loadingPhoto=true;
    try{
      while(photoQueue.length){
        const img=photoQueue.shift(), x=peer;
        if(!img.isConnected)continue;
        watcher.unobserve(img);
        const id=img.dataset.photo;
        try{
          let src=previews.get(id);
          if(!src){
            const res=await fetch(img.dataset.src);
            if(res.status===429&&img.isConnected&&x===peer&&!img.dataset.retry){
              img.dataset.retry='1';
              await new Promise(resolve=>setTimeout(resolve,2400));
              if(img.isConnected)watcher.observe(img);
              continue;
            }
            if(!res.ok||!res.headers.get('Content-Type')?.startsWith('image/'))throw Error();
            const blob=await res.blob();
            if(peer!==x||!img.isConnected)continue;
            src=rememberPhoto(id,blob);
          }
          const bottom=log.scrollHeight-log.scrollTop-log.clientHeight<85;
          img.src=src;
          await img.decode();
          if(bottom&&img.isConnected)log.scrollTop=log.scrollHeight;
        }catch{
          if(img.isConnected){
            img.removeAttribute('src');img.parentNode.classList.add('failed');failedPhotos.add(id);
          }
        }
        await new Promise(resolve=>setTimeout(resolve,350));
      }
    }finally{loadingPhoto=false}
  }
  function observePhotos(){
    watcher.disconnect();photoQueue=[];
    for(const img of log.querySelectorAll('[data-photo]')){
      if(previews.has(img.dataset.photo))img.src=previews.get(img.dataset.photo);
      else if(failedPhotos.has(img.dataset.photo))img.parentNode.classList.add('failed');
      else watcher.observe(img);
    }
  }

  function mediaHTML(m){
    if(!m.media&&!m.hasMedia&&!['image','video','audio','ptt','sticker','document'].includes(m.type))return '';
    const name=m.media?.filename||m.filename||'';
    const url=base+token+'/media?'+new URLSearchParams({chat:peer.id,id:m.id,name});
    let preview='';
    if(['image','sticker'].includes(m.type)||m.media?.mimetype?.startsWith('image/'))
      preview='<button class="waPhoto" title="Ampliar imagem"><img data-photo="'+esc(m.id)+'" data-src="'+esc(url)+'" alt=""></button>';
    if(['audio','ptt','voice'].includes(m.type))preview='<audio controls preload="none" src="'+url+'"></audio>';
    if(m.type==='video')preview='<video controls preload="none" src="'+url+'"></video>';
    return preview+'<a href="'+url+'&download=1" download>'+icon('download')+esc(name||'Baixar')+'</a>';
  }
  function bubble(m,i){
    const who=!m.fromMe&&m.author?(m.contact?.name||m.contact?.pushName||m.author):'';
    const loc=m.location;
    const geo=loc&&Number.isFinite(loc.latitude)&&Number.isFinite(loc.longitude)?
      '<a rel="noopener noreferrer" target="_blank" href="https://maps.google.com/?q='+loc.latitude+','+loc.longitude+'">'+icon('map-pin')+esc(loc.description||'Abrir mapa')+'</a>':'';
    const text=m.poll?[m.poll.name,...m.poll.options].join('\n'):m.body||'';
    const quoted=m.quotedMessage?.body||m.quotedBody||'';
    const date=new Date(m.timestamp*1000);
    return '<article class="waMsg '+(m.fromMe?'mine':'')+'">'+(who?'<b>'+esc(who)+'</b>':'')+
      (quoted?'<blockquote>'+esc(quoted)+'</blockquote>':'')+geo+mediaHTML(m)+
      '<div class="msgText">'+esc(text||(!m.media&&!m.hasMedia?'['+m.type+']':''))+'</div>'+
      '<footer>'+(m.fromMe&&m.type==='text'?'<button data-edit="'+i+'" title="Editar">'+icon('pencil')+'</button>':'')+
      '<button data-forward="'+i+'" title="Encaminhar">'+icon('forward')+'</button><button data-reply="'+i+'" title="Responder">'+icon('reply')+'</button><button data-react="'+i+'" title="Reagir">'+icon('smile')+'</button>'+
      date.toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit'})+' · '+time(m.timestamp)+'</footer></article>';
  }
  function renderLog(bottom=false){
    const old=log.scrollHeight-log.scrollTop, near=old-log.clientHeight<90;
    const term=$('Query').value.trim().toLowerCase();
    const html=messages.map((m,i)=>String(m.body||'').toLowerCase().includes(term)?bubble(m,i):'').join('');
    log.innerHTML=(limit<2000&&messages.length>=limit?'<button id="waOlder">Carregar anteriores</button>':'')+(html||'<p>Nenhuma mensagem disponível.</p>');
    icons();observePhotos();log.scrollTop=bottom||near?log.scrollHeight:log.scrollHeight-old;
  }
  async function history(bottom=false){
    if(!peer)return;
    const id=++msgSeq,x=peer;
    try{
      const {items}=await api('history',{chatId:x.id,limit});
      if(id!==msgSeq||peer!==x)return;
      for(const m of items)pendingPhotos.delete(m.id);
      for(const m of pendingPhotos.values()){
        if(Date.now()/1000-m.timestamp<120)items.push(m);else pendingPhotos.delete(m.id);
      }
      items.sort((a,b)=>a.timestamp-b.timestamp);
      if(bottom||JSON.stringify(messages)!==JSON.stringify(items)){
        messages=items;renderLog(bottom);
      }
      const last=items.at(-1);
      if(last&&!last.fromMe&&lastRead!==last.id&&document.hasFocus()&&chat.classList.contains('inside')){
        lastRead=last.id;
        api('read',{chatId:x.id,messageIds:items.filter(m=>!m.fromMe).map(m=>m.id)}).catch(()=>{});
      }
    }catch(e){if(id===msgSeq){if(bottom)log.innerHTML='<p>Histórico indisponível. Você pode iniciar uma conversa.</p>';notice(e.message)}}
  }
  function setReply(m){
    reply=m?.id||'';$('Reply').hidden=!reply;
    $('Reply').innerHTML=reply?'<span class="waGrow">Responder · '+esc(m.body||m.type)+'</span><button>×</button>':'';
    if(reply)$('Text').focus();
  }
  $('Reply').onclick=()=>setReply(null);
  function emojis(cb){
    show('Emojis',[...'👍❤️😂🙏😊👏🔥😍😢😮✅🚀👋🎉🤝😁😉🙂💚'].filter(c=>c!=='️').map(c=>'<button>'+c+'</button>').join('').replace(/^/,'<div>').concat('</div>'));
    body.querySelectorAll('button').forEach(b=>b.onclick=()=>{modal.close();cb(b.textContent)});
  }
  log.onclick=e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.classList.contains('waPhoto')){
      const img=b.querySelector('img');
      if(img.src&&img.naturalWidth){
        show('Imagem','<img class="waFullPhoto" alt="Imagem ampliada" src="'+esc(img.src)+'">');
      }else{
        failedPhotos.delete(img.dataset.photo);b.classList.remove('failed');watcher.observe(img);
      }
      return;
    }
    if(b.id==='waOlder'){limit=Math.min(2000,limit+100);history();return}
    if(b.dataset.edit!=null){
      const m=messages[b.dataset.edit];
      show('Editar mensagem','<textarea id="waEdit" rows="4" maxlength="4096"></textarea><button class="waPrimary">Salvar</button>');
      $('Edit').value=m.body;
      body.querySelector('button').onclick=async()=>{
        const text=$('Edit').value.trim();if(!text)return;
        try{await api('edit',{chatId:peer.id,messageId:m.id,text});modal.close();history(true)}catch(err){notice(err.message)}
      };
    }
    if(b.dataset.forward!=null){
      const messageId=messages[b.dataset.forward].id;
      show('Encaminhar mensagem','<input id="waForward" placeholder="Buscar conversa"><div id="waTargets"></div>');
      api('chats').then(({items})=>{
        if(!$('Targets'))return;
        const draw=()=>$('Targets').innerHTML=items.map((x,i)=>title(x).toLowerCase().includes($('Forward').value.toLowerCase())?row(x,i):'').join('');
        $('Forward').oninput=draw;draw();
        $('Targets').onclick=async e=>{
          const el=e.target.closest('[data-row]');if(!el)return;
          const to=items[el.dataset.row];if(!confirm('Encaminhar para '+title(to)+'?'))return;
          el.disabled=true;
          try{await api('forward',{chatId:peer.id,messageId,to:to.id});modal.close();notice('Mensagem encaminhada')}catch(err){el.disabled=false;notice(err.message)}
        };
      }).catch(e=>notice(e.message));
    }
    if(b.dataset.reply!=null)setReply(messages[b.dataset.reply]);
    if(b.dataset.react!=null){
      const messageId=messages[b.dataset.react].id;
      emojis(emoji=>api('react',{chatId:peer.id,messageId,emoji}).then(()=>notice('Reação enviada')).catch(err=>notice(err.message)));
    }
  };
  $('Lookup').onclick=()=>{$('Query').hidden=!$('Query').hidden;$('Query').value='';$('Query').focus();renderLog()};
  $('Query').oninput=()=>renderLog();
  $('Emoji').onclick=()=>emojis(c=>{const t=$('Text');t.setRangeText(c,t.selectionStart,t.selectionEnd,'end');t.focus()});
  async function send(data){
    if(sending||!peer)return;
    const target=peer, isForm=data instanceof FormData;
    if(isForm){data.set('chatId',peer.id);if(reply)data.set('reply',reply)}
    else Object.assign(data,{chatId:peer.id,reply});
    sending=true;$('Send').disabled=true;
    const confirm=body.querySelector('.waPrimary');
    if(confirm){confirm.disabled=true;confirm.dataset.label=confirm.textContent;confirm.textContent='Enviando...'}
    try{
      const result=await api('send',data);
      if(peer!==target)return;
      justSent(result,data);
      if(data.kind==='text'&&$('Text').value.trim()===data.text){$('Text').value='';$('Text').oninput()}
      modal.close();setReply(null);await history(true);list();
    }catch(e){notice(e.message)}finally{sending=false;$('Send').disabled=false;if(confirm){confirm.disabled=false;confirm.textContent=confirm.dataset.label}}
  }
  $('Text').oninput=()=>{const t=$('Text');t.style.height='auto';t.style.height=t.scrollHeight+2+'px'};
  $('Text').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('Send').click()}};
  $('Send').onclick=()=>{const text=$('Text').value.trim();if(text)send({kind:'text',text})};
  function album(files){
    if(files.length>30||files.reduce((n,f)=>n+f.size,0)>52428800)return notice('Selecione no máximo 30 imagens, até 50 MB no total.');
    show('Enviar fotos','<small>'+files.length+' fotos selecionadas</small><div style="max-height:180px;overflow:auto">'+files.map(f=>esc(f.name)).join('<br>')+'</div><input id="waCaption" placeholder="Legenda opcional" maxlength="1024"><button class="waPrimary">Enviar para '+esc(title(peer))+'</button>');
    body.querySelector('button').onclick=()=>{
      const form=new FormData();form.set('kind','album');form.set('caption',$('Caption').value);
      files.forEach(f=>form.append('file',f));send(form);
    };
  }
  function preview(file,kind){
    if(file.size>52428800)return notice('O limite é de 50 MB por arquivo.');
    objectUrl=URL.createObjectURL(file);
    let html='';
    if(kind==='image'||kind==='sticker')html='<img src="'+objectUrl+'" alt="Prévia">';
    if(kind==='audio'||kind==='voice')html='<audio controls src="'+objectUrl+'"></audio>';
    if(kind==='video')html='<video controls src="'+objectUrl+'"></video>';
    show('Revisar envio',html+'<p>'+esc(file.name)+' · '+Math.ceil(file.size/1024)+' KB</p>'+
      (['image','video','document'].includes(kind)?'<input id="waCaption" maxlength="1024" placeholder="Legenda opcional">':'')+
      '<button class="waPrimary">Enviar para '+esc(title(peer))+'</button>');
    body.querySelector('button').onclick=()=>{
      const data=new FormData();data.set('kind',kind);data.set('file',file);data.set('caption',$('Caption')?.value||'');send(data);
    };
  }
  let capture=null;
  function cancelRecording(){
    if(!capture)return;
    const c=capture;capture=null;
    clearInterval(c.timer);
    if(c.recorder?.state==='recording')c.recorder.stop();
    c.stream?.getTracks().forEach(t=>t.stop());
    c.context?.close().catch(()=>{});
    $('Recording').hidden=true;$('Composer').hidden=false;$('Level').value=0;
  }
  function micError(error){
    cancelRecording();
    const why={
      NotAllowedError:'Permita o microfone nas configurações deste site no navegador e tente novamente.',
      NotFoundError:'Nenhum microfone foi encontrado. Verifique o dispositivo de entrada.',
      NotReadableError:'O microfone está ocupado ou bloqueado pelo sistema.',
      SecurityError:'O navegador bloqueou o acesso ao microfone.',
    };
    show('Microfone indisponível','<p>'+esc(why[error?.name]||'Não foi possível gravar neste navegador. Tente novamente ou selecione um áudio.')+'</p><button class="waPrimary">Escolher áudio</button>');
    body.querySelector('button').onclick=()=>{
      const input=document.createElement('input');input.type='file';input.accept='audio/*';input.setAttribute('capture','user');
      input.onchange=()=>{if(input.files[0])preview(input.files[0],'voice')};
      input.click();
    };
  }
  $('Discard').onclick=cancelRecording;
  window.addEventListener('pagehide',cancelRecording);
  $('Mic').onclick=async()=>{
    if(capture||!peer||sending)return;
    if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)return micError();
    const c=capture={};
    $('Timer').textContent='Aguardando microfone…';
    $('Recording').hidden=false;$('Composer').hidden=true;$('Stop').disabled=true;
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:true});
      if(capture!==c){stream.getTracks().forEach(t=>t.stop());return}
      c.stream=stream;
      const types=['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4','audio/webm'];
      const mimeType=types.find(t=>MediaRecorder.isTypeSupported?.(t));
      try{c.recorder=new MediaRecorder(stream,mimeType?{mimeType}:{})}
      catch{c.recorder=new MediaRecorder(stream)}
      const recorder=c.recorder,chunks=[];
      recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
      recorder.onerror=e=>{if(capture===c)micError(e.error)};
      recorder.onstop=()=>{
        if(capture!==c)return;
        const mime=recorder.mimeType||chunks[0]?.type||'audio/webm';
        const ext=mime.includes('mp4')?'m4a':mime.includes('ogg')?'ogg':'webm';
        const file=new File(chunks,'audio.'+ext,{type:mime.split(';')[0]});
        cancelRecording();
        if(!file.size)return notice('Gravação vazia. Grave novamente por pelo menos um segundo.');
        preview(file,'voice');
      };
      recorder.start();
      const start=performance.now();
      let analyser,values;
      try{
        c.context=new AudioContext();
        analyser=c.context.createAnalyser();analyser.fftSize=256;
        c.context.createMediaStreamSource(stream).connect(analyser);
        values=new Uint8Array(analyser.fftSize);
      }catch{analyser=null}
      $('Timer').textContent='00:00';
      c.timer=setInterval(()=>{
        const elapsed=performance.now()-start;
        $('Timer').textContent=new Date(elapsed).toISOString().slice(14,19);
        if(elapsed>700)$('Stop').disabled=false;
        if(analyser){
          analyser.getByteTimeDomainData(values);
          $('Level').value=Math.min(1,Math.max(...values.map(v=>Math.abs(v-128)))/55);
        }
      },100);
      $('Stop').onclick=()=>{
        if(recorder.state!=='recording')return;
        $('Stop').disabled=true;clearInterval(c.timer);recorder.stop();
      };
    }catch(error){if(capture===c)micError(error)}
  };

  $('Attach').onclick=()=>{
    const options={image:'Fotos / álbum',video:'Vídeo',audio:'Áudio',document:'Documento',sticker:'Figurinha',contact:'Contato',location:'Localização',poll:'Enquete'};
    show('Compartilhar','<div class="waChoices">'+Object.entries(options).map(([k,v])=>'<button data-kind="'+k+'">'+v+'</button>').join('')+'</div><small>Até 50 MB por arquivo. Para outros formatos, use Documento.</small>');
    body.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{
      const kind=b.dataset.kind;
      const fields={
        contact:'<input name="contactName" placeholder="Nome" required><input type="tel" name="contactNumber" placeholder="Número com DDI" required>',
        location:'<input name="description" placeholder="Nome do local"><input name="latitude" type="number" min="-90" max="90" step="any" placeholder="Latitude" required><input name="longitude" type="number" min="-180" max="180" step="any" placeholder="Longitude" required>',
        poll:'<input name="name" placeholder="Pergunta" required><textarea name="options" rows="5" placeholder="Uma opção por linha" required></textarea>'
      };
      if(fields[kind]){
        show(options[kind],'<form>'+fields[kind]+'<button class="waPrimary">Enviar</button></form>');
        body.querySelector('form').onsubmit=e=>{
          e.preventDefault();const d=Object.fromEntries(new FormData(e.target));d.kind=kind;
          if(kind==='location'){d.latitude=Number(d.latitude);d.longitude=Number(d.longitude)}
          if(kind==='contact')d.contactNumber=digits(d.contactNumber);
          if(kind==='poll'){d.options=d.options.split('\n').map(s=>s.trim()).filter(Boolean);if(d.options.length<2)return notice('Inclua pelo menos duas opções.')}
          send(d);
        };
      }else{
        const input=document.createElement('input');input.type='file';
        input.accept=kind==='document'?'':kind==='sticker'?'image/webp':kind+'/*';
        input.multiple=kind==='image'&&!reply;
        input.onchange=()=>{
          if(!input.files[0]||!modal.open)return;
          if(input.files.length>1)album([...input.files]);else preview(input.files[0],kind);
        };
        input.click();
      }
    });
  };
  let tick=0;
  async function poll(){
    if(!document.hidden){
      if(!token||tick%5===0)await sync();
      if(token){
        if(peer&&chat.classList.contains('inside'))await history();
        if(tab==='chats'&&tick%2===0)await list();
      }
      tick++;
    }
    setTimeout(poll,token?4000:3500);
  }
  icons();poll();
})();