//! Short submissions and read-only observations; execution remains in the native engine.
use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::{fs::{self, OpenOptions}, io::Read, path::{Path, PathBuf}, process::{Command, Stdio}};

fn uuid(value: &str) -> Result<()> {
    ensure!(uuid::Uuid::parse_str(value).is_ok_and(|id| id.to_string() == value), "canonical UUID required");
    Ok(())
}
fn directory(p: &Path) -> Result<()> {
    fs::create_dir_all(p)?;
    ensure!(fs::symlink_metadata(p)?.file_type().is_dir(), "private state must not be a symlink");
    #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; fs::set_permissions(p, fs::Permissions::from_mode(0o700))?; }
    Ok(())
}
fn write(p: &Path, value: &Value) -> Result<()> {
    let temp = p.with_extension(format!("tmp-{}", uuid::Uuid::new_v4()));
    let mut options = OpenOptions::new(); options.write(true).create_new(true);
    #[cfg(unix)] { use std::os::unix::fs::OpenOptionsExt; options.mode(0o600); }
    let mut f = options.open(&temp)?; serde_json::to_writer(&mut f, value)?; f.sync_all()?;
    fs::rename(&temp, p)?; fs::File::open(p.parent().context("state parent absent")?)?.sync_all()?;
    Ok(())
}
fn read(p: &Path) -> Result<Value> {
    ensure!(fs::symlink_metadata(p)?.file_type().is_file(), "state file must not be a symlink");
    let bytes = fs::read(p)?; ensure!(bytes.len() <= 4*1024*1024, "state file too large");
    Ok(serde_json::from_slice(&bytes)?)
}
fn option(args: &[String], key: &str) -> Result<String> {
    let matches: Vec<_> = args.windows(2).filter(|v| v[0] == key).collect();
    ensure!(matches.len() == 1, "exactly one {key} required"); Ok(matches[0][1].clone())
}
fn request_dir(state: &str, id: &str) -> Result<PathBuf> {
    uuid(id)?; let state = PathBuf::from(state);
    ensure!(fs::symlink_metadata(&state)?.file_type().is_dir(), "state directory absent or symlink");
    let parent = state.join(".requests");
    ensure!(fs::symlink_metadata(&parent)?.file_type().is_dir(), "request directory absent or symlink");
    let p = parent.join(id); ensure!(fs::symlink_metadata(&p)?.file_type().is_dir(), "request absent or symlink"); Ok(p)
}
fn status(p: &Path, id: &str) -> Result<Value> {
    let binding = read(&p.join("request.json"))?;
    ensure!(binding["jobRef"] == id, "request identity mismatch");
    let mut out = json!({"jobRef":id,"status":"submitted","statusSource":"native_checkpoint","executionLiveness":"not_inferred"});
    let receipt = p.join("receipt.json");
    if receipt.exists() {
        let job = read(&receipt)?;
        let job_id = job["jobID"].as_str().context("native job ID absent")?; uuid(job_id)?;
        out["jobID"] = json!(job_id);
        for key in ["status", "completed", "total"] { out[key] = job[key].clone(); }
        for key in ["verification", "recordCommitted", "delivery", "consumerTrafficVerified"] {
            if let Some(value) = job["receipt"].get(key) { out[key] = value.clone(); }
        }
    }
    let result = p.join("result.json");
    if result.exists() && read(&result)?["success"] != true {
        out["workerOutcome"] = json!("stopped");
        if matches!(out["status"].as_str(), Some("submitted" | "queued" | "running")) {
            out["status"] = json!("interrupted");
            out["recoveryRequired"] = json!(true);
        }
    }
    Ok(out)
}

pub async fn run_if_requested() -> Result<bool> {
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    let Some(command) = args.first().cloned() else { return Ok(false); };
    if !["install-start", "job-status", "__install-worker"].contains(&command.as_str()) { return Ok(false); }
    args.remove(0);
    if command == "job-status" {
        ensure!(args.len() == 4, "job-status accepts only --state-dir and --job-ref");
        let id = option(&args,"--job-ref")?;
        let p = request_dir(&option(&args,"--state-dir")?, &id)?;
        println!("{}",status(&p,&id)?); return Ok(true);
    }
    if command == "__install-worker" {
        ensure!(args.len() == 4, "invalid worker arguments");
        let id = option(&args,"--job-ref")?;
        let p = request_dir(&option(&args,"--state-dir")?, &id)?;
        let result: Result<bool> = async {
        let mut bytes = Vec::new(); std::io::stdin().take(2*1024*1024+1).read_to_end(&mut bytes)?;
        ensure!(bytes.len() <= 2*1024*1024, "worker credential input too large");
        let mut envelope: Value = serde_json::from_slice(&bytes)?; bytes.fill(0);
        let credential = envelope["kubeconfig"].take().as_str().context("worker credential absent")?.to_string();
        let arguments: Vec<String> = serde_json::from_value(envelope["arguments"].take())?;
        let config = fs::read(option(&arguments,"--config")?)?;
        ensure!(read(&p.join("request.json"))?["configHash"] == crate::hash(&config), "customer configuration changed before execution");
        write(&p.join("ack.json"), &json!({"credentialRead":true}))?;
        crate::cli::run(arguments, Some(credential)).await
        }.await;
        write(&p.join("result.json"), &json!({"success":result.is_ok()}))?;
        // Native receipts retain failure detail privately; short APIs never echo it.
        if result.is_err() { bail!("native async execution stopped; inspect the private receipt and retained claim before recovery"); }
        return Ok(true);
    }
    let mut seen = std::collections::HashSet::new();
    let mut cursor = 0;
    while cursor < args.len() {
        let flag = args[cursor].as_str();
        ensure!(seen.insert(flag), "duplicate async option");
        match flag {
            "--approve" | "--credential-stdin" => cursor += 1,
            "--request-id" | "--config" | "--state-dir" | "--kubeconfig" | "--expect-digest" | "--timeout" => {
                ensure!(cursor+1 < args.len() && !args[cursor+1].starts_with("--"), "missing async option value");
                if flag == "--timeout" { let timeout: u64 = args[cursor+1].parse()?; ensure!((1..=86400).contains(&timeout), "invalid timeout"); }
                cursor += 2;
            }
            _ => bail!("unsupported async option"),
        }
    }
    let id = option(&args,"--request-id")?; uuid(&id)?;
    ensure!(args.iter().any(|a| a == "--approve"), "install-start requires --approve");
    let expected = option(&args,"--expect-digest")?;
    ensure!(expected.len()==64 && expected.bytes().all(|b| b.is_ascii_hexdigit()), "approved SHA256 required");
    ensure!(!args.iter().any(|a| a == "--receipt"), "async receipts are owned by the native request");
    let config_path = option(&args,"--config")?;
    let config = fs::read(&config_path)?;
    let input: Value = serde_json::from_slice(&config)?;
    ensure!(input["profile"] == "customer" && input.get("kubeconfig").is_none(), "async execution requires credential-free customer configuration");
    let state = option(&args,"--state-dir")?; directory(Path::new(&state))?;
    let parent = Path::new(&state).join(".requests"); directory(&parent)?;
    let p = parent.join(&id);
    let binding = json!({"jobRef":id,"configHash":crate::hash(&config),"expectedDigest":expected});
    if let Err(e) = fs::create_dir(&p) {
        if e.kind() != std::io::ErrorKind::AlreadyExists { return Err(e.into()); }
        let checked = request_dir(&state,&id)?;
        // Another process may have atomically admitted the directory but not yet
        // published its binding. Never spawn or return an unverified request.
        let mut attempts = 0;
        let existing = loop {
            match read(&checked.join("request.json")) {
                Ok(value) => break value,
                Err(e) if e.downcast_ref::<std::io::Error>().is_some_and(|e| e.kind() == std::io::ErrorKind::NotFound) && attempts < 40 => {
                    attempts += 1;
                    tokio::time::sleep(std::time::Duration::from_millis(25)).await;
                }
                Err(e) => return Err(e.context("request admission incomplete; retry the same UUID without starting another operation")),
            }
        };
        ensure!(existing == binding, "request ID already bound to different configuration or digest");
        println!("{}",status(&checked,&id)?); return Ok(true);
    }
    let credential_result = (|| -> Result<String> { Ok(if args.iter().any(|a| a == "--credential-stdin") {
        ensure!(!args.iter().any(|a| a == "--kubeconfig"), "choose stdin or file credentials");
        let mut bytes = Vec::new(); std::io::stdin().take(1024*1024+1).read_to_end(&mut bytes)?;
        ensure!(bytes.len() <= 1024*1024,"credential input too large"); String::from_utf8(bytes)?
    } else { fs::read_to_string(option(&args,"--kubeconfig")?)? }) })();
    let credential = match credential_result { Ok(value)=>value, Err(e)=>{ let _=fs::remove_dir(&p); return Err(e); } };
    directory(&p)?; write(&p.join("request.json"),&binding)?;
    let mut arguments = vec!["install".to_string()];
    let mut i=0;
    while i<args.len() {
        match args[i].as_str() {
            "--request-id" | "--kubeconfig" => i+=2,
            "--credential-stdin" => i+=1,
            _ => {arguments.push(args[i].clone());i+=1;}
        }
    }
    arguments.extend(["--receipt".into(),p.join("receipt.json").to_string_lossy().into_owned()]);
    let log = OpenOptions::new().create_new(true).write(true).open(p.join("worker.log"))?;
    #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; log.set_permissions(fs::Permissions::from_mode(0o600))?; }
    let mut command = Command::new(std::env::current_exe()?);
    command.args(["__install-worker","--state-dir",&state,"--job-ref",&id]).stdin(Stdio::piped()).stdout(log.try_clone()?).stderr(log);
    #[cfg(unix)] { use std::os::unix::process::CommandExt; command.process_group(0); }
    let spawned = (|| -> Result<()> {
        let mut child = command.spawn()?;
        serde_json::to_writer(child.stdin.take().context("worker stdin absent")?,&json!({"kubeconfig":credential,"arguments":arguments}))?;
        // A separate process owns execution and its existing native state claim.
        // No credential is persisted and the submitting HTTP request may now end.
        Ok(())
    })();
    if spawned.is_err() { write(&p.join("result.json"),&json!({"success":false}))?; spawned?; }
    println!("{}",status(&p,&id)?); Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn reject_path_traversal_and_noncanonical_ids() {
        for id in ["../secret", "", "A4B49B85-0722-4EE7-865A-F9FBC91734FC"] { assert!(uuid(id).is_err()); }
    }
    #[test] fn readonly_projection_works_with_an_active_writer_claim_and_hides_private_data() {
        let root=std::env::temp_dir().join(format!("pillars-async-{}",uuid::Uuid::new_v4()));directory(&root).unwrap();
        let p=root.join("request");directory(&p).unwrap();let id=uuid::Uuid::new_v4().to_string();
        write(&p.join("request.json"),&json!({"jobRef":id,"private":"secret"})).unwrap();
        let claim=crate::state_lock::StateLock::acquire(&root).unwrap();
        write(&p.join("receipt.json"),&json!({"jobID":uuid::Uuid::new_v4().to_string(),"status":"running","completed":2,"total":85,"receipt":{"verification":"pending","private":"secret"}})).unwrap();
        let got=status(&p,&id).unwrap();assert_eq!(got["completed"],2);assert!(!got.to_string().contains("secret"));assert!(root.join(".writer-claim").exists());
        drop(claim);fs::remove_dir_all(root).unwrap();
    }
}
