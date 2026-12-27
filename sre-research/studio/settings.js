"use strict";

const counted=(n,forms)=>{
 const k=new Intl.PluralRules('ru').select(n);
 return int(n)+' '+forms[k==='one'?0:k==='few'?1:2];
};
const filesText=n=>counted(n,['файл','файла','файлов']);
const callsText=n=>counted(n,['запрос','запроса','запросов']);
const tracesText=n=>counted(n,['трейс','трейса','трейсов']);
const groups={
 provider:['Yandex AI Studio','Ключ хранится на сервере управления. Пустые поля адреса и проекта используют значения выбранного профиля.',[
  ['credential','Профиль доступа'],['base_url','Base URL'],['project','Идентификатор проекта']]],
 models:['Модели','Значения агента применяются при создании версии. Настройки судьи и оптимизатора фиксируются при подтверждении задания.',[
  ['agent_model','Модель нового агента'],['judge_model','Модель судьи'],['temperature','Температура агента',0,2,'any'],['max_tokens','Макс. вывод агента, токенов',1,32768],
  ['optimizer_model','Модель оптимизатора'],['optimizer_temperature','Температура оптимизатора',0,2,'any'],['optimizer_max_tokens','Макс. вывод оптимизатора, токенов',512,32768],['optimizer_timeout','Таймаут оптимизатора, с',5,900]]],
 limits:['Лимиты','Бюджет модели общий для диагностики и восстановления в рамках попытки. Ограничение команд действует на каждом этапе.',[
  ['max_calls','Вызовы модели',1,256],['token_budget','Бюджет токенов',1000,2000000],['context_chars','Контекст, символов',8000,500000],
  ['command_cap','Команд на этап',1,100],['wrap_up','Ответов на завершение этапа',1,10],['diagnosis_share','Доля времени на диагностику',0.1,0.9,'any'],
  ['agent_timeout','Вся попытка, с',60,7200],['command_timeout','Команда, с',1,600],['request_timeout','Запрос модели, с',5,600],
  ['retries','Повторы при сбое API',0,5],['retry_wait','Пауза между повторами драйвера, с',0,60]]],
 experiment:['Эксперименты','Набор и повторы выбираются на вкладке «Стенды». Порог E2E останавливает серию после завершения прогона. Ноль отключает порог.',[
  ['profile','Профиль развёртывания'],['cycles','Учебных циклов по умолчанию',1,5],['stop_at_e2e','Остановить при E2E, %',0,100],['parallelism','Одновременных сценариев на кластер',1,1]]],
 storage:['Хранение','Ноль означает бессрочное хранение. Для новых прогонов сроки отмечают дату пересмотра. Файлы автоматически не удаляются. Исторические архивы сохранены бессрочно.',[
  ['log_days','Журналы, дней',0,3650],['trace_days','Трейсы, дней',0,3650],['artifact_days','Артефакты, дней',0,3650]]]
};
function settingsPanel(tab){
 const {revision,values}=db.settings;
 const [name,hint,fields]=groups[tab];
 const locked=!isAdmin();
 const inputs=fields.map(([key,label,min,max,step=1])=>{
   const value=values[key],numeric=min!==undefined;
   const attrs=`name="${key}" ${locked||min===max&&numeric?'disabled':''}`;
   if(key==='credential'||key==='profile'){
    const options=key==='profile'?['full','svelte']:[...new Set([value,...Object.keys(db.worker.credentials||{})])];
    return field(label,`<select ${attrs}>${options.map(n=>opt(n,n,value)).join('')}</select>`);
   }
   const optional=['base_url','project'].includes(key);
   return field(label,`<input ${attrs} value="${esc(value)}" ${numeric?`type="number" min="${min}" max="${max}" step="${step}"`:'maxlength="144"'} ${optional?'placeholder="Из профиля доступа"':'required'}>`);
 }).join('');
 const provider=tab==='provider'?`<div class="config">${badge(db.worker.credentials?.[values.credential]?'Профиль настроен':'Нет подтверждения профиля',db.worker.credentials?.[values.credential]?'done':'warn')}
 ${badge(db.worker.tls&&db.worker.settings_revision===revision?'HTTPS доступен':'HTTPS не проверен',db.worker.tls&&db.worker.settings_revision===revision?'done':'warn')}<small>Проверка соединения без вызова модели</small></div>`:'';
 return surface(name,`<form id="settingsForm" class="body">
 <p>${esc(hint)}</p>${provider}<div class="settings-grid">${inputs}</div>
 <div class="end"><small>${locked?'Только просмотр':'Новая редакция применяется к будущим заданиям'}</small>
 ${locked?'':'<button type="submit" class="btn primary">Сохранить настройки</button>'}</div></form>`,badge('Редакция '+revision));
}
document.addEventListener('submit',async e=>{
 const form=e.target;
 if(form.id!=='settingsForm')return;
 e.preventDefault();
 const values={...db.settings.values};
 for(const [key,value] of new FormData(form)){
    values[key]=typeof values[key]==='number'?Number(value):value.trim();
 }
 const button=form.querySelector('button');
 button.disabled=true;
 try{
  await request('settings',{previous:db.settings.revision,values});
  await refresh();
  toast('Настройки сохранены');
 }catch(err){toast(err.message);button.disabled=false}
});
function archivePanel(){
 const rows=db.archives;
 if(!rows.length)return '';
 const counts=key=>rows.reduce((sum,row)=>sum+row[key],0);
 return surface('Архив стенда '+badge(rows.length),
 `<div class="note">${filesText(counts('files'))} · ${callsText(counts('requests'))} модели · ${tracesText(counts('traces'))}. Пилоты без подтверждённой версии хранятся отдельно от рейтинга агентов.</div>`+
 table(['Каталог','Связанный прогон','Файлы','Трейсы','Запросы','E2E','SHA-256'],rows.map(r=>
 `<tr><td class="mono"><a class="link" href="#/${r.experiment?"runs/"+r.experiment:"archive/"+esc(r.key)}">${esc(r.native)}</a></td><td>${r.experiment?`<a class="link" href="#/runs/${r.experiment}">Прогон № ${r.experiment}</a>`:badge(r.summary?'Без версии':'Без итогового CSV')}</td>
 <td>${int(r.files)}</td><td>${int(r.traces)}</td><td>${int(r.requests)}</td><td>${pct(r.summary?.e2e)}</td><td><code title="${esc(r.sha256)}">${esc(r.sha256.slice(0,12))}</code></td></tr>`).join('')));
}
function standInfo(engine){
 const stand=db.worker.stands?.[engine];
 return stand?`<small>${esc(stand.type)} · ${esc(stand.transport)} · ${esc(stand.profile)} · ${esc(stand.upstream?.slice(0,8)||'—')}</small>`:'';
}
function runConfig(run){
 const c=run.configuration,arch=db.archives.find(x=>x.experiment===run.id);
 if(!c&&!arch)return '';
 const fields=c?Object.values(groups).flatMap(g=>g[2]).map(([key,label])=>`<div><dt>${esc(key==='agent_model'?'Модель агента':label)}</dt><dd>${esc(c.values[key]=== ''?'Из профиля':c.values[key])}</dd></div>`).join(''):'';
 return `<details class="panel run-config"><summary>${c?'Параметры запуска · редакция '+c.revision:'Исторический прогон'}${arch?' · '+filesText(arch.files):''}</summary>
 ${arch?`<p>${tracesText(arch.traces)} · ${callsText(arch.requests)} · SHA-256 <code>${esc(arch.sha256)}</code></p>`:''}
 ${c?`<p>SREGym <code>${esc(c.stand?.upstream||'—')}</code> · ${esc(c.stand?.profile)}</p><dl class="settings-grid">${fields}</dl>`:'<p>Полная конфигурация при старом запуске не фиксировалась.</p>'}
 </details>`;
}
function archivedRun(r){
 navigation([['Прогоны','runs'],['Архив'],[r.native]]);
 return title('Архив · '+esc(r.native),'Привязка к версии агента не подтверждена')+
 `<div class="config"><span>${filesText(r.files)}</span><span>${tracesText(r.traces)}</span><span>${callsText(r.requests)}</span><span title="${esc(r.sha256)}">SHA-256 <code>${esc(r.sha256.slice(0,12))}</code></span></div>`+
 (r.summary?surface('',metrics(r.summary)):'')+
 (r.items.length?surface('Попытки',table(['Сценарий','Поп.','E2E','Токены','Локализация','Диагностика','Исправление'],r.items.map(attemptRow).join('')),btn('expandAll',opened.size?'Свернуть все':'Раскрыть все','down','small')):
 empty('Нет подтверждённых итоговых оценок. Исходные файлы сохранены в закрытом архиве.'))+
 `<div class="hint">${icon('info')}Архивные попытки без подтверждённой версии не участвуют в сравнении и оптимизации.</div>`;
}
