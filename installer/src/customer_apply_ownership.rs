//! Convert our recorded POST ownership to SSA without taking any foreign fields.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use crate::customer_recipe::Resource;

fn primary(entry: &Value) -> bool {
    entry.get("subresource").is_none() || entry["subresource"] == ""
}

/// None means this resource is outside this narrowly scoped migration or has
/// not yet established an Apply entry. Never synthesize an Apply from live data.
fn patch(resource: &Resource, target: &str, record: &Value, live: &Value) -> Result<Option<Value>> {
    if resource.creation != "must-be-absent" || !resource.expected_uid.is_empty()
        || resource.ownership != "infra-managed" || resource.retain { return Ok(None); }
    ensure!(record["schemaVersion"] == 1 && record["mode"] == "customer"
        && record["targetUID"] == target && record["state"] == "ready"
        && record["fieldManager"] == "pillars-installer", "POST ownership customer record is not ready or bound");
    let uid = record["uidMap"][&resource.id].as_str().context("POST ownership requires recorded UID")?;
    ensure!(live["metadata"]["uid"] == uid
        && live["metadata"]["annotations"]["infra.pillars.io/installation"] == target
        && live["metadata"]["annotations"]["infra.pillars.io/ownership-mode"] == "customer",
        "POST ownership identity or customer owner changed");
    let version = resource.document["apiVersion"].as_str().context("resource API version absent")?;
    ensure!(live["apiVersion"] == version, "POST ownership API version changed");
    let Some(fields) = live["metadata"]["managedFields"].as_array() else { return Ok(None); };
    let ours = |entry: &Value| entry["manager"] == "pillars-installer"
        && entry["apiVersion"] == version && primary(entry);
    if !fields.iter().any(|entry| ours(entry) && entry["operation"] == "Apply"
        && entry["fieldsType"] == "FieldsV1" && entry["fieldsV1"].is_object()) { return Ok(None); }
    let retained: Vec<_> = fields.iter().filter(|entry| !(ours(entry) && entry["operation"] == "Update")).cloned().collect();
    if retained.len() == fields.len() { return Ok(None); }
    ensure!(live["metadata"]["resourceVersion"].as_str().is_some_and(|v| !v.is_empty()), "POST ownership resourceVersion absent");
    Ok(Some(json!([
        {"op":"test","path":"/metadata/uid","value":uid},
        {"op":"test","path":"/metadata/resourceVersion","value":live["metadata"]["resourceVersion"]},
        {"op":"test","path":"/metadata/managedFields","value":fields},
        {"op":"replace","path":"/metadata/managedFields","value":retained}
    ])))
}

pub async fn normalize(p: &crate::Plan, resource: &Resource, record: &Value,
    lease: &crate::cluster_lease::ClusterLease) -> Result<()> {
    if resource.creation != "must-be-absent" || !resource.expected_uid.is_empty()
        || resource.ownership != "infra-managed" || resource.retain { return Ok(()); }
    let live = crate::execution::existing(p, &resource.path).await?.context("POST ownership resource disappeared")?;
    let Some(body) = patch(resource, &p.target, record, &live)? else { return Ok(()); };
    ensure!(!crate::stopping() && lease.healthy(), "coordination lost before POST ownership CAS");
    let response = p.client.patch(format!("{}{}?fieldManager=pillars-installer", p.server, resource.path))
        .timeout(std::time::Duration::from_secs(5))
        .header("content-type", "application/json-patch+json").json(&body).send().await?;
    ensure!(response.status().is_success() && lease.healthy(),
        "POST ownership metadata CAS rejected or coordination lost; replan without forcing conflicts");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (Resource, Value, Value) {
        let resource: Resource = serde_json::from_value(json!({"id":"app","path":"/apis/apps/v1/namespaces/test/deployments/app",
            "document":{"apiVersion":"apps/v1","kind":"Deployment"},"creation":"must-be-absent","expectedUID":"",
            "ownership":"infra-managed","retain":false,"upgradePointers":[]})).unwrap();
        let entry = |manager: &str, operation: &str, version: &str| json!({"manager":manager,"operation":operation,"apiVersion":version,"fieldsType":"FieldsV1","fieldsV1":{"f:spec":{}}});
        let mut status = entry("pillars-installer", "Update", "apps/v1"); status["subresource"] = json!("status");
        let live = json!({"apiVersion":"apps/v1","spec":{"replicas":1},"metadata":{"uid":"owned","resourceVersion":"4",
            "annotations":{"infra.pillars.io/installation":"cluster","infra.pillars.io/ownership-mode":"customer"},
            "managedFields":[entry("pillars-installer","Update","apps/v1"),entry("pillars-installer","Apply","apps/v1"),
                entry("foreign","Update","apps/v1"),entry("pillars-installer","Update","apps/v1beta1"),status]}});
        (resource, json!({"schemaVersion":1,"mode":"customer","targetUID":"cluster","state":"ready","fieldManager":"pillars-installer","uidMap":{"app":"owned"}}), live)
    }
    #[test] fn only_matching_post_update_is_removed_with_complete_cas() {
        let (resource, record, live) = fixture(); let body = patch(&resource,"cluster",&record,&live).unwrap().unwrap();
        assert_eq!(body.as_array().unwrap().len(),4);
        assert_eq!(body[0]["value"],"owned"); assert_eq!(body[1]["value"],"4");
        assert_eq!(body[2]["value"],live["metadata"]["managedFields"]);
        assert_eq!(body[3]["value"],json!(live["metadata"]["managedFields"].as_array().unwrap()[1..]));
        assert!(body.as_array().unwrap().iter().all(|op|op["path"].as_str().unwrap().starts_with("/metadata/")));
        let mut cleaned=live.clone(); cleaned["metadata"]["managedFields"]=body[3]["value"].clone();
        assert!(patch(&resource,"cluster",&record,&cleaned).unwrap().is_none());
    }
    #[test] fn identity_and_scope_are_fail_closed() {
        let (mut resource, record, mut live)=fixture();
        live["metadata"]["uid"]=json!("foreign"); assert!(patch(&resource,"cluster",&record,&live).is_err());
        let (_,_,live)=fixture(); assert!(patch(&resource,"wrong",&record,&live).is_err());
        assert!(patch(&resource,"cluster",&json!({"uidMap":{}}),&live).is_err());
        resource.expected_uid="adopted".into(); assert!(patch(&resource,"cluster",&record,&live).unwrap().is_none());
        resource.expected_uid.clear(); resource.retain=true; assert!(patch(&resource,"cluster",&record,&live).unwrap().is_none());
    }
    #[test] fn update_without_matching_apply_is_not_touched() {
        let (resource, record, mut live)=fixture(); live["metadata"]["managedFields"][1]["apiVersion"]=json!("apps/v1beta1");
        assert!(patch(&resource,"cluster",&record,&live).unwrap().is_none());
    }

    /// Opt-in integration regression against an isolated local Kubernetes API.
    /// Its unschedulable workload never starts a container; no production target.
    #[tokio::test]
    #[ignore = "requires PILLARS_OWNERSHIP_TEST_KUBECONFIG for an isolated loopback cluster"]
    async fn real_api_post_apply_cleanup_preserves_foreign_conflicts() -> Result<()> {
        let config=std::fs::read_to_string(std::env::var("PILLARS_OWNERSHIP_TEST_KUBECONFIG")?)?;
        let (client,server)=crate::kube(&config)?;
        ensure!(server.starts_with("https://127.0.0.1:") || server.starts_with("https://localhost:"), "isolated loopback API required");
        let ns=format!("ownership-{}",uuid::Uuid::new_v4().simple());
        let call=|method: reqwest::Method,path: String,body: Value,content: &'static str| {
            let client=client.clone();let server=server.clone();async move {
                let response=client.request(method,format!("{server}{path}")).header("content-type",content).json(&body).send().await?;
                let code=response.status();let value:Value=response.json().await?;Ok::<_,anyhow::Error>((code,value))
            }
        };
        let (code,_)=call(reqwest::Method::POST,"/api/v1/namespaces".into(),json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}}),"application/json").await?;
        ensure!(code==reqwest::StatusCode::CREATED,"isolated namespace creation failed");
        let target:Value=client.get(format!("{server}/api/v1/namespaces/kube-system")).send().await?.json().await?;
        let target=target["metadata"]["uid"].as_str().context("local target UID absent")?.to_string();
        let outcome=async {
            let doc=json!({"apiVersion":"apps/v1","kind":"DaemonSet","metadata":{"name":"test","namespace":ns,
                "annotations":{"infra.pillars.io/installation":target,"infra.pillars.io/ownership-mode":"customer"}},
                "spec":{"selector":{"matchLabels":{"app":"ownership"}},"template":{"metadata":{"labels":{"app":"ownership"}},
                    "spec":{"nodeSelector":{"pillars-test-unschedulable":"true"},"containers":[{"name":"manager","image":"registry.k8s.io/pause:3.10",
                        "securityContext":{"runAsUser":65532,"runAsGroup":65532,"runAsNonRoot":true}}]}}}});
            let path=format!("/apis/apps/v1/namespaces/{ns}/daemonsets/test");
            let (code,created)=call(reqwest::Method::POST,format!("/apis/apps/v1/namespaces/{ns}/daemonsets?fieldManager=pillars-installer"),doc.clone(),"application/json").await?;
            ensure!(code==reqwest::StatusCode::CREATED,"isolated POST failed");
            let resource:Resource=serde_json::from_value(json!({"id":"test","path":path,"document":doc,"creation":"must-be-absent","expectedUID":"",
                "ownership":"infra-managed","retain":false,"upgradePointers":["/spec/template/spec/containers/0/securityContext"]}))?;
            let record=json!({"schemaVersion":1,"mode":"customer","targetUID":target,"state":"ready","fieldManager":"pillars-installer","uidMap":{"test":created["metadata"]["uid"]}});
            let p=crate::Plan{client:client.clone(),server:server.clone(),target:target.clone(),docs:vec![],digest:"test".into(),full:None,customer:None,enrollment:None};
            let lease=crate::cluster_lease::ClusterLease::acquire(client.clone(),&server,&p.target,&uuid::Uuid::new_v4().to_string()).await?;
            let result=async {
                // No Apply yet: neither a POST Update nor its foreign peers can be removed.
                assert!(patch(&resource,&p.target,&record,&created)?.is_none());
                // Settle the isolated DaemonSet controller's initial status update.
                tokio::time::sleep(std::time::Duration::from_millis(250)).await;
                let current=crate::execution::existing(&p,&path).await?.unwrap();
                let mut same=doc.clone();same["metadata"]["uid"]=created["metadata"]["uid"].clone();same["metadata"]["resourceVersion"]=current["metadata"]["resourceVersion"].clone();
                crate::request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&same)).await.context("initial same-value SSA")?;
                let foreign=json!({"metadata":{"annotations":{"external.example/sentinel":"keep"}}});
                let (code,_)=call(reqwest::Method::PATCH,format!("{path}?fieldManager=foreign-sentinel"),foreign,"application/merge-patch+json").await?;ensure!(code.is_success(),"foreign sentinel failed");
                let before=crate::execution::existing(&p,&path).await?.unwrap();
                let mut changed=doc.clone();changed["spec"]["template"]["spec"]["containers"][0]["securityContext"]=json!({"runAsUser":0,"runAsGroup":0,"runAsNonRoot":false});
                changed["metadata"]["uid"]=before["metadata"]["uid"].clone();changed["metadata"]["resourceVersion"]=before["metadata"]["resourceVersion"].clone();
                assert!(crate::request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&changed)).await.is_err());
                let proposed=patch(&resource,&p.target,&record,&before)?.context("real POST Update entry missing")?;
                normalize(&p,&resource,&record,&lease).await?;
                let clean=crate::execution::existing(&p,&path).await?.unwrap();
                assert_eq!(clean["metadata"]["managedFields"],proposed[3]["value"]);
                assert_eq!(clean["spec"],before["spec"]);assert_eq!(clean["metadata"]["annotations"],before["metadata"]["annotations"]);
                // Replaying a stale complete CAS must not modify the new managedFields.
                let (code,_)=call(reqwest::Method::PATCH,format!("{path}?fieldManager=pillars-installer"),proposed,"application/json-patch+json").await?;assert!(!code.is_success());
                for _ in 0..2 {
                    tokio::time::sleep(std::time::Duration::from_millis(300)).await;
                    let live=crate::execution::existing(&p,&path).await?.unwrap();changed["metadata"]["resourceVersion"]=live["metadata"]["resourceVersion"].clone();
                    crate::request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&changed)).await.context("approved changed-leaf SSA after cleanup")?;
                    normalize(&p,&resource,&record,&lease).await?;
                }
                let (code,_)=call(reqwest::Method::PATCH,format!("{path}?fieldManager=foreign-leaf"),json!({"spec":{"template":{"spec":{"containers":[{"name":"manager","securityContext":{"runAsUser":1234}}]}}}}),"application/strategic-merge-patch+json").await?;ensure!(code.is_success(),"foreign leaf change failed");
                normalize(&p,&resource,&record,&lease).await?;
                let live=crate::execution::existing(&p,&path).await?.unwrap();changed["metadata"]["resourceVersion"]=live["metadata"]["resourceVersion"].clone();
                let rejected=crate::request(&p,reqwest::Method::PATCH,&format!("{path}?fieldManager=pillars-installer&force=false"),Some(&changed)).await.unwrap_err();assert!(rejected.to_string().contains("foreign-leaf"));
                Ok::<_,anyhow::Error>(())
            }.await;
            lease.release().await?;result
        }.await;
        let (code,_)=call(reqwest::Method::DELETE,format!("/api/v1/namespaces/{ns}"),json!({"apiVersion":"v1","kind":"DeleteOptions"}),"application/json").await?;
        ensure!(code.is_success(),"isolated namespace cleanup failed");outcome
    }

    #[tokio::test]
    #[ignore = "requires an isolated loopback cluster with no customer installation record"]
    async fn real_api_customer_execute_creates_applies_and_upgrades_recorded_configmap() -> Result<()> {
        use crate::customer_recipe::{Artifacts, Config, RecordRef, RECORD_PATH, recipe_sha256};
        let (client,server)=crate::kube(&std::fs::read_to_string(std::env::var("PILLARS_OWNERSHIP_TEST_KUBECONFIG")?)?)?;
        ensure!(server.starts_with("https://127.0.0.1:") || server.starts_with("https://localhost:"), "isolated loopback API required");
        let system:Value=client.get(format!("{server}/api/v1/namespaces/kube-system")).send().await?.json().await?;
        let target=system["metadata"]["uid"].as_str().context("local target UID absent")?.to_string();
        let mut p=crate::Plan{client:client.clone(),server:server.clone(),target:target.clone(),docs:vec![],digest:"local-cm".into(),full:None,customer:None,enrollment:None};
        ensure!(crate::execution::existing(&p,RECORD_PATH).await?.is_none(),"isolated cluster already has customer record; refusing overwrite");
        let name=format!("ownership-{}",uuid::Uuid::new_v4().simple());
        let path=format!("/api/v1/namespaces/kube-system/configmaps/{name}");
        let recipe=json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","targetUID":target,"fieldManager":"pillars-installer","resources":[{
            "id":"config","path":path,"document":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":name,"namespace":"kube-system"},"data":{"value":"one"}},
            "expectedUID":"","creation":"must-be-absent","ownership":"infra-managed","retain":false,"upgradePointers":["/data/value"]}],"existingSecretRefs":[]});
        let sha=recipe_sha256(&recipe);
        let response=client.post(format!("{server}/api/v1/namespaces/kube-system/configmaps")).json(&json!({"apiVersion":"v1","kind":"ConfigMap",
            "metadata":{"name":"pillars-network-installation","namespace":"kube-system","annotations":{"infra.pillars.io/installation":target,"infra.pillars.io/managed-by":"pillars-installer"}},
            "data":{"installation.json":json!({"schemaVersion":1,"mode":"customer","targetUID":target,"state":"ready","fieldManager":"pillars-installer","recipeSha256":sha,"uidMap":{}}).to_string()}})).send().await?;
        ensure!(response.status()==reqwest::StatusCode::CREATED,"isolated customer seed creation rejected");
        let seeded:Value=response.json().await?;let record_uid=seeded["metadata"]["uid"].as_str().context("seed UID absent")?.to_string();
        let directory=std::env::temp_dir().join(format!("ownership-execute-{}",uuid::Uuid::new_v4()));
        let outcome=async {
            let app=crate::app_state(directory.clone()).await?;
            let lease=crate::cluster_lease::ClusterLease::acquire(client.clone(),&server,&target,&uuid::Uuid::new_v4().to_string()).await?;
            let result=async {
                let mut desired=recipe.clone();
                for index in 0..3 {
                    if index==1 { desired["resources"][0]["document"]["data"]["value"]=json!("two"); }
                    let sha=recipe_sha256(&desired);let catalog=json!({"schemaVersion":1,"profile":"customer","recipeSha256":sha}).to_string();
                    let cfg=Config{write_ids:None,target_uid:target.clone(),record:RecordRef{namespace:"kube-system".into(),name:"pillars-network-installation".into(),uid:record_uid.clone()},recipe_sha256:sha,
                        recipe_file:String::new(),baseline_recipe_file:String::new(),catalog_file:String::new(),catalog_sha256:format!("sha256:{}",crate::hash(catalog.as_bytes()))};
                    p.customer=Some(crate::customer_recipe::prepare(&p,&cfg,&Artifacts{recipe:desired.clone(),baseline:Some(recipe.clone()),catalog_text:catalog}).await?);
                    let mut job=crate::Job{job_id:uuid::Uuid::new_v4().to_string(),status:"running".into(),completed:0,total:1,error:None,receipt:json!({}),plan_id:"local".into()};
                    crate::customer_recipe::execute(&app,&mut job,&p,&lease).await?;
                    ensure!(job.completed==1 && job.receipt["recordCommitted"]==true,"native execute did not commit");
                    let live=crate::execution::existing(&p,&path).await?.context("executed ConfigMap absent")?;
                    ensure!(live["data"]["value"]==if index==0{"one"}else{"two"},"approved ConfigMap value not applied");
                    let fields=live["metadata"]["managedFields"].as_array().context("real ConfigMap managedFields absent")?;
                    ensure!(fields.iter().any(|e|e["manager"]=="pillars-installer" && e["operation"]=="Apply"),"native POST did not establish Apply");
                    ensure!(!fields.iter().any(|e|e["manager"]=="pillars-installer" && e["operation"]=="Update" && e["apiVersion"]=="v1" && primary(e)),"native self Update ownership remains");
                    let record=crate::execution::existing(&p,RECORD_PATH).await?.unwrap();let data:Value=serde_json::from_str(record["data"]["installation.json"].as_str().unwrap())?;
                    ensure!(data["uidMap"]["config"]==live["metadata"]["uid"],"created UID not committed to record");
                }
                Ok::<_,anyhow::Error>(())
            }.await;
            lease.release().await?;result
        }.await;
        for (object,expected) in [(path,None),(RECORD_PATH.into(),Some(record_uid))] {
            if let Some(live)=crate::execution::existing(&p,&object).await? {
                if let Some(expected)=expected { ensure!(live["metadata"]["uid"]==expected,"isolated seed replaced; do not delete"); }
                let response=client.delete(format!("{server}{object}")).json(&json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":live["metadata"]["uid"],"resourceVersion":live["metadata"]["resourceVersion"]}})).send().await?;
                ensure!(response.status().is_success(),"isolated UID-bound cleanup rejected");
            }
        }
        let _=std::fs::remove_dir_all(directory);outcome
    }
}
