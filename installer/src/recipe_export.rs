//! Pure export after native source/signature, preservation and approval checks.
//! The caller supplies approved live snapshots/prepared sources; no API, disk,
//! key, legacy-state or contract access occurs in this module.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

use crate::customer_recipe_schema::{recipe_sha256 as value_sha256, validate_recipe, validate_transition, Recipe, Resource, SecretRef};

pub const RECIPE_FILE: &str = "customer-recipe.json";
pub const CATALOG_FILE: &str = "catalog.lock";
pub const BUNDLE_FILE: &str = "component.bundle.json";
pub const HISTORY_FILE: &str = "historical-commitments.json";

/// Construct only after the native verifier and source-preserving reconciliation.
/// These commitments are historical evidence, never daily execution authority.
pub struct ApprovedExport {
    pub target_uid: String,
    /// Source-shaped approved values (including separately reviewed retention
    /// overrides), plus actual live UIDs. Never pass unreviewed live defaults.
    pub resources: Vec<Resource>,
    pub existing_secret_refs: Vec<SecretRef>,
    /// Explicit approved source templates. Only declared scalar upgrade pointers
    /// may be copied; all active settings outside those pointers are preserved.
    pub source_updates: BTreeMap<String, Value>,
    pub migration_receipt_sha256: String,
    pub prepared_source_sha256: Vec<String>,
}

pub struct ExportedFiles {
    pub recipe: Value,
    pub recipe_sha256: String,
    pub recipe_bytes: Vec<u8>,
    pub catalog_lock: Value,
    pub catalog_sha256: String,
    pub catalog_bytes: Vec<u8>,
    pub component_bundle: Value,
    pub component_bundle_sha256: String,
    pub component_bundle_bytes: Vec<u8>,
    pub historical_commitments: Value,
    pub historical_bytes: Vec<u8>,
}

pub struct RecordRef<'a> {
    pub namespace: &'a str,
    pub name: &'a str,
    pub uid: &'a str,
}

fn digest(value: &str) -> bool {
    value.strip_prefix("sha256:").is_some_and(|s| {
        s.len() == 64 && s.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    })
}

fn exact_path(resource: &Resource) -> Result<()> {
    let path = &resource.path;
    ensure!(
        !path.contains(['?', '#', '%', '\\']) && !path.contains("..") && !path.contains("//"),
        "resource needs one exact API object path"
    );
    let pieces: Vec<_> = path.split('/').skip(1).collect();
    let (version, rest) = match pieces.as_slice() {
        ["api", version, tail @ ..] => ((*version).to_owned(), tail),
        ["apis", group, version, tail @ ..] => (format!("{group}/{version}"), tail),
        _ => anyhow::bail!("resource needs one exact API object path"),
    };
    let (namespace, name) = match rest {
        [_, name] => (None, *name),
        ["namespaces", namespace, _, name] => (Some(*namespace), *name),
        _ => anyhow::bail!("list or subresource paths cannot be exported"),
    };
    let document = &resource.document;
    ensure!(document["apiVersion"] == version, "API version/path mismatch");
    ensure!(document["metadata"]["name"] == name, "object name/path mismatch");
    let observed = document["metadata"]["namespace"].as_str().filter(|s| !s.is_empty());
    ensure!(observed == namespace, "namespace/path mismatch");
    Ok(())
}

fn secret_reference(resource: &Resource) -> Result<SecretRef> {
    ensure!(resource.creation.is_empty() && !resource.expected_uid.is_empty(),
        "initialize Secret identity first; export only existing UID references");
    let document = &resource.document;
    let mut keys = BTreeSet::new();
    for field in ["data", "stringData"] {
        if let Some(values) = document.get(field) {
            keys.extend(values.as_object().context("Secret key map invalid")?.keys().cloned());
        }
    }
    ensure!(!keys.is_empty(), "existing Secret key names required");
    Ok(SecretRef {
        namespace: document["metadata"]["namespace"].as_str().context("Secret namespace absent")?.into(),
        name: document["metadata"]["name"].as_str().context("Secret name absent")?.into(),
        uid: resource.expected_uid.clone(),
        keys: keys.into_iter().collect(),
    })
}

fn sanitize_document(document: &mut Value, target: &str) -> Result<()> {
    ensure!(document.is_object(), "resource document must be an object");
    ensure!(document["kind"] != "List" && document["kind"] != "SecretList", "List documents cannot be exported");
    ensure!(!document["apiVersion"].as_str().unwrap_or("").starts_with("delivery.re8ch.com/"),
        "legacy delivery authority cannot enter the customer recipe");
    ensure!(document["kind"] != "ConfigMap" || document["data"].get("accepted-state.json").is_none(),
        "legacy accepted-state cannot enter the customer recipe");
    crate::customer_recipe_schema::strip_deployment_revision(document);
    document.as_object_mut().unwrap().remove("status");
    let metadata = document["metadata"].as_object_mut().context("resource metadata absent")?;
    for name in ["uid", "resourceVersion", "managedFields", "creationTimestamp", "deletionTimestamp",
        "deletionGracePeriodSeconds", "generation", "selfLink", "generateName"] {
        metadata.remove(name);
    }
    for field in ["annotations", "labels"] {
        if metadata.get(field).is_some_and(Value::is_null) {
            metadata.remove(field);
            continue;
        }
        if let Some(values) = metadata.get_mut(field) {
            values.as_object_mut().context("resource metadata map invalid")?.retain(|key, _| {
                !key.starts_with("delivery.re8ch.com/")
                    && key != "kubectl.kubernetes.io/last-applied-configuration"
                    && key != "infra.pillars.io/adoption-target"
                    && key != "infra.pillars.io/adoption-handoff"
                    && key != "infra.pillars.io/handoff-protocol"
                    && key != "infra.pillars.io/recipe-sha256"
            });
        }
    }
    let annotations = metadata.entry("annotations").or_insert_with(|| json!({}));
    let annotations = annotations.as_object_mut().context("resource annotations invalid")?;
    annotations.insert("infra.pillars.io/installation".into(), json!(target));
    annotations.insert("infra.pillars.io/ownership-mode".into(), json!("customer"));
    annotations.insert("infra.pillars.io/managed-by".into(), json!("pillars-installer"));
    Ok(())
}

/// Finalization must commit the preserved baseline before any ordinary upgrade.
/// It must not label absent/new resources or future source updates as ready.
pub fn export_adoption_baseline(input: ApprovedExport) -> Result<ExportedFiles> {
    ensure!(input.source_updates.is_empty() && input.resources.iter().all(|r| r.creation.is_empty()),
        "finalization requires an existing preserved baseline, not a future desired upgrade");
    export_recipe(input)
}

/// Emits complete private customer artifacts, but never any Secret document or
/// Secret values. Input resource order is preserved for stable day-two baselines.
pub fn export_recipe(input: ApprovedExport) -> Result<ExportedFiles> {
    ensure!(!input.target_uid.is_empty(), "target UID required");
    ensure!(digest(&input.migration_receipt_sha256) && !input.prepared_source_sha256.is_empty()
        && input.prepared_source_sha256.iter().all(|s| digest(s)), "verified historical commitments required");
    let mut secrets = input.existing_secret_refs;
    let mut resources = Vec::new();
    let mut used_updates = BTreeSet::new();
    for mut resource in input.resources {
        ensure!(!resource.id.is_empty(), "resource logical ID required");
        exact_path(&resource)?;
        if resource.creation.is_empty() {
            ensure!(!resource.expected_uid.is_empty() && resource.document["metadata"]["uid"] == resource.expected_uid,
                "approved live resource UID mismatch");
        } else {
            ensure!(resource.creation == "must-be-absent" && resource.expected_uid.is_empty()
                && resource.document["metadata"].get("uid").is_none(), "new resource requires explicit absence authority");
        }
        if resource.document["kind"] == "Secret" {
            ensure!(!input.source_updates.contains_key(&resource.id), "Secret values cannot be upgraded through export");
            secrets.push(secret_reference(&resource)?);
            continue;
        }
        if let Some(source) = input.source_updates.get(&resource.id) {
            ensure!(resource.creation.is_empty() && resource.ownership == "infra-managed" && !resource.retain
                && !resource.upgrade_pointers.is_empty(), "source upgrade requires explicit mutable leaves");
            ensure!(source["apiVersion"] == resource.document["apiVersion"] && source["kind"] == resource.document["kind"]
                && source["metadata"]["name"] == resource.document["metadata"]["name"]
                && source["metadata"]["namespace"] == resource.document["metadata"]["namespace"], "source template identity mismatch");
            for pointer in &resource.upgrade_pointers {
                let desired = source.pointer(pointer).context("approved source leaf absent")?;
                let active = resource.document.pointer_mut(pointer).context("active configuration leaf absent")?;
                ensure!(!desired.is_array() && !desired.is_object() && !active.is_array() && !active.is_object(),
                    "whole configuration replacements are forbidden; choose explicit scalar leaves");
                *active = desired.clone();
            }
            used_updates.insert(resource.id.clone());
        }
        for pointer in &resource.upgrade_pointers {
            let leaf = resource.document.pointer(pointer).context("active upgrade leaf absent")?;
            ensure!(!leaf.is_object() && !leaf.is_array(), "upgrade capability must select a scalar leaf");
        }
        sanitize_document(&mut resource.document, &input.target_uid)?;
        resources.push(resource);
    }
    ensure!(used_updates.len() == input.source_updates.len(), "unused or unknown approved source selection");
    let mut unique: BTreeMap<(String, String), usize> = BTreeMap::new();
    let mut references: Vec<SecretRef> = Vec::new();
    for mut reference in secrets {
        reference.keys.sort();
        reference.keys.dedup();
        let key = (reference.namespace.clone(), reference.name.clone());
        if let Some(index) = unique.get(&key) {
            let prior = &mut references[*index];
            ensure!(prior.uid == reference.uid, "existing Secret identity cannot be rebound");
            prior.keys.extend(reference.keys);
            prior.keys.sort();
            prior.keys.dedup();
        } else {
            unique.insert(key, references.len());
            references.push(reference);
        }
    }
    let recipe = serde_json::to_value(Recipe {
        schema_version: 1, kind: "CustomerNetworkRecipe".into(), target_uid: input.target_uid.clone(),
        field_manager: "pillars-installer".into(), resources, existing_secret_refs: references,
    })?;
    validate_recipe(&recipe)?;
    let recipe_bytes = serde_json::to_vec(&recipe)?;
    ensure!(recipe_bytes.len() <= 16 * 1024 * 1024, "customer recipe exceeds native file bound");
    let recipe_sha256 = value_sha256(&recipe);
    let component_bundle = json!({"schemaVersion":1,"componentId":"customer-network","recipeSha256":recipe_sha256,
        "targetUID":input.target_uid,"resources":recipe["resources"],"existingSecretRefs":recipe["existingSecretRefs"]});
    let component_bundle_bytes = serde_json::to_vec(&component_bundle)?;
    let component_bundle_sha256 = value_sha256(&component_bundle);
    let catalog_lock = json!({"schemaVersion":1,"profile":"customer","recipeSha256":recipe_sha256,
        "components":[{"componentId":"customer-network","bundleFile":BUNDLE_FILE,"bundleSha256":component_bundle_sha256}]});
    let catalog_bytes = serde_json::to_vec(&catalog_lock)?;
    let catalog_sha256 = value_sha256(&catalog_lock);
    let historical_commitments = json!({"schemaVersion":1,"migrationReceiptSha256":input.migration_receipt_sha256,
        "preparedSourceSha256":input.prepared_source_sha256});
    let historical_bytes = serde_json::to_vec(&historical_commitments)?;
    Ok(ExportedFiles {recipe,recipe_sha256,recipe_bytes,catalog_lock,catalog_sha256,catalog_bytes,
        component_bundle,component_bundle_sha256,component_bundle_bytes,historical_commitments,historical_bytes})
}

impl ExportedFiles {
    /// Call only with the actual UID returned by finalization's record CAS.
    /// Record UID and paths do not alter the recipe hash or create a hash cycle.
    pub fn customer_config(&self, record: RecordRef<'_>, directory: &str) -> Result<Value> {
        ensure!(record.namespace == "kube-system" && record.name == "pillars-network-installation" && !record.uid.is_empty(),
            "actual standard installation record UID required");
        ensure!(!directory.is_empty() && !directory.contains("://") && !directory.contains('\0'), "explicit local recipe directory required");
        let root = std::path::Path::new(directory);
        Ok(json!({"profile":"customer","customer":{"targetUID":self.recipe["targetUID"],
            "record":{"namespace":record.namespace,"name":record.name,"uid":record.uid},
            "recipeSha256":self.recipe_sha256,"recipeFile":root.join(RECIPE_FILE),
            "baselineRecipeFile":root.join(RECIPE_FILE),"catalogFile":root.join(CATALOG_FILE),
            "catalogSha256":self.catalog_sha256}}))
    }

    /// Build a later ordinary upgrade with the actual ready baseline artifact.
    /// The online engine still checks that baseline's SHA against the record.
    pub fn upgrade_customer_config(&self, baseline: &ExportedFiles, record: RecordRef<'_>,
        desired_directory: &str, baseline_recipe_file: &str) -> Result<Value> {
        let old = validate_recipe(&baseline.recipe)?;
        let desired = validate_recipe(&self.recipe)?;
        validate_transition(&old, &desired)?;
        ensure!(!baseline_recipe_file.is_empty() && !baseline_recipe_file.contains("://")
            && !baseline_recipe_file.contains('\0'), "explicit local baseline recipe file required");
        let mut config = self.customer_config(record, desired_directory)?;
        config["customer"]["baselineRecipeFile"] = json!(baseline_recipe_file);
        Ok(config)
    }

}

#[cfg(test)]
mod tests {
    use super::*;
    fn resource(name: &str) -> Resource {
        Resource { id: name.into(), path: format!("/api/v1/namespaces/customer/configmaps/{name}"),
            document: json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":name,"namespace":"customer",
                "uid":format!("uid-{name}"),"resourceVersion":"10","managedFields":[{"manager":"old-authority"}],
                "annotations":{"delivery.re8ch.com/release-id":"old-contract-authority","customer.example/setting":"keep",
                    "kubectl.kubernetes.io/last-applied-configuration":"DO_NOT_EXPORT_SECRET",
                    "infra.pillars.io/adoption-handoff":"old-state-authority","infra.pillars.io/recipe-sha256":"self-reference"}},
                "data":{"observeOnly":"false","image":"customer-api@sha256:old","policy":"active-custom-policy"},"status":{"message":"DO_NOT_EXPORT_SECRET"}}),
            expected_uid: format!("uid-{name}"), ownership:"infra-managed".into(), creation:String::new(), retain:false,
            upgrade_pointers:vec!["/data/image".into()] }
    }
    fn input() -> ApprovedExport {
        ApprovedExport {target_uid:"customer-cluster".into(),resources:vec![resource("runtime")],existing_secret_refs:vec![],
            source_updates:BTreeMap::new(),migration_receipt_sha256:format!("sha256:{}","a".repeat(64)),
            prepared_source_sha256:vec![format!("sha256:{}","b".repeat(64))]}
    }
    fn secret() -> Resource {
        Resource { id:"identity".into(), path:"/api/v1/namespaces/customer/secrets/identity".into(),
            document:json!({"apiVersion":"v1","kind":"Secret","metadata":{"name":"identity","namespace":"customer","uid":"secret-uid"},
                "data":{"tls.crt":"DO_NOT_EXPORT_CERTIFICATE","tls.key":"DO_NOT_EXPORT_PRIVATE_KEY"},
                "stringData":{"token":"DO_NOT_EXPORT_TOKEN"}}),expected_uid:"secret-uid".into(),ownership:"init-once".into(),
            creation:String::new(),retain:true,upgrade_pointers:vec![] }
    }
    #[test]
    fn preserves_active_settings_and_only_updates_explicit_scalar_source_leaves() {
        let mut request=input();let mut source=request.resources[0].document.clone();
        source["data"]=json!({"observeOnly":"true","image":"new-api@sha256:new","policy":"observe-only-default"});
        request.source_updates.insert("runtime".into(),source);
        let out=export_recipe(request).unwrap();let document=&out.recipe["resources"][0]["document"];
        assert_eq!(document["data"]["image"],"new-api@sha256:new");
        assert_eq!(document["data"]["observeOnly"],"false");assert_eq!(document["data"]["policy"],"active-custom-policy");
        assert_eq!(document["metadata"]["annotations"]["customer.example/setting"],"keep");
        assert_eq!(out.recipe["resources"][0]["expectedUID"],"uid-runtime");
        assert_eq!(out.recipe["targetUID"],"customer-cluster");
        for field in ["uid","resourceVersion","managedFields"] {assert!(document["metadata"].get(field).is_none())}
        assert!(document.get("status").is_none());
    }
    #[test]
    fn secrets_export_only_uid_and_key_references_and_never_values() {
        let mut request=input();request.resources.push(secret());let out=export_recipe(request).unwrap();
        assert_eq!(out.recipe["resources"].as_array().unwrap().len(),1);
        assert_eq!(out.recipe["existingSecretRefs"][0],json!({"namespace":"customer","name":"identity","uid":"secret-uid","keys":["tls.crt","tls.key","token"]}));
        for bytes in [&out.recipe_bytes,&out.catalog_bytes,&out.component_bundle_bytes,&out.historical_bytes] {
            assert!(!String::from_utf8_lossy(bytes).contains("DO_NOT_EXPORT"));
        }
    }
    #[test]
    fn historical_authority_is_not_a_routine_dependency() {
        let out=export_recipe(input()).unwrap();
        for value in [&out.recipe,&out.catalog_lock,&out.component_bundle] {
            let text=value.to_string();assert!(!text.contains("old-contract-authority"));assert!(!text.contains("old-state-authority"));
            assert!(!text.contains("migrationReceipt"));assert!(!text.contains("delivery.re8ch.com"));assert!(!text.contains("self-reference"));
        }
        assert!(out.historical_commitments["migrationReceiptSha256"].as_str().unwrap().starts_with("sha256:"));
        let mut request=input();request.resources[0].document["data"]["accepted-state.json"]=json!("old execution authority");
        assert!(export_recipe(request).is_err());
    }
    #[test]
    fn actual_record_uid_is_bound_after_recipe_without_hash_cycle() {
        let out=export_recipe(input()).unwrap();let before=out.recipe_sha256.clone();
        let a=out.customer_config(RecordRef{namespace:"kube-system",name:"pillars-network-installation",uid:"record-a"},"/customer/files").unwrap();
        let b=out.customer_config(RecordRef{namespace:"kube-system",name:"pillars-network-installation",uid:"record-b"},"/customer/files").unwrap();
        assert_ne!(a,b);assert_eq!(before,out.recipe_sha256);assert_eq!(a["customer"]["targetUID"],"customer-cluster");
        assert_eq!(a["customer"]["recipeFile"],a["customer"]["baselineRecipeFile"]);
        assert!(out.customer_config(RecordRef{namespace:"kube-system",name:"pillars-network-installation",uid:""},"/customer/files").is_err());
        assert!(out.customer_config(RecordRef{namespace:"kube-system",name:"pillars-network-installation",uid:"record"},"https://unapproved.invalid").is_err());
    }
    #[test]
    fn exported_bytes_and_catalog_bind_exact_recipe_and_component() {
        let out=export_recipe(input()).unwrap();
        for (bytes,expected) in [(&out.recipe_bytes,&out.recipe_sha256),(&out.catalog_bytes,&out.catalog_sha256),(&out.component_bundle_bytes,&out.component_bundle_sha256)] {
            let value:Value=serde_json::from_slice(bytes).unwrap();assert_eq!(&value_sha256(&value),expected);
            assert_eq!(serde_json::to_vec(&value).unwrap(),*bytes);
        }
        assert_eq!(out.catalog_lock["recipeSha256"],out.recipe_sha256);
        assert_eq!(out.catalog_lock["components"][0]["bundleSha256"],out.component_bundle_sha256);
        assert_eq!(out.component_bundle["resources"],out.recipe["resources"]);
        assert_eq!(export_recipe(input()).unwrap().recipe_bytes,out.recipe_bytes);
    }
    #[test]
    fn explicit_creation_cannot_become_implicit_adoption() {
        let mut request=input();let mut new=resource("new-api");new.creation="must-be-absent".into();new.expected_uid.clear();
        new.document["metadata"].as_object_mut().unwrap().remove("uid");request.resources.push(new);
        let out=export_recipe(request).unwrap();assert_eq!(out.recipe["resources"][1]["creation"],"must-be-absent");
        let mut missing=input();missing.resources[0].expected_uid.clear();assert!(export_recipe(missing).is_err());
        let mut foreign=input();foreign.resources[0].creation="must-be-absent".into();foreign.resources[0].expected_uid.clear();assert!(export_recipe(foreign).is_err());
        let mut unknown_secret=input();let mut value=secret();value.creation="must-be-absent".into();value.expected_uid.clear();value.document["metadata"].as_object_mut().unwrap().remove("uid");unknown_secret.resources.push(value);
        assert!(export_recipe(unknown_secret).is_err());
    }
    #[test]
    fn no_secret_identity_rebinding_or_uid_guessing() {
        let mut request=input();request.resources.push(secret());request.existing_secret_refs.push(SecretRef{namespace:"customer".into(),name:"identity".into(),uid:"different-uid".into(),keys:vec!["tls.crt".into()]});
        assert!(export_recipe(request).is_err());
        let mut request=input();request.resources[0].expected_uid="different-uid".into();assert!(export_recipe(request).is_err());
    }
    #[test]
    fn source_selection_cannot_replace_a_whole_active_configuration() {
        let mut request=input();request.resources[0].upgrade_pointers=vec!["/data".into()];assert!(export_recipe(request).is_err());
        let mut request=input();request.source_updates.insert("unknown-resource".into(),json!({}));assert!(export_recipe(request).is_err());
        let mut request=input();let mut source=request.resources[0].document.clone();source["metadata"]["namespace"]=json!("foreign");request.source_updates.insert("runtime".into(),source);assert!(export_recipe(request).is_err());
    }
    #[test]
    fn exact_paths_reject_discovery_subresources_or_scope_changes() {
        for path in ["/api/v1/namespaces/customer/configmaps/runtime/status","/api/v1/namespaces/other/configmaps/runtime","/api/v1/namespaces/customer/configmaps/runtime?all=true","https://arbitrary.invalid/runtime"] {
            let mut request=input();request.resources[0].path=path.into();assert!(export_recipe(request).is_err(),"{path}");
        }
    }
    #[test]
    fn resource_order_is_preserved_and_secret_keys_merge_without_rebinding() {
        let mut request=input();request.resources.push(resource("second"));request.resources.push(secret());
        request.existing_secret_refs.push(SecretRef{namespace:"customer".into(),name:"identity".into(),uid:"secret-uid".into(),keys:vec!["tls.crt".into()]});
        let out=export_recipe(request).unwrap();assert_eq!(out.recipe["resources"][0]["id"],"runtime");assert_eq!(out.recipe["resources"][1]["id"],"second");
        assert_eq!(out.recipe["existingSecretRefs"].as_array().unwrap().len(),1);
    }
    #[test]
    fn missing_verified_commitments_cannot_be_labeled_as_exported_history() {
        let mut request=input();request.migration_receipt_sha256="unverified".into();assert!(export_recipe(request).is_err());
        let mut request=input();request.prepared_source_sha256.clear();assert!(export_recipe(request).is_err());
    }
    #[test]
    fn baseline_finalization_and_desired_upgrade_are_distinct_transactions() {
        let baseline = export_adoption_baseline(input()).unwrap();
        let mut request = input();
        let mut source = request.resources[0].document.clone();
        source["data"]["image"] = json!("new-api@sha256:new");
        request.source_updates.insert("runtime".into(), source);
        assert!(export_adoption_baseline(request).is_err());
        let mut request = input();
        let mut source = request.resources[0].document.clone();
        source["data"]["image"] = json!("new-api@sha256:new");
        request.source_updates.insert("runtime".into(), source);
        let desired = export_recipe(request).unwrap();
        assert_ne!(desired.recipe_sha256, baseline.recipe_sha256);
        let config = desired.upgrade_customer_config(&baseline,
            RecordRef { namespace: "kube-system", name: "pillars-network-installation", uid: "actual-record-uid" },
            "/customer/desired", "/customer/baseline/customer-recipe.json").unwrap();
        assert_eq!(config["customer"]["baselineRecipeFile"], "/customer/baseline/customer-recipe.json");
        assert_eq!(config["customer"]["recipeSha256"], desired.recipe_sha256);
        assert_eq!(baseline.recipe["resources"][0]["document"]["data"]["image"], "customer-api@sha256:old");
    }

    #[test]
    fn valid_empty_metadata_and_uppercase_secret_key_names_are_preserved() {
        let mut request=input();
        request.resources[0].document["metadata"]["annotations"]=Value::Null;
        request.resources[0].document["metadata"]["labels"]=Value::Null;
        request.existing_secret_refs.push(SecretRef { namespace:"customer".into(), name:"api-identity".into(),
            uid:"existing-identity".into(), keys:vec!["TLS_CA_PEM".into()] });
        let result=export_recipe(request).unwrap();
        assert_eq!(result.recipe["existingSecretRefs"][0]["keys"][0],"TLS_CA_PEM");
        assert_eq!(result.recipe["resources"][0]["document"]["metadata"]["annotations"]["infra.pillars.io/ownership-mode"],"customer");
    }
    #[test]
    fn large_complete_recipe_stays_in_customer_files_with_small_hash_catalog() {
        let mut request=input();
        for name in ["second","third"] { request.resources.push(resource(name)); }
        for resource in &mut request.resources {resource.document["data"]["policy"]=json!("x".repeat(500_000));}
        let result=export_adoption_baseline(request).unwrap();
        assert!(result.recipe_bytes.len()>1024*1024);
        assert!(result.catalog_bytes.len()<2048);
        let config=result.customer_config(RecordRef {namespace:"kube-system",name:"pillars-network-installation",uid:"actual-record"},"/customer/files").unwrap();
        assert!(serde_json::to_vec(&config).unwrap().len()<4096);
        assert!(config.get("recipe").is_none());
    }

}

#[cfg(test)]
mod controller_revision_export_tests {
    use super::*;
    #[test]
    fn fresh_deployment_export_omits_controller_revision_only() {
        let mut doc=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{
            "name":"app","namespace":"customer","annotations":{
                "deployment.kubernetes.io/revision":"39","customer.example/setting":"preserve"}},
            "spec":{"replicas":0,"template":{"metadata":{"annotations":{
                "deployment.kubernetes.io/revision":"pod-setting"}}}}});
        let spec=doc["spec"].clone();
        sanitize_document(&mut doc,"cluster").unwrap();
        assert!(doc["metadata"]["annotations"].get("deployment.kubernetes.io/revision").is_none());
        assert_eq!(doc["metadata"]["annotations"]["customer.example/setting"],"preserve");
        assert_eq!(doc["spec"],spec);
    }
}
