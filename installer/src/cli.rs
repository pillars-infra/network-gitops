//! Local CLI calls the same engine as the UI, without an HTTP listener.
use anyhow::{bail, Context, Result};
use axum::{extract::{Path, State}, Json};
use serde_json::{json, Value};
use std::{path::PathBuf, time::{Duration, Instant}};

fn engine_error(e: crate::Err) -> anyhow::Error {
    anyhow::anyhow!("engine {}: {}", e.0, e.1.0)
}

fn receipt(path: &std::path::Path, value: &Value) -> Result<()> {
    use std::{fs::OpenOptions, io::Write, os::unix::fs::OpenOptionsExt};
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(std::path::Path::new("."));
    let tmp = parent.join(format!(".pillars-receipt-{}", uuid::Uuid::new_v4()));
    let result = (|| -> Result<()> {
        let mut f = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp)?;
        serde_json::to_writer_pretty(&mut f, value)?;
        f.write_all(b"\n")?;
        f.sync_all()?;
        std::fs::rename(&tmp, path)?;
        std::fs::File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err() { let _ = std::fs::remove_file(tmp); }
    result
}

// Delivery success is distinct from cluster-wide workload readiness. Keep the
// actual verification receipt (including pending and unverified traffic) intact.
fn customer_delivery_committed(status: &str, receipt: &Value) -> bool {
    status == "applied"
        && receipt["profile"] == "customer"
        && receipt["delivery"] == "applied"
        && receipt["recordCommitted"] == true
}

pub async fn run_if_requested() -> Result<bool> {
    run(std::env::args().skip(1).collect(), None).await
}

pub(crate) async fn run(arguments: Vec<String>, credential: Option<String>) -> Result<bool> {
    let mut args = arguments.into_iter();
    let Some(command) = args.next() else { return Ok(false) };
    if command == "--version" {
        println!("pillars-installer {}", env!("CARGO_PKG_VERSION"));
        return Ok(true);
    }
    if command == "serve" { if args.next().is_some() { bail!("serve accepts no arguments") } return Ok(false) }
    if command == "--help" || command == "help" {
        println!("pillars-installer [serve]\npillars-installer install-start --config FILE --state-dir PRIVATE_DIR --request-id UUID --approve --expect-digest SHA256 --credential-stdin [--timeout SECONDS]\npillars-installer job-status --state-dir PRIVATE_DIR --job-ref UUID\npillars-installer plan|install --kubeconfig FILE --config JSON_FILE --state-dir PRIVATE_DIR [--receipt FILE] [--approve] [--expect-digest SHA256] [--timeout SECONDS]\nexport-connections --kubeconfig FILE --config JSON_FILE --state-dir PRIVATE_DIR --output-dir NEW_PRIVATE_DIR --endpoint edgectl=https://HOST:PORT --endpoint fabricctl=https://HOST:PORT --endpoint among=https://HOST:PORT\nuninstall-plan --kubeconfig FILE --config JSON_FILE --state-dir PRIVATE_DIR [--receipt PLAN_FILE]\nuninstall-execute --kubeconfig FILE --config JSON_FILE --state-dir PRIVATE_DIR --plan-file PLAN_FILE --expect-digest REVIEWED_SHA256 --approve\nRetained uninstall removes only the reviewed owner-UID runtime graph, keeps foundation/data, and stops on unplanned runtime.\nplan never applies resources. install requires --approve. api-identities-plan|api-identities-init --identity-request-file JSON_ARRAY require explicit customer configuration; init also requires --approve --expect-digest. Configuration contains inputs and supported profile settings; profile=customer requires explicit customer recipe/record/SHA locks (see CUSTOMER.md). Credentials are read locally and never written to receipts. Restart recovery requires the same configuration and credentials.");
        return Ok(true);
    }
    if !["plan", "install", "export-connections", "issue-enrollment", "uninstall-plan", "uninstall-execute", "api-identities-plan", "api-identities-init"].contains(&command.as_str()) { bail!("unknown command: {command}") }
    let (mut kubeconfig, mut config, mut state, mut out) = (None, None, None, None);
    let mut approved = false;
    let mut expected_digest: Option<String> = None;
    let mut connection_dir: Option<PathBuf> = None;
    let mut endpoints = std::collections::HashMap::new();
    let mut enrollment_file: Option<PathBuf> = None;
    let mut hub_endpoint: Option<String> = None;
    let mut uninstall_file: Option<PathBuf> = None;
    let mut identity_file: Option<PathBuf> = None;
    let mut timeout = 600u64;
    while let Some(flag) = args.next() {
        match flag.as_str() {
            "--approve" => approved = true,
            "--kubeconfig" | "--config" | "--state-dir" | "--receipt" | "--timeout" | "--expect-digest" | "--output-dir" | "--endpoint" | "--output-file" | "--hub-endpoint" | "--plan-file" | "--identity-request-file" => {
                let value = args.next().with_context(|| format!("{flag} requires a value"))?;
                match flag.as_str() {
                    "--kubeconfig" => kubeconfig = Some(PathBuf::from(value)),
                    "--config" => config = Some(PathBuf::from(value)),
                    "--state-dir" => state = Some(PathBuf::from(value)),
                    "--receipt" => out = Some(PathBuf::from(value)),
                    "--expect-digest" => expected_digest = Some(value),
                    "--output-dir" => connection_dir = Some(PathBuf::from(value)),
                    "--output-file" => enrollment_file = Some(PathBuf::from(value)),
                    "--hub-endpoint" => hub_endpoint = Some(value),
                    "--plan-file" => uninstall_file = Some(PathBuf::from(value)),
                    "--identity-request-file" => identity_file=Some(PathBuf::from(value)),
                    "--endpoint" => {
                        let (product, url) = value.split_once('=').context("--endpoint requires product=https://origin")?;
                        if endpoints.insert(product.to_string(), url.to_string()).is_some() { bail!("duplicate endpoint product") }
                    }
                    _ => timeout = value.parse().context("invalid timeout")?,
                }
            }
            _ => bail!("unknown option: {flag}"),
        }
    }
    let identity_command=command=="api-identities-plan"||command=="api-identities-init";
    if identity_command && identity_file.is_none(){bail!("API identities require --identity-request-file JSON_ARRAY")}
    if !identity_command&&command!="export-connections"&&identity_file.is_some(){bail!("--identity-request-file requires an API identity command")}
    if command=="api-identities-init"&&(!approved||expected_digest.is_none()){bail!("api-identities-init requires --approve --expect-digest of the reviewed identity plan")}
    if command == "install" && !approved { bail!("install requires --approve; inspect with plan first") }
    if command == "export-connections" && (connection_dir.is_none() || endpoints.is_empty()) { bail!("export-connections requires --output-dir and --endpoint product=https://origin") }
    if command != "export-connections" && (connection_dir.is_some() || !endpoints.is_empty()) { bail!("connection options require export-connections") }
    if command == "issue-enrollment" && (enrollment_file.is_none() || hub_endpoint.is_none()) { bail!("issue-enrollment requires --output-file and --hub-endpoint HTTPS_ORIGIN") }
    if command != "issue-enrollment" && (enrollment_file.is_some() || hub_endpoint.is_some()) { bail!("enrollment export options require issue-enrollment") }
    if command == "uninstall-execute" && (!approved || uninstall_file.is_none() || expected_digest.is_none()) { bail!("uninstall-execute requires --approve --plan-file FILE --expect-digest REVIEWED_SHA256") }
    if command != "uninstall-execute" && command != "uninstall-plan" && uninstall_file.is_some() { bail!("--plan-file requires uninstall-plan or uninstall-execute") }
    if timeout == 0 || timeout > 86400 { bail!("timeout must be 1..86400 seconds") }
    let mut input: Value = serde_json::from_slice(&std::fs::read(config.context("--config required")?)?)?;
    let object = input.as_object_mut().context("configuration must be a JSON object")?;
    if object.contains_key("kubeconfig") { bail!("put credentials in --kubeconfig, not configuration") }
    object.insert("kubeconfig".into(), Value::String(match credential { Some(value) => value, None => std::fs::read_to_string(kubeconfig.context("--kubeconfig required")?)? }));
    let mut req: crate::Request = serde_json::from_value(input)?;
    if req.profile=="customer"{if req.customer_artifacts.is_some(){bail!("CLI customer config must reference local files, not inline artifacts")};req.customer_artifacts=Some(crate::customer_recipe::load_files(req.customer.as_ref().context("customer recipe configuration required")?)?);}
    if identity_command&&req.profile!="customer"{bail!("API identity commands require explicit customer recipe configuration")}
    let app = crate::app_state(state.context("--state-dir required")?).await?;
    let uninstall = command == "uninstall-plan" || command == "uninstall-execute";
    let Json(plan) = if uninstall {crate::plan_uninstall(app.clone(),req).await.map_err(engine_error)?} else {crate::plan(State(app.clone()), Json(req)).await.map_err(engine_error)?};
    if identity_command {
        let id=plan["planID"].as_str().context("plan ID absent")?;let p=app.plans.lock().await.get(id).cloned().context("plan unavailable")?;
        let bytes=std::fs::read(identity_file.unwrap())?;if bytes.len()>64*1024{bail!("identity request file too large")}
        let requests:Vec<crate::api_identity::ApiRequest>=serde_json::from_slice(&bytes)?;let frozen=crate::api_identity::plan(&p,&requests).await?;
        if let Some(expected)=expected_digest.as_ref(){if expected!=&frozen.digest{bail!("API identity plan differs from approved digest; no identity created")}}
        let result=if command=="api-identities-plan"{serde_json::to_value(&frozen)?}else{
            let lease=crate::cluster_lease::ClusterLease::acquire(p.client.clone(),&p.server,&p.target,&crate::id()).await?;
            let operation=async{crate::customer_recipe::check(&p,p.customer.as_ref().context("customer plan absent")?).await?;crate::api_identity::execute(&p,&frozen,&lease).await}.await;
            let released=lease.release().await;let result=operation?;released?;result
        };if let Some(path)=out{receipt(&path,&result)?}println!("{}",serde_json::to_string(&result)?);return Ok(true);
    }
    if uninstall {
        let id=plan["planID"].as_str().context("plan ID absent")?;
        let p=app.plans.lock().await.get(id).cloned().context("plan unavailable")?;
        let result=if command=="uninstall-plan" {
            if let Some(previous)=uninstall_file {let bytes=std::fs::read(previous)?;if bytes.len()>1024*1024 {bail!("previous plan too large")};let old:crate::uninstall::UninstallPlan=serde_json::from_slice(&bytes)?;let trusted=expected_digest.as_deref().context("replan requires --expect-digest of previous reviewed plan")?;serde_json::to_value(crate::uninstall::replan(&p,&old,trusted).await?)?} else {serde_json::to_value(crate::uninstall::plan(&p).await?)?}
        } else {
            let bytes=std::fs::read(uninstall_file.unwrap())?;if bytes.len()>1024*1024 {bail!("uninstall plan too large")}
            let frozen:crate::uninstall::UninstallPlan=serde_json::from_slice(&bytes)?;
            crate::uninstall::execute(&p,&frozen,expected_digest.as_deref().unwrap(),approved).await?
        };
        if let Some(path)=out {receipt(&path,&result)?;}
        println!("{}",serde_json::to_string(&result)?);if command=="uninstall-execute" && result["workloadsStopped"]!=true {bail!("retained uninstall incomplete; review receipt and replan; unplanned runtime was not deleted")};return Ok(true);
    }
    if let Some(expected) = expected_digest {
        if plan["digest"].as_str() != Some(expected.as_str()) { bail!("plan digest differs from the approved digest; no resources applied") }
    }
    if command == "export-connections" || command == "issue-enrollment" {
        let id = plan["planID"].as_str().context("engine plan ID absent")?;
        let p = app.plans.lock().await.get(id).cloned().context("engine plan unavailable")?;
        let result = if command == "export-connections" {
            if p.customer.is_some(){let file=identity_file.context("customer export requires --identity-request-file explicit mappings")?;let bytes=std::fs::read(file)?;if bytes.len()>64*1024{bail!("identity mappings too large")};let requests:Vec<crate::api_identity::ApiRequest>=serde_json::from_slice(&bytes)?;crate::connections::export_customer(&p,&connection_dir.unwrap(),&endpoints,&requests).await?}else{if identity_file.is_some(){bail!("explicit identity mappings require customer profile")};crate::connections::export(&p, &connection_dir.unwrap(), &endpoints).await?}
        } else {
            crate::enrollment_export::issue(&p, &enrollment_file.unwrap(), hub_endpoint.as_deref().unwrap()).await?
        };
        println!("{}", serde_json::to_string(&result)?);
        return Ok(true);
    }
    println!("{}", serde_json::to_string(&json!({"phase":"plan","plan":plan}))?);
    if command == "plan" { if let Some(p) = out { receipt(&p, &plan)?; } return Ok(true) }
    let start: crate::Start = serde_json::from_value(json!({"planID":plan["planID"],"digest":plan["digest"]}))?;
    let Json(mut current) = crate::start(State(app.clone()), Json(start)).await.map_err(engine_error)?;
    if current.status == "failed" || current.status == "interrupted" {
        let Json(resumed) = crate::resume(State(app.clone()), Path(current.job_id.clone())).await.map_err(engine_error)?;
        current = resumed;
    }
    let deadline = Instant::now() + Duration::from_secs(timeout);
    loop {
        if let Some(ref p) = out { receipt(p, &serde_json::to_value(&current)?)?; }
        if crate::stopping() || current.status == "interrupted" { bail!("installer interrupted; checkpoint retained; rerun with identical inputs to recover") }
        if current.status == "failed" { bail!("job {} failed: {}", current.job_id, current.error.as_deref().unwrap_or("see receipt")) }
        if current.completed == current.total && current.status != "queued" && current.status != "running" { break }
        if Instant::now() >= deadline { bail!("timed out; job {} checkpoint retained; rerun with identical inputs to recover", current.job_id) }
        tokio::time::sleep(Duration::from_secs(1)).await;
        let Json(next) = crate::job(State(app.clone()), Path(current.job_id.clone())).await.map_err(engine_error)?;
        current = next;
    }
    loop {
        if crate::stopping() { bail!("installer interrupted during verification; checkpoint retained") }
        let Json(verified) = crate::verify(State(app.clone()), Path(current.job_id.clone())).await.map_err(engine_error)?;
        if verified.status == "interrupted" { bail!("verification interrupted; checkpoint retained") }
        let foundation_ready = verified.status == "applied" && verified.receipt["verification"] == "workloads_ready";
        let evidence = &verified.receipt["consumerEvidence"];
        let profile_ready = verified.status == "ready"
            && verified.receipt["verification"] == "consumer_passed"
            && evidence["state"] == "consumer_passed"
            && evidence["checkedAtEpoch"].is_i64()
            && evidence["proofs"].as_array().is_some_and(|proofs| !proofs.is_empty() && proofs.iter().all(|proof| proof["passed"] == true));
        let ready = foundation_ready || profile_ready
            || customer_delivery_committed(&verified.status, &verified.receipt);
        let value = serde_json::to_value(verified)?;
        if let Some(ref p) = out { receipt(p, &value)?; }
        if ready {
            println!("{}", serde_json::to_string(&json!({"phase":"verification","result":value}))?);
            break;
        }
        if Instant::now() >= deadline { bail!("delivery applied but workload readiness timed out; receipt retained; consumer traffic remains unverified") }
        tokio::time::sleep(Duration::from_secs(2)).await;
    }
    Ok(true)
}

#[cfg(test)]
mod customer_delivery_tests {
    use super::*;
    #[test]
    fn pending_customer_delivery_succeeds_only_with_committed_record() {
        let mut receipt = json!({"profile":"customer","delivery":"applied","recordCommitted":true,
            "verification":"pending","consumerTrafficVerified":false});
        let before = receipt.clone();
        assert!(customer_delivery_committed("applied", &receipt));
        assert_eq!(receipt, before);
        assert_eq!(receipt["verification"], "pending");
        receipt["recordCommitted"] = json!(false);
        assert!(!customer_delivery_committed("applied", &receipt));
    }
    #[test]
    fn customer_commit_does_not_relax_other_profiles_or_active_jobs() {
        for profile in ["foundation", "management", "edge"] {
            assert!(!customer_delivery_committed("applied", &json!({"profile":profile,"delivery":"applied","recordCommitted":true,"verification":"pending"})));
        }
        assert!(!customer_delivery_committed("running", &json!({"profile":"customer","delivery":"applied","recordCommitted":true})));
    }
}
