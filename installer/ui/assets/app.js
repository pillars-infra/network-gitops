'use strict';
const el = id => document.getElementById(id);
let online = false, busy = false, plan = null, job = null, timer = null, generation = 0;
let sessionToken = null, sessionRequest = null;
let profiles = [], settingInputs = new Map(), renderedProfile = null;
let privateEnrollment = null;
const show = value => JSON.stringify(value, null, 2);
function buttons() {
  el('engineReconnect').disabled = busy;
  el('plan').disabled = !online || busy || !selectedProfile()?.usable || !el('kubeconfig').value.trim() || !el('apiServerHost').value.trim() || (selectedProfile()?.requiresEnrollment===true && !privateEnrollment);
  el('approve').disabled = !plan || busy;
  el('install').disabled = !online || busy || !plan || !el('approve').checked || !!job;
  el('reconnect').disabled = !el('jobID').value.trim() || busy;
  el('resume').disabled = !online || busy || !job || !['failed','interrupted','paused'].includes(job.status);
  el('verify').disabled = !online || busy || !['applied','ready'].includes(job?.status);
}
async function localSession() {
  if (sessionToken) return sessionToken;
  if (!sessionRequest) sessionRequest = (async () => {
    const response = await fetch('/v1/session',{method:'POST',headers:{'Content-Type':'application/json','X-Pillars-Client':'local-ui'},body:'{}',cache:'no-store',credentials:'omit'});
    const data = await response.json();
    if (!response.ok || !data.sessionToken) throw new Error(data.error || '无法建立本地安装会话');
    sessionToken = data.sessionToken;
    return sessionToken;
  })().finally(() => {sessionRequest=null;});
  return sessionRequest;
}
async function api(path, body, method = body === undefined ? 'GET':'POST', retry = true) {
  const token = await localSession();
  const response = await fetch(path, {method, headers:{'X-Pillars-Session':token,...(body === undefined ? {}:{'Content-Type':'application/json'})}, body:body === undefined ? undefined:JSON.stringify(body), cache:'no-store',credentials:'omit'});
  if (response.status === 401 && retry) {sessionToken=null;return api(path,body,method,false);}
  const text = await response.text();
  let data;
  try {data=JSON.parse(text);} catch {
    if (!response.ok) {
      const plain=response.headers.get('Content-Type')?.toLowerCase().includes('text/plain');
      throw new Error(plain && text.trim() ? text.trim().slice(0,1000) : `请求失败 (${response.status})`);
    }
    throw new Error(`引擎响应格式错误 (${response.status})`);
  }
  if (!response.ok) throw new Error(data.error || `请求失败 (${response.status})`);
  return data;
}
async function releasePlan(value) {
  if (!value?.planID) return;
  try {await api(`/v1/plans/${encodeURIComponent(value.planID)}`,undefined,'DELETE');}
  catch (error) {el('error').textContent=`已清空本页计划，但服务端凭据释放未确认：${error.message}`;}
}
function invalidate() { generation++; const old=plan;plan = null;releasePlan(old);el('approve').checked = false; el('planResult').textContent = '配置已变更，请重新生成计划。';el('nodes').textContent='配置已变更，请重新读取节点发现结果。'; buttons(); }
function selectedProfile() {return profiles.find(value=>value.id===el('profile').value);}
function enrollmentMaterial() {
  if(selectedProfile()?.requiresEnrollment!==true) return undefined;
  if(!privateEnrollment) throw new Error('请先导入管理端签发的私密加入配置文件。');
  return privateEnrollment;
}
function parseEnrollment(text) {
  if(text.length>65536) throw new Error('加入配置不能超过 64 KiB。');
  if(/PRIVATE KEY/.test(text)) throw new Error('加入配置只接受公开 Hub CA，不能包含私钥。');
  let value;try{value=JSON.parse(text);}catch{throw new Error('加入配置必须是合法 JSON 对象。');}
  const fields=['hubUrl','hubCa','invitationId','token','tenant','trustDomain'];
  if(!value || Array.isArray(value) || typeof value!=='object' || Object.keys(value).some(key=>!fields.includes(key)) || fields.some(key=>typeof value[key]!=='string' || !value[key].trim())) throw new Error('加入配置必须包含完整的 hubUrl、hubCa、invitationId、token、tenant、trustDomain 字符串字段。');
  if(Object.values(value).some(item=>/PRIVATE KEY/.test(item))) throw new Error('加入配置只接受公开 Hub CA，不能包含私钥。');
  return value;
}
function supportedSettings(schema) {
  if (!schema) return false;
  try {
    return schema.type === 'object' && Object.values(schema.properties || {}).every(value=>value.type === 'string' && (value.default===undefined || typeof value.default==='string') && (!value.enum || (value.enum.length>0 && value.enum.every(option=>typeof option==='string'))) && (!value.pattern || !!new RegExp(value.pattern,'u')));
  } catch {return false;}
}
function renderSettings() {
  const profile=selectedProfile();
  if(renderedProfile!==null && renderedProfile!==profile?.id) invalidate();
  if(renderedProfile!==profile?.id){privateEnrollment=null;el('enrollmentFile').value='';}
  const previous=renderedProfile===profile?.id ? new Map([...settingInputs].map(([key,input])=>[key,input.value])) : new Map();
  settingInputs=new Map();renderedProfile=profile?.id;el('settingsFields').replaceChildren();
  el('enrollmentFields').hidden=profile?.requiresEnrollment!==true;
  el('profileComponents').textContent=profile?.componentIds?.length ? `包含组件：${profile.componentIds.join('、')}` : '组件清单以引擎返回的安装计划为准。';
  el('releaseMode').textContent=profile?.releaseMode==='local-only' ? '本地候选制品：当前配置尚不能作为公开的一键安装版本分发。' : profile?.releaseMode==='public' ? '使用已公开的固定版本制品。' : '制品发布状态由引擎计划核验。';
  el('settingsWarning').textContent=profile?.usable ? '' : '当前配置不可安装，或包含此界面尚不支持的参数类型。';
  for(const [key,schema] of Object.entries(profile?.settingsSchema?.properties || {})) {
    if(schema.type!=='string') continue;
    const label=document.createElement('label');label.textContent=schema.title || key;
    const input=document.createElement(schema.enum ? 'select':'input');
    input.dataset.setting=key;input.autocomplete='off';
    if(schema.enum) for(const value of schema.enum) {const option=document.createElement('option');option.value=value;option.textContent=value;input.append(option);}
    else input.type=schema.writeOnly ? 'password':'text';
    input.value=previous.get(key) ?? (schema.writeOnly ? '' : schema.default ?? '');
    input.required=profile.settingsSchema.required?.includes(key) || false;
    input.readOnly=!!schema.readOnly;
    if(schema.readOnly) input.disabled=true;
    if(schema.minLength !== undefined) input.minLength=schema.minLength;
    if(schema.maxLength !== undefined) input.maxLength=schema.maxLength;
    // JSON Schema regex and HTML's Unicode-v pattern grammar are different.
    if(schema.pattern) input.dataset.schemaPattern=schema.pattern;
    input.addEventListener('input',invalidate);label.append(input);
    if(schema.description) {const note=document.createElement('small');note.textContent=schema.description;label.append(note);}
    settingInputs.set(key,input);el('settingsFields').append(label);
  }
}
function renderProfiles(capabilities) {
  const previous=el('profile').value;
  profiles=(capabilities.profiles || []).map(value=>typeof value==='string' ? {id:value,name:value==='foundation'?'Foundation · Cilium 网络基础':value,available:value==='foundation',settingsSchema:value==='foundation'?{type:'object',properties:{}}:undefined} : value).filter(value=>value && typeof value.id==='string').map(value=>({...value,usable:value.available===true && supportedSettings(value.settingsSchema)}));
  el('profile').replaceChildren();
  for(const profile of profiles) {const option=document.createElement('option');option.value=profile.id;option.textContent=(profile.name || profile.id)+(profile.usable?'':' · 尚不可用');option.disabled=!profile.usable;el('profile').append(option);}
  const selected=profiles.find(value=>value.id===previous&&value.usable) || profiles.find(value=>value.usable);
  el('profile').value=selected?.id || '';el('profile').disabled=!selected;renderSettings();
}
function renderNodes(nodes) {
  const container=el('nodes');container.replaceChildren();
  if(!Array.isArray(nodes) || !nodes.length) {container.textContent='引擎未返回节点明细；不据此宣称库存完整。';return;}
  const table=document.createElement('table');const head=document.createElement('tr');
  for(const text of ['节点','UID','内部 IP','Pod CIDR','Ready','库存状态']) {const cell=document.createElement('th');cell.textContent=text;head.append(cell);}table.append(head);
  for(const node of nodes) {const row=document.createElement('tr');for(const value of [node.name,node.uid,(node.internalIPs || []).join('、'),(node.podCIDRs || []).join('、'),String(node.ready ?? '未报告'),node.inventoryState || '未报告']) {const cell=document.createElement('td');cell.textContent=value || '未报告';row.append(cell);}table.append(row);}
  container.append(table);
}
async function connect() {
  try {
    const caps = await api('/v1/capabilities');
    renderProfiles(caps);
    online = caps.providers?.includes('existing-cluster') && profiles.some(value=>value.usable);
    el('connection').textContent = online ? '安装引擎已连接' : '引擎未提供当前安装方式';
    el('limitations').textContent = [...(caps.limitations || []),...profiles.filter(value=>!value.usable).map(value=>`${value.name || value.id}：${value.reason || '制品未就绪或参数类型尚不支持'}`)].join('；');
  } catch (error) { online = false; el('connection').textContent = `安装引擎未连接：${error.message}`; }
  buttons();
}
async function action(work) {
  busy = true; el('error').textContent = ''; buttons();
  try { await work(); } catch (error) { el('error').textContent = error.message; }
  finally { busy = false; buttons(); }
}
function renderJob(value) {
  job = value; el('jobID').value = value.jobID; el('jobStatus').textContent = `任务 ${value.jobID} · ${value.status} · ${value.completed ?? 0}/${value.total ?? 0}`;
  el('progress').max = Math.max(value.total || 1, 1); el('progress').value = value.completed || 0;
  el('receipt').textContent = show(value.receipt || {status:value.status,error:value.error || null});
  if (value.error) el('error').textContent = value.error;
  buttons();
}
function poll() {
  clearTimeout(timer); if (!job || !['queued','running','pending'].includes(job.status)) return;
  const current = generation;
  timer = setTimeout(async () => {
    try { const value = await api(`/v1/jobs/${encodeURIComponent(job.jobID)}`); if(current !== generation) return; renderJob(value); poll(); }
    catch (error) { el('error').textContent = `读取任务失败，可重新连接：${error.message}`; }
  },1500);
}
el('plan').onclick = () => action(async () => {
  const enrollment=enrollmentMaterial();
  for(const input of settingInputs.values()) {
    let valid=true;
    try {if(input.value && input.dataset.schemaPattern) valid=new RegExp(input.dataset.schemaPattern,'u').test(input.value);} catch {valid=false;}
    input.setCustomValidity(valid?'':'参数不符合引擎声明的格式。');
  }
  if(!el('namespace').reportValidity() || [...settingInputs.values()].some(input=>!input.reportValidity())) return;
  invalidate();
  const current = generation;
  const inputs = {};
  for (const key of ['podCIDR','serviceCIDR','apiServerHost','apiServerPort']) inputs[`network.${key}`] = el(key).value.trim();
  inputs['network.kubeProxyReplacement'] = String(el('kubeProxyReplacement').checked);
  const settings=Object.fromEntries([...settingInputs].filter(([,input])=>!input.disabled && (input.value!=='' || input.required)).map(([key,input])=>[key,input.value]));
  const result = await api('/v1/plans',{kubeconfig:el('kubeconfig').value,inputs,profile:el('profile').value,namespace:el('namespace').value.trim(),settings,...(enrollment?{enrollment}:{})});
  if (current !== generation) {await releasePlan(result);return;}
  plan = result;
  el('planResult').textContent = show(plan);
  renderNodes(plan.precheck?.nodes);
});
el('install').onclick = () => action(async () => {
  // Retain the original immutable plan if the response is lost; never silently create another plan.
  const current = generation;
  const result = await api('/v1/jobs',{planID:plan.planID,digest:plan.digest});
  if (current !== generation) return;
  renderJob(result); poll();
});
el('reconnect').onclick = () => action(async () => { await connect(); renderJob(await api(`/v1/jobs/${encodeURIComponent(el('jobID').value.trim())}`)); poll(); });
el('resume').onclick = () => action(async () => { renderJob(await api(`/v1/jobs/${encodeURIComponent(job.jobID)}/resume`,{})); poll(); });
el('verify').onclick = () => action(async () => { renderJob(await api(`/v1/jobs/${encodeURIComponent(job.jobID)}/verify`,{})); });
el('approve').onchange = buttons;
el('engineReconnect').onclick = () => action(connect);
el('jobID').oninput = () => { job = null; buttons(); };
for(const id of ['kubeconfig','podCIDR','serviceCIDR','apiServerHost','apiServerPort','kubeProxyReplacement','provider','namespace']) el(id).addEventListener('input',invalidate);
el('profile').onchange=()=>{privateEnrollment=null;el('enrollmentFile').value='';invalidate();renderSettings();buttons();};
el('enrollmentFile').onchange=async()=>{
  privateEnrollment=null;invalidate();const current=generation;const file=el('enrollmentFile').files?.[0];if(!file)return;
  el('enrollmentStatus').textContent='正在读取加入配置…';
  const stale=()=>{if(current===generation)return false;if(el('enrollmentFile').files?.[0]===file){el('enrollmentFile').value='';el('enrollmentStatus').textContent='集群配置已变化，请重新导入加入配置。';}return true;};
  if(file.size>65536){el('error').textContent='加入配置文件不能超过 64 KiB。';el('enrollmentStatus').textContent='未读入加入配置。';el('enrollmentFile').value='';return;}
  try {
    const text=await file.text();if(stale())return;
    privateEnrollment=parseEnrollment(text);
    el('enrollmentStatus').textContent='私密加入配置已读入本页内存。内容不会写入浏览器存储。';el('error').textContent='';buttons();
  }catch(error){if(stale())return;privateEnrollment=null;el('enrollmentFile').value='';el('enrollmentStatus').textContent='未读入加入配置。';el('error').textContent=error.message;buttons();}
};
el('clear').onclick = async () => {
  generation++; clearTimeout(timer); const old=plan;el('kubeconfig').value='';privateEnrollment=null;el('enrollmentFile').value='';el('jobID').value=''; plan=null;job=null;el('approve').checked=false;
  el('enrollmentStatus').textContent='仅保留在当前页内存，清除凭据时一并清空。';
  el('planResult').textContent='凭据和计划已清除。';el('jobStatus').textContent='已清除当前界面中的任务引用。正在运行的服务端任务不会因此取消。';
  el('receipt').textContent='实际验证结果将在这里显示。';el('error').textContent='';el('progress').value=0;buttons();
  el('nodes').textContent='生成计划后读取真实节点信息。';
  for(const input of settingInputs.values()) if(input.type==='password') input.value='';
  await releasePlan(old);sessionToken=null;
};
connect();
