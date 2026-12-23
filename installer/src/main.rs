mod async_cli;
mod bundle_cache;
mod customer_recipe;
mod customer_apply_ownership;
mod api_identity;
#[cfg(test)]mod api_identity_tests;
mod customer_recipe_schema;
mod cni_guard;
mod uninstall;
mod enrollment_export;
mod connections;
mod execution;
mod identity;
mod profiles;
mod cluster_lease;
mod state_lock;
mod cli;
mod local_security;
use axum::{
    extract::{Path, State},
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use base64::Engine;
use anyhow::Context;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::HashMap, path::PathBuf, sync::Arc};
use tokio::sync::Mutex;
const LOCK:&str="https://github.com/pillars-infra/network-gitops/releases/download/infra-component-v0.1.0-candidate.1/cilium.bundle.json";
const SHA: &str = "ffd004f6405d1d9b63b8e488d86d7eb44769f92d47c3c8df8069d8918a3ee155";
static ACTIVE_JOBS:std::sync::atomic::AtomicUsize=std::sync::atomic::AtomicUsize::new(0);
struct ActiveJobGuard;
impl ActiveJobGuard{fn new()->Self{ACTIVE_JOBS.fetch_add(1,std::sync::atomic::Ordering::SeqCst);Self}}
impl Drop for ActiveJobGuard{fn drop(&mut self){ACTIVE_JOBS.fetch_sub(1,std::sync::atomic::Ordering::SeqCst);}}
async fn drain_jobs(){while ACTIVE_JOBS.load(std::sync::atomic::Ordering::SeqCst)>0{tokio::time::sleep(std::time::Duration::from_millis(50)).await;}}
static STOPPING:std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(false);
fn stopping()->bool{STOPPING.load(std::sync::atomic::Ordering::SeqCst)}
async fn stop_signal(){
    #[cfg(unix)] {if let Ok(mut term)=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()){tokio::select!{_=tokio::signal::ctrl_c()=>{},_=term.recv()=>{}}return;}}
    let _=tokio::signal::ctrl_c().await;
}
type Err = (StatusCode, Json<Value>);
fn err(e: impl std::fmt::Display) -> Err {
    (
        StatusCode::BAD_REQUEST,
        Json(json!({"error":e.to_string()})),
    )
}
#[derive(Clone)]
struct Plan {
    client: reqwest::Client,
    server: String,
    target: String,
    docs: Vec<Value>,
    digest: String,
    full:Option<profiles::Materialized>,
    customer:Option<customer_recipe::Prepared>,
    enrollment:Option<identity::Enrollment>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Job {
    #[serde(rename = "jobID")]
    job_id: String,
    status: String,
    completed: usize,
    total: usize,
    error: Option<String>,
    receipt: Value,
    #[serde(rename = "planID")]
    plan_id: String,
}
#[derive(Clone)]
struct App {
    plans: Arc<Mutex<HashMap<String, Plan>>>,
    jobs: Arc<Mutex<HashMap<String, Job>>>,
    dir: PathBuf,
    _writer_lock: Arc<state_lock::StateLock>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    kubeconfig: String,
    #[serde(default)] customer: Option<customer_recipe::Config>,
    #[serde(default,rename="customerArtifacts")]customer_artifacts:Option<customer_recipe::Artifacts>,
    #[serde(default)] inputs: HashMap<String, String>,
    #[serde(default="default_profile")] profile:String,
    #[serde(default="default_namespace")] namespace:String,
    #[serde(default)] settings:HashMap<String,String>,
    #[serde(default)] enrollment:Option<identity::Enrollment>,
}
fn default_profile()->String{"foundation".into()}
fn default_namespace()->String{"pillars-system".into()}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Start {
    #[serde(rename="planID")] plan_id:String,
    digest:String,
}
fn id() -> String {
    uuid::Uuid::new_v4().to_string()
}
fn hash(b: &[u8]) -> String {
    hex::encode(Sha256::digest(b))
}
fn decode(s: &str) -> anyhow::Result<Vec<u8>> {
    Ok(base64::engine::general_purpose::STANDARD.decode(s)?)
}
async fn request(
    p: &Plan,
    method: reqwest::Method,
    path: &str,
    body: Option<&Value>,
) -> anyhow::Result<Value> {
    anyhow::ensure!(!stopping(),"installer stopping; checkpoint retained");
    let mut r = p.client.request(method, format!("{}{}", p.server, path)).timeout(std::time::Duration::from_secs(5));
    if let Some(b) = body {
        r = r
            .header("Content-Type", "application/apply-patch+yaml")
            .json(b)
    }
    let resp = r.send().await?;
    let code = resp.status();
    let txt = resp.text().await?;
    if !code.is_success(){let sensitive=path.contains("/secrets/")||path.ends_with("/secrets")||body.is_some_and(|b|b["kind"]=="Secret");
        let detail=if sensitive{"private response suppressed".to_string()}else{serde_json::from_str::<Value>(&txt).ok().map(|v|format!("{}: {}",v["reason"].as_str().unwrap_or("rejected"),v["message"].as_str().unwrap_or("request failed").chars().take(400).collect::<String>())).unwrap_or("non-JSON error response suppressed".into())};
        anyhow::bail!("Kubernetes {path} {code}: {detail}");}
    Ok(serde_json::from_str(&txt)?)
}
fn kube(s: &str) -> anyhow::Result<(reqwest::Client, String)> {
    let v: Value = serde_yaml::from_str(s)?;
    let ctx = v["current-context"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("current-context missing"))?;
    let c = v["contexts"]
        .as_array()
        .and_then(|a| a.iter().find(|x| x["name"] == ctx))
        .ok_or_else(|| anyhow::anyhow!("context missing"))?;
    let cluster = &v["clusters"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("clusters missing"))?
        .iter()
        .find(|x| x["name"] == c["context"]["cluster"])
        .ok_or_else(|| anyhow::anyhow!("cluster missing"))?["cluster"];
    anyhow::ensure!(
        cluster["insecure-skip-tls-verify"] != true,
        "insecure TLS prohibited"
    );
    let server = cluster["server"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("server missing"))?
        .trim_end_matches('/')
        .to_string();
    anyhow::ensure!(server.starts_with("https://"), "HTTPS required");
    let ca = decode(
        cluster["certificate-authority-data"]
            .as_str()
            .ok_or_else(|| anyhow::anyhow!("embedded CA required"))?,
    )?;
    let endpoint=reqwest::Url::parse(&server)?;
    anyhow::ensure!(endpoint.username().is_empty() && endpoint.password().is_none() && endpoint.query().is_none() && endpoint.fragment().is_none(),"cluster URL cannot contain credentials/query/fragment");
    let mut b = reqwest::Client::builder()
        .https_only(true).tls_built_in_root_certs(false)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(60));
    let roots=reqwest::Certificate::from_pem_bundle(&ca)?;
    anyhow::ensure!(!roots.is_empty(),"customer CA bundle empty");
    for root in roots { b=b.add_root_certificate(root); }
    let users = v["users"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("users missing"))?;
    let u = &users
        .iter()
        .find(|x| x["name"] == c["context"]["user"])
        .ok_or_else(|| anyhow::anyhow!("user missing"))?["user"];
    if let Some(t) = u["token"].as_str() {
        let mut h = reqwest::header::HeaderMap::new();
        h.insert("Authorization", format!("Bearer {t}").parse()?);
        b = b.default_headers(h)
    } else {
        let mut pem =
            decode(u["client-certificate-data"].as_str().ok_or_else(|| {
                anyhow::anyhow!("embedded client certificate or token required")
            })?)?;
        pem.extend(decode(
            u["client-key-data"]
                .as_str()
                .ok_or_else(|| anyhow::anyhow!("embedded client key required"))?,
        )?);
        b = b.identity(reqwest::Identity::from_pem(&pem)?)
    }
    Ok((b.build()?, server))
}
async fn path(p: &Plan, d: &Value) -> anyhow::Result<String> {
    let av = d["apiVersion"].as_str().unwrap_or("");
    let kind = d["kind"].as_str().unwrap_or("");
    let base = if av == "v1" {
        "/api/v1".to_string()
    } else {
        format!("/apis/{av}")
    };
    for crd in &p.docs {if crd["kind"]=="CustomResourceDefinition" && crd["spec"]["names"]["kind"]==kind && crd["spec"]["versions"].as_array().is_some_and(|v|v.iter().any(|v|format!("{}/{}",crd["spec"]["group"].as_str().unwrap_or(""),v["name"].as_str().unwrap_or(""))==av)) {let ns=if crd["spec"]["scope"]=="Namespaced"{format!("/namespaces/{}",d["metadata"]["namespace"].as_str().context("resource namespace absent")?)}else{String::new()};return Ok(format!("{base}{ns}/{}/{}",crd["spec"]["names"]["plural"].as_str().context("CRD plural absent")?,d["metadata"]["name"].as_str().context("resource name absent")?));}}
    let discovery = request(p, reqwest::Method::GET, &base, None).await?;
    let rs = discovery["resources"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("discovery resources missing"))?;
    let r = rs
        .iter()
        .find(|r| r["kind"] == kind && !r["name"].as_str().unwrap_or("").contains('/'))
        .ok_or_else(|| anyhow::anyhow!("kind undiscovered: {av}/{kind}"))?;
    let name = d["metadata"]["name"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("name missing"))?;
    let ns = if r["namespaced"] == true {
        format!(
            "/namespaces/{}",
            d["metadata"]["namespace"]
                .as_str()
                .ok_or_else(|| anyhow::anyhow!("namespace required"))?
        )
    } else {
        String::new()
    };
    Ok(format!("{base}{ns}/{}/{name}", r["name"].as_str().unwrap()))
}
fn recoverable_job_status(status:&str)->bool{matches!(status,"queued"|"running"|"failed"|"interrupted")}
async fn plan(State(a):State<App>,Json(r):Json<Request>)->Result<Json<Value>,Err>{ plan_context(a,r,true).await }
async fn plan_uninstall(a:App,r:Request)->Result<Json<Value>,Err>{ plan_context(a,r,false).await }
async fn plan_context(a:App,r:Request,install_preflight:bool)->Result<Json<Value>,Err>{
    if a.plans.lock().await.len()>=16{return Err(err("plan cache full; DELETE plans to release credentials"))}
    if !profiles::namespace_ok(&r.namespace){return Err(err("namespace must be a Kubernetes DNS label"))}
    if r.profile=="customer" {return plan_customer(a,r).await}
    if r.customer.is_some()||r.customer_artifacts.is_some(){return Err(err("customer recipe requires explicit profile=customer"))}
    let catalog=if r.profile=="foundation"{if !r.settings.is_empty()||r.enrollment.is_some(){return Err(err("foundation does not accept settings or enrollment material"))}None}else{Some(profiles::load().map_err(err)?.ok_or_else(||err("complete profile release is not configured; no fallback installation"))?)};
    if r.profile=="edge"{r.enrollment.as_ref().ok_or_else(||err("edge requires a private owner enrollment bundle"))?.validate().map_err(err)?;}else if r.enrollment.is_some(){return Err(err("management does not accept foreign enrollment material"))}
    anyhow_input(&r.inputs).map_err(err)?;let(client,server)=kube(&r.kubeconfig).map_err(err)?;
    let mut p=Plan{client,server,target:String::new(),docs:vec![],digest:String::new(),full:None,customer:None,enrollment:r.enrollment.clone()};
    let ns=request(&p,reqwest::Method::GET,"/api/v1/namespaces/kube-system",None).await.map_err(err)?;p.target=ns["metadata"]["uid"].as_str().ok_or_else(||err("cluster identity missing"))?.into();
    customer_recipe::guard_default(&p).await.map_err(err)?;
    let nodes=request(&p,reqwest::Method::GET,"/api/v1/nodes",None).await.map_err(err)?;let facts=node_facts(&nodes);if facts.is_empty(){return Err(err("cluster has no nodes"))}
    for n in nodes["items"].as_array().ok_or_else(||err("node list absent"))?{if let Some(c)=n["spec"]["podCIDR"].as_str(){if !contains_cidr(&r.inputs["network.podCIDR"],c).map_err(err)?{return Err(err("declared pod CIDR differs from actual node allocation"))}}}
    let daemonsets=request(&p,reqwest::Method::GET,"/apis/apps/v1/daemonsets",None).await.map_err(err)?;cni_guard::check(&daemonsets,&nodes,&p.target).map_err(err)?;
    let mut preflight=json!({});
    if let Some(c)=catalog{
        let mut context=r.inputs.iter().map(|(k,v)|(k.clone(),json!(v))).collect::<HashMap<_,_>>();
        let names=facts.iter().map(|n|n["name"].clone()).collect::<Vec<_>>();let ips=facts.iter().flat_map(|n|n["internalIPs"].as_array().cloned().unwrap_or_default()).collect::<Vec<_>>();
        let inventory=facts.iter().map(|n|{let mut item=json!({"name":n["name"],"role":"leaf","inventoryComplete":false,"internalIP":n["internalIPs"][0]});if let Some(cidr)=n["podCIDRs"].as_array().and_then(|a|a.first()){item["podCIDR"]=cidr.clone();}item}).collect::<Vec<_>>();
        context.insert("cluster.nodes".into(),json!(inventory));context.insert("cluster.nodeNames".into(),json!(names));context.insert("cluster.nodeIPs".into(),json!(ips));context.insert("cluster.id".into(),json!(format!("pillars-{}",p.target)));context.insert("cluster.publicEdgeAffinity".into(),json!({"nodeAffinity":{"requiredDuringSchedulingIgnoredDuringExecution":{"nodeSelectorTerms":facts.iter().map(|n|json!({"matchFields":[{"key":"metadata.name","operator":"In","values":[n["name"]]}]})).collect::<Vec<_>>()}}}));
        let(tenant,trust,hub)=if let Some(e)=&r.enrollment{(e.tenant.clone(),e.trust_domain.clone(),e.hub_url.clone())}else{(r.namespace.clone(),r.settings.get("among.trustDomain").cloned().unwrap_or("customer.invalid".into()),format!("https://among-clusters-hub.{}.svc:443",r.namespace))};
        if !identity::domain_ok(&trust){return Err(err("trust domain must be DNS labels"))}context.insert("among.tenant".into(),json!(tenant));context.insert("among.trustDomain".into(),json!(trust));context.insert("among.hubURL".into(),json!(hub));
        let advertised=r.settings.get("among.advertisedHubURL").cloned().filter(|x|!x.is_empty()).unwrap_or_else(||format!("https://{}:31645",facts[0]["internalIPs"][0].as_str().unwrap_or("")));let u=reqwest::Url::parse(&advertised).map_err(err)?;if u.scheme()!="https"||!u.username().is_empty()||u.password().is_some()||u.query().is_some()||u.fragment().is_some()||u.path()!="/"{return Err(err("advertised Hub must be an HTTPS origin"))}context.insert("among.advertisedHubURL".into(),json!(advertised));
        let full=c.materialize(&r.profile,&r.namespace,&r.settings,context).await.map_err(err)?;p.docs=full.units.iter().filter(|u|u.builtin.is_none()).filter_map(|u|u.document.clone()).collect();p.digest=hash(&serde_json::to_vec(&json!({"uid":p.target,"profile":full.profile,"namespace":full.namespace,"releaseDigest":full.release_digest,"docs":p.docs,"steps":full.units.iter().map(|u|json!({"id":u.resource_id,"ownership":u.ownership,"builtin":u.builtin})).collect::<Vec<_>>(),"enrollmentFingerprint":r.enrollment.as_ref().map(|e|hash(&serde_json::to_vec(e).unwrap_or_default()))})).map_err(err)?);p.full=Some(full);if install_preflight {preflight=execution::preflight(&p).await.map_err(err)?;}
    }else{
        let bytes=reqwest::Client::builder().timeout(std::time::Duration::from_secs(60)).build().map_err(err)?.get(LOCK).send().await.map_err(err)?.error_for_status().map_err(err)?.bytes().await.map_err(err)?;if hash(&bytes)!=SHA{return Err(err("bundle SHA256 mismatch"))}let mut bundle:Value=serde_json::from_slice(&bytes).map_err(err)?;
        for b in bundle["bindings"].as_array().ok_or_else(||err("bindings absent"))?.clone(){let k=b["input"].as_str().ok_or_else(||err("binding input absent"))?;let ptr=b["jsonPointer"].as_str().ok_or_else(||err("binding pointer absent"))?;let res=bundle["resources"].as_array_mut().ok_or_else(||err("resources absent"))?.iter_mut().find(|x|x["resourceId"]==b["resourceId"]).ok_or_else(||err("binding resource absent"))?;let dst=res["document"].pointer_mut(ptr).ok_or_else(||err("binding path absent"))?;if *dst!=b["expectedBase"]{return Err(err("binding expectedBase mismatch"))}*dst=json!(r.inputs.get(k).ok_or_else(||err("unknown binding input"))?);}
        for res in bundle["resources"].as_array().ok_or_else(||err("resources absent"))?{if res["ownership"]!="infra-managed"{return Err(err("unsupported foundation disposition"))}p.docs.push(res["document"].clone())}p.digest=hash(&serde_json::to_vec(&json!({"uid":p.target,"docs":p.docs})).map_err(err)?);
    }
    let pid=id();let out=json!({"planID":pid,"digest":p.digest,"targetUID":p.target,"profile":r.profile,"namespace":r.namespace,"resources":p.docs.len(),"tasks":p.full.as_ref().map(|f|f.units.len()).unwrap_or(p.docs.len()),"components":p.full.as_ref().map(|f|f.components.clone()).unwrap_or_else(||vec![json!({"id":"cilium","bundleSha256":SHA})]),"releaseMode":p.full.as_ref().map(|f|if f.local_only{"local-only"}else{"public"}).unwrap_or("public"),"precheck":{"tlsVerified":true,"nodeCount":facts.len(),"nodes":facts,"retention":preflight,"portmapVerified":false,"warning":"portmap is a separate host prerequisite; incomplete inventory is not full measurement readiness"}});
    {let mut jobs=a.jobs.lock().await;for j in jobs.values_mut(){if recoverable_job_status(&j.status)&&j.receipt["planDigest"]==p.digest&&j.receipt["targetUID"]==p.target{j.plan_id=pid.clone();save(&a,j).await.map_err(err)?;}}}a.plans.lock().await.insert(pid,p);Ok(Json(out))
}
async fn plan_customer(a:App,r:Request)->Result<Json<Value>,Err>{
    if !r.inputs.is_empty()||!r.settings.is_empty()||r.enrollment.is_some(){return Err(err("customer profile accepts only an explicit recipe, not default network settings/enrollment"))}
    let c=r.customer.as_ref().ok_or_else(||err("customer profile requires explicit customer recipe configuration"))?;
    let artifacts=r.customer_artifacts.as_ref().ok_or_else(||err("customer mode requires inline hash-locked artifacts; remote file paths are never opened"))?;
    let(client,server)=kube(&r.kubeconfig).map_err(err)?;let mut p=Plan{client,server,target:String::new(),docs:vec![],digest:String::new(),full:None,customer:None,enrollment:None};
    let ns=request(&p,reqwest::Method::GET,"/api/v1/namespaces/kube-system",None).await.map_err(err)?;p.target=ns["metadata"]["uid"].as_str().ok_or_else(||err("target UID absent"))?.into();
    cni_guard::verify_customer(&p).await.map_err(|e|err(format!("cniVerified=false: {e}")))?;
    let prepared=customer_recipe::prepare(&p,c,artifacts).await.map_err(err)?;p.docs=prepared.writes().map(|r|r.document.clone()).collect();let mut approval=json!({"targetUID":p.target,"recordUID":prepared.record_uid,"baselineRecipe":prepared.baseline_sha,"recipeSha256":prepared.sha,"profile":"customer"});if let Some(ids)=&prepared.write_ids{approval["writeIds"]=json!(ids);approval["catalogSha256"]=json!(prepared.catalog_sha);}p.digest=hash(&serde_json::to_vec(&approval).map_err(err)?);let proof=customer_recipe::check(&p,&prepared).await.map_err(err)?;p.customer=Some(prepared);let pid=id();let mut out=json!({"planID":pid,"digest":p.digest,"targetUID":p.target,"profile":"customer","cniVerified":true,"resources":p.docs.len(),"tasks":p.docs.len(),"precheck":proof,"verification":"not_run"});if let Some(ids)=&c.write_ids{out["writeIds"]=json!(ids);}
    {let mut jobs=a.jobs.lock().await;for j in jobs.values_mut(){if recoverable_job_status(&j.status)&&j.receipt["planDigest"]==p.digest&&j.receipt["targetUID"]==p.target{j.plan_id=pid.clone();save(&a,j).await.map_err(err)?;}}}a.plans.lock().await.insert(pid,p);Ok(Json(out))
}
fn node_facts(nodes:&Value)->Vec<Value>{nodes["items"].as_array().map(|items|items.iter().map(|n|json!({"name":n["metadata"]["name"],"uid":n["metadata"]["uid"],"internalIPs":n["status"]["addresses"].as_array().map(|a|a.iter().filter(|v|v["type"]=="InternalIP").map(|v|v["address"].clone()).collect::<Vec<_>>()).unwrap_or_default(),"podCIDRs":n["spec"]["podCIDRs"].as_array().cloned().unwrap_or_default(),"ready":n["status"]["conditions"].as_array().map(|c|c.iter().any(|v|v["type"]=="Ready"&&v["status"]=="True")).unwrap_or(false),"inventoryState":"Partial"})).collect()).unwrap_or_default()}
async fn capabilities()->Json<Value>{let schema=json!({"type":"object","properties":{},"required":[],"additionalProperties":false});let mut profiles=vec![json!({"id":"foundation","name":"Cilium foundation","available":true,"componentIds":["cilium"],"settingsSchema":schema,"releaseMode":"public"})];let mut error=None;if let Ok(Some(c))=profiles::load(){profiles.extend(c.capabilities());}else{for id in ["management","edge"]{profiles.push(json!({"id":id,"name":id,"available":false,"componentIds":[],"settingsSchema":schema,"releaseMode":"local-only","reason":"immutable component release is not configured"}));}if let Err(e)=profiles::load(){error=Some(e.to_string());}}Json(json!({"providers":["existing-cluster"],"customerMode":{"profile":"customer","available":true,"transports":["local-cli","inline-http"],"requiresExplicitRecipe":true,"requiresProductRecord":true,"guiSupported":false},"profiles":profiles,"releaseError":error,"limitations":["local-only catalogs are experiments, not public delivery","no default business Peer/Policy; observe-only Fabric","private identities are retained in customer cluster Secrets","apply and consumer verification are separate states"]}))}

fn cidr(s: &str) -> anyhow::Result<(u32, u32)> {
    let (ip, prefix) = s
        .split_once('/')
        .ok_or_else(|| anyhow::anyhow!("CIDR required"))?;
    let bits: u32 = prefix.parse()?;
    anyhow::ensure!(bits <= 32, "invalid CIDR prefix");
    let n = u32::from(ip.parse::<std::net::Ipv4Addr>()?);
    let mask = if bits == 0 {
        0
    } else {
        u32::MAX << (32 - bits)
    };
    anyhow::ensure!(n & mask == n, "CIDR must be canonical network");
    Ok((n, mask))
}
fn contains_cidr(parent: &str, child: &str) -> anyhow::Result<bool> {
    let (p, pm) = cidr(parent)?;
    let (c, cm) = cidr(child)?;
    Ok(cm >= pm && c & pm == p)
}
fn anyhow_input(i: &HashMap<String, String>) -> anyhow::Result<()> {
    anyhow::ensure!(i.len() == 5, "exactly five declared inputs required");
    for k in [
        "network.podCIDR",
        "network.serviceCIDR",
        "network.apiServerHost",
        "network.apiServerPort",
        "network.kubeProxyReplacement",
    ] {
        let v = i.get(k).ok_or_else(|| anyhow::anyhow!("missing {k}"))?;
        anyhow::ensure!(
            !v.is_empty()
                && v.chars()
                    .all(|c| c.is_ascii_alphanumeric() || "./:-".contains(c)),
            "invalid input {k}"
        );
    }
    let (p, pm) = cidr(&i["network.podCIDR"])?;
    let (s, sm) = cidr(&i["network.serviceCIDR"])?;
    anyhow::ensure!(p & sm != s && s & pm != p, "pod/service CIDRs overlap");
    let port: u16 = i["network.apiServerPort"].parse()?;
    anyhow::ensure!(port > 0, "API port invalid");
    anyhow::ensure!(
        i["network.kubeProxyReplacement"] == "false",
        "only kube-proxy coexistence supported"
    );
    Ok(())
}
async fn save(a: &App, j: &Job) -> anyhow::Result<()> {
    let b = serde_json::to_vec_pretty(j)?;
    let tmp = a.dir.join(format!("{}.tmp", j.job_id));
    let dest = a.dir.join(format!("{}.json", j.job_id));
    use std::io::Write;
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .truncate(true)
        .write(true)
        .open(&tmp)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        f.set_permissions(std::fs::Permissions::from_mode(0o600))?;
    }
    f.write_all(&b)?;
    f.sync_all()?;
    std::fs::rename(tmp, dest)?;
    std::fs::File::open(&a.dir)?.sync_all()?;
    Ok(())
}
async fn run(a:App,mut j:Job,p:Plan){
    let _active=ActiveJobGuard::new();
    if stopping(){j.status="interrupted".into();j.error=Some("installer stopping; checkpoint retained".into());let _=save(&a,&j).await;a.jobs.lock().await.insert(j.job_id.clone(),j);return;}
    j.status="running".into();
    let lease=cluster_lease::ClusterLease::acquire(p.client.clone(),&p.server,&p.target,&id()).await;
    let result=async {
        let lease=lease.as_ref().map_err(|e|anyhow::anyhow!("cluster writer coordination unavailable: {e}"))?;
        let uid=request(&p,reqwest::Method::GET,"/api/v1/namespaces/kube-system",None).await?;
        anyhow::ensure!(uid["metadata"]["uid"]==p.target,"target identity changed");
        if p.customer.is_some(){cni_guard::verify_customer(&p).await?;customer_recipe::execute(&a,&mut j,&p,lease).await?;return Ok(())}
        customer_recipe::guard_default(&p).await?;
        if p.full.is_some(){execution::execute(&a,&mut j,&p,lease).await?;return Ok(())}
        for(idx,doc)in p.docs.iter().enumerate().skip(j.completed){
            anyhow::ensure!(!stopping()&&lease.healthy(),"installer stopping or coordination lost; checkpoint retained");
            customer_recipe::guard_default(&p).await?;
            let path=path(&p,doc).await?;
            let existing=p.client.get(format!("{}{path}",p.server)).timeout(std::time::Duration::from_secs(10)).send().await?;
            if existing.status().is_success(){let v:Value=existing.json().await?;customer_recipe::reject_customer_marker(&v)?;anyhow::ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"]==p.target,"refusing to adopt preexisting foreign resource {path}");}
            else{anyhow::ensure!(existing.status()==reqwest::StatusCode::NOT_FOUND,"existing check failed {path}");}
            anyhow::ensure!(lease.healthy(),"coordination lost after preflight; refusing write");
            let mut d=doc.clone();d["metadata"]["annotations"]["infra.pillars.io/installation"]=json!(p.target);
            request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&d)).await?;
            anyhow::ensure!(lease.healthy(),"cluster coordination lost during apply; inspect persisted state before retry");
            j.completed=idx+1;j.receipt=json!({"targetUID":p.target,"planDigest":p.digest,"bundleSha256":SHA,"lastResource":path,"delivery":"applied","verification":"not_run"});
            save(&a,&j).await?;a.jobs.lock().await.insert(j.job_id.clone(),j.clone());
        }
        Ok::<(),anyhow::Error>(())
    }.await;
    if let Ok(lease)=lease{if let Err(e)=lease.release().await{j.receipt["coordinationWarning"]=json!(format!("conditional lease release failed: {e}"));}}
    if result.is_ok()&&p.full.as_ref().is_some_and(|f|!f.has_consumer_check()){j.receipt["verification"]=json!("workloads_ready");j.receipt["consumerTrafficVerified"]=json!(false);}
    match result{Ok(())=>{j.status=if p.full.is_some()&&j.receipt["verification"]=="consumer_passed"{"ready".into()}else{"applied".into()};j.receipt["delivery"]=json!("applied");},Err(e)=>{j.status=if stopping(){"interrupted".into()}else{"failed".into()};j.error=Some(e.to_string());}}
    let _=save(&a,&j).await;a.jobs.lock().await.insert(j.job_id.clone(),j);
}
async fn start(State(a): State<App>, Json(r): Json<Start>) -> Result<Json<Job>, Err> {
    let p = a
        .plans
        .lock()
        .await
        .get(&r.plan_id)
        .cloned()
        .ok_or_else(|| err("unknown plan; replan after restart"))?;
    if r.digest != p.digest {
        return Err(err("plan digest mismatch"));
    }
    let mut jobs = a.jobs.lock().await;
    if let Some(j) = jobs.values().find(|j| j.plan_id == r.plan_id) {
        return Ok(Json(j.clone()));
    }
    if jobs.values().any(|j| j.receipt["targetUID"] == p.target && (j.status == "queued" || j.status == "running")) {
        return Err(err("another job is active on this target"));
    }
    let j = Job {
        job_id: id(),
        status: "queued".into(),
        completed: 0,
        total: p.full.as_ref().map(|f|f.units.len()).unwrap_or(p.docs.len()),
        error: None,
        receipt: json!({"targetUID":p.target,"planDigest":p.digest,"verification":"not_run"}),
        plan_id: r.plan_id,
    };
    let mut j=j;
    if let Some(f)=&p.full{j.receipt["profile"]=json!(f.profile);j.receipt["namespace"]=json!(f.namespace);j.receipt["releaseDigest"]=json!(f.release_digest);j.receipt["artifacts"]=json!(f.components);j.receipt["verification"]=json!("not_run");}
    save(&a, &j).await.map_err(err)?;
    jobs.insert(j.job_id.clone(), j.clone());
    drop(jobs);
    tokio::spawn(run(a, j.clone(), p));
    Ok(Json(j))
}
async fn job(State(a): State<App>, Path(id): Path<String>) -> Result<Json<Job>, Err> {
    a.jobs
        .lock()
        .await
        .get(&id)
        .cloned()
        .map(Json)
        .ok_or_else(|| err("unknown job"))
}
async fn resume(State(a): State<App>, Path(id): Path<String>) -> Result<Json<Job>, Err> {
    let mut jobs = a.jobs.lock().await;
    let mut j = jobs.get(&id).cloned().ok_or_else(|| err("unknown job"))?;
    if j.status == "running" || j.status == "queued" {
        return Err(err("job active"));
    }
    if (j.status == "applied" || j.status == "ready") && j.completed == j.total { return Ok(Json(j)); }
    let p = a
        .plans
        .lock()
        .await
        .get(&j.plan_id)
        .cloned()
        .ok_or_else(|| err("credentials absent after restart; replan required"))?;
    j.error = None;
    j.status = "queued".into();
    jobs.insert(id, j.clone());
    drop(jobs);
    tokio::spawn(run(a, j.clone(), p));
    Ok(Json(j))
}
async fn verify(State(a): State<App>, Path(id): Path<String>) -> Result<Json<Job>, Err> {
    {let current=a.jobs.lock().await.get(&id).cloned().ok_or_else(||err("unknown job"))?;let cached=a.plans.lock().await.get(&current.plan_id).cloned();if let Some(p)=cached.filter(|p|p.customer.is_some()){if current.completed!=current.total||current.status!="applied"{return Err(err("customer delivery incomplete or active"))}let proof=customer_recipe::verify(&p).await.map_err(err)?;let mut j=current;j.receipt["verification"]=proof["state"].clone();j.receipt["customerEvidence"]=proof;j.receipt["consumerTrafficVerified"]=json!(false);save(&a,&j).await.map_err(err)?;a.jobs.lock().await.insert(id,j.clone());return Ok(Json(j));}}
    {let current=a.jobs.lock().await.get(&id).cloned().ok_or_else(||err("unknown job"))?;let full_plan=a.plans.lock().await.get(&current.plan_id).cloned();if full_plan.is_none(){return Err(err("credentials absent: replan unfinished work to resume; completed history requires a fresh approved reconciliation"))}if let Some(p)=full_plan.filter(|p|p.full.is_some()){
        if current.status=="queued"||current.status=="running"{return Ok(Json(current))}
        if current.completed!=current.total{return Err(err("complete delivery required before consumer verification"))}
        let f=p.full.as_ref().unwrap();let ready=execution::wait_checks(&p,&f.checks,None).await.map_err(err)?;let fresh=current.receipt["consumerEvidence"]["checkedAtEpoch"].as_i64().is_some_and(|t|time::OffsetDateTime::now_utc().unix_timestamp()-t<60)&&current.receipt["consumerEvidence"]["proofs"].as_array().is_some_and(|ps|ps.iter().any(|p|p["task"]=="hub-heartbeat"&&p["passed"]==true));
        if ready&&fresh&&current.receipt["verification"]=="consumer_passed"{return Ok(Json(current))}
        let mut j=current;if !ready{j.status="applied".into();j.receipt["verification"]=json!("pending");j.receipt["consumerTrafficVerified"]=json!(false);save(&a,&j).await.map_err(err)?;a.jobs.lock().await.insert(id,j.clone());return Ok(Json(j))}
        if !f.has_consumer_check(){j.status="applied".into();j.receipt["verification"]=json!("workloads_ready");j.receipt["consumerTrafficVerified"]=json!(false);save(&a,&j).await.map_err(err)?;a.jobs.lock().await.insert(id,j.clone());return Ok(Json(j))}
        j.completed=j.total.saturating_sub(1);j.status="queued".into();j.receipt["verification"]=json!("pending");j.receipt["consumerTrafficVerified"]=json!(false);save(&a,&j).await.map_err(err)?;a.jobs.lock().await.insert(id,j.clone());tokio::spawn(run(a,j.clone(),p));return Ok(Json(j));
    }}

    let mut j = a
        .jobs
        .lock()
        .await
        .get(&id)
        .cloned()
        .ok_or_else(|| err("unknown job"))?;
    if j.completed != j.total || j.status != "applied" {
        return Err(err("delivery incomplete or active"));
    }
    let p = a
        .plans
        .lock()
        .await
        .get(&j.plan_id)
        .cloned()
        .ok_or_else(|| err("replan with credentials required"))?;
    let uid = request(
        &p,
        reqwest::Method::GET,
        "/api/v1/namespaces/kube-system",
        None,
    )
    .await
    .map_err(err)?;
    if uid["metadata"]["uid"] != p.target {
        return Err(err("target identity changed"));
    }
    let ds = request(
        &p,
        reqwest::Method::GET,
        "/apis/apps/v1/namespaces/kube-system/daemonsets/cilium",
        None,
    )
    .await
    .map_err(err)?;
    let dep = request(
        &p,
        reqwest::Method::GET,
        "/apis/apps/v1/namespaces/kube-system/deployments/cilium-operator",
        None,
    )
    .await
    .map_err(err)?;
    let ready = ds["status"]["desiredNumberScheduled"].as_u64().unwrap_or(0) > 0
        && ds["status"]["numberReady"] == ds["status"]["desiredNumberScheduled"]
        && ds["status"]["updatedNumberScheduled"] == ds["status"]["desiredNumberScheduled"]
        && ds["status"]["observedGeneration"].as_u64().unwrap_or(0) >= ds["metadata"]["generation"].as_u64().unwrap_or(1)
        && dep["status"]["observedGeneration"].as_u64().unwrap_or(0) >= dep["metadata"]["generation"].as_u64().unwrap_or(1)
        && dep["status"]["availableReplicas"].as_u64().unwrap_or(0) >= dep["spec"]["replicas"].as_u64().unwrap_or(1)
        && dep["status"]["updatedReplicas"].as_u64().unwrap_or(0) >= dep["spec"]["replicas"].as_u64().unwrap_or(1);
    j.receipt["verification"] = json!(if ready { "workloads_ready" } else { "pending" });
    j.receipt["consumerTrafficVerified"] = json!(false);
    j.receipt["daemonSetStatus"] = ds["status"].clone();
    j.receipt["operatorStatus"] = dep["status"].clone();
    save(&a, &j).await.map_err(err)?;
    a.jobs.lock().await.insert(id, j.clone());
    Ok(Json(j))
}
async fn app_state(dir:PathBuf) -> anyhow::Result<App> {
    std::fs::create_dir_all(&dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    }
    let writer_lock=state_lock::StateLock::acquire(&dir)?;
    let mut jobs = HashMap::new();
    for f in std::fs::read_dir(&dir)? {
        let p = f?.path();
        if p.extension().and_then(|x| x.to_str()) == Some("json") {
            let mut j: Job = serde_json::from_slice(&std::fs::read(p)?)?;
            if j.status == "running" || j.status == "queued" {
                j.status = "interrupted".into()
            }
            jobs.insert(j.job_id.clone(), j);
        }
    }
    let a = App {
        dir,
        plans: Arc::new(Mutex::new(HashMap::new())),
        jobs: Arc::new(Mutex::new(jobs)),
        _writer_lock:Arc::new(writer_lock),
    };
    Ok(a)
}
async fn forget_plan(State(a):State<App>,Path(id):Path<String>)->Json<Value>{
    let removed=a.plans.lock().await.remove(&id).is_some();
    Json(json!({"removed":removed,"credentialsReleased":removed}))
}
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let stop=Arc::new(tokio::sync::Notify::new());let notifier=stop.clone();tokio::spawn(async move{stop_signal().await;STOPPING.store(true,std::sync::atomic::Ordering::SeqCst);notifier.notify_one();});
    match async_cli::run_if_requested().await {
        Ok(true) => { drain_jobs().await; return Ok(()); },
        Ok(false) => {},
        Err(e) => { if stopping() { drain_jobs().await; } return Err(e); }
    }
    match cli::run_if_requested().await{Ok(true)=>{drain_jobs().await;return Ok(())},Ok(false)=>{},Err(e)=>{if stopping(){drain_jobs().await;}return Err(e)}}
    let a=app_state(PathBuf::from(std::env::var("PILLARS_STATE_DIR").unwrap_or("./state".into()))).await?;
    let security=local_security::LocalSecurity::new(&std::env::var("PILLARS_UI_ORIGINS").unwrap_or("http://127.0.0.1:17900,http://localhost:17900".into()))?;

    let active_jobs=a.jobs.clone();let state_claim=a._writer_lock.clone();
    let app=Router::new().route("/openapi.json",get(||async{([("content-type","application/json")],include_str!("../openapi.json"))})).route("/",get(||async{axum::response::Html(include_str!("../ui/index.html"))})).route("/assets/app.js",get(||async{([("content-type","application/javascript")],include_str!("../ui/assets/app.js"))})).route("/assets/styles.css",get(||async{([("content-type","text/css")],include_str!("../ui/assets/styles.css"))})).route("/healthz",get(||async{Json(json!({"status":"ok"}))})).route("/v1/capabilities",get(capabilities)).route("/v1/plans",post(plan)).route("/v1/plans/{id}",axum::routing::delete(forget_plan)).route("/v1/jobs",post(start)).route("/v1/jobs/{id}",get(job)).route("/v1/jobs/{id}/resume",post(resume)).route("/v1/jobs/{id}/verify",post(verify)).layer(axum::extract::DefaultBodyLimit::max(1024*1024)).with_state(a).merge(Router::new().route("/v1/session",post(local_security::session)).with_state(security.clone())).layer(axum::middleware::from_fn_with_state(security,local_security::guard));
    let listen = std::env::var("PILLARS_LISTEN").unwrap_or("127.0.0.1:17900".into());
    axum::serve(tokio::net::TcpListener::bind(listen).await?, app).with_graceful_shutdown(async move{if !stopping(){stop.notified().await;}}).await?;
    while active_jobs.lock().await.values().any(|j|j.status=="running"||j.status=="queued"){tokio::time::sleep(std::time::Duration::from_millis(50)).await;}
    drop(state_claim);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_unfinished_jobs_recover_into_fresh_plans(){
        for status in ["queued","running","failed","interrupted"]{assert!(recoverable_job_status(status));}
        for status in ["ready","applied","unknown"]{assert!(!recoverable_job_status(status));}
    }
    #[tokio::test]
    async fn repeated_start_of_same_plan_remains_idempotent_after_success(){
        let dir=std::env::temp_dir().join(format!("pillars-start-test-{}",id()));let a=app_state(dir.clone()).await.unwrap();
        let p=Plan{client:reqwest::Client::new(),server:"https://127.0.0.1:9".into(),target:"target".into(),docs:vec![],digest:"digest".into(),full:None,customer:None,enrollment:None};
        a.plans.lock().await.insert("same-plan".into(),p);
        let j=Job{job_id:"history".into(),plan_id:"same-plan".into(),status:"ready".into(),completed:1,total:1,error:None,receipt:json!({"targetUID":"target","planDigest":"digest"})};a.jobs.lock().await.insert(j.job_id.clone(),j);
        for _ in 0..2{let result=start(State(a.clone()),Json(Start{plan_id:"same-plan".into(),digest:"digest".into()})).await.unwrap().0;assert_eq!(result.job_id,"history");assert_eq!(result.status,"ready");}
        assert_eq!(a.jobs.lock().await.len(),1);a.plans.lock().await.clear();let resumed=resume(State(a.clone()),Path("history".into())).await.unwrap().0;assert_eq!(resumed.status,"ready");let missing=verify(State(a.clone()),Path("history".into())).await.err().expect("historical verification must require fresh credentials");assert!(missing.1.0["error"].as_str().unwrap().contains("fresh approved reconciliation"));drop(a);std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    fn checks_cidr_containment() {
        assert!(contains_cidr("10.82.0.0/16", "10.82.1.0/24").unwrap());
        assert!(!contains_cidr("10.82.0.0/16", "10.82.0.0/15").unwrap());
        assert!(cidr("10.82.1.0/16").is_err());
    }
    #[test]
    fn rejects_missing_context() {
        assert!(kube("{}").is_err());
    }
    #[test]
    fn rejects_insecure_tls() {
        let s = r#"current-context: t
contexts: [{name: t, context: {cluster: t, user: t}}]
clusters: [{name: t, cluster: {server: 'https://127.0.0.1', insecure-skip-tls-verify: true}}]
"#;
        assert!(kube(s).unwrap_err().to_string().contains("insecure"));
    }
    #[test]
    fn rejects_kpr_and_unknown_inputs() {
        let mut i = HashMap::from([
            ("network.podCIDR".into(), "10.82.0.0/16".into()),
            ("network.serviceCIDR".into(), "10.83.0.0/16".into()),
            ("network.apiServerHost".into(), "127.0.0.1".into()),
            ("network.apiServerPort".into(), "6443".into()),
            ("network.kubeProxyReplacement".into(), "false".into()),
        ]);
        assert!(anyhow_input(&i).is_ok());
        i.insert("network.kubeProxyReplacement".into(), "true".into());
        assert!(anyhow_input(&i).is_err());
        i.insert("unknown".into(), "x".into());
        assert!(anyhow_input(&i).is_err());
    }
}

#[cfg(test)]mod customer_discovery_tests{#[tokio::test]async fn explicit_customer_mode_is_discoverable_without_claiming_gui(){let axum::Json(v)=super::capabilities().await;assert_eq!(v["customerMode"]["profile"],"customer");assert_eq!(v["customerMode"]["requiresExplicitRecipe"],true);assert_eq!(v["customerMode"]["guiSupported"],false);}}
