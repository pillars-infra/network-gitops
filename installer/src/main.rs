use axum::{
    extract::{Path, State},
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use base64::Engine;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::HashMap, path::PathBuf, sync::Arc};
use tokio::sync::Mutex;
const LOCK:&str="https://github.com/pillars-infra/network-gitops/releases/download/infra-component-v0.1.0-candidate.1/cilium.bundle.json";
const SHA: &str = "ffd004f6405d1d9b63b8e488d86d7eb44769f92d47c3c8df8069d8918a3ee155";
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
}
#[derive(Deserialize)]
struct Request {
    kubeconfig: String,
    inputs: HashMap<String, String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Start {
    #[serde(rename = "planID")]
    plan_id: String,
    digest: String,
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
    let mut r = p.client.request(method, format!("{}{}", p.server, path));
    if let Some(b) = body {
        r = r
            .header("Content-Type", "application/apply-patch+yaml")
            .json(b)
    }
    let resp = r.send().await?;
    let code = resp.status();
    let txt = resp.text().await?;
    anyhow::ensure!(
        code.is_success(),
        "Kubernetes {} {}: {}",
        path,
        code,
        txt.chars().take(700).collect::<String>()
    );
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
    let mut b = reqwest::Client::builder()
        .https_only(true)
        .timeout(std::time::Duration::from_secs(60))
        .add_root_certificate(reqwest::Certificate::from_pem(&ca)?);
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
async fn plan(State(a): State<App>, Json(r): Json<Request>) -> Result<Json<Value>, Err> {
    if a.plans.lock().await.len() >= 16 { return Err(err("plan capacity reached; restart to clear credential cache")); }
    let (client, server) = kube(&r.kubeconfig).map_err(err)?;
    let mut p = Plan {
        client,
        server,
        target: String::new(),
        docs: vec![],
        digest: String::new(),
    };
    let ns = request(
        &p,
        reqwest::Method::GET,
        "/api/v1/namespaces/kube-system",
        None,
    )
    .await
    .map_err(err)?;
    p.target = ns["metadata"]["uid"]
        .as_str()
        .ok_or_else(|| err("target UID missing"))?
        .to_string();
    let nodes = request(&p, reqwest::Method::GET, "/api/v1/nodes", None)
        .await
        .map_err(err)?;
    let _bindings = [
        ("network.podCIDR", "__PILLARS_POD_CIDR__"),
        ("network.serviceCIDR", "__PILLARS_SERVICE_CIDR__"),
        ("network.apiServerHost", "__PILLARS_API_HOST__"),
        ("network.apiServerPort", "__PILLARS_API_PORT__"),
        (
            "network.kubeProxyReplacement",
            "__PILLARS_KUBE_PROXY_REPLACEMENT__",
        ),
    ];
    anyhow_input(&r.inputs).map_err(err)?;
    for n in nodes["items"]
        .as_array()
        .ok_or_else(|| err("node list absent"))?
    {
        if let Some(c) = n["spec"]["podCIDR"].as_str() {
            if !contains_cidr(&r.inputs["network.podCIDR"], c).map_err(err)? {
                return Err(err("node pod CIDR differs from input"));
            }
        }
    }
    let bytes = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(60))
        .build()
        .map_err(err)?
        .get(LOCK)
        .send()
        .await
        .map_err(err)?
        .error_for_status()
        .map_err(err)?
        .bytes()
        .await
        .map_err(err)?;
    if hash(&bytes) != SHA {
        return Err(err("bundle SHA256 mismatch"));
    }
    let mut bundle: Value = serde_json::from_slice(&bytes).map_err(err)?;
    let bs = bundle["bindings"]
        .as_array()
        .ok_or_else(|| err("bindings missing"))?
        .clone();
    for b in bs {
        let k = b["input"]
            .as_str()
            .ok_or_else(|| err("binding input missing"))?;
        let ptr = b["jsonPointer"]
            .as_str()
            .ok_or_else(|| err("binding pointer missing"))?;
        let rs = bundle["resources"]
            .as_array_mut()
            .ok_or_else(|| err("resources missing"))?;
        let res = rs
            .iter_mut()
            .find(|x| x["resourceId"] == b["resourceId"])
            .ok_or_else(|| err("binding resource absent"))?;
        let dst = res["document"]
            .pointer_mut(ptr)
            .ok_or_else(|| err("binding pointer absent"))?;
        if *dst != b["expectedBase"] {
            return Err(err("binding expected base mismatch"));
        }
        *dst = json!(r
            .inputs
            .get(k)
            .ok_or_else(|| err("undeclared binding input"))?);
    }
    for res in bundle["resources"]
        .as_array()
        .ok_or_else(|| err("bundle resources absent"))?
    {
        if res["ownership"] != "infra-managed" {
            return Err(err("unsupported ownership disposition"));
        }
        p.docs.push(res["document"].clone())
    }
    p.digest = hash(&serde_json::to_vec(&json!({"uid":p.target,"docs":p.docs})).map_err(err)?);
    let pid = id();
    let out = json!({"planID":pid,"digest":p.digest,"targetUID":p.target,"resources":p.docs.len(),"precheck":{"tlsVerified":true,"nodeCount":nodes["items"].as_array().map(Vec::len),"portmapVerified":false,"warning":"portmap prerequisite and runtime health must be verified separately"}});
    {
        let mut js = a.jobs.lock().await;
        for j in js.values_mut() {
            if j.receipt["planDigest"] == p.digest && j.receipt["targetUID"] == p.target {
                j.plan_id = pid.clone();
                save(&a, j).await.map_err(err)?;
            }
        }
    }
    a.plans.lock().await.insert(pid, p);
    Ok(Json(out))
}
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
async fn run(a: App, mut j: Job, p: Plan) {
    j.status = "running".into();
    let result=async{let uid=request(&p,reqwest::Method::GET,"/api/v1/namespaces/kube-system",None).await?;anyhow::ensure!(uid["metadata"]["uid"]==p.target,"target identity changed");for (idx,doc) in p.docs.iter().enumerate().skip(j.completed){let path=path(&p,doc).await?;let existing=p.client.get(format!("{}{path}",p.server)).send().await?;if existing.status().is_success(){let v:Value=existing.json().await?;anyhow::ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"]==p.target,"refusing to adopt preexisting foreign resource {path}");}else{anyhow::ensure!(existing.status()==reqwest::StatusCode::NOT_FOUND,"existing check failed {path}");}let mut d=doc.clone();d["metadata"]["annotations"]["infra.pillars.io/installation"]=json!(p.target);request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&d)).await?;j.completed=idx+1;j.receipt=json!({"targetUID":p.target,"planDigest":p.digest,"bundleSha256":SHA,"lastResource":path,"delivery":"applied","verification":"not_run"});save(&a,&j).await?;a.jobs.lock().await.insert(j.job_id.clone(),j.clone());}Ok::<(),anyhow::Error>(())}.await;
    match result {
        Ok(()) => j.status = "applied".into(),
        Err(e) => {
            j.status = "failed".into();
            j.error = Some(e.to_string())
        }
    }
    let _ = save(&a, &j).await;
    a.jobs.lock().await.insert(j.job_id.clone(), j);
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
        total: p.docs.len(),
        error: None,
        receipt: json!({"targetUID":p.target,"planDigest":p.digest,"verification":"not_run"}),
        plan_id: r.plan_id,
    };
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
    if j.status == "applied" && j.completed == j.total { return Ok(Json(j)); }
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
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let dir = PathBuf::from(std::env::var("PILLARS_STATE_DIR").unwrap_or("./state".into()));
    std::fs::create_dir_all(&dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    }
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
    };
    let app=Router::new().route("/",get(||async{axum::response::Html(include_str!("../ui/index.html"))})).route("/assets/app.js",get(||async{([("content-type","application/javascript")],include_str!("../ui/assets/app.js"))})).route("/assets/styles.css",get(||async{([("content-type","text/css")],include_str!("../ui/assets/styles.css"))})).route("/healthz",get(||async{Json(json!({"status":"ok"}))})).route("/v1/capabilities",get(||async{Json(json!({"providers":["existing-cluster"],"profiles":["foundation"],"limitations":["Cilium candidate only; no SSH provisioning or uninstall","credentials remain in memory; restart requires identical replan before resume","apply completion is not runtime acceptance","portmap requires separate host precheck"]}))})).route("/v1/plans",post(plan)).route("/v1/jobs",post(start)).route("/v1/jobs/{id}",get(job)).route("/v1/jobs/{id}/resume",post(resume)).route("/v1/jobs/{id}/verify",post(verify)).layer(axum::extract::DefaultBodyLimit::max(1024*1024)).with_state(a);
    let listen = std::env::var("PILLARS_LISTEN").unwrap_or("127.0.0.1:17900".into());
    axum::serve(tokio::net::TcpListener::bind(listen).await?, app).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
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
