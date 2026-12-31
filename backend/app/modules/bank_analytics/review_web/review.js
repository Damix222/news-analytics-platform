"use strict";
const $=id=>document.getElementById(id);
const token=new URLSearchParams(location.hash.slice(1)).get('token')||sessionStorage.getItem('bank-human-qa-token')||'';
if(token)sessionStorage.setItem('bank-human-qa-token',token);
history.replaceState(null,'',location.pathname);
let state,row,choice=null,zoom=100,selection=null;
async function api(path,payload){
 const response=await fetch(path,{method:payload?'POST':'GET',headers:{'X-Review-Token':token,...(payload?{'Content-Type':'application/json'}:{})},...(payload?{body:JSON.stringify(payload)}:{})});
 const value=await response.json();if(!response.ok)throw Error(value.error);return value;
}
function privateUrl(path){return path+'?token='+encodeURIComponent(token)+'&evidence_id='+encodeURIComponent(row.evidence_id);}
function pdf(){const url=privateUrl('/source.pdf')+'#page='+row.page_number+'&zoom='+zoom;const image=privateUrl('/page.png');if($('pdf-page').getAttribute('src')!==image){$('preview-error').hidden=true;$('pdf-page').src=image;}$('pdf-page').style.width=zoom+'%';$('original-pdf').href=url;$('zoom-value').textContent=zoom+'%';}
function dirty(){return choice!==null||$('corrected').value!==row.effective_text||$('comment').value!==row.comment;}
function clearChoice(){choice=null;for(const button of document.querySelectorAll('[data-status]'))button.setAttribute('aria-pressed','false');$('save').disabled=true;}
function show(){
 row=state.candidates.find(r=>r.evidence_id===$('candidate').value);selection=row.evidence_id;clearChoice();
 $('candidate-title').textContent='Кандидат №'+row.chunk_index;$('status').textContent=row.qa_status;$('status').className='badge '+row.qa_status;
 $('source-title').textContent=row.document_title;$('page-label').textContent='Страница '+row.page_number;
 const values={'candidate_id':row.candidate_id,'evidence_id':row.evidence_id,'document_id':row.document_id,'content_sha256 · текущая версия':row.content_sha256,'content_sha256 · исходный индекс':row.source_content_sha256,'PDF SHA-256':row.pdf_sha256,'Дата документа':row.document_date||'неизвестна','Метод извлечения':row.extraction_method,'Статус в индексе (не изменяется)':row.source_review_status};
 $('metadata').replaceChildren(...Object.entries(values).flatMap(([key,value])=>{const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=key;dd.textContent=value;return [dt,dd];}));
 $('manual-warning').hidden=row.public_dto_eligible;
 $('document-meta').textContent='Дата: '+(row.document_date||'неизвестна')+' · метод: '+row.extraction_method+' · индекс: '+row.source_review_status;
 $('original-text').textContent=row.original_text;$('corrected').value=row.effective_text;$('comment').value=row.comment;$('attestation').checked=false;
 $('context').textContent=JSON.stringify({numbers:row.effective_text.match(/\d+(?:[.,]\d+)?/g)||[],...row.context},null,2);
 const events=state.history.filter(e=>e.evidence_id===row.evidence_id);
 $('history').replaceChildren(...events.map(e=>{const div=document.createElement('div');div.className='history-event';const title=document.createElement('strong');title.textContent=e.status+' · '+e.reviewer+' · '+new Date(e.reviewed_at).toLocaleString('ru-RU');const comment=document.createElement('p');comment.textContent=e.comment||'Без комментария';const text=document.createElement('p');text.textContent='Проверяемый текст: '+e.effective_text;div.append(title,comment,text);return div;}));
 $('message').textContent=row.stale_decision?'Источник изменился. Прежнее решение сохранено в истории, текущий статус PENDING.':'';
 pdf();
}
function render(selected){
 $('progress').textContent='Проверено '+state.checked+' из '+state.total;
 $('counts').replaceChildren(...Object.entries(state.counts).map(([key,value])=>{const span=document.createElement('span');span.textContent=key+' '+value;return span;}));
 $('candidate').replaceChildren(...state.candidates.map(r=>{const option=document.createElement('option');option.value=r.evidence_id;option.textContent='№'+r.chunk_index+' · '+r.qa_status+' · '+r.extraction_method;return option;}));
 if(selected)$('candidate').value=selected;$('attestation-text').textContent=state.attestation;show();
 $('export').href='/api/export?token='+encodeURIComponent(token);$('export').download='bank_human_qa.json';
}
$('candidate').addEventListener('change',()=>{if(dirty()){$('candidate').value=selection;$('message').textContent='Сохраните решение или отмените несохранённые правки перед переходом.';return;}show();});
$('next').addEventListener('click',()=>{if(dirty()){$('message').textContent='Сохраните решение или отмените несохранённые правки перед переходом.';return;}const index=state.candidates.findIndex(r=>r.evidence_id===row.evidence_id);$('candidate').value=state.candidates[(index+1)%state.candidates.length].evidence_id;show();});
$('reset').addEventListener('click',show);
$('corrected').addEventListener('input',()=>{$('attestation').checked=false;if(choice==='PASS')clearChoice();$('message').textContent='Правки ещё не сохранены. Прежний PASS не подтверждает изменённый текст. Сохраните FIX.';});
for(const button of document.querySelectorAll('[data-status]'))button.addEventListener('click',()=>{choice=button.dataset.status;for(const b of document.querySelectorAll('[data-status]'))b.setAttribute('aria-pressed',String(b===button));$('save').disabled=false;$('message').textContent='Выбрано '+choice+'. Нажмите «Сохранить решение».';});
$('save').addEventListener('click',async()=>{
 $('save').disabled=true;
 try{const selected=row.evidence_id;const saved=choice;state=await api('/api/decision',{evidence_id:selected,expected_revision:state.revision,source_snapshot:state.source_snapshot,content_sha256:row.content_sha256,corrected_text:$('corrected').value,status:choice,comment:$('comment').value,reviewer:$('reviewer').value,human_attestation:$('attestation').checked});render(selected);$('message').textContent='Сохранено: '+saved+'. Это локальный QA, статус в SQLite не изменён.';}
 catch(error){$('message').textContent=error.message;$('save').disabled=false;}
});
$('pdf-page').addEventListener('error',()=>{$('preview-error').hidden=false;});
$('zoom-in').addEventListener('click',()=>{zoom=Math.min(200,zoom+25);pdf();});$('zoom-out').addEventListener('click',()=>{zoom=Math.max(50,zoom-25);pdf();});
api('/api/state').then(value=>{state=value;render();}).catch(error=>$('message').textContent=error.message);
