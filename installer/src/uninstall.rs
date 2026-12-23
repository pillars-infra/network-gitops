//! Conservative retained uninstall. No namespace/data deletion or implicit garbage collection.
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::HashSet, time::Duration};
const SCHEMA: &str = "infra.pillars.io/retained-uninstall/v1";
#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Frozen {
    pub component: String,
    pub path: String,
    pub api_version: String,
    pub kind: String,
    pub namespace: String,
    pub name: String,
    pub uid: String,
    pub resource_version: String,
    pub root: bool,
    pub depth: u32,
    pub owner_refs: Vec<Value>,
    pub lineage_parents: Vec<String>,
    pub semantic_hash: String,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct UninstallPlan {
    pub schema_version: String,
    pub target_uid: String,
    pub profile: String,
    pub namespace: String,
    pub release_digest: String,
    pub install_digest: String,
    pub created_at_epoch: i64,
    pub delete: Vec<Frozen>,
    pub lineage: Vec<Frozen>,
    pub selectors: Vec<Value>,
    pub absent: Vec<String>,
    pub retained: Vec<Value>,
    pub digest: String,
}
fn rest_path(d: &Value) -> Result<Option<String>> {
    let av = d["apiVersion"]
        .as_str()
        .context("resource API version absent")?;
    let kind = d["kind"].as_str().context("resource kind absent")?;
    let (prefix, plural, namespaced) = match (av, kind) {
        ("apps/v1", "Deployment") => ("/apis/apps/v1", "deployments", true),
        ("apps/v1", "DaemonSet") => ("/apis/apps/v1", "daemonsets", true),
        ("apps/v1", "StatefulSet") => ("/apis/apps/v1", "statefulsets", true),
        ("apps/v1", "ReplicaSet") => ("/apis/apps/v1", "replicasets", true),
        ("batch/v1", "Job") => ("/apis/batch/v1", "jobs", true),
        ("v1", "Pod") => ("/api/v1", "pods", true),
        ("v1", "Service") => ("/api/v1", "services", true),
        ("v1", "ServiceAccount") => ("/api/v1", "serviceaccounts", true),
        ("rbac.authorization.k8s.io/v1", "Role") => {
            ("/apis/rbac.authorization.k8s.io/v1", "roles", true)
        }
        ("rbac.authorization.k8s.io/v1", "RoleBinding") => {
            ("/apis/rbac.authorization.k8s.io/v1", "rolebindings", true)
        }
        ("rbac.authorization.k8s.io/v1", "ClusterRole") => {
            ("/apis/rbac.authorization.k8s.io/v1", "clusterroles", false)
        }
        ("rbac.authorization.k8s.io/v1", "ClusterRoleBinding") => (
            "/apis/rbac.authorization.k8s.io/v1",
            "clusterrolebindings",
            false,
        ),
        _ => return Ok(None),
    };
    let name = d["metadata"]["name"]
        .as_str()
        .context("resource name absent")?;
    ensure!(
        !name.is_empty() && name.len() <= 253 && name.split('.').all(crate::profiles::namespace_ok),
        "invalid resource name"
    );
    let ns = if namespaced {
        let ns = d["metadata"]["namespace"]
            .as_str()
            .context("resource namespace absent")?;
        ensure!(crate::profiles::namespace_ok(ns), "invalid namespace");
        format!("/namespaces/{ns}")
    } else {
        ensure!(
            d["metadata"]["namespace"].is_null(),
            "cluster resource has namespace"
        );
        String::new()
    };
    Ok(Some(format!("{prefix}{ns}/{plural}/{name}")))
}
fn candidates(p: &crate::Plan) -> Result<(Vec<(String, Value)>, Vec<Value>)> {
    let f = p
        .full
        .as_ref()
        .context("retained uninstall requires a catalog profile")?;
    ensure!(
        ["management", "edge", "outside-computers"].contains(&f.profile.as_str())
            && crate::profiles::namespace_ok(&f.namespace),
        "invalid product profile or namespace"
    );
    let mut deletes = Vec::new();
    let mut retained = Vec::new();
    let mut paths = HashSet::new();
    for u in f.units.iter().rev() {
        if u.builtin.is_some() {
            continue;
        }
        let d = u.document.as_ref().context("catalog document absent")?;
        if u.component == "cilium" || u.ownership != "infra-managed" || rest_path(d)?.is_none() {
            retained.push(json!({"component":u.component,"resourceId":u.resource_id,"kind":d["kind"],"reason":if u.component=="cilium"{"foundation retained"}else{"data/shared/unsupported kind retained"}}));
            continue;
        }
        let path = rest_path(d)?.unwrap();
        ensure!(paths.insert(path), "duplicate uninstall resource");
        // A namespaced resource may never escape this exact profile namespace.
        if let Some(ns) = d["metadata"]["namespace"].as_str() {
            ensure!(ns == f.namespace, "resource namespace escapes profile");
        }
        deletes.push((u.component.clone(), d.clone()));
    }
    for name in ["pillars-invitation-task", "pillars-consumer-task"] {
        for (av, kind) in [
            ("v1", "ServiceAccount"),
            ("rbac.authorization.k8s.io/v1", "Role"),
            ("rbac.authorization.k8s.io/v1", "RoleBinding"),
        ] {
            let d = json!({"apiVersion":av,"kind":kind,"metadata":{"name":name,"namespace":f.namespace}});
            let path = rest_path(&d)?.unwrap();
            if paths.insert(path) {
                deletes.push(("native-task-identity".into(), d));
            }
        }
    }
    retained.push(json!({"scope":"all Namespaces, Secrets, CRDs, ConfigMaps, PVCs/PVs, custom resources and runtime observations","reason":"never deleted; customer data and identities retained"}));
    Ok((deletes, retained))
}
fn digest(plan: &UninstallPlan) -> Result<String> {
    let mut copy = plan.clone();
    copy.digest.clear();
    Ok(crate::hash(&serde_json::to_vec(&copy)?))
}
fn owner(p: &crate::Plan, d: &Value, expected: &Value) -> Result<()> {
    ensure!(
        d["metadata"]["annotations"]["infra.pillars.io/installation"] == p.target,
        "foreign resource owner; refusing uninstall"
    );
    for key in ["apiVersion", "kind"] {
        ensure!(d[key] == expected[key], "resource identity mismatch");
    }
    for key in ["name", "namespace"] {
        ensure!(
            d["metadata"][key] == expected["metadata"][key],
            "resource name/namespace mismatch"
        );
    }
    ensure!(
        d["metadata"]["deletionTimestamp"].is_null(),
        "resource is already terminating; no force cleanup"
    );
    Ok(())
}
async fn target(p: &crate::Plan) -> Result<()> {
    let ns = crate::execution::existing(p, "/api/v1/namespaces/kube-system")
        .await?
        .context("target cluster absent")?;
    ensure!(
        ns["metadata"]["uid"] == p.target,
        "target cluster UID changed"
    );
    Ok(())
}
fn semantic_hash(live: &Value) -> Result<String> {
    let mut value = live.clone();
    let root = value
        .as_object_mut()
        .context("resource must be an object")?;
    root.remove("status");
    let m = &live["metadata"];
    root.insert("metadata".into(),json!({"name":m["name"],"namespace":m["namespace"],"labels":m["labels"],"annotations":m["annotations"],"finalizers":m["finalizers"],"generateName":m["generateName"]}));
    Ok(crate::hash(&serde_json::to_vec(&value)?))
}
fn runtime(kind: &str) -> bool {
    [
        "Deployment",
        "DaemonSet",
        "StatefulSet",
        "ReplicaSet",
        "Job",
        "Pod",
    ]
    .contains(&kind)
}
fn owner_matches(owner: &Value, parent: &Frozen) -> bool {
    owner["uid"] == parent.uid
        && owner["name"] == parent.name
        && owner["kind"] == parent.kind
        && owner["apiVersion"] == parent.api_version
}
fn refs(v: &Value) -> Vec<Value> {
    v["metadata"]["ownerReferences"]
        .as_array()
        .cloned()
        .unwrap_or_default()
}
fn freeze(component: String, live: &Value, root: bool, depth: u32) -> Result<Frozen> {
    let path = rest_path(live)?.context("unsupported frozen kind")?;
    Ok(Frozen {
        component,
        path,
        api_version: live["apiVersion"].as_str().context("API absent")?.into(),
        kind: live["kind"].as_str().context("kind absent")?.into(),
        namespace: live["metadata"]["namespace"].as_str().unwrap_or("").into(),
        name: live["metadata"]["name"]
            .as_str()
            .context("name absent")?
            .into(),
        uid: live["metadata"]["uid"]
            .as_str()
            .filter(|s| !s.is_empty())
            .context("resource UID absent")?
            .into(),
        resource_version: live["metadata"]["resourceVersion"]
            .as_str()
            .filter(|s| !s.is_empty())
            .context("resource version absent")?
            .into(),
        root,
        depth,
        lineage_parents: refs(live)
            .iter()
            .filter_map(|o| o["uid"].as_str().map(str::to_owned))
            .collect(),
        owner_refs: refs(live),
        semantic_hash: semantic_hash(live)?,
    })
}
async fn inventory(p: &crate::Plan, ns: &str) -> Result<Vec<Value>> {
    let mut result = Vec::new();
    for (api, kind, base, plural) in [
        ("apps/v1", "ReplicaSet", "/apis/apps/v1", "replicasets"),
        ("batch/v1", "Job", "/apis/batch/v1", "jobs"),
        ("v1", "Pod", "/api/v1", "pods"),
    ] {
        // Discover metadata only; full GET is restricted to children of approved owner UIDs.
        let r = p
            .client
            .get(format!(
                "{}{base}/namespaces/{ns}/{plural}?limit=500",
                p.server
            ))
            .header(
                "Accept",
                "application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1,application/json",
            )
            .timeout(Duration::from_secs(5))
            .send()
            .await?;
        ensure!(
            r.status().is_success(),
            "runtime inventory read rejected (status {})",
            r.status()
        );
        let v: Value = r.json().await?;
        ensure!(
            v["metadata"]["continue"].as_str().unwrap_or("").is_empty(),
            "runtime inventory exceeds bounded plan; no partial discovery allowed"
        );
        let empty=Vec::new();
        let items=if let Some(items)=v["items"].as_array(){items}else if v["items"].is_null() && v["kind"].as_str().is_some_and(|k|k.ends_with("List")) && v["metadata"]["resourceVersion"].is_string(){&empty}else{anyhow::bail!("runtime inventory malformed for {kind}")};
        ensure!(items.len() <= 500, "runtime inventory too large");
        for item in items {
            let mut d = json!({"apiVersion":api,"kind":kind,"metadata":item["metadata"]});
            ensure!(
                d["metadata"]["namespace"] == ns,
                "runtime namespace mismatch"
            );
            d["metadata"]["namespace"] = json!(ns);
            result.push(d);
        }
    }
    Ok(result)
}
fn selector(live: &Value) -> Option<Value> {
    if live["kind"] == "Pod" {
        return None;
    }
    let s = &live["spec"]["selector"];
    if s.is_object() {
        Some(
            json!({"rootUID":live["metadata"]["uid"],"namespace":live["metadata"]["namespace"],"selector":s}),
        )
    } else {
        None
    }
}
fn labels_match(selector: &Value, labels: &Value) -> Result<bool> {
    let s = &selector["selector"];
    let mut terms = 0;
    if let Some(map) = s["matchLabels"].as_object() {
        for (k, v) in map {
            terms += 1;
            if labels[k] != *v {
                return Ok(false);
            }
        }
    }
    if let Some(expressions) = s["matchExpressions"].as_array() {
        for e in expressions {
            terms += 1;
            let key = e["key"].as_str().context("selector key absent")?;
            let exists = labels.get(key).is_some();
            let contains = e["values"]
                .as_array()
                .is_some_and(|vs| vs.contains(&labels[key]));
            let yes = match e["operator"].as_str() {
                Some("In") => exists && contains,
                Some("NotIn") => !exists || !contains,
                Some("Exists") => exists,
                Some("DoesNotExist") => !exists,
                _ => anyhow::bail!("unsupported runtime selector"),
            };
            if !yes {
                return Ok(false);
            }
        }
    }
    ensure!(
        terms > 0,
        "empty runtime selector cannot establish ownership"
    );
    Ok(true)
}
pub async fn plan(p: &crate::Plan) -> Result<UninstallPlan> {
    target(p).await?;
    let f = p.full.as_ref().context("full profile absent")?;
    let (docs, retained) = candidates(p)?;
    let mut delete = Vec::new();
    let mut absent = Vec::new();
    let mut selectors = Vec::new();
    for (component, expected) in docs {
        let path = rest_path(&expected)?.unwrap();
        if let Some(live) = crate::execution::existing(p, &path).await? {
            owner(p, &live, &expected)?;
            if runtime(live["kind"].as_str().unwrap_or("")) {
                if let Some(s) = selector(&live) {
                    selectors.push(s)
                }
            }
            delete.push(freeze(component, &live, true, 0)?);
        } else {
            if runtime(expected["kind"].as_str().unwrap_or("")) && expected["spec"]["selector"].is_object() {
                selectors.push(json!({"catalogPath":path,"rootUID":null,"namespace":f.namespace,"selector":expected["spec"]["selector"]}));
            }
            absent.push(path)
        }
    }
    if delete.iter().any(|r| runtime(&r.kind)) {
        let items = inventory(p, &f.namespace).await?;
        for depth in 1..=8 {
            let known = delete.iter().map(|r| r.uid.clone()).collect::<HashSet<_>>();
            let mut added = 0;
            for meta in &items {
                let uid = meta["metadata"]["uid"]
                    .as_str()
                    .context("runtime UID absent")?;
                if known.contains(uid) {
                    continue;
                }
                let owners = refs(meta);
                if !owners
                    .iter()
                    .any(|o| o["uid"].as_str().is_some_and(|u| known.contains(u)))
                {
                    continue;
                }
                ensure!(
                    owners.iter().all(|o| delete
                        .iter()
                        .any(|parent| known.contains(&parent.uid) && owner_matches(o, parent))),
                    "runtime child has shared/foreign/mismatched owners; refusing deletion"
                );
                let path = rest_path(meta)?.unwrap();
                let live = crate::execution::existing(p, &path)
                    .await?
                    .context("runtime changed during graph discovery")?;
                ensure!(
                    live["metadata"]["uid"] == uid && refs(&live) == owners,
                    "runtime owner graph changed during plan"
                );
                ensure!(
                    live["metadata"]["deletionTimestamp"].is_null(),
                    "runtime child terminating; replan later"
                );
                if let Some(s) = selector(&live) {
                    selectors.push(s)
                }
                delete.push(freeze(
                    "approved-runtime-child".into(),
                    &live,
                    false,
                    depth,
                )?);
                added += 1;
            }
            if added == 0 {
                break;
            }
            ensure!(depth < 8, "runtime graph exceeds bounded depth");
        }
    }
    delete.sort_by_key(|r| {
        (
            if runtime(&r.kind) {
                if r.kind == "Pod" {
                    20
                } else {
                    r.depth
                }
            } else {
                30
            },
            r.path.clone(),
        )
    });
    let mut result = UninstallPlan {
        schema_version: SCHEMA.into(),
        target_uid: p.target.clone(),
        profile: f.profile.clone(),
        namespace: f.namespace.clone(),
        release_digest: f.release_digest.clone(),
        install_digest: p.digest.clone(),
        created_at_epoch: time::OffsetDateTime::now_utc().unix_timestamp(),
        delete,
        lineage: vec![],
        selectors,
        absent,
        retained,
        digest: String::new(),
    };
    result.digest = digest(&result)?;
    Ok(result)
}

/// Replan using a caller-reviewed historical UID graph. No selector-only orphan adoption.
pub async fn replan(
    p: &crate::Plan,
    old: &UninstallPlan,
    old_digest: &str,
) -> Result<UninstallPlan> {
    ensure!(
        old.digest == old_digest && digest(old)? == old_digest,
        "previous reviewed plan digest mismatch"
    );
    let mut checked = old.clone();
    checked.created_at_epoch = time::OffsetDateTime::now_utc().unix_timestamp();
    checked.digest = digest(&checked)?;
    validate(p, &checked, &checked.digest)?;
    let mut fresh = plan(p).await?;
    let mut gone = HashSet::new();
    let mut historical = Vec::new();
    let mut survivors = Vec::new();
    for r in old.delete.iter().chain(old.lineage.iter()) {
        if let Some(live) = crate::execution::existing(p, &r.path).await? {
            ensure!(
                live["metadata"]["uid"] == r.uid,
                "historical resource recreated; explicit owner review required"
            );
            survivors.push((r, live));
        } else {
            gone.insert(r.uid.clone());
            historical.push(r.clone());
        }
    }
    for (r, live) in survivors {
        // A new plan may freeze a new status-only RV, but never a semantic/owner mutation.
        let mut check = r.clone();
        check.resource_version = live["metadata"]["resourceVersion"]
            .as_str()
            .context("resource RV absent")?
            .into();
        match_live(p, &check, &live, &gone)?;
        if !fresh.delete.iter().any(|x| x.uid == r.uid) {
            let mut current = freeze(r.component.clone(), &live, r.root, r.depth)?;
            current.lineage_parents = r.lineage_parents.clone();
            fresh.delete.push(current);
        }
    }
    for h in historical {
        if !fresh.lineage.iter().any(|x| x.uid == h.uid) {
            fresh.lineage.push(h)
        }
    }
    for sel in &old.selectors {
        if !fresh.selectors.contains(sel) {
            fresh.selectors.push(sel.clone())
        }
    }
    // New descendants still require a live owner UID in the reviewed lineage.
    if !fresh.delete.is_empty() {
        let items = inventory(p, &fresh.namespace).await?;
        for _ in 0..8 {
            let mut added = 0;
            for meta in &items {
                let uid = meta["metadata"]["uid"]
                    .as_str()
                    .context("runtime UID absent")?;
                if fresh
                    .delete
                    .iter()
                    .chain(fresh.lineage.iter())
                    .any(|x| x.uid == uid)
                {
                    continue;
                }
                let owners = refs(meta);
                let parents = owners
                    .iter()
                    .filter_map(|o| o["uid"].as_str())
                    .map(|uid| {
                        fresh
                            .delete
                            .iter()
                            .chain(fresh.lineage.iter())
                            .find(|r| r.uid == uid)
                    })
                    .collect::<Vec<_>>();
                if !parents.iter().any(|p| p.is_some()) {
                    continue;
                }
                ensure!(
                    !parents.is_empty()
                        && owners.iter().all(|o| fresh
                            .delete
                            .iter()
                            .chain(fresh.lineage.iter())
                            .any(|r| owner_matches(o, r))),
                    "new descendant has foreign/shared/mismatched owner"
                );
                let depth = parents.iter().map(|p| p.unwrap().depth).max().unwrap() + 1;
                ensure!(depth <= 8, "runtime lineage too deep");
                let live = crate::execution::existing(p, &rest_path(meta)?.unwrap())
                    .await?
                    .context("runtime disappeared during replan")?;
                ensure!(
                    refs(&live) == owners && live["metadata"]["uid"] == uid,
                    "runtime owner changed during replan"
                );
                if let Some(sel) = selector(&live) {
                    fresh.selectors.push(sel)
                }
                fresh.delete.push(freeze(
                    "reviewed-new-descendant".into(),
                    &live,
                    false,
                    depth,
                )?);
                added += 1;
            }
            if added == 0 {
                break;
            }
        }
    }
    fresh.delete.sort_by_key(|r| {
        (
            if runtime(&r.kind) {
                if r.kind == "Pod" {
                    20
                } else {
                    r.depth
                }
            } else {
                30
            },
            r.path.clone(),
        )
    });
    fresh.created_at_epoch = time::OffsetDateTime::now_utc().unix_timestamp();
    fresh.digest = digest(&fresh)?;
    validate(p, &fresh, &fresh.digest)?;
    Ok(fresh)
}

fn validate(p: &crate::Plan, v: &UninstallPlan, approved: &str) -> Result<()> {
    ensure!(
        v.schema_version == SCHEMA && v.digest == approved && v.digest == digest(v)?,
        "reviewed uninstall digest mismatch"
    );
    let f = p.full.as_ref().context("full profile absent")?;
    ensure!(
        v.target_uid == p.target
            && v.profile == f.profile
            && v.namespace == f.namespace
            && v.release_digest == f.release_digest
            && v.install_digest == p.digest,
        "uninstall target/profile/release changed"
    );
    let age = time::OffsetDateTime::now_utc().unix_timestamp() - v.created_at_epoch;
    ensure!(
        (0..=900).contains(&age),
        "uninstall plan expired or has future timestamp"
    );
    let (docs, retained) = candidates(p)?;
    ensure!(
        v.retained == retained,
        "retention policy changed; replan required"
    );
    let allowed = docs
        .iter()
        .map(|(_, d)| Ok(rest_path(d)?.unwrap()))
        .collect::<Result<HashSet<_>>>()?;
    let mut seen = HashSet::new();
    for r in &v.delete {
        let mut d = json!({"apiVersion":r.api_version,"kind":r.kind,"metadata":{"name":r.name}});
        if !r.namespace.is_empty() {
            d["metadata"]["namespace"] = json!(r.namespace)
        }
        ensure!(
            rest_path(&d)?.as_deref() == Some(r.path.as_str())
                && (if r.root {
                    allowed.contains(&r.path)
                } else {
                    r.namespace == f.namespace
                        && ["ReplicaSet", "Job", "Pod"].contains(&r.kind.as_str())
                })
                && seen.insert(r.path.clone())
                && !r.uid.is_empty()
                && !r.resource_version.is_empty(),
            "uninstall resource escapes approved catalog"
        );
    }
    for path in &v.absent {
        ensure!(
            allowed.contains(path) && seen.insert(path.clone()),
            "uninstall absent resource escapes catalog"
        );
    }
    let roots = v
        .delete
        .iter()
        .filter(|r| r.root)
        .map(|r| r.path.clone())
        .chain(v.absent.iter().cloned())
        .collect::<HashSet<_>>();
    ensure!(roots == allowed, "uninstall plan omitted catalog roots");
    let all = v.delete.iter().chain(v.lineage.iter()).collect::<Vec<_>>();
    let mut uids = HashSet::new();
    for r in &all {
        ensure!(
            uids.insert(&r.uid) && r.semantic_hash.len() == 64,
            "duplicate runtime UID or invalid semantic hash"
        );
        let mut d = json!({"apiVersion":r.api_version,"kind":r.kind,"metadata":{"name":r.name}});
        if !r.namespace.is_empty() {
            d["metadata"]["namespace"] = json!(r.namespace)
        }
        ensure!(
            rest_path(&d)?.as_deref() == Some(r.path.as_str()),
            "lineage path invalid"
        );
        if r.root {
            ensure!(allowed.contains(&r.path), "historical root escapes catalog");
        } else {
            ensure!(
                r.namespace == f.namespace
                    && ["ReplicaSet", "Job", "Pod"].contains(&r.kind.as_str())
                    && !r.lineage_parents.is_empty()
                    && r.lineage_parents.iter().all(|uid| all
                        .iter()
                        .any(|parent| parent.uid == *uid
                            && parent.depth < r.depth
                            && runtime(&parent.kind))),
                "runtime child lacks approved parent UID lineage"
            );
        }
    }
    for selector in &v.selectors {
        ensure!(
            selector["namespace"] == f.namespace
                && (all.iter().any(|r| selector["rootUID"] == r.uid && runtime(&r.kind)) ||
                    (selector["rootUID"].is_null() && docs.iter().any(|(_,d)|rest_path(d).ok().flatten().is_some_and(|path|selector["catalogPath"]==path) && runtime(d["kind"].as_str().unwrap_or("")) && d["spec"]["selector"]==selector["selector"]))),
            "selector escapes approved lineage"
        );
    }
    Ok(())
}
fn match_live(p: &crate::Plan, r: &Frozen, live: &Value, gone: &HashSet<String>) -> Result<String> {
    ensure!(
        live["apiVersion"] == r.api_version
            && live["kind"] == r.kind
            && live["metadata"]["name"] == r.name
            && live["metadata"]["namespace"].as_str().unwrap_or("") == r.namespace
            && live["metadata"]["uid"] == r.uid,
        "resource changed or recreated; replan required"
    );
    if r.root {
        ensure!(
            live["metadata"]["annotations"]["infra.pillars.io/installation"] == p.target,
            "foreign resource owner"
        );
    }
    ensure!(
        live["metadata"]["deletionTimestamp"].is_null() && semantic_hash(live)? == r.semantic_hash,
        "runtime semantic change or terminating object; replan required"
    );
    let current = refs(live);
    ensure!(
        current.iter().all(|o| r.owner_refs.contains(o)),
        "runtime gained/changed owner reference"
    );
    let removed = r
        .owner_refs
        .iter()
        .filter(|o| !current.contains(o))
        .collect::<Vec<_>>();
    ensure!(
        removed
            .iter()
            .all(|o| o["uid"].as_str().is_some_and(|u| gone.contains(u))),
        "unapproved owner reference removal"
    );
    let rv = live["metadata"]["resourceVersion"]
        .as_str()
        .filter(|s| !s.is_empty())
        .context("runtime RV absent")?;
    ensure!(
        rv == r.resource_version || !removed.is_empty(),
        "resource version changed without approved GC reference removal; replan required"
    );
    Ok(rv.into())
}
async fn unplanned(p: &crate::Plan, v: &UninstallPlan) -> Result<Vec<Value>> {
    if v.selectors.is_empty() && !v.delete.iter().any(|r| runtime(&r.kind)) {
        return Ok(vec![]);
    }
    let approved = v
        .delete
        .iter()
        .map(|r| r.uid.as_str())
        .collect::<HashSet<_>>();
    let mut extra = Vec::new();
    for meta in inventory(p, &v.namespace).await? {
        let uid = meta["metadata"]["uid"]
            .as_str()
            .context("inventory UID absent")?;
        if approved.contains(uid) {
            continue;
        }
        let lineage = refs(&meta)
            .iter()
            .any(|o| o["uid"].as_str().is_some_and(|u| approved.contains(u)));
        let mut selected = false;
        for s in &v.selectors {
            if labels_match(s, &meta["metadata"]["labels"])? {
                selected = true;
                break;
            }
        }
        if lineage || selected {
            extra.push(json!({"kind":meta["kind"],"name":meta["metadata"]["name"],"uid":uid,"resourceVersion":meta["metadata"]["resourceVersion"],"reason":"not in reviewed runtime UID graph; never deleted automatically"}));
        }
    }
    Ok(extra)
}

pub async fn execute(
    p: &crate::Plan,
    v: &UninstallPlan,
    approved: &str,
    approve: bool,
) -> Result<Value> {
    ensure!(approve, "uninstall execute requires --approve");
    validate(p, v, approved)?;
    target(p).await?;
    let lease = crate::cluster_lease::ClusterLease::acquire(
        p.client.clone(),
        &p.server,
        &p.target,
        &format!("uninstall-{}", crate::id()),
    )
    .await?;
    let result=async {
        // Preflight every candidate before the first deletion. Partial progress is still possible;
        // every later DELETE is fenced again and conditional on the original UID AND RV.
        let mut historical_gone=HashSet::new();for r in &v.lineage{ensure!(crate::execution::existing(p,&r.path).await?.is_none(),"historical owner was recreated; replan refused");historical_gone.insert(r.uid.clone());}
        for r in &v.delete {let live=crate::execution::existing(p,&r.path).await?.context("planned resource disappeared; replan required")?;match_live(p,r,&live,&historical_gone)?;}
        for path in &v.absent {ensure!(crate::execution::existing(p,path).await?.is_none(),"resource appeared after review; replan required");}
        let mut deleted=Vec::new();let mut gone=historical_gone;for r in &v.delete {
            let extra=unplanned(p,v).await?;if !extra.is_empty(){return Ok(json!({"state":"incomplete_replan_required","digest":v.digest,"deleted":deleted,"unplannedRuntime":extra,"workloadsStopped":false,"completeProductUninstallVerified":false}));}ensure!(!crate::stopping()&&lease.healthy(),"coordination lost before uninstall write");target(p).await?;let live=crate::execution::existing(p,&r.path).await?.context("resource disappeared during uninstall")?;let current_rv=match_live(p,r,&live,&gone)?;ensure!(!crate::stopping()&&lease.healthy(),"coordination lost immediately before conditional deletion");
            let response=p.client.delete(format!("{}{}",p.server,r.path)).timeout(Duration::from_secs(5)).json(&json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":r.uid,"resourceVersion":current_rv},"propagationPolicy":"Orphan"})).send().await?;
            ensure!(lease.healthy()&&response.status().is_success(),"conditional uninstall deletion rejected; partial progress possible (status {})",response.status());
            // A finalizer may retain this resource. Never strip it or report it gone.
            let deadline=tokio::time::Instant::now()+Duration::from_secs(90);loop{ensure!(!crate::stopping()&&lease.healthy(),"coordination lost waiting for conditional deletion");if let Some(still)=crate::execution::existing(p,&r.path).await?{ensure!(still["metadata"]["uid"]==r.uid,"resource recreated during uninstall; replan required");ensure!(tokio::time::Instant::now()<deadline,"resource still terminating; no force/finalizer cleanup");tokio::time::sleep(Duration::from_millis(200)).await;}else{break}}
            gone.insert(r.uid.clone());deleted.push(json!({"path":r.path,"uid":r.uid}));
        }
        for r in &v.delete{ensure!(crate::execution::existing(p,&r.path).await?.is_none(),"approved runtime reappeared after deletion; incomplete");}
        let extra=unplanned(p,v).await?;let stopped=extra.is_empty();
        Ok::<_,anyhow::Error>(json!({"state":if stopped{"retained_uninstall_complete"}else{"incomplete_replan_required"},"digest":v.digest,"deleted":deleted,"retained":v.retained,"unplannedRuntime":extra,"propagationPolicy":"Orphan","workloadsStopped":stopped,"completeProductUninstallVerified":stopped,"dataPurged":false,"notice":"Only reviewed UID graph removed. Customer identities, data, CRDs and foundation remain for recovery/reinstall."}))
    }.await;
    let released = lease.release().await;
    match (result, released) {
        (Ok(v), Ok(())) => Ok(v),
        (Err(e), _) => Err(e),
        (Ok(_), Err(e)) => {
            Err(e.context("uninstall writes completed but lease release unconfirmed"))
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn context() -> crate::Plan {
        let units = vec![
            crate::profiles::Unit {
                component: "api".into(),
                resource_id: "v1/Service/lab/api".into(),
                ownership: "infra-managed".into(),
                document: Some(
                    json!({"apiVersion":"v1","kind":"Service","metadata":{"name":"api","namespace":"lab"}}),
                ),
                builtin: None,
            },
            crate::profiles::Unit {
                component: "cilium".into(),
                resource_id: "v1/Service/lab/cilium".into(),
                ownership: "infra-managed".into(),
                document: Some(
                    json!({"apiVersion":"v1","kind":"Service","metadata":{"name":"cilium","namespace":"lab"}}),
                ),
                builtin: None,
            },
        ];
        crate::Plan {
            client: reqwest::Client::new(),
            server: "http://127.0.0.1:1".into(),
            target: "cluster-u".into(),
            docs: vec![],
            digest: "install-digest".into(),
            enrollment: None,
            customer: None,
            full: Some(crate::profiles::Materialized {
                profile: "management".into(),
                namespace: "lab".into(),
                release_id: "release".into(),
                release_digest: "release-digest".into(),
                local_only: true,
                task_image: String::new(),
                units,
                checks: vec![],
                components: vec![],
                context: Default::default(),
            }),
        }
    }
    fn frozen_plan(p: &crate::Plan) -> UninstallPlan {
        let (docs, retained) = candidates(p).unwrap();
        let mut v = UninstallPlan {
            schema_version: SCHEMA.into(),
            target_uid: p.target.clone(),
            profile: "management".into(),
            namespace: "lab".into(),
            release_digest: "release-digest".into(),
            install_digest: p.digest.clone(),
            created_at_epoch: time::OffsetDateTime::now_utc().unix_timestamp(),
            delete: vec![],
            lineage: vec![],
            selectors: vec![],
            absent: docs
                .iter()
                .map(|(_, d)| rest_path(d).unwrap().unwrap())
                .collect(),
            retained,
            digest: String::new(),
        };
        v.digest = digest(&v).unwrap();
        v
    }
    #[test]
    fn digest_tamper_and_catalog_escape_fail_closed() {
        let p = context();
        let mut v = frozen_plan(&p);
        validate(&p, &v, &v.digest).unwrap();
        assert!(!v.absent.iter().any(|s| s.ends_with("/cilium")));
        v.absent[0] = "/api/v1/namespaces/lab/secrets/root".into();
        assert!(validate(&p, &v, &v.digest).is_err());
        v.digest = digest(&v).unwrap();
        assert!(validate(&p, &v, &v.digest).is_err());
    }
    #[test]
    fn foreign_recreated_or_changed_objects_are_rejected() {
        let p = context();
        let mut r = Frozen {
            component: "api".into(),
            path: "/api/v1/namespaces/lab/services/api".into(),
            api_version: "v1".into(),
            kind: "Service".into(),
            namespace: "lab".into(),
            name: "api".into(),
            uid: "u".into(),
            resource_version: "7".into(),
            root: true,
            depth: 0,
            owner_refs: vec![],
            lineage_parents: vec![],
            semantic_hash: String::new(),
        };
        let mut live = json!({"apiVersion":"v1","kind":"Service","metadata":{"name":"api","namespace":"lab","uid":"u","resourceVersion":"7","annotations":{"infra.pillars.io/installation":"cluster-u"}}});
        r.semantic_hash = semantic_hash(&live).unwrap();
        match_live(&p, &r, &live, &HashSet::new()).unwrap();
        live["metadata"]["uid"] = json!("recreated");
        assert!(match_live(&p, &r, &live, &HashSet::new()).is_err());
        live["metadata"]["uid"] = json!("u");
        live["metadata"]["resourceVersion"] = json!("8");
        assert!(match_live(&p, &r, &live, &HashSet::new()).is_err());
        live["metadata"]["resourceVersion"] = json!("7");
        live["metadata"]["annotations"]["infra.pillars.io/installation"] = json!("foreign");
        assert!(match_live(&p, &r, &live, &HashSet::new()).is_err());
    }
    #[tokio::test]
    async fn approval_is_required_before_any_network_call() {
        let p = context();
        let v = frozen_plan(&p);
        assert!(execute(&p, &v, &v.digest, false)
            .await
            .unwrap_err()
            .to_string()
            .contains("--approve"));
    }
    #[test]
    fn sensitive_kinds_never_become_delete_paths() {
        for kind in [
            "Secret",
            "Namespace",
            "CustomResourceDefinition",
            "ConfigMap",
            "PersistentVolumeClaim",
            "AdvancedFabric",
        ] {
            assert!(rest_path(
                &json!({"apiVersion":"v1","kind":kind,"metadata":{"name":"x","namespace":"lab"}})
            )
            .unwrap()
            .is_none());
        }
    }
    #[test]
    fn path_rejects_escape_and_wrong_api() {
        assert!(rest_path(&json!({"apiVersion":"v1","kind":"Service","metadata":{"name":"../secrets/root","namespace":"lab"}})).is_err());
        assert!(rest_path(&json!({"apiVersion":"v1","kind":"Deployment","metadata":{"name":"x","namespace":"lab"}})).unwrap().is_none());
    }
    #[tokio::test]
    async fn plan_reads_only_named_candidates_and_freezes_live_identity() {
        use axum::{
            extract::State,
            http::{StatusCode, Uri},
            routing::get,
            Json, Router,
        };
        use std::{collections::HashMap, sync::Arc};
        let mut p = context();
        let mut map = HashMap::new();
        map.insert(
            "/api/v1/namespaces/kube-system".to_string(),
            json!({"metadata":{"uid":p.target}}),
        );
        map.insert("/api/v1/namespaces/lab/services/api".to_string(),json!({"apiVersion":"v1","kind":"Service","metadata":{"name":"api","namespace":"lab","uid":"service-u","resourceVersion":"17","annotations":{"infra.pillars.io/installation":p.target}}}));
        let app = Router::new()
            .fallback(get(
                |uri: Uri, State(map): State<Arc<HashMap<String, Value>>>| async move {
                    match map.get(uri.path()) {
                        Some(v) => (StatusCode::OK, Json(v.clone())),
                        None => (StatusCode::NOT_FOUND, Json(json!({"kind":"Status"}))),
                    }
                },
            ))
            .with_state(Arc::new(map));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        p.server = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let frozen = plan(&p).await.unwrap();
        assert_eq!(frozen.delete.len(), 1);
        assert_eq!(frozen.delete[0].uid, "service-u");
        assert_eq!(frozen.delete[0].resource_version, "17");
        assert_eq!(frozen.absent.len(), 6);
        validate(&p, &frozen, &frozen.digest).unwrap();
        assert!(execute(&p, &frozen, "wrong-reviewed-digest", true)
            .await
            .is_err());
        server.abort();
    }

    #[test]
    fn only_approved_gc_owner_removal_can_relax_rv() {
        let p = context();
        let mut pod = json!({"apiVersion":"v1","kind":"Pod","metadata":{"name":"child","namespace":"lab","uid":"pod-u","resourceVersion":"1","labels":{"app":"owned"},"ownerReferences":[{"apiVersion":"apps/v1","kind":"ReplicaSet","name":"rs","uid":"rs-u"}]},"spec":{"containers":[{"name":"x","image":"example"}]}});
        let frozen = freeze("child".into(), &pod, false, 2).unwrap();
        pod["metadata"]["resourceVersion"] = json!("2");
        assert!(match_live(&p, &frozen, &pod, &HashSet::new()).is_err());
        pod["metadata"]["ownerReferences"] = json!([]);
        assert!(match_live(&p, &frozen, &pod, &HashSet::new()).is_err());
        let gone = HashSet::from(["rs-u".to_string()]);
        assert_eq!(match_live(&p, &frozen, &pod, &gone).unwrap(), "2");
        pod["spec"]["containers"][0]["image"] = json!("foreign");
        assert!(match_live(&p, &frozen, &pod, &gone).is_err());
        pod["spec"]["containers"][0]["image"] = json!("example");
        pod["metadata"]["ownerReferences"] = json!([{"uid":"new-owner"}]);
        assert!(match_live(&p, &frozen, &pod, &gone).is_err());
    }
    #[derive(Default)]
    struct FakeKube {
        objects: std::collections::HashMap<String, Value>,
        deletes: Vec<(String, Value)>,
        late_pod: bool,
    }
    async fn fake_api(
        axum::extract::State(state): axum::extract::State<
            std::sync::Arc<std::sync::Mutex<FakeKube>>,
        >,
        request: axum::extract::Request,
    ) -> (axum::http::StatusCode, axum::Json<Value>) {
        use axum::http::{Method, StatusCode};
        let method = request.method().clone();
        let path = request.uri().path().to_string();
        let bytes = axum::body::to_bytes(request.into_body(), 65536)
            .await
            .unwrap();
        let body: Value = if bytes.is_empty() {
            Value::Null
        } else {
            serde_json::from_slice(&bytes).unwrap()
        };
        let mut s = state.lock().unwrap();
        if method == Method::GET {
            let kind = if path.ends_with("/replicasets") {
                Some("ReplicaSet")
            } else if path.ends_with("/jobs") {
                Some("Job")
            } else if path.ends_with("/pods") {
                Some("Pod")
            } else {
                None
            };
            if let Some(kind) = kind {
                let items = s
                    .objects
                    .values()
                    .filter(|v| v["kind"] == kind)
                    .map(|v| json!({"metadata":v["metadata"]}))
                    .collect::<Vec<_>>();
                return (
                    StatusCode::OK,
                    axum::Json(if kind=="Job" && items.is_empty(){json!({"kind":"PartialObjectMetadataList","metadata":{"resourceVersion":"17"},"items":null})}else{json!({"metadata":{},"items":items})}),
                );
            }
            return match s.objects.get(&path) {
                Some(v) => (StatusCode::OK, axum::Json(v.clone())),
                None => (StatusCode::NOT_FOUND, axum::Json(json!({"kind":"Status"}))),
            };
        }
        if method == Method::POST && path.ends_with("/leases") {
            let mut v = body;
            v["metadata"]["uid"] = json!("lease-u");
            v["metadata"]["resourceVersion"] = json!("1");
            s.objects
                .insert(format!("{path}/pillars-infra-installer"), v.clone());
            return (StatusCode::CREATED, axum::Json(v));
        }
        if method == Method::DELETE {
            let Some(v) = s.objects.get(&path).cloned() else {
                return (StatusCode::NOT_FOUND, axum::Json(json!({"kind":"Status"})));
            };
            if body["preconditions"]["uid"] != v["metadata"]["uid"]
                || body["preconditions"]["resourceVersion"] != v["metadata"]["resourceVersion"]
            {
                return (StatusCode::CONFLICT, axum::Json(json!({"kind":"Status"})));
            }
            if !path.contains("/leases/") {
                assert_eq!(body["propagationPolicy"], "Orphan");
                assert!(!path.contains("/secrets/"));
            }
            s.deletes.push((path.clone(), body));
            s.objects.remove(&path);
            let uid = v["metadata"]["uid"].as_str().unwrap();
            for child in s.objects.values_mut() {
                let old = refs(child);
                let new = old
                    .iter()
                    .filter(|o| o["uid"] != uid)
                    .cloned()
                    .collect::<Vec<_>>();
                if new.len() != old.len() {
                    child["metadata"]["ownerReferences"] = json!(new);
                    let rv = child["metadata"]["resourceVersion"]
                        .as_str()
                        .unwrap()
                        .parse::<u64>()
                        .unwrap()
                        + 1;
                    child["metadata"]["resourceVersion"] = json!(rv.to_string());
                }
            }
            if uid == "deploy-u" && s.late_pod {
                let mut pod = s.objects["/api/v1/namespaces/lab/pods/pod"].clone();
                pod["metadata"]["name"] = json!("late");
                pod["metadata"]["uid"] = json!("late-u");
                s.objects
                    .insert("/api/v1/namespaces/lab/pods/late".into(), pod);
                s.late_pod = false;
            }
            return (
                StatusCode::OK,
                axum::Json(json!({"kind":"Status","status":"Success"})),
            );
        }
        (
            StatusCode::METHOD_NOT_ALLOWED,
            axum::Json(json!({"kind":"Status"})),
        )
    }
    async fn graph_fixture(
        late: bool,
    ) -> (
        crate::Plan,
        std::sync::Arc<std::sync::Mutex<FakeKube>>,
        tokio::task::JoinHandle<()>,
    ) {
        let mut p = context();
        let deploy = json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"root","namespace":"lab","uid":"deploy-u","resourceVersion":"1","annotations":{"infra.pillars.io/installation":p.target}},"spec":{"replicas":1,"selector":{"matchLabels":{"app":"owned"}},"template":{"metadata":{"labels":{"app":"owned"}}}}});
        let rs = json!({"apiVersion":"apps/v1","kind":"ReplicaSet","metadata":{"name":"rs","namespace":"lab","uid":"rs-u","resourceVersion":"2","labels":{"app":"owned"},"ownerReferences":[{"apiVersion":"apps/v1","kind":"Deployment","name":"root","uid":"deploy-u"}]},"spec":{"replicas":1,"selector":{"matchLabels":{"app":"owned"}}}});
        let pod = json!({"apiVersion":"v1","kind":"Pod","metadata":{"name":"pod","namespace":"lab","uid":"pod-u","resourceVersion":"3","labels":{"app":"owned"},"ownerReferences":[{"apiVersion":"apps/v1","kind":"ReplicaSet","name":"rs","uid":"rs-u"}]},"spec":{"containers":[{"name":"x","image":"example"}]}});
        p.full.as_mut().unwrap().units[0].document = Some(deploy.clone());
        let mut fake = FakeKube {
            late_pod: late,
            ..Default::default()
        };
        fake.objects.insert(
            "/api/v1/namespaces/kube-system".into(),
            json!({"metadata":{"uid":p.target}}),
        );
        for v in [deploy, rs, pod] {
            fake.objects.insert(rest_path(&v).unwrap().unwrap(), v);
        }
        for (name, owner) in [("data-deployment", "deploy-u"), ("data-pod", "pod-u")] {
            fake.objects.insert(format!("/api/v1/namespaces/lab/secrets/{name}"),json!({"apiVersion":"v1","kind":"Secret","metadata":{"name":name,"namespace":"lab","uid":name,"resourceVersion":"1","ownerReferences":[{"uid":owner}]},"data":{"customer":"cHJlc2VydmVk"}}));
        }
        let state = std::sync::Arc::new(std::sync::Mutex::new(fake));
        let app = axum::Router::new()
            .fallback(axum::routing::any(fake_api))
            .with_state(state.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        p.server = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        (p, state, server)
    }
    #[tokio::test]
    async fn approved_graph_stops_mock_runtime_and_retains_secrets_with_ownerrefs() {
        let (p, state, server) = graph_fixture(false).await;
        let frozen = plan(&p).await.unwrap();
        assert_eq!(frozen.delete.iter().filter(|r| runtime(&r.kind)).count(), 3);
        let receipt = execute(&p, &frozen, &frozen.digest, true).await.unwrap();
        assert_eq!(receipt["workloadsStopped"], true);
        let s = state.lock().unwrap();
        for name in ["data-deployment", "data-pod"] {
            let secret = &s.objects[&format!("/api/v1/namespaces/lab/secrets/{name}")];
            assert_eq!(secret["metadata"]["uid"], name);
            assert_eq!(secret["data"]["customer"], "cHJlc2VydmVk");
        }
        let rs = s
            .deletes
            .iter()
            .find(|(p, _)| p.ends_with("/replicasets/rs"))
            .unwrap();
        assert_eq!(rs.1["preconditions"]["resourceVersion"], "3");
        drop(s);
        server.abort();
    }
    #[tokio::test]
    async fn unplanned_mock_pod_never_gets_chased_or_deleted() {
        let (p, state, server) = graph_fixture(true).await;
        let frozen = plan(&p).await.unwrap();
        let receipt = execute(&p, &frozen, &frozen.digest, true).await.unwrap();
        assert_eq!(receipt["workloadsStopped"], false);
        assert_eq!(receipt["state"], "incomplete_replan_required");
        assert!(!state
            .lock()
            .unwrap()
            .deletes
            .iter()
            .any(|(p, _)| p.ends_with("/pods/late")));
        let next = replan(&p, &frozen, &frozen.digest).await.unwrap();
        assert!(next.delete.iter().any(|r| r.uid == "late-u"));
        assert!(next.lineage.iter().any(|r| r.uid == "deploy-u"));
        assert!(execute(&p, &next, &frozen.digest, true).await.is_err());
        let done = execute(&p, &next, &next.digest, true).await.unwrap();
        assert_eq!(done["workloadsStopped"], true);
        server.abort();
    }
}
