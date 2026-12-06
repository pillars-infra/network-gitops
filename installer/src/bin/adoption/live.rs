use super::*;
use base64::Engine;
use std::{path::Path, time::Duration};
fn decode(s: &str) -> Result<Vec<u8>> {
    Ok(base64::engine::general_purpose::STANDARD.decode(s)?)
}
include!("kube.rs");
pub(super) async fn get(client: &reqwest::Client, server: &str, path: &str) -> Result<Value> {
    ensure!(
        path.starts_with("/api/") || path.starts_with("/apis/"),
        "exact Kubernetes API path required"
    );
    ensure!(
        path.split('/').skip(1).all(|s| !s.is_empty()
            && s != "."
            && s != ".."
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"-._".contains(&c))),
        "unsafe API path"
    );
    let r = client
        .get(format!("{server}{path}"))
        .timeout(Duration::from_secs(5))
        .send()
        .await?;
    ensure!(
        r.status().is_success(),
        "live API read rejected (body suppressed): {}",
        r.status()
    );
    Ok(r.json().await?)
}
pub(super) fn private_json(path: &Path, value: &Value) -> Result<()> {
    use std::io::Write;
    let mut opts = std::fs::OpenOptions::new();
    opts.create_new(true).write(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut file = opts
        .open(path)
        .context("private output must be new; never overwrite evidence")?;
    file.write_all(&serde_json::to_vec_pretty(value)?)?;
    file.sync_all()?;
    Ok(())
}
pub(super) fn validate_selection(policy:&Policy)->Result<()> {
 ensure!(!policy.objects.is_empty(),"empty adoption inventory forbidden");
 for pin in &policy.objects{ensure!(!pin.relinquish_managers.is_empty()&&pin.relinquish_managers.iter().all(|m|m!=NATIVE_MANAGER&&pin.allowed_managers.contains(m)),"select explicit inactive legacy managers from the reviewed allowlist before approved plan/reservation");}Ok(())
}
pub async fn plan(policy: &Policy, kubeconfig: &Path, snapshot_path: &Path) -> Result<Value> {
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    let target = get(&client, &server, "/api/v1/namespaces/kube-system").await?;
    ensure!(
        target["metadata"]["uid"] == policy.target_uid,
        "actual target cluster UID differs from policy"
    );
    let mut objects = vec![];
    for pin in &policy.objects {
        objects.push(Observed {
            path: pin.path.clone(),
            document: get(&client, &server, &pin.path).await?,
        });
    }
    let snapshot = Snapshot {
        target_uid: policy.target_uid.clone(),
        objects,
        handoff: Observed {
            path: policy.handoff.pin.path.clone(),
            document: get(&client, &server, &policy.handoff.pin.path).await?,
        },
    };
    let mut result = review(policy, &snapshot)?;
    // The private snapshot retains exact customer state; public result only commitments.
    private_json(snapshot_path, &serde_json::to_value(&snapshot)?)?;
    for (pin, actual) in policy.objects.iter().zip(snapshot.objects.iter()) {
        let patch = claim_patch(pin, &actual.document, &policy.target_uid)?;
        let r = client
            .patch(format!("{server}{}?dryRun=All", pin.path))
            .timeout(Duration::from_secs(5))
            .header("Content-Type", "application/json-patch+json")
            .json(&patch)
            .send()
            .await?;
        ensure!(
            r.status().is_success(),
            "metadata-only server dry-run rejected (body suppressed): {}",
            r.status()
        );
    }
    // Re-read every pin after dry-run to catch handoff/resource drift, not only before.
    check(
        &policy.handoff.pin,
        &Observed {
            path: policy.handoff.pin.path.clone(),
            document: get(&client, &server, &policy.handoff.pin.path).await?,
        },
    )?;
    for pin in &policy.objects {
        check(
            pin,
            &Observed {
                path: pin.path.clone(),
                document: get(&client, &server, &pin.path).await?,
            },
        )?;
    }
    result["metadataServerDryRunPassed"] = json!(true);
    result["state"] = json!("live_preflight_only");
    Ok(result)
}
// This phase records a reservation only. It deliberately does not set the normal
// installation owner: claiming that owner could unlock default catalog overwrite.
pub fn claim_patch(pin: &Pin, live: &Value, target: &str) -> Result<Value> {
    check(
        pin,
        &Observed {
            path: pin.path.clone(),
            document: live.clone(),
        },
    )?;
    ensure!(
        live.pointer("/metadata/annotations/infra.pillars.io~1adoption-target")
            .is_none(),
        "existing adoption reservation requires explicit recovery"
    );
    let mut ops = vec![
        json!({"op":"test","path":"/metadata/uid","value":pin.uid}),
        json!({"op":"test","path":"/metadata/resourceVersion","value":pin.resource_version}),
    ];
    if live["metadata"].get("annotations").is_none() {
        ops.push(json!({"op":"add","path":"/metadata/annotations","value":{}}));
    }
    ops.push(json!({"op":"add","path":"/metadata/annotations/infra.pillars.io~1adoption-target","value":target}));
    Ok(json!(ops))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn metadata_reservation_is_cas_and_never_changes_normal_owner_or_live_config() {
        let (p, s) = super::super::tests::fixture();
        let patch = claim_patch(&p.objects[0], &s.objects[0].document, "cluster").unwrap();
        let ops = patch.as_array().unwrap();
        assert_eq!(ops[0]["path"], "/metadata/uid");
        assert_eq!(ops[1]["path"], "/metadata/resourceVersion");
        for op in &ops[2..] {
            assert!(op["path"]
                .as_str()
                .unwrap()
                .starts_with("/metadata/annotations"));
            assert!(!op.to_string().contains("installation"));
        }
    }
}

const HANDOFF_KEY: &str = "infra.pillars.io/adoption-handoff";
fn handoff_patch(pin: &Pin, document: &Value, digest: &str) -> Result<Value> {
    check(
        pin,
        &Observed {
            path: pin.path.clone(),
            document: document.clone(),
        },
    )?;
    ensure!(
        document["metadata"]["annotations"]
            .get(HANDOFF_KEY)
            .is_none(),
        "handoff already claimed; explicit receipt recovery required"
    );
    let mut ops = vec![
        json!({"op":"test","path":"/metadata/uid","value":pin.uid}),
        json!({"op":"test","path":"/metadata/resourceVersion","value":pin.resource_version}),
    ];
    if document["metadata"].get("annotations").is_none() {
        ops.push(json!({"op":"add","path":"/metadata/annotations","value":{}}));
    }
    ops.push(json!({"op":"add","path":"/metadata/annotations/infra.pillars.io~1adoption-handoff","value":digest}));
    Ok(json!(ops))
}
async fn patch(
    client: &reqwest::Client,
    server: &str,
    path: &str,
    body: &Value,
    dry: bool,
) -> Result<Value> {
    let response = client
        .patch(format!(
            "{server}{path}{}",
            if dry { "?dryRun=All" } else { "" }
        ))
        .query(&[("fieldManager", NATIVE_MANAGER)])
        .timeout(Duration::from_secs(5))
        .header("Content-Type", "application/json-patch+json")
        .json(body)
        .send()
        .await?;
    ensure!(
        response.status().is_success(),
        "adoption metadata CAS rejected (body suppressed): {}",
        response.status()
    );
    Ok(response.json().await?)
}
pub(super) fn checkpoint(path: &Path, value: &Value) -> Result<()> {
    let parent = path.parent().context("receipt parent absent")?;
    let tmp = parent.join(format!(".adoption-{}.tmp", uuid::Uuid::new_v4()));
    private_json(&tmp, value)?;
    std::fs::rename(&tmp, path)?;
    let dir = std::fs::File::open(parent)?;
    dir.sync_all()?;
    Ok(())
}
pub async fn reserve(
    policy: &Policy,
    kubeconfig: &Path,
    approved: &str,
    receipt_path: &Path,
) -> Result<Value> {
    let digest = hash(&serde_json::to_vec(policy)?);
    ensure!(
        approved == digest,
        "explicit approval does not match full policy digest"
    );
    // The marker protocol is supported only after reviewed old executors reject this
    // marker for EVERY write action including resume/reset; caller must approve that
    // production migration before invoking this command. No shared-v1 assumption.
    ensure!(
        policy.handoff.release_id.is_some(),
        "metadata reservation currently requires suspended SSA state authority"
    );
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    let target = get(&client, &server, "/api/v1/namespaces/kube-system").await?;
    ensure!(
        target["metadata"]["uid"] == policy.target_uid,
        "actual cluster UID mismatch"
    );
    let authority = get(&client, &server, &policy.handoff.pin.path).await?;
    ensure!(
        authority["metadata"]["annotations"]["infra.pillars.io/handoff-protocol"]
            == "suspended-state-cas-marker/v1",
        "reviewed legacy handoff protocol not enabled"
    );
    let lease = cluster_lease::acquire(
        client.clone(),
        &server,
        &policy.target_uid,
        &uuid::Uuid::new_v4().to_string(),
    )
    .await?;
    let mut receipt = json!({"schemaVersion":1,"policySHA256":digest,"targetUID":policy.target_uid,"state":"preflight","writesAttempted":false,"ownershipTransferred":false,"reconciled":false,"objects":[],"handoff":null});
    private_json(receipt_path, &receipt)?;
    let result:Result<()>=async {
  let mut objects=vec![];for pin in &policy.objects{objects.push(Observed{path:pin.path.clone(),document:get(&client,&server,&pin.path).await?});}
  let snapshot=Snapshot{target_uid:policy.target_uid.clone(),objects,handoff:Observed{path:policy.handoff.pin.path.clone(),document:get(&client,&server,&policy.handoff.pin.path).await?}};
  review(policy,&snapshot)?;
  ensure!(snapshot.handoff.document["metadata"]["annotations"]["infra.pillars.io/handoff-protocol"]=="suspended-state-cas-marker/v1","legacy handoff protocol changed");
  let hpatch=handoff_patch(&policy.handoff.pin,&snapshot.handoff.document,&digest)?;
  patch(&client,&server,&policy.handoff.pin.path,&hpatch,true).await?;
  for(pin,obj)in policy.objects.iter().zip(&snapshot.objects){patch(&client,&server,&pin.path,&claim_patch(pin,&obj.document,&policy.target_uid)?,true).await?;}
  ensure!(lease.healthy(),"native coordination lost before handoff marker");
  receipt["writesAttempted"]=json!(true);receipt["state"]=json!("handoff-marker-outcome-pending");checkpoint(receipt_path,&receipt)?;
  let h=patch(&client,&server,&policy.handoff.pin.path,&hpatch,false).await?;
  receipt["handoff"]=json!({"path":policy.handoff.pin.path,"uid":h["metadata"]["uid"],"resourceVersion":h["metadata"]["resourceVersion"],"marker":digest});receipt["state"]=json!("handoff-reserved");checkpoint(receipt_path,&receipt)?;
  for(pin,obj)in policy.objects.iter().zip(&snapshot.objects){
   ensure!(lease.healthy(),"native coordination lost before resource reservation");
   let current_h=get(&client,&server,&policy.handoff.pin.path).await?;
   ensure!(current_h["metadata"]["uid"]==policy.handoff.pin.uid&&current_h["metadata"]["annotations"][HANDOFF_KEY]==digest,"legacy handoff marker lost");
   let state:Value=serde_json::from_str(current_h["data"]["accepted-state.json"].as_str().context("handoff state missing")?)?;ensure!(state["suspended"]==true,"legacy suspension lost");
   receipt["state"]=json!("resource-reservation-outcome-pending");receipt["pendingPath"]=json!(pin.path);checkpoint(receipt_path,&receipt)?;
   ensure!(lease.healthy(),"native coordination lost immediately before reservation");
   let changed=patch(&client,&server,&pin.path,&claim_patch(pin,&obj.document,&policy.target_uid)?,false).await?;
   receipt["objects"].as_array_mut().unwrap().push(json!({"path":pin.path,"uid":changed["metadata"]["uid"],"resourceVersion":changed["metadata"]["resourceVersion"],"originalContentSHA256":pin.content_sha256}));checkpoint(receipt_path,&receipt)?;
  }
  receipt["state"]=json!("metadata-reserved-only");receipt["pendingPath"]=Value::Null;checkpoint(receipt_path,&receipt)?;Ok(())
 }.await;
    // Failure retains the old-writer marker. Never silently resume an old writer
    // after an unknown write; exact receipt recovery is required.
    if result.is_err() {
        receipt["state"] = json!("failed-or-unknown-manual-recovery-required");
        let _ = checkpoint(receipt_path, &receipt);
    }
    let release = lease.release().await;
    result?;
    release?;
    Ok(receipt)
}
fn rollback_patch(pin: &Pin, live: &Value, key: &str, expected: &str) -> Result<Option<Value>> {
    ensure!(
        live["metadata"]["uid"] == pin.uid,
        "rollback refuses replaced resource UID"
    );
    let mut original = live.clone();
    let mut remove_map = false;
    let actual = original["metadata"]["annotations"]
        .get(key)
        .and_then(Value::as_str)
        .map(str::to_owned);
    if actual.is_some() {
        ensure!(
            actual.as_deref() == Some(expected),
            "rollback reservation owned by another operation"
        );
        original["metadata"]["annotations"]
            .as_object_mut()
            .context("annotations invalid")?
            .remove(key);
    }
    // Preserve absence vs an empty annotations map for policies without annotations.
    if original["metadata"]["annotations"]
        .as_object()
        .is_some_and(|v| v.is_empty())
    {
        let mut absent = original.clone();
        absent["metadata"]
            .as_object_mut()
            .unwrap()
            .remove("annotations");
        if hash(&serde_json::to_vec(&content(&absent)?)?) == pin.content_sha256 {
            original = absent;
            remove_map = true;
        }
    }
    ensure!(
        hash(&serde_json::to_vec(&content(&original)?)?) == pin.content_sha256,
        "rollback refuses declarative configuration drift; no spec restoration"
    );
    if actual.is_none() {
        return Ok(None);
    }
    let escaped = key.replace('~', "~0").replace('/', "~1");
    let rv = live["metadata"]["resourceVersion"]
        .as_str()
        .context("rollback resourceVersion absent")?;
    Ok(Some(
        json!([{"op":"test","path":"/metadata/uid","value":pin.uid},{"op":"test","path":"/metadata/resourceVersion","value":rv},{"op":"test","path":format!("/metadata/annotations/{escaped}"),"value":expected},{"op":"remove","path":if remove_map{"/metadata/annotations".to_string()}else{format!("/metadata/annotations/{escaped}")}}]),
    ))
}
pub async fn rollback(
    policy: &Policy,
    kubeconfig: &Path,
    approved: &str,
    receipt_path: &Path,
) -> Result<Value> {
    let digest = hash(&serde_json::to_vec(policy)?);
    ensure!(
        approved == digest,
        "rollback approval differs from exact policy"
    );
    let mut receipt: Value = serde_json::from_slice(&std::fs::read(receipt_path)?)?;
    ensure!(
        receipt["policySHA256"] == digest && receipt["targetUID"] == policy.target_uid,
        "rollback receipt belongs to another policy/cluster"
    );
    ensure!(
        receipt["ownershipTransferAttempted"] != true,
        "ownership transfer needs explicit field handback rollback; metadata-only rollback refused"
    );
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    ensure!(
        get(&client, &server, "/api/v1/namespaces/kube-system").await?["metadata"]["uid"]
            == policy.target_uid,
        "rollback target UID mismatch"
    );
    let lease = cluster_lease::acquire(
        client.clone(),
        &server,
        &policy.target_uid,
        &uuid::Uuid::new_v4().to_string(),
    )
    .await?;
    let result: Result<()> = async {
        let authority = get(&client, &server, &policy.handoff.pin.path).await?;
        ensure!(
            authority["metadata"]["annotations"][HANDOFF_KEY] == digest,
            "rollback requires retained exact handoff marker"
        );
        rollback_patch(&policy.handoff.pin, &authority, HANDOFF_KEY, &digest)?
            .context("handoff marker absent")?;
        let state: Value = serde_json::from_str(
            authority["data"]["accepted-state.json"]
                .as_str()
                .context("SSA state absent")?,
        )?;
        ensure!(state["suspended"] == true, "old writer suspension changed");
        let mut patches = vec![];
        for pin in &policy.objects {
            let current = get(&client, &server, &pin.path).await?;
            if let Some(body) = rollback_patch(
                pin,
                &current,
                "infra.pillars.io/adoption-target",
                &policy.target_uid,
            )? {
                patch(&client, &server, &pin.path, &body, true).await?;
                patches.push((pin.path.clone(), body));
            }
        }
        receipt["state"] = json!("rollback-outcome-pending");
        checkpoint(receipt_path, &receipt)?;
        for (path, body) in patches {
            ensure!(lease.healthy(), "coordination lost before rollback write");
            patch(&client, &server, &path, &body, false).await?;
        }
        // Verify every original declarative hash before unlocking the OLD writer.
        for pin in &policy.objects {
            let current = get(&client, &server, &pin.path).await?;
            ensure!(
                current["metadata"]["uid"] == pin.uid
                    && hash(&serde_json::to_vec(&content(&current)?)?) == pin.content_sha256,
                "post-rollback configuration drift; handoff remains held"
            );
        }
        let authority = get(&client, &server, &policy.handoff.pin.path).await?;
        let body = rollback_patch(&policy.handoff.pin, &authority, HANDOFF_KEY, &digest)?
            .context("handoff disappeared")?;
        ensure!(lease.healthy(), "coordination lost before handoff release");
        patch(&client, &server, &policy.handoff.pin.path, &body, false).await?;
        receipt["state"] = json!("metadata-reservation-rolled-back-old-writer-still-suspended");
        receipt["oldWriterResumed"] = json!(false);
        checkpoint(receipt_path, &receipt)?;
        Ok(())
    }
    .await;
    if result.is_err() {
        receipt["state"] = json!("rollback-failed-or-unknown-manual-recovery-required");
        let _ = checkpoint(receipt_path, &receipt);
    }
    let release = lease.release().await;
    result?;
    release?;
    Ok(receipt)
}
#[cfg(test)]
mod rollback_tests {
    use super::*;
    #[test]
    fn rollback_never_reverts_live_spec_and_rejects_other_reservations() {
        let (p, s) = super::super::tests::fixture();
        let pin = &p.objects[0];
        let mut v = s.objects[0].document.clone();
        v["metadata"]["annotations"] = json!({"infra.pillars.io/adoption-target":"cluster"});
        let patch = rollback_patch(pin, &v, "infra.pillars.io/adoption-target", "cluster")
            .unwrap()
            .unwrap();
        assert_eq!(patch[3]["op"], "remove");
        v["spec"]["business-config"] = json!("changed");
        assert!(rollback_patch(pin, &v, "infra.pillars.io/adoption-target", "cluster").is_err());
        v = s.objects[0].document.clone();
        v["metadata"]["annotations"] = json!({"infra.pillars.io/adoption-target":"other-cluster"});
        assert!(rollback_patch(pin, &v, "infra.pillars.io/adoption-target", "cluster").is_err());
    }
}
const NATIVE_MANAGER: &str = "pillars-legacy-adoption";
pub(super) fn preserved(pin: &Pin, v: &Value, target: &str) -> Result<()> {
    ensure!(
        v["metadata"]["annotations"]["infra.pillars.io/adoption-target"] == target,
        "exact native reservation absent"
    );
    rollback_patch(pin, v, "infra.pillars.io/adoption-target", target)?
        .context("reservation absent")?;
    for entry in v["metadata"]["managedFields"]
        .as_array()
        .context("managedFields absent")?
    {
        let manager = entry["manager"].as_str().context("manager absent")?;
        ensure!(
            pin.allowed_managers.contains(manager) || manager == NATIVE_MANAGER,
            "unreviewed writer appeared during handoff"
        );
    }
    Ok(())
}
pub(super) fn field_paths(v: &Value) -> BTreeSet<String> {
    fn visit(v: &Value, path: &mut Vec<String>, out: &mut BTreeSet<String>) {
        if let Some(m) = v.as_object() {
            if m.is_empty() {
                out.insert(path.join("\0"));
            } else {
                for (k, v) in m {
                    if k == "." {
                        continue;
                    }
                    if let (Some(selector), Some(field)) = (
                        path.last().and_then(|p| p.strip_prefix("k:")),
                        k.strip_prefix("f:"),
                    ) {
                        if serde_json::from_str::<Value>(selector)
                            .ok()
                            .is_some_and(|v| v.get(field).is_some())
                        {
                            continue;
                        }
                    }
                    path.push(k.clone());
                    visit(v, path, out);
                    path.pop();
                }
            }
        }
    }
    let mut out = BTreeSet::new();
    visit(v, &mut vec![], &mut out);
    out.remove("");
    out
}
pub(super) fn manager_fields(v: &Value, manager: &str) -> BTreeSet<String> {
    v["metadata"]["managedFields"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|e| e["manager"] == manager && e["subresource"].as_str().unwrap_or("").is_empty())
        .flat_map(|e| field_paths(&e["fieldsV1"]))
        .collect()
}
#[cfg(test)]
fn legacy_coverage(pin: &Pin, v: &Value) -> Result<()> {
    ensure!(
        !pin.relinquish_managers.is_empty()
            && pin
                .relinquish_managers
                .iter()
                .all(|m| pin.allowed_managers.contains(m) && m != NATIVE_MANAGER),
        "explicit legacy relinquish manager allowlist required"
    );
    let native = manager_fields(v, NATIVE_MANAGER);
    ensure!(!native.is_empty(), "native writer holds no fields");
    for manager in &pin.relinquish_managers {
        ensure!(
            manager_fields(v, manager).is_subset(&native),
            "native writer must own every legacy field before relinquishment"
        );
    }
    Ok(())
}
pub(super) async fn ssa(
    client: &reqwest::Client,
    server: &str,
    path: &str,
    document: &Value,
    manager: &str,
    dry: bool,
) -> Result<Value> {
    let mut r = client
        .patch(format!("{server}{path}"))
        .query(&[("fieldManager", manager), ("force", "false")])
        .timeout(Duration::from_secs(10))
        .header("Content-Type", "application/apply-patch+yaml");
    if dry {
        r = r.query(&[("dryRun", "All")]);
    }
    let response = r.body(serde_json::to_vec(document)?).send().await?;
    ensure!(
        response.status().is_success(),
        "native no-force SSA rejected (body suppressed): {}",
        response.status()
    );
    Ok(response.json().await?)
}
pub(super) fn relinquish_apply(v: &Value) -> Value {
    let mut metadata = json!({"name":v["metadata"]["name"],"uid":v["metadata"]["uid"],"resourceVersion":v["metadata"]["resourceVersion"]});
    if let Some(ns) = v["metadata"].get("namespace") {
        metadata["namespace"] = ns.clone();
    }
    json!({"apiVersion":v["apiVersion"],"kind":v["kind"],"metadata":metadata})
}
pub(super) async fn held_handoff(
    client: &reqwest::Client,
    server: &str,
    policy: &Policy,
    digest: &str,
) -> Result<()> {
    let h = get(client, server, &policy.handoff.pin.path).await?;
    ensure!(
        h["metadata"]["uid"] == policy.handoff.pin.uid
            && h["metadata"]["annotations"][HANDOFF_KEY] == digest,
        "handoff authority changed"
    );
    rollback_patch(&policy.handoff.pin, &h, HANDOFF_KEY, digest)?
        .context("handoff marker absent")?;
    let state: Value = serde_json::from_str(
        h["data"]["accepted-state.json"]
            .as_str()
            .context("SSA state absent")?,
    )?;
    ensure!(state["suspended"] == true, "old writer resumed");
    Ok(())
}
pub async fn reconcile_preserved(
    policy: &Policy,
    snapshot: &Snapshot,
    prepared: &artifact::Prepared,
    kubeconfig: &Path,
    receipt_path: &Path,
) -> Result<Value> {
    let digest = hash(&serde_json::to_vec(policy)?);
    let mut receipt: Value = serde_json::from_slice(&std::fs::read(receipt_path)?)?;
    ensure!(
        receipt["policySHA256"] == digest && receipt["targetUID"] == policy.target_uid,
        "reservation receipt mismatch"
    );
    ensure!(
        snapshot.objects.len() == policy.objects.len(),
        "approved snapshot inventory mismatch"
    );
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    ensure!(
        get(&client, &server, "/api/v1/namespaces/kube-system").await?["metadata"]["uid"]
            == policy.target_uid,
        "live cluster UID differs"
    );
    let lease = cluster_lease::acquire(
        client.clone(),
        &server,
        &policy.target_uid,
        &uuid::Uuid::new_v4().to_string(),
    )
    .await?;
    let result: Result<()> = async {
        held_handoff(&client, &server, policy, &digest).await?;
        // ALL resources must pass preserving no-force dry-run before a first write.
        for pin in &policy.objects {
            ensure!(
                !pin.relinquish_managers.is_empty()
                    && pin
                        .relinquish_managers
                        .iter()
                        .all(|m| m != NATIVE_MANAGER && pin.allowed_managers.contains(m)),
                "relinquish managers must be a reviewed subset of old writer allowlist"
            );
            let v = get(&client, &server, &pin.path).await?;
            preserved(pin, &v, &policy.target_uid)?;
            let desired = desired_apply(prepared, &v, &policy.target_uid)?;
            let preview = ssa(&client, &server, &pin.path, &desired, NATIVE_MANAGER, true).await?;
            preserved(pin, &preview, &policy.target_uid)?;
        }
        receipt["ownershipTransferAttempted"] = json!(true);
        receipt["reconciled"] = json!(false);
        receipt["nativeManager"] = json!(NATIVE_MANAGER);
        receipt["state"] = json!("native-coownership-outcome-pending");
        checkpoint(receipt_path, &receipt)?;
        for pin in &policy.objects {
            held_handoff(&client, &server, policy, &digest).await?;
            let current = get(&client, &server, &pin.path).await?;
            preserved(pin, &current, &policy.target_uid)?;
            ensure!(
                lease.healthy(),
                "native lease lost immediately before preserved SSA"
            );
            let desired = desired_apply(prepared, &current, &policy.target_uid)?;
            let coowned = ssa(&client, &server, &pin.path, &desired, NATIVE_MANAGER, false).await?;
            preserved(pin, &coowned, &policy.target_uid)?;
            for manager in &pin.relinquish_managers {
                held_handoff(&client, &server, policy, &digest).await?;
                let v = get(&client, &server, &pin.path).await?;
                preserved(pin, &v, &policy.target_uid)?;
                let transferred = manager_fields(&v, NATIVE_MANAGER);
                if manager_fields(&v, manager).is_disjoint(&transferred) {
                    continue;
                }
                let update_owned = v["metadata"]["managedFields"].as_array().context("managedFields absent")?.iter().any(|e| e["manager"] == manager.as_str() && e["operation"] == "Update" && e["subresource"].as_str().unwrap_or("").is_empty() && !field_paths(&e["fieldsV1"]).is_disjoint(&transferred));
                let update_patch = if update_owned { Some(update_relinquish_patch(&v, manager, &transferred)?) } else { None };
                let after_update = if let Some(body) = &update_patch { patch(&client, &server, &pin.path, body, true).await? } else { v.clone() };
                let retained = retained_apply(&after_update, manager, &transferred)?;
                let preview = if update_owned { after_update.clone() } else { ssa(&client, &server, &pin.path, &retained, manager, true).await? };
                preserved(pin, &preview, &policy.target_uid)?;
                ensure!(
                    if update_owned { preview["metadata"]["managedFields"].as_array().context("managedFields absent")?.iter().filter(|e| e["manager"] == manager.as_str() && e["operation"] == "Update" && e["subresource"].as_str().unwrap_or("").is_empty()).all(|e| field_paths(&e["fieldsV1"]).is_disjoint(&transferred)) } else { manager_fields(&preview, manager).is_disjoint(&transferred) },
                    "legacy writer still owns fields after relinquish dry-run; no force transfer"
                );
                receipt["state"] = json!("legacy-relinquish-outcome-pending");
                receipt["pendingPath"] = json!(pin.path);
                receipt["pendingManager"] = json!(manager);
                checkpoint(receipt_path, &receipt)?;
                ensure!(
                    lease.healthy(),
                    "coordination lost immediately before legacy relinquishment"
                );
                let mut changed = if let Some(body) = &update_patch {
                    patch(&client, &server, &pin.path, body, false).await?
                } else { ssa(&client, &server, &pin.path, &retained, manager, false).await? };
                preserved(pin, &changed, &policy.target_uid)?;
                // The same legacy name can also hold an independent Apply entry.
                if update_owned && !manager_fields(&changed, manager).is_disjoint(&transferred) {
                    let retained = retained_apply(&changed, manager, &transferred)?;
                    let preview = ssa(&client, &server, &pin.path, &retained, manager, true).await?;
                    preserved(pin, &preview, &policy.target_uid)?;
                    ensure!(manager_fields(&preview, manager).is_disjoint(&transferred), "legacy Apply fields remain after Update retirement");
                    held_handoff(&client, &server, policy, &digest).await?;
                    ensure!(lease.healthy(), "coordination lost before remaining Apply retirement");
                    changed = ssa(&client, &server, &pin.path, &retained, manager, false).await?;
                    preserved(pin, &changed, &policy.target_uid)?;
                }
                ensure!(
                    manager_fields(&changed, manager).is_disjoint(&transferred),
                    "legacy field ownership remains; explicit recovery required"
                );
            }
        }
        for pin in &policy.objects {
            let v = get(&client, &server, &pin.path).await?;
            preserved(pin, &v, &policy.target_uid)?;
            let transferred = manager_fields(&v, NATIVE_MANAGER);
            ensure!(
                !transferred.is_empty()
                    && pin
                        .relinquish_managers
                        .iter()
                        .all(|m| manager_fields(&v, m).is_disjoint(&transferred)),
                "legacy desired-field ownership remains"
            );
        }
        held_handoff(&client, &server, policy, &digest).await?;
        receipt["state"] = json!("preserved-state-reconciled");
        receipt["reconciled"] = json!(true);
        receipt["ownershipTransferred"] = json!(true);
        receipt["normalInstallerOwnershipUnlocked"] = json!(false);
        receipt["versionUpgraded"] = json!(false);
        receipt["legacyWriterResumed"] = json!(false);
        receipt["pendingPath"] = Value::Null;
        receipt["pendingManager"] = Value::Null;
        checkpoint(receipt_path, &receipt)?;
        Ok(())
    }
    .await;
    if result.is_err() {
        receipt["state"] = json!("reconcile-failed-or-unknown-old-writer-fenced");
        let _ = checkpoint(receipt_path, &receipt);
    }
    let release = lease.release().await;
    result?;
    release?;
    Ok(receipt)
}
#[cfg(test)]
mod ownership_tests {
    use super::*;
    #[test]
    fn refuses_relinquishment_until_native_holds_all_exact_legacy_paths() {
        let (p, s) = super::super::tests::fixture();
        let pin = &p.objects[0];
        let mut v = s.objects[0].document.clone();
        v["metadata"]["managedFields"] = json!([{"manager":"legacy-ssa","operation":"Apply","fieldsV1":{"f:spec":{"f:template":{}}}},{"manager":NATIVE_MANAGER,"operation":"Apply","fieldsV1":{"f:metadata":{"f:labels":{}}}}]);
        assert!(legacy_coverage(pin, &v).is_err());
        v["metadata"]["managedFields"][1]["fieldsV1"] = json!({"f:spec":{"f:template":{}}});
        assert!(legacy_coverage(pin, &v).is_ok());
        let d = relinquish_apply(&v);
        assert!(d.get("spec").is_none());
        assert_eq!(d["metadata"]["resourceVersion"], "7");
    }
}
#[cfg(test)]
#[path = "actual_api_tests.rs"]
mod actual_api_tests;

pub(super) fn desired_apply(prepared: &artifact::Prepared, current: &Value, target: &str) -> Result<Value> {
    let id = artifact::identity(current)?;
    let matches: Vec<_> = prepared
        .objects
        .iter()
        .filter(|d| artifact::identity(d).ok().as_deref() == Some(&id))
        .collect();
    ensure!(
        matches.len() == 1,
        "reviewed signed desired resource absent/ambiguous"
    );
    let mut desired = content(matches[0])?;
    desired["metadata"]["uid"] = current["metadata"]["uid"].clone();
    desired["metadata"]["resourceVersion"] = current["metadata"]["resourceVersion"].clone();
    if desired["metadata"].get("annotations").is_none() {
        desired["metadata"]["annotations"] = json!({});
    }
    desired["metadata"]["annotations"]["infra.pillars.io/adoption-target"] = json!(target);
    Ok(desired)
}
// Update entries are independent of Apply entries even for the same manager.
// Retire only approved source fields already held by the native Apply owner.
fn update_relinquish_patch(v: &Value, manager: &str, transferred: &BTreeSet<String>) -> Result<Value> {
    fn prune(tree: &Value, path: &mut Vec<String>, removed: &BTreeSet<String>) -> Option<Value> {
        let m = tree.as_object()?;
        if m.is_empty() { return (!removed.contains(&path.join("\0"))).then(|| json!({})); }
        let mut out = serde_json::Map::new();
        for (key, value) in m {
            if key == "." { out.insert(key.clone(), value.clone()); continue; }
            path.push(key.clone());
            if let Some(next) = prune(value, path, removed) { out.insert(key.clone(), next); }
            path.pop();
        }
        // Structural membership alone must not keep a removed leaf subtree alive.
        if out.keys().all(|k| k == ".") { None } else { Some(Value::Object(out)) }
    }
    ensure!(transferred.is_subset(&manager_fields(v, NATIVE_MANAGER)), "native coverage missing");
    let mut entries = v["metadata"]["managedFields"].as_array().context("managedFields absent")?.clone();
    let mut changed = false;
    for entry in &mut entries {
        if entry["manager"] == manager && entry["operation"] == "Update" && entry["subresource"].as_str().unwrap_or("").is_empty() {
            let before = field_paths(&entry["fieldsV1"]);
            if !before.is_disjoint(transferred) {
                entry["fieldsV1"] = prune(&entry["fieldsV1"], &mut vec![], transferred).unwrap_or(json!({}));
                changed = true;
            }
        }
    }
    ensure!(changed, "no approved Update fields to retire");
    entries.retain(|e| !(e["manager"] == manager && e["operation"] == "Update" && e["subresource"].as_str().unwrap_or("").is_empty() && e["fieldsV1"].as_object().is_some_and(|m| m.is_empty())));
    Ok(json!([
        {"op":"test","path":"/metadata/uid","value":v["metadata"]["uid"]},
        {"op":"test","path":"/metadata/resourceVersion","value":v["metadata"]["resourceVersion"]},
        {"op":"test","path":"/metadata/managedFields","value":v["metadata"]["managedFields"]},
        {"op":"replace","path":"/metadata/managedFields","value":entries}
    ]))
}
pub(super) fn retained_apply(v: &Value, manager: &str, transferred: &BTreeSet<String>) -> Result<Value> {
    fn subtract(v: &Value, path: &mut Vec<String>, removed: &BTreeSet<String>) -> Option<Value> {
        let m = v.as_object()?;
        if m.is_empty() {
            return (!removed.contains(&path.join("\0"))).then(|| json!({}));
        }
        let mut out = serde_json::Map::new();
        for (k, v) in m {
            if k == "." {
                continue;
            }
            path.push(k.clone());
            if let Some(next) = subtract(v, path, removed) {
                out.insert(k.clone(), next);
            }
            path.pop();
        }
        (!out.is_empty()).then(|| Value::Object(out))
    }
    fn project(live: &Value, tree: &Value) -> Result<Value> {
        let fields = tree.as_object().context("field tree invalid")?;
        if fields.is_empty() {
            return Ok(live.clone());
        }
        if live.is_object() {
            let mut out = serde_json::Map::new();
            for (k, tree) in fields {
                if k == "." {
                    continue;
                }
                let name = k
                    .strip_prefix("f:")
                    .context("unsupported object field selector")?;
                let item = live.get(name).context("retained legacy field absent")?;
                out.insert(name.into(), project(item, tree)?);
            }
            return Ok(Value::Object(out));
        }
        if let Some(list) = live.as_array() {
            let mut out = vec![];
            for (k, tree) in fields {
                if k == "." {
                    continue;
                }
                if let Some(selector) = k.strip_prefix("k:") {
                    let keys: Value = serde_json::from_str(selector)?;
                    let keys = keys.as_object().context("invalid list-map keys")?;
                    let found: Vec<_> = list
                        .iter()
                        .filter(|item| keys.iter().all(|(k, v)| item.get(k) == Some(v)))
                        .collect();
                    ensure!(
                        found.len() == 1,
                        "retained list-map selector absent/ambiguous"
                    );
                    let mut item = project(found[0], tree)?;
                    for (k, v) in keys {
                        item.as_object_mut()
                            .context("list-map item invalid")?
                            .insert(k.clone(), v.clone());
                    }
                    out.push(item);
                } else if let Some(value) = k.strip_prefix("v:") {
                    let value: Value = serde_json::from_str(value)?;
                    ensure!(list.contains(&value), "retained set value absent");
                    out.push(value);
                } else {
                    anyhow::bail!("unsupported legacy list field selector; no ownership transfer")
                }
            }
            return Ok(json!(out));
        }
        anyhow::bail!("cannot project retained legacy scalar fields")
    }
    fn merge(dst: &mut Value, src: &Value) {
        if let (Some(a), Some(b)) = (dst.as_object_mut(), src.as_object()) {
            for (k, v) in b {
                if let Some(prev) = a.get_mut(k) {
                    merge(prev, v)
                } else {
                    a.insert(k.clone(), v.clone());
                }
            }
        }
    }
    let mut tree = json!({});
    for entry in v["metadata"]["managedFields"]
        .as_array()
        .context("managedFields absent")?
        .iter()
        .filter(|e| e["manager"] == manager && e["subresource"].as_str().unwrap_or("").is_empty())
    {
        if let Some(t) = subtract(&entry["fieldsV1"], &mut vec![], transferred) {
            merge(&mut tree, &t)
        }
    }
    let mut retained = if tree.as_object().is_some_and(|m| m.is_empty()) {
        json!({})
    } else {
        project(v, &tree)?
    };
    let minimum = relinquish_apply(v);
    merge(&mut retained, &minimum);
    Ok(retained)
}
pub async fn rollback_transfer(
    policy: &Policy,
    snapshot: &Snapshot,
    kubeconfig: &Path,
    receipt_path: &Path,
) -> Result<Value> {
    let digest = hash(&serde_json::to_vec(policy)?);
    let mut receipt: Value = serde_json::from_slice(&std::fs::read(receipt_path)?)?;
    ensure!(
        receipt["policySHA256"] == digest && receipt["targetUID"] == policy.target_uid,
        "field handback receipt mismatch"
    );
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    ensure!(
        get(&client, &server, "/api/v1/namespaces/kube-system").await?["metadata"]["uid"]
            == policy.target_uid,
        "field handback target mismatch"
    );
    let lease = cluster_lease::acquire(
        client.clone(),
        &server,
        &policy.target_uid,
        &uuid::Uuid::new_v4().to_string(),
    )
    .await?;
    let result: Result<()> = async {
        held_handoff(&client, &server, policy, &digest).await?;
        for pin in &policy.objects {
            let matches: Vec<_> = snapshot
                .objects
                .iter()
                .filter(|o| o.path == pin.path)
                .collect();
            ensure!(matches.len() == 1, "original private snapshot absent");
            check(pin, matches[0])?;
            for manager in &pin.relinquish_managers {
                let current = get(&client, &server, &pin.path).await?;
                preserved(pin, &current, &policy.target_uid)?;
                // Restore only this exact manager's original field projection; never hand
                // every desired field to every historical manager or alter live values.
                let mut original = retained_apply(&matches[0].document, manager, &BTreeSet::new())?;
                original["metadata"]["uid"] = current["metadata"]["uid"].clone();
                original["metadata"]["resourceVersion"] =
                    current["metadata"]["resourceVersion"].clone();
                let preview = ssa(&client, &server, &pin.path, &original, manager, true).await?;
                preserved(pin, &preview, &policy.target_uid)?;
                held_handoff(&client, &server, policy, &digest).await?;
                ensure!(
                    lease.healthy(),
                    "coordination lost before old-field handback"
                );
                receipt["state"] = json!("field-handback-outcome-pending");
                receipt["pendingPath"] = json!(pin.path);
                checkpoint(receipt_path, &receipt)?;
                let changed = ssa(&client, &server, &pin.path, &original, manager, false).await?;
                preserved(pin, &changed, &policy.target_uid)?;
            }
            let current = get(&client, &server, &pin.path).await?;
            preserved(pin, &current, &policy.target_uid)?;
            let marker_path = "f:metadata\0f:annotations\0f:infra.pillars.io/adoption-target";
            let native: BTreeSet<_> = manager_fields(&current, NATIVE_MANAGER)
                .into_iter()
                .filter(|p| p != marker_path)
                .collect();
            let mut others = BTreeSet::new();
            for e in current["metadata"]["managedFields"]
                .as_array()
                .context("managedFields absent")?
            {
                if e["manager"] != NATIVE_MANAGER
                    && e["subresource"].as_str().unwrap_or("").is_empty()
                {
                    others.extend(field_paths(&e["fieldsV1"]));
                }
            }
            ensure!(
                native.is_subset(&others),
                "old field handback incomplete; never release native-owned unprotected fields"
            );
            let mut minimum = relinquish_apply(&current);
            minimum["metadata"]["annotations"] =
                json!({"infra.pillars.io/adoption-target":policy.target_uid});
            let preview = ssa(&client, &server, &pin.path, &minimum, NATIVE_MANAGER, true).await?;
            preserved(pin, &preview, &policy.target_uid)?;
            ensure!(
                manager_fields(&preview, NATIVE_MANAGER)
                    .iter()
                    .all(|p| p == marker_path),
                "native desired fields remain in relinquish dry-run"
            );
            held_handoff(&client, &server, policy, &digest).await?;
            ensure!(
                lease.healthy(),
                "coordination lost before native relinquish"
            );
            let changed = ssa(&client, &server, &pin.path, &minimum, NATIVE_MANAGER, false).await?;
            preserved(pin, &changed, &policy.target_uid)?;
            ensure!(
                manager_fields(&changed, NATIVE_MANAGER)
                    .iter()
                    .all(|p| p == marker_path),
                "native desired-field ownership remains"
            );
        }
        receipt["ownershipTransferAttempted"] = json!(false);
        receipt["ownershipTransferred"] = json!(false);
        receipt["state"] = json!("old-fields-restored-reservation-still-held");
        checkpoint(receipt_path, &receipt)?;
        Ok(())
    }
    .await;
    if result.is_err() {
        receipt["state"] = json!("field-handback-failed-or-unknown-old-writer-fenced");
        let _ = checkpoint(receipt_path, &receipt);
    }
    let release = lease.release().await;
    result?;
    release?;
    rollback(policy, kubeconfig, &digest, receipt_path).await
}
pub async fn observe(
    template: &phases::Config,
    prepared: &artifact::Prepared,
    kubeconfig: &Path,
) -> Result<phases::Config> {
    let (client, server) = kube(&std::fs::read_to_string(kubeconfig)?)?;
    let target = get(&client, &server, "/api/v1/namespaces/kube-system").await?;
    ensure!(
        target["metadata"]["uid"] == template.policy.target_uid,
        "observe actual target UID differs from explicit template"
    );
    fn propose(path: String, v: &Value) -> Result<Pin> {
        let managers = v["metadata"]["managedFields"]
            .as_array()
            .context("writer inventory absent")?
            .iter()
            .map(|e| {
                e["manager"]
                    .as_str()
                    .map(str::to_owned)
                    .context("manager missing")
            })
            .collect::<Result<BTreeSet<_>>>()?;
        ensure!(!managers.is_empty(), "no existing writer inventory");
        Ok(Pin {
            path,
            uid: v["metadata"]["uid"].as_str().context("UID absent")?.into(),
            resource_version: v["metadata"]["resourceVersion"]
                .as_str()
                .context("RV absent")?
                .into(),
            content_sha256: hash(&serde_json::to_vec(&content(v)?)?),
            previous_installation: v
                .pointer("/metadata/annotations/infra.pillars.io~1installation")
                .and_then(Value::as_str)
                .map(str::to_owned),
            allowed_managers: managers,
            relinquish_managers: BTreeSet::new(),
        })
    }
    let mut objects = vec![];
    let mut observed = vec![];
    for desired in &prepared.objects {
        let version = desired["apiVersion"]
            .as_str()
            .context("signed apiVersion absent")?;
        let base = if version.contains('/') {
            format!("/apis/{version}")
        } else {
            format!("/api/{version}")
        };
        let discovery = get(&client, &server, &base).await?;
        let resources = discovery["resources"]
            .as_array()
            .context("API resources absent")?;
        let resources: Vec<_> = resources
            .iter()
            .filter(|r| {
                r["kind"] == desired["kind"] && r["name"].as_str().is_some_and(|n| !n.contains('/'))
            })
            .collect();
        ensure!(
            resources.len() == 1,
            "signed GVK cannot be mapped to exact API resource"
        );
        let resource = resources[0]["name"]
            .as_str()
            .context("resource name absent")?;
        let name = desired["metadata"]["name"]
            .as_str()
            .context("signed object name absent")?;
        let path = if resources[0]["namespaced"] == true {
            format!(
                "{base}/namespaces/{}/{resource}/{name}",
                desired["metadata"]["namespace"]
                    .as_str()
                    .context("signed namespace absent")?
            )
        } else {
            format!("{base}/{resource}/{name}")
        };
        let actual = get(&client, &server, &path).await?;
        objects.push(propose(path.clone(), &actual)?);
        observed.push(Observed {
            path,
            document: actual,
        });
    }
    let h = get(&client, &server, &template.policy.handoff.pin.path).await?;
    let state: Value = serde_json::from_str(
        h["data"]["accepted-state.json"]
            .as_str()
            .context("legacy state absent")?,
    )?;
    ensure!(
        state["releaseId"].as_str() == template.policy.handoff.release_id.as_deref()
            && state["acceptedDigest"].as_str()
                == template.policy.handoff.accepted_digest.as_deref()
            && state["appliedDigest"].as_str() == template.policy.handoff.applied_digest.as_deref(),
        "actual legacy state differs from approved artifact pins; refresh and review"
    );
    let snapshot = Snapshot {
        target_uid: template.policy.target_uid.clone(),
        objects: observed,
        handoff: Observed {
            path: template.policy.handoff.pin.path.clone(),
            document: h.clone(),
        },
    };
    artifact::preserves(prepared, &snapshot)?;
    let policy = Policy {
        target_uid: template.policy.target_uid.clone(),
        objects,
        handoff: Handoff {
            pin: propose(template.policy.handoff.pin.path.clone(), &h)?,
            release_id: template.policy.handoff.release_id.clone(),
            accepted_digest: template.policy.handoff.accepted_digest.clone(),
            applied_digest: template.policy.handoff.applied_digest.clone(),
        },
    };
    let mut config: phases::Config = serde_json::from_value(serde_json::to_value(template)?)?;
    config.policy = policy;
    Ok(config)
}
