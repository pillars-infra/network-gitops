//! Pure customer recipe contract, shared by exporter, finalizer and normal engine.
use anyhow::{ensure,Context,Result};
use serde::{Deserialize,Serialize};
use serde_json::Value;
use sha2::Digest;
use std::collections::HashSet;
const RECORD_PATH:&str="/api/v1/namespaces/kube-system/configmaps/pillars-network-installation";
#[derive(Clone,Debug,Serialize,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct Resource {pub id:String,pub path:String,pub document:Value,#[serde(rename="expectedUID")]pub expected_uid:String,pub ownership:String,#[serde(default)]pub creation:String,pub retain:bool,pub upgrade_pointers:Vec<String>}
#[derive(Clone,Debug,Serialize,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct SecretRef {pub namespace:String,pub name:String,pub uid:String,pub keys:Vec<String>}
#[derive(Clone,Debug,Serialize,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct Recipe {pub schema_version:u32,pub kind:String,#[serde(rename="targetUID")]pub target_uid:String,pub field_manager:String,pub resources:Vec<Resource>,pub existing_secret_refs:Vec<SecretRef>}
/// Kubernetes owns this revision counter. Historical recipes may commit it as
/// provenance, but a customer reconcile must never write it back after rollout.
/// Keep the recipe bytes and every business field unchanged.
pub fn strip_deployment_revision(document: &mut Value) {
    if document["apiVersion"] != "apps/v1" || document["kind"] != "Deployment" {
        return;
    }
    if let Some(annotations) = document.pointer_mut("/metadata/annotations").and_then(Value::as_object_mut) {
        annotations.remove("deployment.kubernetes.io/revision");
    }
}
pub fn recipe_sha256(v:&Value)->String{format!("sha256:{}",hex::encode(sha2::Sha256::digest(serde_json::to_vec(v).expect("JSON value"))))}
fn safe_name(s:&str)->bool{!s.is_empty()&&s.len()<=253&&s.bytes().all(|c|c.is_ascii_lowercase()||c.is_ascii_digit()||b"-._".contains(&c))}
fn pinned_workloads(v:&Value)->Result<()>{match v{Value::Object(map)=>{for(k,v)in map{if k=="containers"||k=="initContainers"||k=="ephemeralContainers"{for c in v.as_array().context("container list invalid")?{let image=c["image"].as_str().context("container image absent")?;ensure!(image.rsplit_once("@sha256:").is_some_and(|(repo,sha)|!repo.is_empty()&&sha.len()==64&&sha.bytes().all(|c|c.is_ascii_digit()||(b'a'..=b'f').contains(&c))),"runtime image must have an immutable sha256 digest");}}pinned_workloads(v)?}},Value::Array(a)=>for v in a{pinned_workloads(v)?},_=>{}}Ok(())}
pub fn validate_recipe(v:&Value)->Result<Recipe>{
 let bytes=serde_json::to_vec(v)?;if bytes.len()>16*1024*1024{return Err(anyhow::anyhow!("recipe exceeds bounded input size"))}let r:Recipe=serde_json::from_slice(&bytes)?;ensure!(r.schema_version==1&&r.kind=="CustomerNetworkRecipe"&&r.field_manager=="pillars-installer"&&!r.target_uid.is_empty(),"unsupported customer recipe identity");ensure!(!r.resources.is_empty()&&r.resources.len()<=512,"recipe resource count invalid");let(mut ids,mut paths)=(HashSet::new(),HashSet::new());
 for x in &r.resources{ensure!(!x.id.is_empty()&&ids.insert(&x.id)&&paths.insert(&x.path),"duplicate resource or missing UID");ensure!(x.path.starts_with("/api/")||x.path.starts_with("/apis/"),"resource path must be an exact Kubernetes API path");ensure!(!x.path.contains(['?','#','%'])&&!x.path.contains("..")&&x.path!=RECORD_PATH,"invalid or reserved resource path");ensure!((x.creation.is_empty()&&!x.expected_uid.is_empty())||(x.creation=="must-be-absent"&&x.expected_uid.is_empty()&&((x.ownership=="infra-managed"&&!x.retain)||(x.ownership=="shared-crd"&&x.retain&&x.document["kind"]=="CustomResourceDefinition"&&x.document["apiVersion"]=="apiextensions.k8s.io/v1")||(x.ownership=="init-once"&&x.retain&&x.document["kind"]=="ConfigMap"&&x.document["apiVersion"]=="v1"))),"explicit creation or existing UID required");let d=&x.document;pinned_workloads(d)?;let api=d["apiVersion"].as_str().context("apiVersion absent")?;let prefix=if api.contains('/'){format!("/apis/{api}/")}else{format!("/api/{api}/")};ensure!(x.path.starts_with(&prefix),"API version/path mismatch");let tail=&x.path[prefix.len()..];let parts=tail.split('/').collect::<Vec<_>>();ensure!(parts.len()==2||(parts.len()==4&&parts[0]=="namespaces"),"path must select one resource, not list/subresource");ensure!((parts.len()==4)==d["metadata"]["namespace"].is_string(),"namespace scope/path mismatch");let name=d["metadata"]["name"].as_str().context("resource name absent")?;ensure!(safe_name(name)&&x.path.ends_with(&format!("/{name}")),"resource path/name mismatch");if let Some(ns)=d["metadata"]["namespace"].as_str(){ensure!(safe_name(ns)&&x.path.contains(&format!("/namespaces/{ns}/")),"resource namespace/path mismatch")}
 ensure!(d["kind"]!="Secret"&&!d["kind"].is_null()&&!d["apiVersion"].is_null()&&d.get("status").is_none(),"Secret/status documents forbidden");for key in ["uid","resourceVersion","managedFields","creationTimestamp","deletionTimestamp"]{ensure!(d["metadata"].get(key).is_none(),"server metadata forbidden")}
 ensure!(["infra-managed","init-once","shared-crd"].contains(&x.ownership.as_str()),"unsupported disposition");if x.ownership!="infra-managed"||x.retain{ensure!(x.upgrade_pointers.is_empty(),"retained resources cannot expose upgrades")}
 ensure!(d["kind"]!="Namespace"||x.retain,"namespace must be retained");ensure!(d["kind"]!="CustomResourceDefinition"||x.ownership=="shared-crd","CRD must be shared read-only");for ptr in &x.upgrade_pointers{ensure!((ptr.starts_with("/spec/")||ptr.starts_with("/data/"))&&d.pointer(ptr).is_some_and(|v|!v.is_object()&&!v.is_array()),"upgrade pointer must select an existing spec/data leaf");ensure!(!x.upgrade_pointers.iter().any(|p|p!=ptr&&ptr.starts_with(&format!("{p}/"))),"overlapping upgrade pointers")}
 }
 for s in &r.existing_secret_refs{ensure!(safe_name(&s.namespace)&&safe_name(&s.name)&&!s.uid.is_empty()&&!s.keys.is_empty()&&s.keys.iter().all(|k|!k.is_empty()&&k.bytes().all(|c|c.is_ascii_alphanumeric()||b"-._".contains(&c))),"invalid existing Secret reference")}Ok(r)
}
// Introducing a verifier is a separate, plan-bound transaction. No general
// authority to add environment variables or change an existing issuer.
fn verifier_transition(old: &Recipe, new: &Recipe) -> Result<bool> {
    let mut expected = serde_json::to_value(old)?;
    for (index, (a, b)) in old.resources.iter().zip(&new.resources).enumerate() {
        if a.ownership != "infra-managed" || a.retain || a.expected_uid.is_empty()
            || a.document["kind"] != "Deployment" || a.document["apiVersion"] != "apps/v1"
            || a.document["metadata"]["name"] != "pillars-network-publicedge-api" {
            continue;
        }
        let ns = a.document["metadata"]["namespace"].as_str().context("missing namespace")?;
        ensure!(a.path == format!("/apis/apps/v1/namespaces/{ns}/deployments/pillars-network-publicedge-api"), "unexpected PublicEdge target");
        let path = "/spec/template/spec/containers/0";
        let Some(container) = a.document.pointer(path) else { continue };
        if container["name"] != "api" || container.get("env").is_some()
            || container["image"] != "ghcr.io/pillars-infra/public-edge-manager-api@sha256:25182883241434b019cf5fce83885a8a5829d0729f98e162ae694106b556f855" {
            continue;
        }
        let Some(env) = b.document.pointer(&format!("{path}/env")) else { continue };
        let url = env[0]["value"].as_str().context("missing decision URL")?;
        let host = url.strip_prefix("https://")
            .and_then(|s| s.strip_suffix("/internal/v1/installation/decision"))
            .context("expected HTTPS decision route")?;
        ensure!(host.len() <= 253 && host.contains('.') && host.split('.').all(|part| {
            !part.is_empty() && part.len() <= 63 && !part.starts_with('-') && !part.ends_with('-')
                && part.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        }), "invalid verifier hostname");
        expected["resources"][index]["document"].pointer_mut(path).unwrap()["env"] =
            serde_json::json!([{"name":"PUBLICEDGE_INSTALLATION_DECISION_URL","value":url}]);
        ensure!(expected == serde_json::to_value(new)?, "verifier must be the only change");
        return Ok(true);
    }
    Ok(false)
}
pub fn validate_transition(old:&Recipe,new:&Recipe)->Result<()>{
 if verifier_transition(old,new)? { validate_recipe(&serde_json::to_value(new)?)?; return Ok(()) }
 // A policy-only amendment must commit before any newly authorized value changes.
 // Comparing complete normalized recipes binds graph, order, identity and all data.
 if old.resources.iter().zip(&new.resources).any(|(a,b)| a.upgrade_pointers!=b.upgrade_pointers) {
  validate_recipe(&serde_json::to_value(new)?)?;
  ensure!(old.resources.len()==new.resources.len(),"policy amendment cannot change graph");
  let before=serde_json::to_value(old)?;
  let mut normalized=serde_json::to_value(new)?;
  for (i,(a,b)) in old.resources.iter().zip(&new.resources).enumerate() {
   ensure!(b.upgrade_pointers.starts_with(&a.upgrade_pointers),"policy amendment cannot remove or reorder existing pointers");
   let mut seen=a.upgrade_pointers.iter().collect::<HashSet<_>>();
   for ptr in &b.upgrade_pointers[a.upgrade_pointers.len()..] {ensure!(seen.insert(ptr),"policy amendment cannot duplicate pointers");}
   normalized["resources"][i]["upgradePointers"]=serde_json::to_value(&a.upgrade_pointers)?;
  }
  ensure!(before==normalized,"policy amendment must not change documents, identities, graph or ownership");
  return Ok(());
 }
let mut before=serde_json::to_value(old)?;let mut after=serde_json::to_value(new)?;ensure!(new.existing_secret_refs.len()>=old.existing_secret_refs.len(),"existing identity references cannot be removed");after["existingSecretRefs"].as_array_mut().unwrap().truncate(old.existing_secret_refs.len());ensure!(old.resources.len()<=new.resources.len()&&new.resources[old.resources.len()..].iter().all(|r|r.creation=="must-be-absent"),"only explicit new resources may extend the recipe");after["resources"].as_array_mut().unwrap().truncate(old.resources.len());for (i,(a,b)) in old.resources.iter().zip(&new.resources).enumerate(){for ptr in &a.upgrade_pointers{let av=before["resources"][i]["document"].pointer_mut(ptr).context("baseline upgrade pointer absent")?;*av=Value::Null;let bv=after["resources"][i]["document"].pointer_mut(ptr).context("upgrade removes approved pointer")?;*bv=Value::Null;}ensure!(a.id==b.id,"resource order changed")};ensure!(before==after,"desired recipe changes fields outside approved upgrade pointers");Ok(())}

#[cfg(test)]mod tests{use super::*;use serde_json::json;#[test]fn images_are_pinned_in_nested_jobs(){assert!(pinned_workloads(&json!({"spec":{"jobTemplate":{"spec":{"template":{"spec":{"containers":[{"image":"repo:latest"}]}}}}}})).is_err());assert!(pinned_workloads(&json!({"spec":{"containers":[{"image":format!("repo@sha256:{}","a".repeat(64))}]}})).is_ok());}}

#[cfg(test)]mod bound_tests{#[test]fn oversized_recipe_is_rejected_before_typed_deserialization(){let v=serde_json::Value::String("x".repeat(16*1024*1024));let e=super::validate_recipe(&v).unwrap_err();assert!(e.to_string().contains("bounded input size"));}}

#[cfg(test)]
mod deployment_revision_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn apply_projection_ignores_only_root_controller_revision_without_rewriting_recipe() {
        let recipe_document = json!({
            "apiVersion":"apps/v1", "kind":"Deployment",
            "metadata":{"name":"example", "annotations":{
                "deployment.kubernetes.io/revision":"39", "customer.example/setting":"keep"}},
            "spec":{"template":{"metadata":{"annotations":{
                "deployment.kubernetes.io/revision":"customer-pod-setting"}}},"replicas":2}
        });
        let committed = serde_json::to_vec(&recipe_document).unwrap();
        let mut projected = recipe_document.clone();
        strip_deployment_revision(&mut projected);
        assert!(projected["metadata"]["annotations"].get("deployment.kubernetes.io/revision").is_none());
        assert_eq!(projected["metadata"]["annotations"]["customer.example/setting"],"keep");
        assert_eq!(projected["spec"],recipe_document["spec"]);
        assert_eq!(serde_json::to_vec(&recipe_document).unwrap(),committed);
        let repeated=projected.clone();strip_deployment_revision(&mut projected);assert_eq!(projected,repeated);
    }

    #[test]
    fn annotation_on_other_kinds_or_api_versions_is_not_reinterpreted() {
        for (api,kind) in [("v1","ConfigMap"),("apps/v1","DaemonSet"),("other.example/v1","Deployment")] {
            let mut d=json!({"apiVersion":api,"kind":kind,"metadata":{"annotations":{"deployment.kubernetes.io/revision":"keep"}}});
            let before=d.clone();strip_deployment_revision(&mut d);assert_eq!(d,before);
        }
    }
}

#[cfg(test)]
#[path = "customer_policy_tests.rs"]
mod policy_tests;

#[test]
fn installation_changes_only_the_approved_verifier() {
    use serde_json::json;
    let name = "pillars-network-publicedge-api";
    let raw = json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","fieldManager":"pillars-installer",
        "targetUID":"customer","existingSecretRefs":[],"resources":[{"id":"api",
        "path":format!("/apis/apps/v1/namespaces/network/deployments/{name}"),
        "ownership":"infra-managed","retain":false,"expectedUID":"instance","upgradePointers":[],
        "document":{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"namespace":"network","name":name},
        "spec":{"template":{"spec":{"containers":[{"name":"api","image":"ghcr.io/pillars-infra/public-edge-manager-api@sha256:25182883241434b019cf5fce83885a8a5829d0729f98e162ae694106b556f855"}]}}}}}]});
    let old = validate_recipe(&raw).unwrap();
    let mut new = old.clone();
    let route = "https://auth.example.org/internal/v1/installation/decision";
    new.resources[0].document["spec"]["template"]["spec"]["containers"][0]["env"] =
        json!([{"name":"PUBLICEDGE_INSTALLATION_DECISION_URL","value":route}]);
    validate_transition(&old, &new).unwrap();
    let mut drift = new.clone();
    drift.resources[0].document["spec"]["replicas"] = json!(3);
    assert!(validate_transition(&old,&drift).is_err());
    for binding in [json!({"name":"OTHER","value":route}),
                    json!({"name":"PUBLICEDGE_INSTALLATION_DECISION_URL","value":"http://other.example.org"}),
                    json!({"name":"PUBLICEDGE_INSTALLATION_DECISION_URL","value":route,"valueFrom":{}})] {
        new.resources[0].document["spec"]["template"]["spec"]["containers"][0]["env"][0]=binding;
        assert!(validate_transition(&old,&new).is_err());
    }
}
