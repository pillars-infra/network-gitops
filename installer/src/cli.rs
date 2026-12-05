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

pub async fn run_if_requested() -> Result<bool> {
    let mut args = std::env::args().skip(1);
    let Some(command) = args.next() else { return Ok(false) };
    if command == "serve" { if args.next().is_some() { bail!("serve accepts no arguments") } return Ok(false) }
    if command == "--help" || command == "help" {
        println!("pillars-installer [serve]\npillars-installer plan|install --kubeconfig FILE --config JSON_FILE --state-dir PRIVATE_DIR [--receipt FILE] [--approve] [--expect-digest SHA256] [--timeout SECONDS]\nplan never applies resources. install requires --approve. Configuration contains inputs and supported profile settings. Credentials are read locally and never written to receipts. Restart recovery requires the same configuration and credentials.");
        return Ok(true);
    }
    if command != "plan" && command != "install" { bail!("unknown command: {command}") }
    let (mut kubeconfig, mut config, mut state, mut out) = (None, None, None, None);
    let mut approved = false;
    let mut expected_digest: Option<String> = None;
    let mut timeout = 600u64;
    while let Some(flag) = args.next() {
        match flag.as_str() {
            "--approve" => approved = true,
            "--kubeconfig" | "--config" | "--state-dir" | "--receipt" | "--timeout" | "--expect-digest" => {
                let value = args.next().with_context(|| format!("{flag} requires a value"))?;
                match flag.as_str() {
                    "--kubeconfig" => kubeconfig = Some(PathBuf::from(value)),
                    "--config" => config = Some(PathBuf::from(value)),
                    "--state-dir" => state = Some(PathBuf::from(value)),
                    "--receipt" => out = Some(PathBuf::from(value)),
                    "--expect-digest" => expected_digest = Some(value),
                    _ => timeout = value.parse().context("invalid timeout")?,
                }
            }
            _ => bail!("unknown option: {flag}"),
        }
    }
    if command == "install" && !approved { bail!("install requires --approve; inspect with plan first") }
    if timeout == 0 || timeout > 86400 { bail!("timeout must be 1..86400 seconds") }
    let mut input: Value = serde_json::from_slice(&std::fs::read(config.context("--config required")?)?)?;
    let object = input.as_object_mut().context("configuration must be a JSON object")?;
    if object.contains_key("kubeconfig") { bail!("put credentials in --kubeconfig, not configuration") }
    object.insert("kubeconfig".into(), Value::String(std::fs::read_to_string(kubeconfig.context("--kubeconfig required")?)?));
    let req: crate::Request = serde_json::from_value(input)?;
    let app = crate::app_state(state.context("--state-dir required")?).await?;
    let Json(plan) = crate::plan(State(app.clone()), Json(req)).await.map_err(engine_error)?;
    if let Some(expected) = expected_digest {
        if plan["digest"].as_str() != Some(expected.as_str()) { bail!("plan digest differs from the approved digest; no resources applied") }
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
        if current.status == "failed" { bail!("job {} failed: {}", current.job_id, current.error.as_deref().unwrap_or("see receipt")) }
        if current.completed == current.total && current.status != "queued" && current.status != "running" { break }
        if Instant::now() >= deadline { bail!("timed out; job {} checkpoint retained; rerun with identical inputs to recover", current.job_id) }
        tokio::time::sleep(Duration::from_secs(1)).await;
        let Json(next) = crate::job(State(app.clone()), Path(current.job_id.clone())).await.map_err(engine_error)?;
        current = next;
    }
    loop {
        let Json(verified) = crate::verify(State(app.clone()), Path(current.job_id.clone())).await.map_err(engine_error)?;
        let foundation_ready = verified.status == "applied" && verified.receipt["verification"] == "workloads_ready";
        let evidence = &verified.receipt["consumerEvidence"];
        let profile_ready = verified.status == "ready"
            && verified.receipt["verification"] == "consumer_passed"
            && evidence["state"] == "consumer_passed"
            && evidence["checkedAtEpoch"].is_i64()
            && evidence["proofs"].as_array().is_some_and(|proofs| !proofs.is_empty() && proofs.iter().all(|proof| proof["passed"] == true));
        let ready = foundation_ready || profile_ready;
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
