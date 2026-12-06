//! Explicit source-bound legacy adoption with customer-owned native HTTPS identity.
use anyhow::{ensure, Context, Result};
#[path = "adoption/artifact.rs"]
mod artifact;
#[path = "../cluster_lease.rs"]
mod cluster_lease;
#[path = "adoption/live.rs"]
mod live;
#[path = "adoption/phases.rs"]
mod phases;
#[path="../customer_recipe_schema.rs"] mod customer_recipe_schema;
#[path="../recipe_export.rs"] mod recipe_export;
#[path="adoption/finalize.rs"] mod finalize;
#[path = "../state_lock.rs"]
mod state_lock;
#[cfg(test)]
fn kube(s: &str) -> Result<(reqwest::Client, String)> {
    live::kube(s)
}
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Policy {
    #[serde(rename = "targetUID")]
    target_uid: String,
    objects: Vec<Pin>,
    handoff: Handoff,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Pin {
    path: String,
    uid: String,
    resource_version: String,
    content_sha256: String,
    previous_installation: Option<String>,
    allowed_managers: BTreeSet<String>,
    #[serde(default)]
    relinquish_managers: BTreeSet<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Handoff {
    pin: Pin,
    release_id: Option<String>,
    accepted_digest: Option<String>,
    applied_digest: Option<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Snapshot {
    #[serde(rename = "targetUID")]
    target_uid: String,
    objects: Vec<Observed>,
    handoff: Observed,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Observed {
    path: String,
    document: Value,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Review {
    path: String,
    uid: String,
    resource_version: String,
    content_sha256: String,
}
fn hash(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}
// Include ALL declarative fields (RBAC subjects/rules, ConfigMap data, Secret data,
// metadata labels/annotations, finalizers and ownerReferences), not just spec.
// Exclude only API bookkeeping and controller status. Never print this projection.
fn content(v: &Value) -> Result<Value> {
    let mut out = v.as_object().context("object document required")?.clone();
    out.remove("status");
    let m = out
        .get_mut("metadata")
        .and_then(Value::as_object_mut)
        .context("metadata absent")?;
    for key in [
        "uid",
        "resourceVersion",
        "generation",
        "creationTimestamp",
        "managedFields",
    ] {
        m.remove(key);
    }
    ensure!(
        !m.contains_key("deletionTimestamp"),
        "terminating resources cannot be adopted"
    );
    Ok(Value::Object(out))
}
fn check(pin: &Pin, actual: &Observed) -> Result<Review> {
    ensure!(
        !pin.uid.is_empty() && !pin.resource_version.is_empty(),
        "UID/RV pins mandatory"
    );
    ensure!(
        pin.path == actual.path
            && pin.path.starts_with("/api")
            && !pin.path.contains('?')
            && !pin.path.contains('#'),
        "exact API path mismatch"
    );
    let v = &actual.document;
    ensure!(v["metadata"]["uid"] == pin.uid, "object UID drift");
    ensure!(
        v["metadata"]["resourceVersion"] == pin.resource_version,
        "object resourceVersion drift"
    );
    let owner = v
        .pointer("/metadata/annotations/infra.pillars.io~1installation")
        .and_then(Value::as_str);
    ensure!(
        owner == pin.previous_installation.as_deref(),
        "previous installation owner differs from explicit allowlist"
    );
    ensure!(
        !pin.allowed_managers.is_empty(),
        "manager allowlist required"
    );
    let fields = v["metadata"]["managedFields"]
        .as_array()
        .context("managedFields required for adoption review")?;
    ensure!(
        !fields.is_empty(),
        "empty writer inventory cannot establish ownership"
    );
    for field in fields {
        let manager = field["manager"]
            .as_str()
            .context("writer manager missing")?;
        ensure!(
            pin.allowed_managers.contains(manager),
            "unapproved existing writer manager"
        );
    }
    let digest = hash(&serde_json::to_vec(&content(v)?)?);
    ensure!(pin.content_sha256 == digest, "declarative content drift");
    Ok(Review {
        path: pin.path.clone(),
        uid: pin.uid.clone(),
        resource_version: pin.resource_version.clone(),
        content_sha256: digest,
    })
}
fn review(policy: &Policy, snapshot: &Snapshot) -> Result<Value> {
    ensure!(
        !policy.target_uid.is_empty() && policy.target_uid == snapshot.target_uid,
        "target cluster UID mismatch"
    );
    ensure!(!policy.objects.is_empty(), "empty adoption set forbidden");
    let handoff = check(&policy.handoff.pin, &snapshot.handoff)?;
    let h = &snapshot.handoff.document;
    match (h["apiVersion"].as_str(), h["kind"].as_str()) {
        (Some("kustomize.toolkit.fluxcd.io/v1"), Some("Kustomization"))
        | (Some("helm.toolkit.fluxcd.io/v2"), Some("HelmRelease")) => {
            ensure!(
                h.pointer("/spec/suspend") == Some(&json!(true)),
                "legacy GitOps writer must be explicitly suspended"
            );
            ensure!(
                policy.handoff.release_id.is_none()
                    && policy.handoff.accepted_digest.is_none()
                    && policy.handoff.applied_digest.is_none(),
                "Flux handoff must not specify SSA release"
            );
        }
        (Some("v1"), Some("ConfigMap")) => {
            let state: Value = serde_json::from_str(
                h.pointer("/data/accepted-state.json")
                    .and_then(Value::as_str)
                    .context("accepted SSA state absent")?,
            )?;
            let release = policy
                .handoff
                .release_id
                .as_deref()
                .context("exact legacy SSA release required")?;
            ensure!(
                !release.is_empty() && state["releaseId"] == release && state["suspended"] == true,
                "legacy SSA release must be explicitly suspended"
            );
            ensure!(
                policy
                    .handoff
                    .accepted_digest
                    .as_ref()
                    .is_some_and(|d| state["acceptedDigest"] == *d)
                    && policy
                        .handoff
                        .applied_digest
                        .as_ref()
                        .is_some_and(|d| state["appliedDigest"] == *d),
                "legacy accepted/applied digest pins mismatch"
            );
        }
        _ => anyhow::bail!("unsupported handoff authority; no inferred writer shutdown"),
    }
    let mut paths = BTreeSet::new();
    let mut reviewed = Vec::new();
    for pin in &policy.objects {
        ensure!(
            paths.insert(pin.path.clone()) && pin.path != policy.handoff.pin.path,
            "duplicate or handoff resource in adoption set"
        );
        let matches: Vec<_> = snapshot
            .objects
            .iter()
            .filter(|o| o.path == pin.path)
            .collect();
        ensure!(matches.len() == 1, "missing or duplicate observed resource");
        reviewed.push(check(pin, matches[0])?);
    }
    ensure!(
        snapshot.objects.len() == policy.objects.len(),
        "unreviewed resource in snapshot"
    );
    Ok(
        json!({"schemaVersion":1,"targetUID":policy.target_uid,"state":"reviewed_snapshot_only","objects":reviewed,"handoff":handoff,"policySha256":hash(&serde_json::to_vec(policy)?),"writesPerformed":false,"adopted":false,"upgradeAuthorized":false,"requiresFreshLivePreflight":true,"requiresLegacyWriterHandoff":true,"requiresNativeCoordination":true,"rollback":"No mutation performed; future metadata claim must retain previous ownership and use UID/RV CAS for reversal"}),
    )
}
#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).is_some_and(|m| m == "--help" || m == "-h") {
        println!("pillars-adoption observe|plan|reconcile|rollback --config FILE --kubeconfig FILE --state-dir DIR --receipt FILE [--approve --expect-digest SHA]\nExplicit legacy handoff; no default-catalog or force adoption. Production use requires reviewed original artifact and suspended old-writer protocol.");
        return Ok(());
    }
    if let Some(result)=finalize::run(&args).await?{println!("{}",serde_json::to_string_pretty(&result)?);return Ok(())}
    if let Some(result) = phases::run(&args).await? {
        println!("{}", serde_json::to_string_pretty(&result)?);
        return Ok(());
    }
    if args
        .get(1)
        .is_some_and(|m| m == "reserve-live" || m == "rollback-live")
    {
        ensure!(args.len()==7 && args[4]=="--approve", "usage: pillars-adoption reserve-live POLICY.json KUBECONFIG --approve POLICY-SHA PRIVATE-RECEIPT.json");
        let policy: Policy = serde_json::from_slice(&std::fs::read(&args[2])?)?;
        let result = if args[1] == "reserve-live" {
            live::reserve(
                &policy,
                std::path::Path::new(&args[3]),
                &args[5],
                std::path::Path::new(&args[6]),
            )
            .await?
        } else {
            live::rollback(
                &policy,
                std::path::Path::new(&args[3]),
                &args[5],
                std::path::Path::new(&args[6]),
            )
            .await?
        };
        println!("{}", serde_json::to_string_pretty(&result)?);
        return Ok(());
    }
    if args.get(1).map(String::as_str) == Some("plan-live") {
        ensure!(
            args.len() == 5,
            "usage: pillars-adoption plan-live POLICY.json KUBECONFIG PRIVATE-SNAPSHOT-OUTPUT.json"
        );
        let policy: Policy = serde_json::from_slice(&std::fs::read(&args[2])?)?;
        println!(
            "{}",
            serde_json::to_string_pretty(
                &live::plan(
                    &policy,
                    std::path::Path::new(&args[3]),
                    std::path::Path::new(&args[4])
                )
                .await?
            )?
        );
        return Ok(());
    }
    ensure!(
        args.len() == 3,
        "usage: pillars-adoption POLICY.json PRIVATE-SNAPSHOT.json (offline review only)"
    );
    let policy: Policy =
        serde_json::from_slice(&std::fs::read(&args[1])?).context("invalid policy")?;
    let snapshot: Snapshot =
        serde_json::from_slice(&std::fs::read(&args[2])?).context("invalid private snapshot")?;
    println!(
        "{}",
        serde_json::to_string_pretty(&review(&policy, &snapshot)?)?
    );
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    fn observed(path: &str, kind: &str, spec: Value) -> Observed {
        Observed {
            path: path.into(),
            document: json!({"apiVersion":"v1","kind":kind,"metadata":{"name":"sample","uid":"object-uid","resourceVersion":"7","managedFields":[{"manager":"legacy-ssa"}]},"spec":spec}),
        }
    }
    fn pin(v: &Observed) -> Pin {
        Pin {
            path: v.path.clone(),
            uid: "object-uid".into(),
            resource_version: "7".into(),
            content_sha256: hash(&serde_json::to_vec(&content(&v.document).unwrap()).unwrap()),
            previous_installation: None,
            allowed_managers: BTreeSet::from(["legacy-ssa".into()]),
            relinquish_managers: BTreeSet::from(["legacy-ssa".into()]),
        }
    }
    pub(super) fn fixture() -> (Policy, Snapshot) {
        let object = observed(
            "/apis/apps/v1/namespaces/kube-system/daemonsets/cilium",
            "DaemonSet",
            json!({"template":{"safe":"preserve"}}),
        );
        let mut handoff = observed(
            "/api/v1/namespaces/legacy/configmaps/ssa-state",
            "ConfigMap",
            json!({}),
        );
        handoff.document["data"] = json!({"accepted-state.json":json!({"releaseId":"legacy-network","suspended":true,"acceptedDigest":"sha256:old","appliedDigest":"sha256:old"}).to_string()});
        (
            Policy {
                target_uid: "cluster".into(),
                objects: vec![pin(&object)],
                handoff: Handoff {
                    pin: pin(&handoff),
                    release_id: Some("legacy-network".into()),
                    accepted_digest: Some("sha256:old".into()),
                    applied_digest: Some("sha256:old".into()),
                },
            },
            Snapshot {
                target_uid: "cluster".into(),
                objects: vec![object],
                handoff,
            },
        )
    }
    #[test]
    fn preserves_config_and_never_claims_mutation() {
        let (p, s) = fixture();
        let r = review(&p, &s).unwrap();
        assert_eq!(r["adopted"], false);
        assert_eq!(r["writesPerformed"], false);
        assert!(!r.to_string().contains("preserve"));
    }
    #[test]
    fn rejects_target_uid_rv_spec_owner_and_new_writer_drift() {
        for case in 0..6 {
            let (p, mut s) = fixture();
            match case {
                0 => s.target_uid = "other".into(),
                1 => s.objects[0].document["metadata"]["uid"] = json!("replacement"),
                2 => s.objects[0].document["metadata"]["resourceVersion"] = json!("8"),
                3 => s.objects[0].document["spec"]["changed"] = json!(true),
                4 => {
                    s.objects[0].document["metadata"]["annotations"] =
                        json!({"infra.pillars.io/installation":"foreign"})
                }
                _ => {
                    s.objects[0].document["metadata"]["managedFields"] =
                        json!([{"manager":"unreviewed-controller"}])
                }
            };
            assert!(review(&p, &s).is_err(), "case {case}");
        }
    }
    #[test]
    fn refuses_unsuspended_handoff_even_when_repinned() {
        let (mut p, mut s) = fixture();
        s.handoff.document["data"]["accepted-state.json"] =
            json!(json!({"releaseId":"legacy-network","suspended":false}).to_string());
        p.handoff.pin = pin(&s.handoff);
        assert!(review(&p, &s).is_err());
    }
    #[test]
    fn configmap_secret_rbac_and_service_fields_are_all_bound() {
        for key in ["data", "rules", "subjects", "spec"] {
            let mut o = observed("/api/v1/namespaces/x/secrets/x", "Secret", json!({}));
            let p = pin(&o);
            o.document[key] = json!({"changed":"sensitive-never-output"});
            assert!(check(&p, &o).is_err());
        }
    }
    #[test]
    fn rejects_extra_and_duplicate_objects() {
        let (p, mut s) = fixture();
        s.objects.push(observed(
            "/api/v1/namespaces/x/configmaps/x",
            "ConfigMap",
            json!({}),
        ));
        assert!(review(&p, &s).is_err());
    }
}
