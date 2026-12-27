"use strict";
const $ = s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const dialog = $("#dialog"), root = $("#root");
let session=null, expiry, compared=[];
const canWrite=()=>!db?.preview && session && session.role!=='viewer';
const isAdmin=()=>!db?.preview && session?.role==='admin';
const shapes = {
 info:'M12 3a9 9 0 1 0 .01 0M12 11v5m0-9v.5',
 agents:'M6 7h12a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3v-7a3 3 0 0 1 3-3Zm6 0V3H9m-1 9v3m8-3v3M1 12v3m22-3v3',
 runs:'M3 12h4l3-9 4 18 3-9h4',
 jobs:'M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1',
 settings:'M3 6h4m4 0h10M3 18h10m4 0h4M7 4h4v4H7zM13 16h4v4h-4z',
 plus:'M12 5v14M5 12h14',right:'m9 6 6 6-6 6',down:'m6 9 6 6 6-6',close:'m6 6 12 12M6 18 18 6',
 launch:'M6 4v16l13-8z',magic:'M10 3c0 6-2 9-8 9 6 0 8 3 8 9 0-6 2-9 8-9-6 0-8-3-8-9ZM19 2v6m-3-3h6',
 version:'M5 4v12m14-8v2a5 5 0 0 1-5 5H9a4 4 0 0 0-4 4m0-4a3 3 0 1 0 .1 0m14-13a3 3 0 1 0 .1 0',
 refresh:'M20 5v5h-5m5 0a8 8 0 1 0-1 6',copy:'M9 9h12v12H9zM5 15H3V3h12v2',
 clock:'M12 3a9 9 0 1 0 .01 0M12 7v5l3 2',arrow:'M4 12h16m-6-6 6 6-6 6',
 server:'M3 4h18v6H3zM3 14h18v6H3zM7 7h1M7 17h1',
 check:'m4 12 5 5L20 6',code:'M8 6l-6 6 6 6m8-12 6 6-6 6M14 4l-4 16',
 chart:'M4 20v-6m7 6V5m7 15V9',layers:'m2 8 10-5 10 5-10 5zm0 5 10 5 10-5M2 18l10 5 10-5',
 token:'M3 7c0-5 18-5 18 0s-18 5-18 0zm0 0v10c0 5 18 5 18 0V7M3 12c0 5 18 5 18 0',
 edit:'m4 16 13-13 4 4L8 20l-5 1zM14 6l4 4',target:'M12 3a9 9 0 1 0 .01 0M12 8a4 4 0 1 0 .01 0',
 search:'M10 3a7 7 0 1 0 .01 0m5 12 6 6',shield:'m12 2 9 4v5c0 6-5 9-9 11-4-2-9-5-9-11V6zm-4 10 3 3 5-6'
};
shapes.compare=shapes.chart;
const icon=(key,size=18)=>`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${shapes[key]||''}"/></svg>`;
const esc = s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const int=n=>n==null?'—':Math.round(n).toLocaleString('ru-RU');
const pct=n=>n==null?'—':(100*n).toLocaleString('ru-RU',{maximumFractionDigits:1})+'%';
const date=t=>t?new Date(t).toLocaleString('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}).replace(' г.',''):'—';
const statuses={done:'Завершён',failed:'Ошибка',stopped:'Остановлен',queued:'В очереди',building:'Сборка',running:'Выполняется',optimizing:'Оптимизация'};
const methods={prompt:'Промпт',workflow:'Сценарий',baseline:'Базовая',manual:'Вручную'};
const plannedMethods=[
 ['tools','Tool Optimization','Выбор инструментов, параметры и условия их вызова.'],
 ['context','Context Optimization','Информация, которую агент получает при выполнении задачи.'],
 ['memory','Memory Optimization','Хранение, извлечение и использование прошлого опыта.'],
 ['response','Response Refinement','Проверка и исправление ответа перед его выдачей.']
];
const researchHint='to be researched...';
const purposes={history:'Из архива',development:'Учебный',evaluation:'Контрольный'};
const active=s=>['running','queued','building','optimizing'].includes(s);
const badge=(s,c='')=>`<span class="badge ${c}">${esc(s)}</span>`;
const status=s=>badge(statuses[s]||s,s);
const verdict=b=>b==null?'—':b?badge('Успех','done'):badge('Неуспех','failed');
const btn=(action,label,key,kind='',id='',disabled=false)=>`<button type="button" class="btn ${kind}" data-action="${action}" data-id="${id}" ${disabled?'disabled':''}>${key?icon(key,17):''}${esc(label)}</button>`;
const opt=(v,l,cur)=>`<option value="${esc(v)}" ${String(cur)===String(v)?'selected':''}>${esc(l)}</option>`;
const title=(name,sub,buttons='')=>`<div class="page-head"><div><h1>${esc(name)}</h1>${sub?`<p>${sub}</p>`:''}</div><div class="actions">${buttons}</div></div>`;
const empty=message=>`<div class="empty">${esc(message)}</div>`;
const surface=(heading,inner,tools='')=>`<section class="panel">${heading?`<div class="section-head"><h2>${heading}</h2>${tools}</div>`:''}${inner}</section>`;
const table=(heads,rows,emptyText='Пока нет данных')=>rows?`<div class="scroll"><table><thead><tr>${heads.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`:empty(emptyText);
let db, current, page, id, sub, requestNo=0, toastTimer, filter='', lastHash, opened=new Set();
const get=(type,key)=>db[type].find(x=>x.id===Number(key));
const vers=a=>db.versions.filter(v=>v.agent===a);
const vruns=v=>db.runs.filter(r=>r.version===v);
const attemptsLabel=n=>n+' '+(n%100>=11&&n%100<=14?'попыток':n%10===1?'попытка':[2,3,4].includes(n%10)?'попытки':'попыток');
const agentOf=v=>get('agents',get('versions',v).agent);
const forAgent=a=>db.runs.filter(r=>agentOf(r.version).id===a);
const accessible=s=>s.enabled&&db.engines[s.engine]?.length;
const target=p=>p.target==='sregym-lite'?'SREGym-Lite':p.target;
const runName=r=>r.native||'№ '+r.id;
const vlink=v=>`<a class="version" href="#/versions/${v.id}">${esc(v.label)}</a>`;
const runLink=r=>`<a class="mono" href="#/runs/${r.id}">${esc(runName(r))}</a>`;
const planKey=r=>[r.plan.stand,r.plan.engine,r.plan.target,r.plan.attempts,r.plan.purpose,r.plan.dataset_version].join('/');
const modelName=v=>esc(v.model.replace('deepseek-', 'DeepSeek ').replace('-flash',' Flash').replace('/latest',''));
function winner(runs){
 return runs.filter(r=>r.state==='done'&&r.summary.n&&!r.summary.unknown).sort((a,b)=>{
   const cost=m=>m.coverage.tokens===m.n?m.avg_tokens:Infinity;
   return b.summary.e2e-a.summary.e2e||cost(a.summary)-cost(b.summary)||b.summary.n-a.summary.n||b.id-a.id;
 })[0];
}
function metrics(m,details=true){
 if(!m||!m.n)return empty('Нет оценённых попыток');
 const rate=(key,label,glyph)=>`<div class="metric"><label>${icon(glyph,16)}${label}</label><b>${pct(m[key])}</b><small>${m.coverage[key]} из ${m.n} с оценкой</small></div>`;
 const circle=`<svg class="ring" viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="20"/><circle cx="24" cy="24" r="20" pathLength="100" stroke-dasharray="${m.e2e*100} 100" transform="rotate(-90 24 24)"/></svg>`;
 return `<div class="metrics"><div class="metric mainmetric"><label>End-to-End Success Rate</label><div class="strong">${circle}<div><b>${pct(m.e2e)}</b><small>${m.wins} из ${m.n} успешно</small></div></div></div>
 <div class="metric"><label>${icon('token',16)}Токены / попытка</label><b>${int(m.avg_tokens)}</b><small>${m.coverage.tokens===m.n?'Всего '+int(m.tokens):'Измерено '+m.coverage.tokens+' из '+m.n}</small></div>
 ${rate('localization','Локализация','target')}${rate('diagnosis','Диагностика','search')}${details?rate('mitigation','Исправление','check'):''}</div>`;
}
function navigation(crumbs){
 const links={agents:'Агенты',runs:'Прогоны',compare:'Сравнение',jobs:'Задания',settings:'Настройки'};
 const selected=page==='versions'?'agents':page==='archive'?'runs':page;
 const jobs=db.jobs.filter(j=>active(j.state)).length;
 $('#nav').innerHTML=Object.entries(links).map(([k,l])=>`<a href="#/${k}" class="${selected===k?'active':''}">${icon(k,19)}${l}${k==='jobs'&&jobs?badge(jobs,'accent'):''}</a>`).join('');
 $('.foot').innerHTML=`<a href="#/settings/stands">${icon('server',20)}<div><strong>Стенды</strong><small>Настроено ${db.stands.filter(accessible).length} из ${db.stands.length}</small></div>${icon('right',14)}</a>`;
 $('#crumb').innerHTML=crumbs.map(([name,href])=>href?`<a href="#/${href}">${esc(name)}</a>`:`<span>${esc(name)}</span>`).join(icon('right',14));
 $('#tools').innerHTML=`<span class="online"><i></i>${Object.keys(db.engines).length?'Исполнитель подключён':'Нет исполнителя'}</span><a href="/docs" target="_blank" rel="noopener">API</a><button type="button" class="logout" data-action="logout" title="Завершить сеанс">Выйти</button><button aria-label="Обновить" title="Обновить" data-action="refresh">${icon('refresh')}</button>`;
 document.title=crumbs.at(-1)[0]+' · SRE Research';
}
function runTable(runs,showAgent=false){
 return table(['Прогон',...(showAgent?['Агент']:[]),'Версия','Сценарий / набор','Статус','E2E','Токены','Дата, МСК',''],runs.map(r=>{
  const v=get('versions',r.version);
  return `<tr data-go="runs/${r.id}"><td>${runLink(r)}</td>${showAgent?`<td>${esc(agentOf(r.version).name)}</td>`:''}<td>${vlink(v)}</td>
  <td><div class="clip" title="${esc(target(r.plan))}">${esc(target(r.plan))}</div><small>${purposes[r.plan.purpose]} · ${r.summary.total} из ${r.plan.total}</small></td>
  <td>${status(r.state)}</td><td><strong>${pct(r.summary.e2e)}</strong></td><td>${int(r.summary.tokens)}</td><td>${date(r.created)}</td><td>${icon('right',16)}</td></tr>`;
 }).join(''),'У этой версии ещё нет прогонов');
}
function agentsPage(){
 navigation([['Агенты']]);
 return title('Агенты','Версии, эксперименты и результаты бенчмарков',btn('newAgent','Создать агента','plus','primary'))+
 db.agents.map(a=>{
   const versions=vers(a.id), runs=forAgent(a.id), w=winner(runs);
   return `<section class="panel agent" data-go="agents/${a.id}">
    <div class="section-head"><div class="identity"><div class="avatar">${icon('agents',25)}</div><div>
    <h2><a href="#/agents/${a.id}">${esc(a.name)}</a></h2>
    <small>${modelName(versions[0])} · Версий ${versions.length} · Прогонов ${runs.length}</small></div></div>
    <a class="link" href="#/agents/${a.id}">К версиям ${icon('arrow',16)}</a></div>
    ${w?`<div class="caption">Лучший прогон ${runLink(w)} ${vlink(get('versions',w.version))} <span>${esc(target(w.plan))}</span></div>${metrics(w.summary,false)}`:empty('Перейдите к версиям для запуска первого бенчмарка')}</section>`;
 }).join('')+surface('Последние прогоны',runTable(db.runs.slice(0,5),db.agents.length>1),'<a class="link" href="#/runs">Все прогоны '+icon('arrow',16)+'</a>');
}
function agentPage(a){
 navigation([['Агенты','agents'],[a.name]]);
 const vs=vers(a.id),runs=forAgent(a.id), available=vs.some(v=>devRuns(v).length);
 const plans=new Map(runs.map(r=>[planKey(r),r.plan]));
 const selection=`<select aria-label="Сравнить на одном наборе" id="scope">${opt('','Все прогоны',filter)}${[...plans].map(([k,p])=>opt(k,target(p)+' · '+p.name+' · ×'+p.attempts+' · '+purposes[p.purpose],filter)).join('')}</select>`;
 const rows=vs.map(v=>{
   const all=vruns(v.id), b=winner(all.filter(r=>!filter||planKey(r)===filter)), m=b?.summary;
   return `<tr data-go="versions/${v.id}"><td>${vlink(v)} ${!all.length?badge('Кандидат','accent'):''}<small>${methods[v.method]}${v.parent?' от '+get('versions',v.parent).label:''}</small></td>
    <td data-label="T / макс. вывод">${v.temperature} / ${int(v.max_tokens)}</td><td data-label="Лучший прогон">${b?runLink(b):'—'}<small class="clip">${b?esc(target(b.plan)):all.length?'Нет оценки':'Нет прогонов'}</small></td>
    <td data-label="E2E"><strong>${pct(m?.e2e)}</strong>${m?`<small>${m.wins} из ${m.n}</small>`:''}</td>
    <td data-label="Токены / попытка">${int(m?.avg_tokens)}</td><td data-label="Локализация">${pct(m?.localization)}</td><td data-label="Диагностика">${pct(m?.diagnosis)}</td>
    <td>${btn('launch','Запустить','launch','small',v.id)}</td></tr>`;
 }).join('');
 const jobs=db.jobs.filter(j=>agentOf(j.version).id===a.id&&active(j.state));
 return title(a.name,modelName(vs[0])+' · Yandex AI Studio',btn('newVersion','Новая версия','plus','',vs[0].id)+btn('optimize','Оптимизировать','magic','primary',a.id,!available))+
 (jobs.length?jobsTable(jobs):'')+
 surface('Версии '+badge(vs.length),table(['Версия','T / макс. вывод','Лучший прогон','E2E','Токены / попытка','Локализация','Диагностика',''],rows),selection)+
 `<div class="hint">${icon('chart')}<span>Для каждой версии показаны метрики одного прогона. Выше оценивается End-to-End Success Rate, при равенстве — меньший расход токенов на попытку. Для сравнения выберите одинаковый набор и число попыток.</span></div>`+
 (!available?empty('Для оптимизации нужен хотя бы один завершённый учебный прогон.'):'');
}

function checkReport(v){
 const r=v.report;
 if(!r?.changes?.length)return '';
 return surface('Изменения оптимизатора',`<div class="body changes">${r.changes.map(c=>`<article>
 <strong>${esc(c.change)}</strong><p>${esc(c.observation)}</p><p><b>Проверка</b> · ${esc(c.check)}</p>
 ${c.refs.map(ref=>{
   const t=r.sources[ref.split(':')[0]], run=db.runs.find(x=>x.native===t?.run);
   const name=esc(`${ref} · ${t?.run} / ${t?.problem}`);
   return run?`<a href="#/runs/${run.id}/${t.problem}" class="ref">${name}</a>`:`<span class="ref">${name}</span>`;
 }).join('')}</article>`).join('')}
 ${r.template?`<details><summary>Запрос оптимизатора · ${methods[r.template.method]} r${r.template.revision}</summary><pre>${esc(r.template.text)}</pre></details>`:''}
 <small>${esc(r.optimizer_model)} · Токены оптимизатора ${int(r.optimizer_usage?.total_tokens)} · Использовано трейсов ${Object.keys(r.sources).length} из ${r.available_traces||Object.keys(r.sources).length}</small></div>`);
}
// Preserve whitespace and punctuation so either original can be recovered exactly.
function promptDiff(before,after){
 const tokenize=text=>text.match(/\s+|[\p{L}\p{M}\p{N}_]+[.!?]?|[^\s]/gu)||[];
 const a=tokenize(before), b=tokenize(after), parts=[];
 const add=(oldText,newText)=>{
  if(!oldText&&!newText)return;
  const prev=parts.at(-1);
  if(prev&&prev.oldText===prev.newText&&oldText===newText){
   prev.oldText+=oldText;
   prev.newText+=newText;
  }else parts.push({oldText,newText});
 };
 // Match whole phrases first. Cap comparisons for very large or repetitive prompts.
 let budget=4000000;
 function compare(i,end,j,stop,depth){
  const start=i,tail=end;
  while(i<end&&j<stop&&a[i]===b[j]){i++;j++}
  const prefix=a.slice(start,i).join('');
  add(prefix,prefix);
  while(i<end&&j<stop&&a[end-1]===b[stop-1]){end--;stop--}
  let length=0,x=0,y=0;
  const cost=(end-i)*(stop-j);
  if(cost&&cost<=budget&&depth<40){
   budget-=cost;
   const matches=new Uint32Array(stop-j+1);
   for(let p=i;p<end;p++){
    for(let q=stop-1;q>=j;q--){
     const n=matches[q-j+1]=a[p]===b[q]?matches[q-j]+1:0;
     if(n>length){length=n;x=p+1-n;y=q+1-n}
    }
   }
  }
  const common=a.slice(x,x+length).join('');
  if(common.trim().length>=4&&/[\p{L}\p{N}]/u.test(common)){
   compare(i,x,j,y,depth+1);
   add(common,common);
   compare(x+length,end,y+length,stop,depth+1);
  }else add(a.slice(i,end).join(''),b.slice(j,stop).join(''));
  const suffix=a.slice(end,tail).join('');
  add(suffix,suffix);
 }
 compare(0,a.length,0,b.length,0);
 return parts;
}

function renderDiff(parts,mode){
 const mark=(tag,text)=>text?`<${tag}>${esc(text)}</${tag}>`:'';
 if(mode==='inline')return `<div class="diff-text diff-inline">${parts.map(({oldText,newText})=>
  oldText===newText?esc(oldText):mark('del',oldText)+mark('ins',newText)).join('')}</div>`;
 // Start a new pair at shared line breaks to keep subsequent paragraphs aligned.
 const rows=[];
 let left='',right='';
 function flush(){
  if(left||right)rows.push(`<div class="diff-pair"><div class="diff-text">${left}</div><div class="diff-text">${right}</div></div>`);
  left=right='';
 }
 for(const {oldText,newText} of parts){
  if(oldText!==newText){
   left+=mark('del',oldText);
   right+=mark('ins',newText);
   continue;
  }
  for(const piece of oldText.split(/(\n+)/)){
   left+=esc(piece);right+=esc(piece);
   if(piece.startsWith('\n'))flush();
  }
 }
 flush();
 return rows.join('');
}

let diffMode;
function promptPanel(v,parent){
 if(!parent||parent.prompt===v.prompt){
  const note=parent?' '+badge('Без изменений'):'';
  return surface('Системный промпт'+note,`<div class="body"><pre>${esc(v.prompt)}</pre></div>`,btn('copy','Копировать','copy','small',v.id));
 }
 const mode=diffMode||(window.matchMedia('(max-width: 660px)').matches?'inline':'split');
 const toggle=`<div class="diff-switch" role="group" aria-label="Вид сравнения">${[['split','Рядом'],['inline','В тексте']].map(([key,label])=>
  `<button type="button" data-action="diff" data-mode="${key}" aria-pressed="${key===mode}">${label}</button>`).join('')}</div>`;
 const caption=(version,kind,label)=>{
  const copy='Копировать промпт '+esc(version.label);
  return `<div class="diff-${kind}"><span>${kind==='old'?'−':'+'}</span>${label} ${esc(version.label)}
   <button type="button" aria-label="${copy}" title="${copy}" data-action="copy" data-id="${version.id}">${icon('copy',16)}</button></div>`;
 };
 return surface('Системный промпт',`<div class="prompt-diff">
  <div class="diff-captions">${caption(parent,'old','Исходный')}${caption(v,'new','Новый')}</div>
  <div class="diff-content">${renderDiff(promptDiff(parent.prompt,v.prompt),mode)}</div></div>`,toggle);
}
function versionPage(v){
 const a=agentOf(v.id), parent=get('versions',v.parent), runs=vruns(v.id);
 navigation([['Агенты','agents'],[a.name,'agents/'+a.id],[v.label]]);
 const w=winner(runs);
 return title('Версия '+v.label,`${methods[v.method]} ${parent?'от '+vlink(parent):''} ${!runs.length?badge('Кандидат','accent'):''}`,
  btn('forward','Проверить шаг','search','',v.id)+btn('newVersion','Создать на основе','plus','',v.id)+btn('launch','Запустить бенчмарк','launch','primary',v.id))+
 `<div class="config"><span>${icon('agents')}${modelName(v)}</span><span>Температура <b>${v.temperature}</b></span><span>Макс. вывод <b>${int(v.max_tokens)}</b></span>
 <span title="${v.sha}">SHA-256 <code>${v.sha.slice(0,12)}</code></span></div>`+
 surface('Прогоны '+badge(runs.length),runTable(runs),devRuns(v).length?btn('optimizeVersion','Оптимизировать','magic','small',v.id):'')+
 (w?surface('Лучший результат · '+runLink(w),metrics(w.summary),''):'')+
 promptPanel(v,parent)+
 checkReport(v);
}
const phaseNames={deploy:'Развёртывание',deploy_retries:'Повторы',cleanup:'Очистка',fix_kubernetes:'Кластер',inject_fault:'Воспроизведение',undeploy_leftovers:'Очистка стенда',propagation:'Ожидание', 'stage:diagnosis':'Диагностика','stage:mitigation':'Исправление','evaluate:diagnosis':'Оценка диагноза','evaluate:mitigation':'Проверка восстановления',undeploy:'Завершение'};
function attemptRow(r,index){
 const key='attempt-'+index, isOpen=opened.has(key);
 const e2e={infra:badge('Сбой стенда','warn'),incomplete:badge('Не завершён','failed'),unknown:badge('Нет оценки')}[r.status]||verdict(r.success);
 return `<tr class="attempt ${isOpen?'expanded':''}" data-expand="${key}"><td><button type="button" class="expand" aria-expanded="${isOpen}" aria-controls="${key}">${icon('right',16)}${esc(r.problem)}</button></td>
 <td>${r.attempt}</td><td>${e2e}</td><td>${int(r.tokens)}</td><td>${pct(r.localization)}</td><td>${verdict(r.diagnosis)}</td><td>${verdict(r.mitigation)}</td></tr>
 <tr id="${key}" class="more" ${isOpen?'':'hidden'}><td colspan="7"><div>
 <div class="config"><span>Оценка диагноза <b>${pct(r.accuracy==null?null:r.accuracy/100)}</b></span><span>TTL <b>${r.ttl==null?'—':int(r.ttl)+' с'}</b></span><span>TTM <b>${r.ttm==null?'—':int(r.ttm)+' с'}</b></span></div>
 ${r.status==='infra'?'<p>Сбой до запуска агента. Попытка исключена из расчёта E2E.</p>':''}
 ${r.submission?`<strong>Диагноз агента</strong><pre>${esc(r.submission)}</pre>`:'<p>Текст диагноза отсутствует.</p>'}
 ${r.reason?`<p><b>Результат проверки</b> · ${esc(r.reason)}</p>`:''}
 <div class="phases">${r.phases.map(p=>`<span>${esc(phaseNames[p.phase]||p.phase)} <b>${int(p.seconds)} с</b></span>`).join('')}</div>
 </div></td></tr>`;
}
function jobProgress(j){
 return active(j.state)?`<div class="notice">${icon('clock')}<span><a class="link" href="#/jobs">Задание № ${j.id} · ${statuses[j.state]}</a>Цикл ${j.cycle} из ${j.cycles}${j.stop?' · Остановка после текущей операции':''}</span>${j.stop?'':btn('stop','Остановить','','small',j.id)}</div>`:'';
}
function runPage(r){
 const v=get('versions',r.version),a=agentOf(v.id),j=get('jobs',r.job),p=r.plan,m=r.summary;
 navigation([['Агенты','agents'],[a.name,'agents/'+a.id],[v.label,'versions/'+v.id],[runName(r)]]);
 if(sub)r.items.forEach((s,i)=>{if(s.problem===sub)opened.add('attempt-'+i)});
 const actual=r.current;
 return title('Прогон '+runName(r),`${esc(p.name)} · ${esc(target(p))} · ${purposes[p.purpose]} · ${date(r.created)} МСК`,status(r.state)+btn('repeat','Повторить','refresh','',v.id,active(r.state)))+
 `<div class="config"><span>${esc(a.name)} ${vlink(v)}</span><span>${methods[v.method]}</span><span>Температура ${v.temperature}</span><span>Макс. вывод ${int(v.max_tokens)}</span><span title="${v.sha}">SHA-256 <code>${v.sha.slice(0,12)}</code></span></div>`+
 runConfig(r)+(j?jobProgress(j):'')+
 (j?.cycles>1?`<div class="config"><a href="#/jobs" class="link">Цепочка № ${j.id}</a>${db.runs.filter(x=>x.job===j.id).reverse().map(x=>`<span>${vlink(get('versions',x.version))} ${runLink(x)} ${status(x.state)}</span>`).join('')}</div>`:'')+
 (j?.error&&j.error!==r.error?`<div class="notice error">${esc(j.error)}</div>`:'')+(r.error?`<div class="notice error">${esc(r.error)}</div>`:'')+
 (actual?`<div class="notice">${esc(actual.problem)} · ${esc(actual.stage)}</div>`:'')+
 surface('',metrics(m)+(m.excluded||m.unknown?`<div class="note">Исключено из E2E · Сбои стенда ${m.excluded} · Без оценки ${m.unknown}</div>`:''))+
 surface('Сценарии '+badge(m.total+' из '+p.total),table(['Сценарий','Поп.','E2E','Токены','Локализация','Диагностика','Исправление'],r.items.map(attemptRow).join(''),'Ожидаем результаты сценариев'),r.items.length?btn('expandAll',opened.size?'Свернуть все':'Раскрыть все','down','small'):'')+
 `<div class="hint">${icon('chart')}<span>E2E учитывает успешные диагностику и исправление в одной попытке. Незавершённая попытка агента считается неуспехом. Локализация — средняя оценка D1 Fault Localization. Диагностика — доля успешных диагнозов среди оценённых.</span></div>`;
}
function jobsTable(jobs){
 return surface('',table(['Задание','Агент','Статус','Цикл','Результат','Дата, МСК',''],jobs.map(j=>{
   const v=get('versions',j.version);
   return `<tr><td>№ ${j.id} · ${j.kind==='launch'?'Бенчмарк':'Оптимизация'}<small>${j.method?methods[j.method]+' · r'+get('templates',j.template).revision:esc(target(j.plan))}</small></td>
   <td>${esc(agentOf(v.id).name)} ${vlink(v)}</td><td>${status(j.state)}${j.stop&&active(j.state)?'<small>Останавливается</small>':''}</td><td>${j.cycle} / ${j.cycles}</td>
   <td class="job-out">${j.candidates.map(c=>vlink(get('versions',c))).join(' ')}
   ${db.runs.filter(r=>r.job===j.id).map(runLink).join(' ')}${j.error?`<small class="red">${esc(j.error)}</small>`:''}</td>
   <td>${date(j.created)}</td><td>${active(j.state)&&!j.stop?btn('stop','Остановить','','small',j.id):''}</td></tr>`;
 }).join(''),'История появится после запуска бенчмарка или оптимизатора'));
}
function comparePage(){
 navigation([['Сравнение']]);
 const runs=db.runs.filter(r=>r.state==='done');
 const heading=title('Сравнение версий','Выберите два завершённых прогона. Изменения считаются относительно первого.');
 if(runs.length<2)return heading+empty('Для сравнения нужны два завершённых прогона.');
 const selectRun=(name,idx)=>field(name,`<select required>${runs.map(r=>{
   const label=[agentOf(r.version).name,get('versions',r.version).label,runName(r),target(r.plan),purposes[r.plan.purpose],'×'+r.plan.attempts].join(' · ');
   return opt(r.id,label,compared[idx]||runs[1-idx].id);
 }).join('')}</select>`);
 return heading+surface('Прогоны',`<form id="compareForm" class="body">
 <div class="pair">${selectRun('Исходный',0)}${selectRun('Сравниваемый',1)}</div>
 <div class="end"><div class="red" role="alert" id="compareError"></div><button class="btn primary">Сравнить</button></div></form>`)+
 '<div id="comparison" aria-live="polite"></div>';
}
function setupComparison(){
 const form=$('#compareForm'),output=$('#comparison'),error=$('#compareError');
 let seq=0;
 form.onsubmit=async ev=>{
  ev.preventDefault();const n=++seq;
  const ids=[...form.querySelectorAll('select')].map(e=>Number(e.value));
  output.replaceChildren();error.textContent='';
  if(ids[0]===ids[1]){error.textContent='Выберите два разных прогона';return}
  compared=ids;
  try{
   const c=await request('models/compare?strict=false&'+ids.map(i=>'experiment_ids='+i).join('&'));
   if(seq!==n||!form.isConnected)return;
   const [a,b]=c.experiments,sign=x=>x>0?'+':'';
   const diff=(v,percent=false)=>v==null?'—':sign(v)+(percent?(100*v).toLocaleString('ru-RU',{maximumFractionDigits:2})+' п. п.':int(v));
   const rows=[['E2E','e2e',pct,diff(c.delta_e2e[1],true)],['Токены / попытка','avg_tokens',int,diff(c.delta_avg_tokens[1])],
    ['Локализация','localization',pct],['Диагностика','diagnosis',pct],['Исправление','mitigation',pct],
    ['Оценено','n',int],['Сбои стенда','excluded',int],['Без оценки','unknown',int]];
   const cell=(r,k,fmt)=>{
    const value=r.summary[k],coverage=r.summary.coverage[k==='avg_tokens'?'tokens':k];
    const max=k==='avg_tokens'?Math.max(a.summary[k]||0,b.summary[k]||0,1):1;
    const plot=(value!=null&&(fmt===pct||k==='avg_tokens'))?
     `<progress aria-hidden="true" max="${max}" value="${value}"></progress>`:'';
    const sample=coverage!=null?`<small>Измерено ${coverage} из ${r.summary.n}</small>`:
     k==='e2e'?`<small>Успехов ${r.summary.wins} из ${r.summary.n}</small>`:'';
    return `<td><b>${fmt(value)}</b>${plot}${sample}</td>`;
   };
   output.innerHTML=(c.warnings.length?`<div class="notice">${icon('info')}<span><b>Условия различаются. Сравнение описательное.</b> ${esc(c.warnings.join('. '))}.</span></div>`:'')+
   surface('Метрики',table(['Показатель',runLink(a)+' · '+vlink(get('versions',a.version)),runLink(b)+' · '+vlink(get('versions',b.version)),'Изменение'],
    rows.map(([label,k,fmt,d])=>`<tr><td>${label}</td>${cell(a,k,fmt)}${cell(b,k,fmt)}<td>${d||'—'}</td></tr>`).join('')))+
   `<div class="hint">${icon('chart')}<span>Общих сценариев с оценкой ${c.common_scenarios.length}. E2E на совпавших попытках
   ${c.common_metrics.map(m=>pct(m.e2e)+' ('+m.wins+'/'+m.n+')').join(' и ')}. Расход оптимизатора не учитывается.</span></div>`;
  }catch(e){error.textContent=e.message}
 };
 form.onchange=()=>{seq++;output.replaceChildren();error.textContent=''};
 form.requestSubmit();
}
function forward(v){
 modal('Проверить шаг · '+v.label,
  field('Инцидент','<textarea name="incident" required maxlength="4000" placeholder="Что произошло с сервисом?"></textarea>')+
  field('Наблюдения, по одному в строке','<textarea name="observations" maxlength="8000" placeholder="До восьми строк по 1 000 символов"></textarea>')+
  '<p class="note">Один запрос в AI Studio. Команды не выполняются, результат не влияет на E2E. Исключите пароли и ключи.</p>'+
  '<label class="choice"><input required type="checkbox" name="confirm">Подтверждаю расход токенов</label>'+
  '<div id="reply" aria-live="polite"></div>','Получить ответ',()=>{});
 const form=dialog.querySelector('form'),submit=form.querySelector('button[type=submit]');
 form.onsubmit=async ev=>{
  ev.preventDefault();if(submit.disabled)return;
  const d=Object.fromEntries(new FormData(form)),out=$('#reply'),err=$('#err');
  submit.disabled=true;err.textContent='';out.textContent='Ожидаем ответ модели…';
  for(const field of form.querySelectorAll('textarea,input'))field.disabled=true;
  try{
   const data=await request('forward',{version_id:v.id,incident:d.incident,confirm:!!d.confirm,
    observations:d.observations.split('\n').map(s=>s.trim()).filter(Boolean)});
   out.innerHTML=`<h2>Ответ агента</h2><pre>${esc(data.response)}</pre><small>Токены · ${int(data.tokens)}</small>`;
   submit.hidden=true;
   form.querySelector('footer [data-action=close]').textContent='Закрыть';
  }catch(e){out.textContent='';err.textContent=e.message;submit.disabled=false;
   for(const field of form.querySelectorAll('textarea,input'))field.disabled=false;
  }
 };
}
function settingsPage(){
 navigation([['Настройки']]);
 const tab=['prompt','workflow','research',...Object.keys(groups)].includes(id)?id:'stands';
 const tabs=`<div class="tabs">${[['stands','Стенды'],...Object.entries(groups).map(([k,v])=>[k,v[0]]),['prompt','Промпт'],['workflow','Сценарий'],['research','Другие методы']].map(([k,l])=>`<a class="${tab===k?'selected':''}" href="#/settings/${k}">${l}</a>`).join('')}</div>`;
 let html=title('Настройки','Параметры исследования и подключения')+tabs;
 if(Object.hasOwn(groups,tab))return html+settingsPanel(tab);
 if(tab==='research')return html+surface('Методы в исследовании',researchMethods(true));
 if(tab==='stands'){
  return html+surface('Стенды',table(['Название','Исполнитель','По умолчанию','Доступность',''],db.stands.map(s=>`<tr>
   <td><b>${esc(s.name)}</b></td><td class="mono">${esc(s.engine)}${standInfo(s.engine)}</td><td>${db.engines[s.engine]?.length?esc(target(s))+' · ×'+s.attempts:'—'}</td>
   <td>${accessible(s)?badge('Включён','done'):db.engines[s.engine]?.length?badge('Выключен'):badge('Нет адаптера','warn')}</td>
   <td>${btn('stand','Изменить','edit','small',s.id)}</td></tr>`).join('')),btn('stand','Добавить стенд','plus','primary small'))+
   `<div class="hint">${icon('shield')}Исполнители регистрируются на сервере приложения. Стенд Linux станет доступен после подключения интерфейса SREGym.</div>`;
 }
 const list=db.templates.filter(t=>t.method===tab),t=list[0];
 if(!t)return html+empty('Инструкции появятся после подключения исполнителя.');
 return html+surface('Оптимизация · '+methods[tab],`<div class="body">
 <p>${tab==='prompt'?'Уточнение отдельных инструкций с сохранением порядка действий.':'Перестройка порядка действий, ветвлений и условий перехода внутри системного промпта.'}</p>
 <label for="templateText">Запрос к оптимизатору</label>
 <textarea id="templateText" class="large" maxlength="48000">${esc(t.text)}</textarea>
 <div class="end"><small>Новая редакция применяется к будущим заданиям.</small>${btn('saveTemplate','Сохранить редакцию','check','primary',t.id)}</div></div>`,
 `<select id="revision" aria-label="Редакция шаблона">${list.map(t=>opt(t.id,'r'+t.revision+' · '+date(t.created),list[0].id)).join('')}</select>`);
}
function draw(){
 let html;
 switch(page){
  case 'agents':html=id?agentPage(get('agents',id)):agentsPage();break;
  case 'versions':html=versionPage(get('versions',id));break;
  case 'runs':
   if(id)html=runPage(current);
   else{navigation([['Прогоны']]);html=title('Прогоны','Все версии и стенды')+surface('',runTable(db.runs,true))+archivePanel()}break;
  case 'archive':html=archivedRun(current);break;
  case 'jobs':navigation([['Задания']]);html=title('Задания','Бенчмарки и оптимизация по трейсам')+jobsTable(db.jobs);break;
  case 'settings':html=settingsPage();break;
  case 'compare':html=comparePage();break;
  default:location.hash='/agents';return;
 }
 root.innerHTML=(db.preview?'<div class="notice">Снимок истории · только просмотр. Рабочий эксперимент продолжает выполняться в прежнем интерфейсе.</div>':'')+html;
 if(!isAdmin()){
  for(const button of $$('[data-action="stand"],[data-action="saveTemplate"]'))button.remove();
  if($('#templateText'))$('#templateText').readOnly=true;
 }
 if(!canWrite()){
  for(const button of $$('[data-action]'))if(['forward','newVersion','launch','repeat','optimizeVersion','optimize','stop','newAgent'].includes(button.dataset.action))button.remove();
 }
 for(const button of $$('[data-action="stop"]')){
  if(!isAdmin() && get('jobs',button.dataset.id)?.owner!==session.user_id)button.remove();
 }
 if(page==='compare' && $('#compareForm'))setupComparison();

 if(page==='runs'&&sub&&opened.size){
  document.getElementById([...opened][0])?.previousElementSibling.scrollIntoView({block:'center'});
  sub='';
 }
}

function toast(message){
 clearTimeout(toastTimer);
 const t=$('#toast'); t.textContent=message;t.hidden=false;
 toastTimer=setTimeout(()=>{t.hidden=true},3800);
}
function signIn(message=''){
 clearTimeout(expiry);++requestNo;
 session=null;db=null;current=null;compared=[];lastHash='';filter='';opened.clear();
 dialog.close();dialog.replaceChildren();
 document.body.classList.add('signed-out');
 $('#nav').replaceChildren();$('.foot').replaceChildren();$('#tools').replaceChildren();$('#crumb').replaceChildren();
 document.title='Вход · SRE Research';
 root.innerHTML=`<section class="panel login"><form id="login">
 <div class="identity"><img width="42" height="42" src="/mark.svg" alt=""><h1>SRE Research</h1></div>
 <p>Войдите, чтобы открыть эксперименты и версии агентов.</p>
 ${field('Логин','<input required name="username" autocomplete="username" maxlength="80">')}
 ${field('Пароль','<input type="password" required name="password" autocomplete="current-password" maxlength="256">')}
 <div class="red" id="loginError" role="alert">${esc(message)}</div>
 <button class="btn primary" type="submit">Войти</button>
 <a href="/docs" class="link">Документация API ${icon('arrow',15)}</a></form></section>`;
 const form=$('#login');
 form.onsubmit=async ev=>{
  ev.preventDefault();const button=form.querySelector('button');button.disabled=true;
  try{
   session=await request('auth/token',Object.fromEntries(new FormData(form)));
   expiry=setTimeout(()=>signIn('Срок действия сеанса истёк.'),session.expires_in*1000);
   form.reset();document.body.classList.remove('signed-out');
   root.innerHTML=empty('Загрузка экспериментов…');
   await refresh();
  }catch(e){
   if($('#loginError'))$('#loginError').textContent=e.message;
   button.disabled=false;
  }
 };
}
async function request(path,data){
 const headers={};
 if(session)headers.Authorization='Bearer '+session.access_token;
 if(data)headers['Content-Type']='application/json';
 if(['optimizations','experiments','forward'].includes(path)){
  if(data)data.settings_revision=db.settings.revision;
  const form=dialog.querySelector('form');
  if(form&&!form.dataset.requestKey)form.dataset.requestKey=crypto.randomUUID();
  headers['Idempotency-Key']=form?.dataset.requestKey||crypto.randomUUID();
 }
 const response=await fetch('/'+path,{method:data?'POST':'GET',headers,body:data?JSON.stringify(data):undefined});
 const result=await response.json().catch(()=>({error:'Ошибка HTTP '+response.status}));
 if(response.status===401&&path!=='auth/token'&&session)signIn('Войдите ещё раз.');
 if(!response.ok)throw Error(result.issues?.length?result.issues[0].reason:result.error||'Ошибка сервера');
 return result;
}
async function refresh(){
 if(!session){if(!$('#login'))signIn();return}
 const n=++requestNo,hash=location.hash;
 const [path='agents',key='',detail='']=hash.replace(/^#\/?/,'').split('/');
 try{
  const [state,r,items]=await Promise.all([request('api/state'),
   path==='runs'&&key?request('experiments/'+Number(key)):null,
   path==='archive'&&key?request('archives/'+encodeURIComponent(key)+'/attempts'):path==='runs'&&key?request('experiments/'+Number(key)+'/attempts'):null]);
  if(r)r.items=items;
  if(n!==requestNo||hash!==location.hash||dialog.open)return;
  if(hash!==lastHash){filter='';opened.clear();window.scrollTo(0,0)}
  db=state;current=path==="archive"?{...db.archives.find(x=>x.key===key),items}:r;page=path||'agents';id=key;sub=hash!==lastHash?detail:'';lastHash=hash;
  draw();
 }catch(e){
  if(n!==requestNo)return;
  if(!db||hash!==lastHash)root.innerHTML=empty('Не удалось открыть страницу. Проверьте ссылку и SSH-соединение.')+btn('refresh','Обновить','refresh');
  toast(e.message);
 }
}
function go(path){
 if(location.hash==='#/'+path)refresh();else location.hash='/'+path;
}
function modal(name,body,ok,onSubmit){
 dialog.innerHTML=`<form><div class="section-head"><h2>${esc(name)}</h2><button aria-label="Закрыть" type="button" data-action="close">${icon('close')}</button></div>
 <div class="formbody">${body}<div class="red" role="alert" id="err"></div></div><footer>${btn('close','Отмена')}<button type="submit" class="btn primary">${esc(ok)}</button></footer></form>`;
 const form=dialog.querySelector('form');
 form.addEventListener('input',()=>{delete form.dataset.requestKey});
 form.onsubmit=async ev=>{
  ev.preventDefault();const button=form.querySelector('button[type=submit]');
  if(button.disabled)return;
  button.disabled=true;$('#err').textContent='';
  try{
   const next=await onSubmit(Object.fromEntries(new FormData(form)));
   dialog.close();if(next)go(next);else refresh();
  }catch(e){if($('#err'))$('#err').textContent=e.message;button.disabled=false}
 };
 dialog.showModal();
}
const field=(label,content)=>`<label class="field"><span>${label}</span>${content}</label>`;
function newVersion(parent){
 const v=parent||{...db.settings.values,model:db.settings.values.agent_model};
 const body=(parent?`<p>${esc(agentOf(v.id).name)} · На основе ${v.label}</p>`:field('Название агента','<input required name="name" maxlength="80" placeholder="Например, SRE Assistant">'))+
 field('Модель Yandex AI Studio',`<input required name="model" maxlength="141" value="${esc(v.model)}">`)+
 field('Системный промпт',`<textarea required name="prompt" maxlength="32000" placeholder="Опишите роль и порядок действий агента">${esc(parent?v.prompt:'')}</textarea>`)+
 `<div class="pair">${field('Температура',`<input type="number" name="temperature" required min="0" max="2" step="any" value="${v.temperature}">`)}
 ${field('Макс. вывод, токенов',`<input required type="number" name="max_tokens" min="1" max="32768" value="${v.max_tokens}">`)}</div>`;
 modal(parent?'Новая версия':'Создать агента',body,parent?'Создать версию':'Создать агента',async d=>{
  const result=await request(parent?'versions':'agents',{...d,parent:parent?.id,temperature:+d.temperature,max_tokens:+d.max_tokens});
  return (parent?'versions/':'agents/')+result.id;
 });
}
function standForm(s){
 const engines=Object.keys(db.engines);
 if(s&&!engines.includes(s.engine))engines.push(s.engine);
 modal(s?'Настройки стенда':'Добавить стенд',
 field('Название',`<input required maxlength="80" name="name" value="${esc(s?.name)}">`)+
 field('Исполнитель SREGym',`<select id="engine" name="engine">${engines.map(e=>opt(e,e,s?.engine)).join('')}</select>`)+
 field('Сценарий по умолчанию','<select id="targets" name="target"></select>')+
 field('Попыток на сценарий',`<input required name="attempts" type="number" min="1" max="5" value="${s?.attempts||1}">`)+
 `<label class="choice"><input name="enabled" type="checkbox" ${!s||s.enabled?'checked':''}>Доступен для запуска</label>`,'Сохранить',async d=>{
   await request('stands',{...d,id:s?.id,attempts:+d.attempts,enabled:!!d.enabled});toast('Настройки сохранены');
 });
 function changed(){
  const engine=$('#engine').value,enabled=$('[name=enabled]');
  $('#targets').innerHTML=targetOptions(engine,s?.target);
  enabled.disabled=!db.engines[engine]?.length;
  if(enabled.disabled)enabled.checked=false;
 }
 $('#engine').onchange=changed;changed();
}
function targetOptions(engine,t){
 const problems=db.engines[engine]||[];
 return opt('sregym-lite',problems.length?'SREGym-Lite · все '+problems.length+' сценариев':'SREGym-Lite',t)+problems.map(p=>opt(p,p,t)).join('');
}
const template=k=>db.templates.find(t=>t.method===k);
function methodOptions(k){
 const enabled=Object.entries({prompt:'Промпт · точечная правка',workflow:'Сценарий · перестройка workflow'})
  .map(([m,l])=>opt(m,l+' · r'+template(m).revision,k)).join('');
 const planned=plannedMethods.map(([key,name])=>`<option value="${key}" disabled title="${researchHint}">${name}</option>`).join('');
 return enabled+`<optgroup disabled label="В исследовании">${planned}</optgroup>`;
}
// Native option tooltips are unreliable on mobile and in system select menus.
function researchMethods(full=false){
 const cards=plannedMethods.map(([key,name,description])=>{
  const tip=(full?'settings-':'form-')+key;
  return `<div class="research-item">
  <button type="button" aria-describedby="${tip}" class="research-info"><span>${name}${full?`<small>${description}</small>`:''}</span>${icon('info',16)}</button>
  <span id="${tip}" role="tooltip" hidden><span lang="en">${researchHint}</span>${full?'':`<span>${description}</span>`}</span></div>`;
 }).join('');
 return `<div class="research ${full?'full':''}">${full?'':'<span>В исследовании</span>'}<div class="research-grid">${cards}</div></div>`;
}
let activeTip;
function showResearchTip(item){
 if(activeTip===item)return;
 if(activeTip)activeTip.querySelector('[role=tooltip]').hidden=true;
 activeTip=item;
 if(item){
  const tip=item.querySelector('[role=tooltip]');
  tip.hidden=false;
  const boundary=item.closest('.formbody,.panel').getBoundingClientRect();
  item.classList.toggle('below',item.getBoundingClientRect().top-boundary.top<tip.offsetHeight+10);
 }
}
document.addEventListener('pointerover',e=>{
 if(e.pointerType==='mouse')showResearchTip(e.target.closest('.research-item'));
});
document.addEventListener('focusin',e=>showResearchTip(e.target.closest('.research-item')));
document.addEventListener('click',e=>showResearchTip(e.target.closest('.research-item')));
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&activeTip){
  e.preventDefault();
  showResearchTip(null);
 }
});
dialog.addEventListener('close',()=>showResearchTip(null));
const devRuns=v=>vruns(v.id).filter(r=>r.state==='done'&&r.plan.purpose!=='evaluation'&&r.summary.n);
function optimize(a,v){
 const versions=vers(a).filter(x=>devRuns(x).length);
 if(!versions.length)return toast('Сначала завершите учебный прогон');
 modal('Оптимизировать агента',field('Исходная версия',`<select name="version">${versions.map(x=>opt(x.id,x.label+' · '+methods[x.method],v?.id)).join('')}</select>`)+
 field('Метод',`<select name="method">${methodOptions('prompt')}</select>`)+
 researchMethods()+
 '<div><b>Трейсы прогонов</b><div id="sources"></div></div>'+
 '<div class="note">Модель оптимизатора · '+esc(db.settings.values.optimizer_model)+'<br>Оптимизатор отправит в AI Studio промпт и сокращённые признаки выбранных трейсов. Если данные не поместятся, целые попытки будут выбраны по очереди из разных сценариев. Кандидат сохранит настройки версии. Запуск бенчмарка подтверждается отдельно.</div>',
 'Создать кандидата',async d=>{
  const runs=$$('#sources input:checked').map(i=>+i.value);
  if(!runs.length)throw Error('Выберите хотя бы один прогон');
  await request('optimizations',{version_id:+d.version,runs,confirm:true,method:d.method,template_id:template(d.method).id});
  return 'jobs';
 });
 function sources(){
  const source=get('versions',$('[name=version]').value);
  $('#sources').innerHTML=devRuns(source).map((r,i)=>`<label class="choice"><input type="checkbox" value="${r.id}" ${i?'':'checked'}><span>${esc(runName(r))} · ${esc(target(r.plan))}<small>${attemptsLabel(r.summary.n)} · E2E ${pct(r.summary.e2e)} · ${purposes[r.plan.purpose]}</small></span></label>`).join('');
 }
 $('[name=version]').onchange=sources;sources();
}
function launch(v,previous){
 const stands=db.stands.filter(accessible);
 if(!stands.length)return toast('В настройках нет доступного стенда');
 const body=`<div class="config"><strong>${esc(agentOf(v.id).name)} · ${v.label}</strong><span>${modelName(v)}</span><span>T ${v.temperature}</span><span>Вывод ${int(v.max_tokens)}</span></div>`+
 `<div class="hint">Редакция ${db.settings.revision} · Судья ${esc(db.settings.values.judge_model)} · Бюджет ${int(db.settings.values.token_budget)} токенов на попытку · До ${db.settings.values.max_calls} вызовов</div>`+
 field('Стенд',`<select name="stand">${stands.map(s=>opt(s.id,s.name,previous?.stand)).join('')}</select>`)+
 field('Набор или отдельный сценарий','<select name="target"></select>')+
 `<div class="pair">${field('Попыток на сценарий','<input name="attempts" required type="number" min="1" max="5">')}
 ${field('Назначение',`<select name="purpose">${opt('development','Учебный',previous?.purpose)}${opt('evaluation','Контрольный',previous?.purpose)}</select>`)}</div>`+
 `<div class="pair">${field('Циклы, включая первый',`<select name="cycles">${[1,2,3,4,5].map(i=>opt(i,i===1?'1 · только прогон':i)).join('')}</select>`)}
 ${field('Между циклами',`<select name="method">${methodOptions(v.method)}</select>`)}</div>`+
 researchMethods()+
 '<div class="note" id="planInfo"></div><label class="choice"><input name="confirm" required type="checkbox">Подтверждаю план и расход токенов AI Studio</label>';
 modal('Запуск бенчмарка',body,'Запустить',async d=>{
  const j=await request('experiments',{version_id:v.id,stand_id:+d.stand,target:d.target,attempts:+d.attempts,purpose:d.purpose,
    cycles:+(d.cycles||1),method:d.method,template_id:d.method?template(d.method).id:null,confirm:!!d.confirm});
  return 'runs/'+j.id;
 });
 const f=dialog.querySelector('form').elements;
 function setStand(prev){
  const s=get('stands',f.stand.value);f.target.innerHTML=targetOptions(s.engine,prev?.target||s.target);
  f.attempts.value=prev?.attempts||s.attempts; f.cycles.value=db.settings.values.cycles;
 }
 function summary(){
  const evalRun=f.purpose.value==='evaluation';
  if(evalRun)f.cycles.value=1;
  f.cycles.disabled=evalRun;
  const n=+f.cycles.value, total=(f.target.value==='sregym-lite'?db.engines[get('stands',f.stand.value).engine].length:1)*n*(+f.attempts.value||1);
  f.method.disabled=n===1;f.confirm.checked=false;
  dialog.querySelector('.research').hidden=n===1;
  $('#planInfo').innerHTML=`<strong>Прогонов ${n} · Попыток до ${total} · Вызовов оптимизатора ${n-1}</strong><br>${n>1?'После каждого прогона, кроме последнего, новый кандидат создаётся по свежим трейсам и запускается автоматически. Можно остановить цепочку после текущей операции.':evalRun?'Трейсы контрольного прогона недоступны для оптимизации.':'Запустится только выбранная версия. Для автоматической оптимизации увеличьте число циклов.'}`;
 }
 setStand(previous);summary();
 dialog.querySelector('form').oninput=e=>{if(e.target===f.confirm)return;if(e.target===f.stand)setStand();summary()};
}
document.addEventListener('click',async e=>{
 const el=e.target.closest('[data-action]'), tr=e.target.closest('[data-go]'), row=e.target.closest('[data-expand]');
 if(e.target.closest('a'))return;
 if(row){
  const k=row.dataset.expand;
  if(opened.has(k))opened.delete(k);else opened.add(k);
  sub='';row.classList.toggle('expanded',opened.has(k));
  row.querySelector('button').setAttribute('aria-expanded',String(opened.has(k)));
  document.getElementById(k).hidden=!opened.has(k);
  document.querySelector('[data-action="expandAll"]').lastChild.textContent=opened.size?'Свернуть все':'Раскрыть все';
  return;
 }
 if(!el){if(tr)go(tr.dataset.go);return}
 const key=Number(el.dataset.id);
 try{
  switch(el.dataset.action){
   case 'close':dialog.close();break;
   case 'logout':signIn();break;
   case 'forward':forward(get('versions',key));break;
   case 'refresh':await refresh();break;
   case 'newAgent':newVersion();break;
   case 'newVersion':newVersion(get('versions',key));break;
   case 'diff':{
    const v=get('versions',id), parent=get('versions',v.parent);
    diffMode=el.dataset.mode;
    for(const button of $$('.diff-switch button'))button.setAttribute('aria-pressed',String(button===el));
    $('.diff-content').innerHTML=renderDiff(promptDiff(parent.prompt,v.prompt),diffMode);
    break;
   }
   case 'stand':standForm(get('stands',key));break;
   case 'copy':await navigator.clipboard.writeText(get('versions',key).prompt);toast('Промпт скопирован');break;
   case 'optimize':optimize(key);break;
   case 'optimizeVersion':optimize(agentOf(key).id,get('versions',key));break;
   case 'launch':launch(get('versions',key));break;
   case 'repeat':launch(get('versions',key),current.plan);break;
   case 'expandAll':sub='';opened=opened.size?new Set():new Set(current.items.map((r,i)=>'attempt-'+i));draw();break;
   case 'saveTemplate':
    await request('optimizer-templates',{previous:key,method:get('templates',key).method,text:$('#templateText').value});
    await refresh();toast('Редакция сохранена');break;
   case 'stop':modal('Остановить задание','<p>Текущая операция завершится штатно. Следующие циклы не запустятся.</p>','Остановить',async()=>{await request('jobs/'+key+'/stop',{})});break;
  }
 }catch(e){toast(e.message)}
});
document.addEventListener('change',e=>{
 if(e.target.id==='scope'){filter=e.target.value;draw()}
 if(e.target.id==='revision')$('#templateText').value=get('templates',e.target.value).text;
});
window.addEventListener('hashchange',()=>{dialog.close();refresh()});
setInterval(()=>{if(!document.hidden&&!dialog.open&&!['settings','compare'].includes(page)&&db?.jobs.some(j=>active(j.state)))refresh()},5000);
refresh();
