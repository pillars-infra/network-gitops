'use strict';
// Shared by index.html and zh.html, so both languages offer the same pinned release and checks.
(()=>{
const $=id=>document.getElementById(id);let release=null;
const zh=document.documentElement.lang.startsWith('zh');
const text=zh?{
  copied:'已复制。',copyFailed:'无法使用剪贴板，请手动选择并复制上面的命令。',
  unavailable:'暂时读不到固定的发行版本，请到仓库的发行页面下载。',
  scope:'已核验的 Linux amd64/arm64 原生程序。安装成功不等于业务和流量已经验收，这两项需要另外检查。',
  downloads:['经核验的安装说明','Linux amd64','Linux arm64','校验和','安装程序 OpenAPI'],
}:{
  copied:'Copied to clipboard.',copyFailed:'Clipboard unavailable. Select and copy the command above.',
  unavailable:'Pinned release unavailable. Use the repository release page; no fallback command is executed.',
  scope:null,
  downloads:['Verified installation instructions','Linux amd64','Linux arm64','Checksums','Installer OpenAPI'],
};
const files=['INSTALL.txt','pillars-installer-linux-amd64.tar.gz','pillars-installer-linux-arm64.tar.gz','SHA256SUMS','installer.openapi.json'];
async function copy(value){try{await navigator.clipboard.writeText(value);$('action-status').textContent=text.copied;}catch{$('action-status').textContent=text.copyFailed;}}
function launchCommand(){if(!release)return '';const arch=$('arch').value;if(!['amd64','arm64'].includes(arch))throw Error('Unsupported architecture');const dir=`pillars-${release.tag}-ui`;const binary=`pillars-installer-linux-${arch}.tar.gz`;return `mkdir -m 700 ${dir} && cd ${dir} &&\ncurl --proto '=https' --tlsv1.2 -fLsS '${release.baseURL}/SHA256SUMS' -o SHA256SUMS &&\nprintf '%s  %s\\n' '${release.manifestSHA256}' SHA256SUMS | sha256sum -c - &&\ncurl --proto '=https' --tlsv1.2 -fLsS '${release.baseURL}/${binary}' -o ${binary} &&\ncurl --proto '=https' --tlsv1.2 -fLsS '${release.baseURL}/profiles.tar.gz' -o profiles.tar.gz &&\nsha256sum --check --ignore-missing SHA256SUMS &&\ntar -xzf ${binary} && tar -xzf profiles.tar.gz &&\nsha256sum --check --ignore-missing SHA256SUMS &&\nexport PILLARS_PROFILE_LOCK="$PWD/profiles/lock.json" &&\nexport PILLARS_PROFILE_LOCK_SHA256=$(awk '$2=="profiles/lock.json" {print $1}' SHA256SUMS) &&\n./pillars-installer`;}
function commands(){if(!release)return;$('ui-command').textContent=launchCommand();$('copy-ui').disabled=false;}
$('arch').onchange=commands;$('copy-ui').onclick=()=>copy(launchCommand());
fetch('installer-release.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error('Release metadata unavailable');return r.json();}).then(data=>{
  if(!/^installer-v[\w.-]+$/.test(data.tag)||!/^https:\/\/github\.com\/pillars-infra\/network-gitops\/releases\/download\/installer-v[\w.-]+$/.test(data.baseURL)||!/^[a-f0-9]{64}$/.test(data.manifestSHA256))throw Error('Pinned release metadata is invalid');
  release=data;commands();
  files.forEach((name,i)=>{const a=document.createElement('a');a.href=data.baseURL+'/'+name;a.textContent=text.downloads[i]+' ↗';$('downloads').append(a);});
  $('release-note').textContent=data.tag+' · '+(text.scope||data.scope);
}).catch(error=>{$('ui-command').textContent=text.unavailable;$('release-note').textContent=error.message;});
})();
