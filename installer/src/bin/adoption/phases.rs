use super::*;
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
};
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Config {
    pub profile: String,
    pub policy: Policy,
    pub artifact: artifact::Artifact,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub baseline_mode: Option<String>,
}
impl Config {
    pub fn effective(&self, prepared: &artifact::Prepared, snapshot: &Snapshot) -> Result<artifact::Prepared> {
        artifact::effective_baseline(prepared, snapshot, self.baseline_mode.as_deref())
    }
    pub fn approved_live(&self) -> bool { self.baseline_mode.as_deref() == Some("approved-live-snapshot") }
}
fn parse(args: &[String]) -> Result<HashMap<String, String>> {
    let mut out = HashMap::new();
    let mut i = 2;
    while i < args.len() {
        let key = &args[i];
        ensure!(
            [
                "--kubeconfig",
                "--config",
                "--state-dir",
                "--receipt",
                "--expect-digest",
                "--approve"
            ]
            .contains(&key.as_str()),
            "unknown native adoption argument"
        );
        let value = if key == "--approve" {
            "true".to_string()
        } else {
            i += 1;
            args.get(i).context("argument value missing")?.clone()
        };
        ensure!(
            out.insert(key.clone(), value).is_none(),
            "duplicate argument"
        );
        i += 1;
    }
    Ok(out)
}
pub async fn run(args: &[String]) -> Result<Option<Value>> {
    if !args.get(1).is_some_and(|m| {
        [
            "plan",
            "reconcile",
            "rollback",
            "observe",
            "inspect-artifact",
        ]
        .contains(&m.as_str())
    }) {
        return Ok(None);
    }
    let opts = parse(args)?;
    let required = |key: &str| opts.get(key).context("required argument missing");
    let config: Config = serde_json::from_slice(&std::fs::read(required("--config")?)?)
        .context("invalid private adoption config")?;
    ensure!(
        config.profile == "legacy-adoption",
        "explicit legacy-adoption profile required"
    );
    ensure!(config.baseline_mode.as_deref().is_none_or(|m| m == "approved-live-snapshot"), "unsupported explicit baselineMode");
    let digest = hash(&serde_json::to_vec(&config)?);
    // No live requests or mutations before original accepted artifact admission.
    let prepared = artifact::load(&config.artifact, &config.policy)?;
    if args[1] == "observe" {
        let proposed =
            live::observe(&config, &prepared, Path::new(required("--kubeconfig")?)).await?;
        live::private_json(
            Path::new(required("--receipt")?),
            &serde_json::to_value(&proposed)?,
        )?;
        return Ok(Some(
            json!({"profile":"legacy-adoption","status":"proposal-only","resources":proposed.policy.objects.len(),"writesPerformed":false,"requiresOwnerReview":true,"relinquishManagersUnset":true,"next":"Review exact previous owners/managers and select relinquishManagers; suspend through reviewed old-writer workflow; reobserve fresh UID/RV before approved plan"}),
        ));
    }
    if args[1] == "inspect-artifact" {
        return Ok(Some(
            json!({"artifactValidated":true,"resources":prepared.objects.len(),"renderedSHA256":prepared.rendered_sha256,"clusterVerified":false,"productionMutationPerformed":false,"signatureVerification":"performed in reviewed owner preparation; runtime checked approved raw OCI/layer/payload/source/evidence pins"}),
        ));
    }
    if args[1]!="rollback"{live::validate_selection(&config.policy)?;}
    let dir = PathBuf::from(required("--state-dir")?);
    std::fs::create_dir_all(&dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    }
    let _lock = state_lock::StateLock::acquire(&dir)?;
    let kube = Path::new(required("--kubeconfig")?);
    let receipt = Path::new(required("--receipt")?);
    let plan_file = dir.join(format!("plan-{digest}.json"));
    if args[1] == "plan" {
        let snapshot_file = dir.join(format!("snapshot-{}.json", uuid::Uuid::new_v4()));
        let preflight = live::plan(&config.policy, kube, &snapshot_file).await?;
        let snapshot: Snapshot = serde_json::from_slice(&std::fs::read(&snapshot_file)?)?;
        config.effective(&prepared, &snapshot)?;
        let state = json!({"digest":digest,"snapshotFile":snapshot_file,"snapshotSHA256":hash(&std::fs::read(&snapshot_file)?),"artifactSHA256":config.artifact.payload_sha256,"preparedEvidenceSHA256":config.artifact.preparation_receipt_sha256});
        live::checkpoint(&plan_file, &state)?;
        let output = json!({"profile":"legacy-adoption","status":"planned","planID":digest,"digest":digest,"targetUID":config.policy.target_uid,"resources":config.policy.objects.len(),"precheck":preflight,"sourcePreserved":!config.approved_live(),"signedSourceProvenanceOnly":config.approved_live(),"baselineMode":config.baseline_mode,"approvedSnapshotSHA256":hash(&std::fs::read(&snapshot_file)?),"adopted":false,"versionUpgraded":false,"migrationOnly":true,"cleanProductInstallationEstablished":false});
        live::private_json(receipt, &output)?;
        return Ok(Some(output));
    }
    ensure!(
        opts.get("--approve").map(String::as_str) == Some("true")
            && opts.get("--expect-digest") == Some(&digest),
        "reconcile requires explicit approval of complete config digest"
    );
    let plan: Value = serde_json::from_slice(
        &std::fs::read(&plan_file).context("fresh explicit approved plan required")?,
    )?;
    ensure!(plan["digest"] == digest, "stored plan mismatch");
    let snapshot_path = Path::new(
        plan["snapshotFile"]
            .as_str()
            .context("private snapshot absent")?,
    );
    ensure!(
        snapshot_path
            .canonicalize()?
            .starts_with(dir.canonicalize()?),
        "snapshot escaped state directory"
    );
    let snapshot_bytes = std::fs::read(snapshot_path)?;
    ensure!(
        plan["snapshotSHA256"] == hash(&snapshot_bytes),
        "approved private snapshot bytes changed"
    );
    let snapshot: Snapshot = serde_json::from_slice(&snapshot_bytes)?;
    let prepared = config.effective(&prepared, &snapshot)?;
    review(&config.policy, &snapshot)?;
    let reservation = dir.join(format!("reservation-{digest}.json"));
    if !reservation.exists() {
        live::reserve(
            &config.policy,
            kube,
            &hash(&serde_json::to_vec(&config.policy)?),
            &reservation,
        )
        .await?;
    }
    let transferred = if args[1] == "rollback" {
        live::rollback_transfer(&config.policy, &snapshot, kube, &reservation).await?
    } else {
        live::reconcile_preserved(&config.policy, &snapshot, &prepared, kube, &reservation).await?
    };
    let mut transferred = transferred;
    transferred["signedSourceProvenanceOnly"] = json!(config.approved_live());
    transferred["baselineMode"] = json!(config.baseline_mode);
    transferred["approvedSnapshotSHA256"] = plan["snapshotSHA256"].clone();
    transferred["signedArtifactPayloadSHA256"] = json!(config.artifact.payload_sha256);
    live::checkpoint(&reservation, &transferred)?;
    let output = json!({"signedSourceProvenanceOnly":config.approved_live(),"baselineMode":config.baseline_mode,"profile":"legacy-adoption","status":"reconciled","verification":"preserved-state-and-ownership-only","digest":digest,"targetUID":config.policy.target_uid,"receipt":transferred,"versionUpgraded":false,"migrationOnly":true,"cleanProductInstallationEstablished":false,"scope":if config.approved_live(){"explicitly approved live snapshot preserved; original signed source establishes inventory and provenance only"}else{"original signed desired-state preserved; ownership handoff is distinct from a version upgrade"}});
    live::private_json(receipt, &output)?;
    Ok(Some(output))
}

#[cfg(test)]
mod baseline_tests {
    use super::*;
    #[test]
    fn mode_is_explicit_and_absence_preserves_old_serialized_config_digest() {
        let artifact=json!({"directory":"unused","reference":"oci://registry.example/repo@sha256:abc","ociManifestSha256":"a","payloadSha256":"b","layerSha256":"c","certificateSourceCommit":"d","sourceRevision":"e","preparationReceiptSha256":"f"});
        let(policy,_)=super::super::tests::fixture();
        let raw=json!({"profile":"legacy-adoption","policy":policy,"artifact":artifact});
        let legacy:Config=serde_json::from_value(raw.clone()).unwrap();
        assert!(!legacy.approved_live());
        assert_eq!(serde_json::to_value(&legacy).unwrap(),raw);
        let mut explicit=raw;explicit["baselineMode"]=json!("approved-live-snapshot");
        let explicit:Config=serde_json::from_value(explicit).unwrap();
        assert!(explicit.approved_live());
        assert_ne!(hash(&serde_json::to_vec(&legacy).unwrap()),hash(&serde_json::to_vec(&explicit).unwrap()));
    }
}
