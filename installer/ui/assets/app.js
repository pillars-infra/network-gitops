'use strict';
const el = id => document.getElementById(id);
let online = false, busy = false, plan = null, job = null, timer = null, generation = 0;
const show = value => JSON.stringify(value, null, 2);
function buttons() {
  el('plan').disabled = !online || busy || !el('kubeconfig').value.trim() || !el('apiServerHost').value.trim();
  el('approve').disabled = !plan || busy;
  el('install').disabled = !online || busy || !plan || !el('approve').checked || !!job;
  el('reconnect').disabled = !el('jobID').value.trim() || busy;
  el('resume').disabled = !online || busy || !job || !['failed','interrupted','paused'].includes(job.status);
  el('verify').disabled = !online || busy || job?.status !== 'applied';
}
async function api(path, body) {
  const response = await fetch(path, {method:body === undefined ? 'GET':'POST', headers:body === undefined ? {}:{'Content-Type':'application/json'}, body:body === undefined ? undefined:JSON.stringify(body), cache:'no-store'});
  const data = await response.json().catch(() => ({error:`引擎响应格式错误 (${response.status})`}));
  if (!response.ok) throw new Error(data.error || `请求失败 (${response.status})`);
  return data;
}
function invalidate() { generation++; plan = null; el('approve').checked = false; el('planResult').textContent = '配置已变更，请重新生成计划。'; buttons(); }
async function connect() {
  try {
    const caps = await api('/v1/capabilities');
    online = caps.providers?.includes('existing-cluster') && caps.profiles?.includes('foundation');
    el('connection').textContent = online ? '安装引擎已连接' : '引擎未提供当前安装方式';
    el('limitations').textContent = (caps.limitations || []).join('；');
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
  invalidate();
  const current = generation;
  const inputs = {};
  for (const key of ['podCIDR','serviceCIDR','apiServerHost','apiServerPort']) inputs[`network.${key}`] = el(key).value.trim();
  inputs['network.kubeProxyReplacement'] = String(el('kubeProxyReplacement').checked);
  const result = await api('/v1/plans',{kubeconfig:el('kubeconfig').value,inputs});
  if (current !== generation) return;
  plan = result;
  el('planResult').textContent = show(plan);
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
el('jobID').oninput = () => { job = null; buttons(); };
for(const id of ['kubeconfig','podCIDR','serviceCIDR','apiServerHost','apiServerPort','kubeProxyReplacement','provider','profile']) el(id).addEventListener('input',invalidate);
el('clear').onclick = () => {
  generation++; clearTimeout(timer); el('kubeconfig').value='';el('jobID').value=''; plan=null;job=null;el('approve').checked=false;
  el('planResult').textContent='凭据和计划已清除。';el('jobStatus').textContent='已清除当前界面中的任务引用。正在运行的服务端任务不会因此取消。';
  el('receipt').textContent='实际验证结果将在这里显示。';el('error').textContent='';el('progress').value=0;buttons();
};
connect();
