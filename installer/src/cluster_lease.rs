//! Advisory Kubernetes coordination for independent local state directories.
use anyhow::{Context, Result};
use reqwest::{Client, Method, StatusCode};
use serde_json::{json, Value};
use std::sync::{Arc, Mutex, atomic::{AtomicBool, Ordering}};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const COLLECTION: &str = "/apis/coordination.k8s.io/v1/namespaces/kube-system/leases";
const NAME: &str = "pillars-infra-installer";
const TTL: u64 = 45;
const TARGET: &str = "infra.pillars.io/target-uid";
const RENEWED: &str = "infra.pillars.io/renewed-unix-ms";

fn millis() -> Result<u64> { Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis().try_into()?) }
fn timestamp(ms: u64) -> String {
    // Gregorian conversion from Unix days. No timezone or process locale dependency.
    let seconds = ms / 1000;
    let z = (seconds / 86400) as i64 + 719468;
    let era = z / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let mut year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = mp + if mp < 10 { 3 } else { -9 };
    year += i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{:06}Z", seconds % 86400 / 3600, seconds % 3600 / 60, seconds % 60, ms % 1000 * 1000)
}
async fn call(client: &Client, server: &str, method: Method, path: &str, body: Option<&Value>) -> Result<(StatusCode, Value)> {
    let mut req = client.request(method, format!("{}{path}", server.trim_end_matches('/'))).timeout(Duration::from_secs(5));
    if let Some(v) = body { req = req.json(v); }
    let response = req.send().await?;
    let status = response.status();
    // Do not echo API error bodies: callers may use credentials with broader permissions.
    let value = response.json().await.context("invalid Kubernetes lease response")?;
    Ok((status, value))
}
fn owned(v: &Value, target: &str) -> Result<()> {
    anyhow::ensure!(v["metadata"]["annotations"][TARGET] == target, "foreign cluster lease ownership; refusing adoption");
    anyhow::ensure!(v["metadata"]["uid"].is_string() && v["metadata"]["resourceVersion"].is_string(), "lease lacks UID/resourceVersion");
    Ok(())
}
fn renew_fields(v: &mut Value, holder: &str, now: u64) {
    v["spec"]["holderIdentity"] = json!(holder);
    v["spec"]["leaseDurationSeconds"] = json!(TTL);
    v["spec"]["renewTime"] = json!(timestamp(now));
    v["metadata"]["annotations"][RENEWED] = json!(now.to_string());
}

pub struct ClusterLease {
    client: Client,
    server: String,
    document: Arc<tokio::sync::Mutex<Value>>,
    alive: Arc<AtomicBool>,
    success: Arc<Mutex<Instant>>,
    task: Option<tokio::task::JoinHandle<()>>,
}

impl ClusterLease {
    pub async fn acquire(client: Client, server: &str, target_uid: &str, holder: &str) -> Result<Self> {
        acquire(client, server, target_uid, holder).await
    }
    /// True only with a recent confirmed renewal. Check before every bounded write.
    pub fn healthy(&self) -> bool {
        self.alive.load(Ordering::SeqCst) && self.success.lock().map(|i| i.elapsed() < Duration::from_secs(20)).unwrap_or(false)
    }
    pub async fn release(mut self) -> Result<()> {
        self.alive.store(false, Ordering::SeqCst);
        if let Some(t) = self.task.take() { t.abort(); let _ = t.await; }
        let v = self.document.lock().await.clone();
        let body = json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":v["metadata"]["uid"],"resourceVersion":v["metadata"]["resourceVersion"]}});
        let (status, _) = call(&self.client, &self.server, Method::DELETE, &format!("{COLLECTION}/{NAME}"), Some(&body)).await?;
        anyhow::ensure!(status.is_success() || status == StatusCode::NOT_FOUND, "conditional lease release rejected: {status}");
        Ok(())
    }
}
impl Drop for ClusterLease {
    fn drop(&mut self) {
        self.alive.store(false, Ordering::SeqCst);
        if let Some(t) = self.task.take() { t.abort(); }
        // Abrupt exit deliberately leaves the Lease to expire; no unfenced deletion.
    }
}

pub async fn acquire(client: Client, server: &str, target_uid: &str, holder: &str) -> Result<ClusterLease> {
    anyhow::ensure!(!holder.is_empty() && holder.len() <= 128 && !target_uid.is_empty(), "invalid lease identity");
    let (status, ns) = call(&client, server, Method::GET, "/api/v1/namespaces/kube-system", None).await?;
    anyhow::ensure!(status.is_success() && ns["metadata"]["uid"] == target_uid, "lease target identity changed");
    let path = format!("{COLLECTION}/{NAME}");
    let (status, mut v) = call(&client, server, Method::GET, &path, None).await?;
    let now = millis()?;
    let create = status == StatusCode::NOT_FOUND;
    if create {
        v = json!({"apiVersion":"coordination.k8s.io/v1","kind":"Lease","metadata":{"name":NAME,"namespace":"kube-system","annotations":{}},"spec":{"acquireTime":timestamp(now),"leaseTransitions":0}});
        v["metadata"]["annotations"][TARGET] = json!(target_uid);
    } else {
        anyhow::ensure!(status.is_success(), "cannot read cluster lease: {status}");
        owned(&v, target_uid)?;
        let renewed: u64 = v["metadata"]["annotations"][RENEWED].as_str().context("lease renewal timestamp absent; manual owner review required")?.parse()?;
        let duration = v["spec"]["leaseDurationSeconds"].as_u64().context("lease duration absent")?;
        anyhow::ensure!(duration == TTL, "unexpected lease protocol duration");
        // Extra skew allowance is conservative; future clock values never unlock early.
        anyhow::ensure!(now > renewed.saturating_add((duration + 15) * 1000), "another installer holds the cluster lease; retry after expiry");
        v["spec"]["leaseTransitions"] = json!(v["spec"]["leaseTransitions"].as_u64().unwrap_or(0).saturating_add(1));
        v["spec"]["acquireTime"] = json!(timestamp(now));
    }
    renew_fields(&mut v, holder, now);
    let (status, v) = call(&client, server, if create { Method::POST } else { Method::PUT }, if create { COLLECTION } else { &path }, Some(&v)).await?;
    anyhow::ensure!(status.is_success(), "cluster lease compare-and-swap rejected: {status}");
    owned(&v, target_uid)?;
    anyhow::ensure!(v["spec"]["holderIdentity"] == holder, "lease holder mismatch");
    let uid = v["metadata"]["uid"].clone();
    let doc = Arc::new(tokio::sync::Mutex::new(v));
    let alive = Arc::new(AtomicBool::new(true));
    let success = Arc::new(Mutex::new(Instant::now()));
    let (c, s, d, a, ok, h, target) = (client.clone(), server.to_string(), doc.clone(), alive.clone(), success.clone(), holder.to_string(), target_uid.to_string());
    let task = tokio::spawn(async move {
        loop {
            tokio::time::sleep(Duration::from_secs(10)).await;
            if !a.load(Ordering::SeqCst) { return; }
            let result = async {
                let mut v = d.lock().await;
                let now = millis()?;
                renew_fields(&mut v, &h, now);
                let (status, next) = call(&c, &s, Method::PUT, &format!("{COLLECTION}/{NAME}"), Some(&v)).await?;
                anyhow::ensure!(status.is_success(), "lease renewal rejected");
                owned(&next, &target)?;
                anyhow::ensure!(next["metadata"]["uid"] == uid && next["spec"]["holderIdentity"] == h, "lease was replaced");
                *v = next;
                *ok.lock().map_err(|_| anyhow::anyhow!("lease clock unavailable"))? = Instant::now();
                Ok::<(), anyhow::Error>(())
            }.await;
            if result.is_err() { a.store(false, Ordering::SeqCst); return; }
        }
    });
    Ok(ClusterLease { client, server: server.to_string(), document: doc, alive, success, task: Some(task) })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn timestamps_are_utc_microtimes() {
        assert_eq!(timestamp(0), "1970-01-01T00:00:00.000000Z");
        assert_eq!(timestamp(1709251200123), "2024-03-01T00:00:00.123000Z");
    }
    #[tokio::test]
    #[ignore = "requires an explicitly guarded disposable Kubernetes cluster"]
    async fn actual_disposable_cluster_coordination() -> Result<()> {
        let file = std::env::var("PILLARS_LEASE_TEST_KUBECONFIG").context("explicit disposable kubeconfig required")?;
        anyhow::ensure!(std::env::var("PILLARS_LEASE_TEST_ALLOW")? == "pillars-infra-acceptance", "explicit disposable test guard required");
        let target = std::env::var("PILLARS_LEASE_TEST_TARGET_UID")?;
        let (client, server) = crate::kube(&std::fs::read_to_string(file)?)?;
        let (status, nodes) = call(&client, &server, Method::GET, "/api/v1/nodes", None).await?;
        anyhow::ensure!(status.is_success() && nodes["items"].as_array().is_some_and(|n| n.len() == 1 && n[0]["metadata"]["name"] == "pillars-infra-acceptance-control-plane"), "not the disposable cluster");
        let path = format!("{COLLECTION}/{NAME}");
        let (status, _) = call(&client, &server, Method::GET, &path, None).await?;
        anyhow::ensure!(status == StatusCode::NOT_FOUND, "fixture lease already exists; do not disrupt another installer");
        let first = acquire(client.clone(), &server, &target, &uuid::Uuid::new_v4().to_string()).await?;
        let rv = first.document.lock().await["metadata"]["resourceVersion"].clone();
        assert!(acquire(client.clone(), &server, &target, "competitor").await.is_err());
        tokio::time::sleep(Duration::from_secs(11)).await;
        assert!(first.healthy());
        assert_ne!(first.document.lock().await["metadata"]["resourceVersion"], rv);
        first.release().await?;

        // Only create and delete fixture UIDs obtained by this test.
        let now = millis()?;
        let mut fixture = json!({"apiVersion":"coordination.k8s.io/v1","kind":"Lease","metadata":{"name":NAME,"namespace":"kube-system","annotations":{}},"spec":{"holderIdentity":"old-fixture","leaseDurationSeconds":TTL,"leaseTransitions":0,"renewTime":timestamp(now-61000)}});
        fixture["metadata"]["annotations"][TARGET] = json!("foreign-fixture");
        fixture["metadata"]["annotations"][RENEWED] = json!((now-61000).to_string());
        let (status, foreign) = call(&client, &server, Method::POST, COLLECTION, Some(&fixture)).await?;
        anyhow::ensure!(status.is_success(), "fixture creation failed");
        assert!(acquire(client.clone(), &server, &target, "candidate").await.is_err());
        let mut expired = foreign.clone();
        expired["metadata"]["annotations"][TARGET] = json!(target);
        let (status, expired) = call(&client, &server, Method::PUT, &path, Some(&expired)).await?;
        anyhow::ensure!(status.is_success(), "fixture owner update failed");
        let next = acquire(client.clone(), &server, &target, "fresh-fixture").await?;
        assert_eq!(next.document.lock().await["metadata"]["uid"], expired["metadata"]["uid"]);
        assert_eq!(next.document.lock().await["spec"]["leaseTransitions"], 1);
        next.release().await?;

        let lost = acquire(client.clone(), &server, &target, "renew-failure-fixture").await?;
        let mut replacement = lost.document.lock().await.clone();
        replacement["spec"]["holderIdentity"] = json!("external-fixture");
        let (status, replacement) = call(&client, &server, Method::PUT, &path, Some(&replacement)).await?;
        anyhow::ensure!(status.is_success(), "fixture replacement failed");
        tokio::time::sleep(Duration::from_secs(11)).await;
        assert!(!lost.healthy());
        assert!(lost.release().await.is_err()); // stale RV must not delete the new holder.
        let body = json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":replacement["metadata"]["uid"],"resourceVersion":replacement["metadata"]["resourceVersion"]}});
        let (status, _) = call(&client, &server, Method::DELETE, &path, Some(&body)).await?;
        anyhow::ensure!(status.is_success(), "fixture cleanup failed");
        Ok(())
    }
}
