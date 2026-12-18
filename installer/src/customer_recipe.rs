//! Customer-owned steady-state reconciliation. No legacy authority or implicit defaults.
use anyhow::{ensure,Context,Result};
use serde::Deserialize;
use serde_json::{json,Value};
pub const RECORD_PATH:&str="/api/v1/namespaces/kube-system/configmaps/pillars-network-installation";
pub use crate::customer_recipe_schema::{Recipe,Resource,validate_recipe,recipe_sha256,validate_transition};
#[derive(Clone,Debug,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct RecordRef {pub namespace:String,pub name:String,pub uid:String}
#[derive(Clone,Debug,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct Config {#[serde(default,deserialize_with="scope::ids")]pub write_ids:Option<Vec<String>>,#[serde(rename="targetUID")]pub target_uid:String,pub record:RecordRef,pub recipe_sha256:String,#[serde(default)]pub recipe_file:String,#[serde(default)]pub baseline_recipe_file:String,#[serde(default)]pub catalog_file:String,pub catalog_sha256:String}
#[derive(Clone,Debug,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct Artifacts {pub recipe:Value,#[serde(default)]pub baseline:Option<Value>,pub catalog_text:String}
/// Called only by the local CLI. The HTTP engine never opens request-controlled paths.
pub fn load_files(c:&Config)->Result<Artifacts>{fn read(path:&str,max:u64)->Result<Vec<u8>>{ensure!(!path.is_empty()&&std::fs::metadata(path)?.len()<=max,"customer artifact path missing or file too large");Ok(std::fs::read(path)?)}let recipe=serde_json::from_slice(&read(&c.recipe_file,16*1024*1024)?)?;let baseline=read(&c.baseline_recipe_file,16*1024*1024).ok().and_then(|b|serde_json::from_slice(&b).ok());let catalog_text=String::from_utf8(read(&c.catalog_file,1024*1024)?)?;Ok(Artifacts{recipe,baseline,catalog_text})}
#[derive(Clone)]pub struct Prepared {pub write_ids:Option<Vec<String>>,pub recipe:Recipe,pub recipe_value:Value,pub sha:String,pub record_uid:String,pub baseline_sha:String,pub catalog_sha:String}
fn annotation<'a>(v:&'a Value,k:&str)->Option<&'a str>{v["metadata"]["annotations"][k].as_str()}
pub fn reject_customer_marker(v:&Value)->Result<()>{ensure!(!matches!(annotation(v,"infra.pillars.io/ownership-mode"),Some("customer"|"pending")),"customer-owned resource requires explicit customer recipe; default catalog refused");Ok(())}
pub async fn guard_default(p:&crate::Plan)->Result<()>{ensure!(crate::execution::existing(p,RECORD_PATH).await?.is_none(),"customer installation record exists; explicit customer recipe required");Ok(())}
async fn record(p:&crate::Plan)->Result<(Value,Value)>{let v=crate::execution::existing(p,RECORD_PATH).await?.context("customer installation record absent")?;ensure!(annotation(&v,"infra.pillars.io/installation")==Some(&p.target)&&annotation(&v,"infra.pillars.io/managed-by")==Some("pillars-installer"),"customer record owner mismatch");let data:Value=serde_json::from_str(v["data"]["installation.json"].as_str().context("record payload absent")?)?;ensure!(data["schemaVersion"]==1&&data["mode"]=="customer"&&data["targetUID"]==p.target&&data["state"]=="ready"&&data["fieldManager"]=="pillars-installer","customer record not ready/target mismatch");Ok((v,data))}
pub async fn prepare(p:&crate::Plan,c:&Config,artifacts:&Artifacts)->Result<Prepared>{ensure!(c.target_uid==p.target&&c.record.namespace=="kube-system"&&c.record.name=="pillars-network-installation"&&!c.record.uid.is_empty(),"customer target/record mismatch");let value=artifacts.recipe.clone();ensure!(serde_json::to_vec(&value)?.len()<=16*1024*1024,"recipe too large");ensure!(recipe_sha256(&value)==c.recipe_sha256,"recipe SHA mismatch");let recipe=validate_recipe(&value)?;ensure!(recipe.target_uid==p.target,"recipe targets another cluster");let catalog=artifacts.catalog_text.as_bytes();if catalog.len()>1024*1024{return Err(anyhow::anyhow!("catalog exceeds bounded input size"))}ensure!(format!("sha256:{}",crate::hash(catalog))==c.catalog_sha256,"customer catalog SHA mismatch");let cat:Value=serde_json::from_slice(catalog)?;ensure!(cat["schemaVersion"]==1&&cat["profile"]=="customer"&&cat["recipeSha256"]==c.recipe_sha256,"catalog does not bind the customer recipe");let(v,data)=record(p).await?;ensure!(v["metadata"]["uid"]==c.record.uid,"customer record replaced");if data["recipeSha256"]!=c.recipe_sha256{let baseline=artifacts.baseline.as_ref().context("baseline artifact required for upgrade")?;let old=validate_recipe(baseline)?;ensure!(recipe_sha256(baseline)==data["recipeSha256"].as_str().unwrap_or(""),"baseline recipe does not match record commitment");validate_transition(&old,&recipe)?;}if let Some(ids)=&c.write_ids{let base=if data["recipeSha256"]==c.recipe_sha256{&value}else{artifacts.baseline.as_ref().context("missing baseline")?};scope::validate(ids,&value,base)?;}let prepared=Prepared{write_ids:c.write_ids.clone(),recipe,recipe_value:value,sha:c.recipe_sha256.clone(),record_uid:c.record.uid.clone(),baseline_sha:data["recipeSha256"].as_str().context("baseline SHA absent")?.into(),catalog_sha:c.catalog_sha256.clone()};check(p,&prepared).await?;Ok(prepared)}
fn expected_uid<'a>(x:&'a Resource,data:&'a Value)->Result<Option<&'a str>>{let map=data["uidMap"].get(&x.id).and_then(Value::as_str);if !x.expected_uid.is_empty(){if let Some(uid)=map{ensure!(uid==x.expected_uid,"record UID differs from recipe")};Ok(Some(&x.expected_uid))}else{ensure!(x.creation=="must-be-absent","missing UID without explicit creation");Ok(map)}}
pub async fn check(p:&crate::Plan,c:&Prepared)->Result<Value>{let target=crate::execution::existing(p,"/api/v1/namespaces/kube-system").await?.context("target identity absent")?;ensure!(target["metadata"]["uid"]==p.target,"target identity changed");let(v,data)=record(p).await?;ensure!(v["metadata"]["uid"]==c.record_uid&&(data["recipeSha256"]==c.baseline_sha||data["recipeSha256"]==c.sha),"record changed; replan required");for x in &c.recipe.resources{let live=crate::execution::existing(p,&x.path).await?;if let Some(uid)=expected_uid(x,&data)?{let v=live.context("customer resource missing; ownership recovery must be explicit")?;ensure!(v["metadata"]["uid"]==uid,"customer resource UID changed");if x.ownership=="shared-crd"{ensure!(crate::execution::compatible_crd(&x.document,&v),"shared CRD incompatible")}else if !x.retain{ensure!(annotation(&v,"infra.pillars.io/installation")==Some(&p.target)&&annotation(&v,"infra.pillars.io/ownership-mode")==Some("customer"),"customer resource owner/mode changed")}}else{ensure!(live.is_none(),"explicit new resource already exists; refusing adoption")}}for s in &c.recipe.existing_secret_refs{let v=crate::execution::existing(p,&format!("/api/v1/namespaces/{}/secrets/{}",s.namespace,s.name)).await?.context("existing customer Secret absent")?;ensure!(v["metadata"]["uid"]==s.uid&&s.keys.iter().all(|k|v["data"].get(k).is_some()),"customer Secret UID/key changed");}Ok(json!({"recordUID":c.record_uid,"recipeSha256":c.sha,"existingIdentityReferencesVerified":true,"legacyAuthorityRead":false}))}
/// Safe lifecycle declaration; written only after all customer SSA operations finish.
/// This is delivery evidence, never a claim of workload or traffic readiness.
fn runtime_receipt() -> Value {
    let now = time::OffsetDateTime::now_utc();
    let hour = format!("{:04}-{:02}-{:02}T{:02}:00Z", now.year(), u8::from(now.month()), now.day(), now.hour());
    let version = option_env!("PILLARS_RELEASE_VERSION").filter(|v| !v.is_empty())
        .unwrap_or(concat!(env!("CARGO_PKG_VERSION"), "+development"));
    json!({"apiVersion":"runtime.pillars-infra.github.io/v1", "pillarsVersion":version,
           "outcome":"applied", "verification":"not_inferred", "observedHour":hour})
}
async fn commit_record(p:&crate::Plan,c:&Prepared,v:&Value,data:&Value,lease:&crate::cluster_lease::ClusterLease)->Result<()>{let patch=json!({"metadata":{"uid":c.record_uid,"resourceVersion":v["metadata"]["resourceVersion"]},"data":{"installation.json":data.to_string()}});ensure!(!crate::stopping()&&lease.healthy(),"coordination lost before record commit");let response=p.client.patch(format!("{}{RECORD_PATH}",p.server)).header("content-type","application/merge-patch+json").json(&patch).send().await?;ensure!(response.status().is_success(),"customer record CAS failed; inspect/replan before retry");Ok(())}
async fn tag_recipe(p:&crate::Plan,c:&Prepared,x:&Resource,lease:&crate::cluster_lease::ClusterLease)->Result<()>{check(p,c).await?;let live=crate::execution::existing(p,&x.path).await?.context("customer resource disappeared before marker commit")?;let(_,record)=record(p).await?;ensure!(live["metadata"]["uid"]==expected_uid(x,&record)?.context("owned resource UID missing")?&&annotation(&live,"infra.pillars.io/installation")==Some(&p.target)&&annotation(&live,"infra.pillars.io/ownership-mode")==Some("customer"),"customer resource changed before marker commit");for ptr in &x.upgrade_pointers{ensure!(live.pointer(ptr)==x.document.pointer(ptr),"desired upgrade field changed before marker commit")};let body=json!({"metadata":{"uid":live["metadata"]["uid"],"resourceVersion":live["metadata"]["resourceVersion"],"annotations":{"infra.pillars.io/recipe-sha256":c.sha}}});ensure!(!crate::stopping()&&lease.healthy(),"coordination lost before marker commit");let r=p.client.patch(format!("{}{}?fieldManager=pillars-installer",p.server,x.path)).header("content-type","application/merge-patch+json").json(&body).send().await?;ensure!(r.status().is_success()&&lease.healthy(),"customer marker CAS rejected or coordination lost");Ok(())}
/// Atomic initialization for explicitly absent retained bootstrap objects.
/// Their returned UID is mandatory on every later read-only reconciliation.
async fn initialize_retained(
    p: &crate::Plan, c: &Prepared, resource: &Resource, known_uid: Option<&str>,
    record_live: &Value, data: &mut Value, lease: &crate::cluster_lease::ClusterLease,
) -> Result<String> {
    ensure!(resource.retain && resource.creation == "must-be-absent"
        && resource.expected_uid.is_empty() && resource.upgrade_pointers.is_empty(), "invalid retained initializer");
    let name=resource.document["metadata"]["name"].as_str().context("initializer name absent")?;
    let canonical=match (resource.document["apiVersion"].as_str(),resource.document["kind"].as_str(),resource.ownership.as_str()) {
        (Some("apiextensions.k8s.io/v1"),Some("CustomResourceDefinition"),"shared-crd") =>
            format!("/apis/apiextensions.k8s.io/v1/customresourcedefinitions/{name}"),
        (Some("v1"),Some("ConfigMap"),"init-once") => {
            let namespace=resource.document["metadata"]["namespace"].as_str().context("ConfigMap namespace absent")?;
            format!("/api/v1/namespaces/{namespace}/configmaps/{name}")
        },
        _ => anyhow::bail!("unsupported retained initializer; Namespace and Secret creation remain forbidden"),
    };
    ensure!(resource.path==canonical,"initializer requires its exact API collection");
    if let Some(uid)=known_uid { return Ok(uid.to_string()); }
    ensure!(!crate::stopping() && lease.healthy(), "coordination lost before retained resource initialization");
    let collection=resource.path.rsplit_once('/').context("initializer collection absent")?.0;
    let response=p.client.post(format!("{}{collection}?fieldManager=pillars-installer",p.server))
        .json(&resource.document).send().await?;
    ensure!(response.status()==reqwest::StatusCode::CREATED,
        "retained initialization rejected; existing resources are never adopted or overwritten");
    let created:Value=response.json().await?;
    let uid=created["metadata"]["uid"].as_str().context("created resource UID absent")?.to_string();
    ensure!(lease.healthy(),"coordination lost after creation; inspect retained checkpoint before recovery");
    data["uidMap"][&resource.id]=json!(uid);
    commit_record(p,c,record_live,data,lease).await?;
    Ok(uid)
}

async fn initialize_shared_crd(
    p: &crate::Plan, c: &Prepared, resource: &Resource, known_uid: Option<&str>,
    record_live: &Value, data: &mut Value, lease: &crate::cluster_lease::ClusterLease,
) -> Result<()> {
    let uid=initialize_retained(p,c,resource,known_uid,record_live,data,lease).await?;
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(90);
    loop {
        ensure!(!crate::stopping() && lease.healthy(), "coordination lost while waiting for shared CRD");
        let live = crate::execution::existing(p,&resource.path).await?.context("initialized CRD disappeared")?;
        ensure!(live["metadata"]["uid"] == uid && crate::execution::compatible_crd(&resource.document,&live),
            "initialized shared CRD identity or schema changed");
        let conditions = live["status"]["conditions"].as_array();
        ensure!(!conditions.is_some_and(|cs|cs.iter().any(|x|x["type"]=="NamesAccepted" && x["status"]=="False")),
            "shared CRD names rejected; dependent resources were not applied");
        if conditions.is_some_and(|cs|cs.iter().any(|x|x["type"]=="Established" && x["status"]=="True")) { return Ok(()); }
        ensure!(std::time::Instant::now() < deadline, "shared CRD did not establish; checkpoint retained");
        tokio::time::sleep(std::time::Duration::from_secs(1)).await;
    }
}

pub async fn execute(a:&crate::App,j:&mut crate::Job,p:&crate::Plan,lease:&crate::cluster_lease::ClusterLease)->Result<()>{let c=p.customer.as_ref().context("customer plan absent")?;check(p,c).await?;for(i,x)in c.writes().enumerate().skip(j.completed){ensure!(!crate::stopping()&&lease.healthy(),"coordination lost before customer write");check(p,c).await?;let(record_live,mut data)=record(p).await?;let uid=expected_uid(x,&data)?.map(str::to_owned);ensure!(c.write_ids.is_none()||uid.is_some(),"scoped write needs an existing UID");if x.ownership=="shared-crd"&&x.creation=="must-be-absent"{initialize_shared_crd(p,c,x,uid.as_deref(),&record_live,&mut data,lease).await?;}else if x.ownership=="init-once"&&x.creation=="must-be-absent"{initialize_retained(p,c,x,uid.as_deref(),&record_live,&mut data,lease).await?;}else if x.ownership=="infra-managed"&&!x.retain{let mut doc=x.document.clone();crate::customer_recipe_schema::strip_deployment_revision(&mut doc);pod_defaults::normalize(&mut doc);scope::route_defaults(&mut doc);doc["metadata"]["annotations"]["infra.pillars.io/installation"]=json!(p.target);doc["metadata"]["annotations"]["infra.pillars.io/ownership-mode"]=json!("customer");doc["metadata"]["annotations"]["infra.pillars.io/recipe-sha256"]=json!(c.sha);if let Some(uid)=uid{crate::customer_apply_ownership::normalize(p,x,&data,lease).await?;let live=crate::execution::existing(p,&x.path).await?.context("resource disappeared")?;ensure!(live["metadata"]["uid"]==uid,"resource replaced before write");doc["metadata"]["uid"]=json!(uid);doc["metadata"]["resourceVersion"]=live["metadata"]["resourceVersion"].clone();doc["metadata"]["annotations"].as_object_mut().context("annotations invalid")?.remove("infra.pillars.io/recipe-sha256");crate::request(p,reqwest::Method::PATCH,&format!("{}?fieldManager=pillars-installer&force=false",x.path),Some(&doc)).await?;tag_recipe(p,c,x,lease).await?;crate::customer_apply_ownership::normalize(p,x,&data,lease).await?;}else{let collection=x.path.rsplit_once('/').context("collection absent")?.0;let response=p.client.post(format!("{}{collection}?fieldManager=pillars-installer",p.server)).json(&doc).send().await?;ensure!(response.status().is_success(),"explicit resource creation failed; conflicts are never adopted");let created:Value=response.json().await?;let uid=created["metadata"]["uid"].as_str().context("created UID absent")?;data["uidMap"][&x.id]=json!(uid);commit_record(p,c,&record_live,&data,lease).await?;let live=crate::execution::existing(p,&x.path).await?.context("created resource disappeared before first Apply")?;ensure!(live["metadata"]["uid"]==uid&&lease.healthy(),"created resource replaced or coordination lost before first Apply");doc["metadata"]["uid"]=json!(uid);doc["metadata"]["resourceVersion"]=live["metadata"]["resourceVersion"].clone();crate::request(p,reqwest::Method::PATCH,&format!("{}?fieldManager=pillars-installer&force=false",x.path),Some(&doc)).await?;crate::customer_apply_ownership::normalize(p,x,&data,lease).await?;}}ensure!(lease.healthy(),"coordination lost during customer apply");j.completed=i+1;j.receipt=json!({"targetUID":p.target,"planDigest":p.digest,"profile":"customer","recordUID":c.record_uid,"recipeSha256":c.sha,"delivery":"applying","verification":"not_run","lastResource":x.id});crate::save(a,j).await?;a.jobs.lock().await.insert(j.job_id.clone(),j.clone());}
 check(p,c).await?;let(v,mut data)=record(p).await?;data["recipeSha256"]=json!(c.sha);data["catalogSha256"]=json!(c.catalog_sha);data["runtimeReceipt"]=runtime_receipt();commit_record(p,c,&v,&data,lease).await?;j.receipt["delivery"]=json!("applied");j.receipt["recordCommitted"]=json!(true);Ok(())}
pub async fn verify(p:&crate::Plan)->Result<Value>{let c=p.customer.as_ref().context("customer plan absent")?;check(p,c).await?;let(_,data)=record(p).await?;ensure!(data["recipeSha256"]==c.sha,"desired recipe not committed");let mut count=0;let mut ready=true;for r in &c.recipe.resources{if matches!(r.document["kind"].as_str(),Some("Deployment"|"DaemonSet")){let live=crate::execution::existing(p,&r.path).await?.context("workload absent")?;count+=1;ready&=crate::execution::workload_ready(&live)}}Ok(json!({"state":if ready{"workloads_ready"}else{"pending"},"workloadsChecked":count,"recordUID":c.record_uid,"recipeSha256":c.sha,"consumerTrafficVerified":false,"legacyAuthorityRead":false}))}
#[cfg(test)]mod tests{use super::*;fn fixture()->Value{json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","targetUID":"cluster","fieldManager":"pillars-installer","resources":[{"id":"deployment","path":"/apis/apps/v1/namespaces/test/deployments/example","document":{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"namespace":"test","name":"example"},"spec":{"replicas":1}},"expectedUID":"uid","ownership":"infra-managed","retain":false,"upgradePointers":["/spec/replicas"]}],"existingSecretRefs":[]})}#[test]fn upgrade_only_explicit_pointers(){let a=fixture();let mut b=a.clone();b["resources"][0]["document"]["spec"]["replicas"]=json!(2);assert!(validate_transition(&validate_recipe(&a).unwrap(),&validate_recipe(&b).unwrap()).is_ok());b["resources"][0]["document"]["metadata"]["namespace"]=json!("other");assert!(validate_transition(&validate_recipe(&a).unwrap(),&serde_json::from_value(b).unwrap()).is_err());}#[test]fn reject_secrets_and_ownership_changes(){let mut a=fixture();a["resources"][0]["document"]["kind"]=json!("Secret");assert!(validate_recipe(&a).is_err());let mut b=fixture();b["resources"][0]["ownership"]=json!("init-once");assert!(validate_recipe(&b).is_err());}#[test]fn markers_fail_closed(){for mode in ["pending","customer"]{assert!(reject_customer_marker(&json!({"metadata":{"annotations":{"infra.pillars.io/ownership-mode":mode}}})).is_err())}}}

#[cfg(test)]mod native_tests {
 use super::*;use axum::{Router,extract::State,http::{Method,StatusCode,Uri},body::Bytes,response::IntoResponse};use std::{collections::HashMap,sync::Arc};
 #[derive(Default)]struct Api {objects:HashMap<String,Value>,calls:Vec<String>,conflict:bool,crd_names_rejected:bool}
 async fn api(State(s):State<Arc<tokio::sync::Mutex<Api>>>,method:Method,uri:Uri,body:Bytes)->impl IntoResponse{let path=uri.path().to_string();let mut s=s.lock().await;s.calls.push(format!("{method} {path}"));if method==Method::GET{return if let Some(v)=s.objects.get(&path){(StatusCode::OK,axum::Json(v.clone()))}else{(StatusCode::NOT_FOUND,axum::Json(json!({})))}}
 let b:Value=serde_json::from_slice(&body).unwrap();if method==Method::POST{if s.conflict&&path.ends_with("/services"){return(StatusCode::CONFLICT,axum::Json(json!({})))}let name=b["metadata"]["name"].as_str().unwrap().to_string();let p=format!("{path}/{name}");if s.objects.contains_key(&p){return(StatusCode::CONFLICT,axum::Json(json!({})))}let mut v=b;v["metadata"]["uid"]=json!(format!("new-{name}"));v["metadata"]["resourceVersion"]=json!("1");if v["kind"]=="CustomResourceDefinition"{v["status"]=json!({"conditions":[{"type":if s.crd_names_rejected{"NamesAccepted"}else{"Established"},"status":if s.crd_names_rejected{"False"}else{"True"}}]});}s.objects.insert(p,v.clone());return(StatusCode::CREATED,axum::Json(v))}
 if method==Method::DELETE{s.objects.remove(&path);return(StatusCode::OK,axum::Json(json!({})))}
 if method==Method::PATCH{let Some(old)=s.objects.get(&path).cloned()else{return(StatusCode::NOT_FOUND,axum::Json(json!({})))};if b["metadata"]["uid"]!=old["metadata"]["uid"]||b["metadata"]["resourceVersion"]!=old["metadata"]["resourceVersion"]{return(StatusCode::CONFLICT,axum::Json(json!({})))}let mut v=old;if path==RECORD_PATH{v["data"]=b["data"].clone()}else if b.get("kind").is_none(){v["metadata"]["annotations"]["infra.pillars.io/recipe-sha256"]=b["metadata"]["annotations"]["infra.pillars.io/recipe-sha256"].clone()}else{v=b}v["metadata"]["resourceVersion"]=json!("2");s.objects.insert(path,v.clone());return(StatusCode::OK,axum::Json(v))}
 (StatusCode::METHOD_NOT_ALLOWED,axum::Json(json!({}))) }
 #[tokio::test]
 async fn shared_crd_initialization_is_absent_only_retained_and_established_before_progress() {
    let state=Arc::new(tokio::sync::Mutex::new(Api::default()));
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let server=format!("http://{}",listener.local_addr().unwrap());
    let router=Router::new().fallback(api).with_state(state.clone());
    let handle=tokio::spawn(async move{axum::serve(listener,router).await.unwrap()});
    let baseline=json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","targetUID":"cluster","fieldManager":"pillars-installer","resources":[{
        "id":"namespace","path":"/api/v1/namespaces/kube-system","document":{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"kube-system"}},
        "expectedUID":"cluster","ownership":"init-once","retain":true,"upgradePointers":[]}],"existingSecretRefs":[]});
    let crd_path="/apis/apiextensions.k8s.io/v1/customresourcedefinitions/widgets.example.test";
    let crd=json!({"apiVersion":"apiextensions.k8s.io/v1","kind":"CustomResourceDefinition","metadata":{"name":"widgets.example.test"},"spec":{
        "group":"example.test","scope":"Namespaced","names":{"kind":"Widget","plural":"widgets"},
        "versions":[{"name":"v1","served":true,"storage":true,"schema":{"openAPIV3Schema":{"type":"object"}}}]}});
    let mut desired=baseline.clone();
    desired["resources"].as_array_mut().unwrap().push(json!({"id":"widgets-crd","path":crd_path,"document":crd,"expectedUID":"","creation":"must-be-absent","ownership":"shared-crd","retain":true,"upgradePointers":[]}));
    desired["resources"].as_array_mut().unwrap().push(json!({"id":"runtime","path":"/api/v1/namespaces/customer/configmaps/runtime","document":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"runtime","namespace":"customer"},"data":{"runtime.json":"{}"}},"expectedUID":"","creation":"must-be-absent","ownership":"init-once","retain":true,"upgradePointers":[]}));
    let mut rejected=desired.clone();rejected["resources"][1]["retain"]=json!(false);assert!(validate_recipe(&rejected).is_err());
    let mut rejected=desired.clone();rejected["resources"][1]["ownership"]=json!("infra-managed");assert!(validate_recipe(&rejected).is_err());
    let mut rejected=desired.clone();rejected["resources"][1]["document"]["apiVersion"]=json!("example.test/v1");assert!(validate_recipe(&rejected).is_err());
    let sha=recipe_sha256(&desired);let catalog=json!({"schemaVersion":1,"profile":"customer","recipeSha256":sha}).to_string();
    let config=Config{write_ids:None,target_uid:"cluster".into(),record:RecordRef{namespace:"kube-system".into(),name:"pillars-network-installation".into(),uid:"record".into()},recipe_sha256:sha.clone(),recipe_file:String::new(),baseline_recipe_file:String::new(),catalog_file:String::new(),catalog_sha256:format!("sha256:{}",crate::hash(catalog.as_bytes()))};
    let artifacts=Artifacts{recipe:desired,baseline:Some(baseline.clone()),catalog_text:catalog};
    {
        let mut s=state.lock().await;s.objects.insert("/api/v1/namespaces/kube-system".into(),json!({"metadata":{"uid":"cluster"}}));
        s.objects.insert(RECORD_PATH.into(),json!({"metadata":{"uid":"record","resourceVersion":"1","annotations":{"infra.pillars.io/installation":"cluster","infra.pillars.io/managed-by":"pillars-installer"}},
            "data":{"installation.json":json!({"schemaVersion":1,"mode":"customer","targetUID":"cluster","fieldManager":"pillars-installer","state":"ready","recipeSha256":recipe_sha256(&baseline),"uidMap":{}}).to_string()}}));
        let mut foreign=crd.clone();foreign["metadata"]["uid"]=json!("foreign");s.objects.insert(crd_path.into(),foreign);
    }
    let mut plan=crate::Plan{client:reqwest::Client::new(),server,target:"cluster".into(),docs:vec![],digest:"approved".into(),full:None,customer:None,enrollment:None};
    assert!(prepare(&plan,&config,&artifacts).await.is_err()); // No implicit adoption, even if compatible.
    state.lock().await.objects.remove(crd_path);
    state.lock().await.objects.insert("/api/v1/namespaces/customer/configmaps/runtime".into(),json!({"metadata":{"uid":"foreign-runtime"},"data":{"runtime.json":"{}"}}));
    assert!(prepare(&plan,&config,&artifacts).await.is_err());
    state.lock().await.objects.remove("/api/v1/namespaces/customer/configmaps/runtime");
    plan.customer=Some(prepare(&plan,&config,&artifacts).await.unwrap());
    let dir=std::env::temp_dir().join(format!("shared-crd-test-{}",uuid::Uuid::new_v4()));
    let app=crate::app_state(dir.clone()).await.unwrap();
    let mut job=crate::Job{job_id:"fixture".into(),status:"running".into(),completed:0,total:3,error:None,receipt:json!({}),plan_id:"plan".into()};
    let lease=crate::cluster_lease::ClusterLease::acquire(plan.client.clone(),&plan.server,"cluster","test").await.unwrap();
    state.lock().await.crd_names_rejected=true;
    assert!(execute(&app,&mut job,&plan,&lease).await.is_err());
    assert_eq!(job.completed,1); // UID is committed, but no dependent stage passed the establishment gate.
    let (_,record)=record(&plan).await.unwrap();assert_eq!(record["uidMap"]["widgets-crd"],"new-widgets.example.test");assert!(record.get("runtimeReceipt").is_none());
    state.lock().await.objects.get_mut(crd_path).unwrap()["status"]=json!({"conditions":[{"type":"Established","status":"True"}]});
    execute(&app,&mut job,&plan,&lease).await.unwrap();assert_eq!(job.completed,3);
    state.lock().await.objects.get_mut("/api/v1/namespaces/customer/configmaps/runtime").unwrap()["data"]["runtime.json"]=json!("{\"operator\":\"day2\"}");
    job.completed=0;execute(&app,&mut job,&plan,&lease).await.unwrap();
    {
        let mut s=state.lock().await;
        assert_eq!(s.calls.iter().filter(|x|x.as_str()=="POST /apis/apiextensions.k8s.io/v1/customresourcedefinitions").count(),1);
        assert!(!s.calls.iter().any(|x|x.starts_with("PATCH /apis/apiextensions.k8s.io/v1/customresourcedefinitions")));
        assert_eq!(s.calls.iter().filter(|x|x.as_str()=="POST /api/v1/namespaces/customer/configmaps").count(),1);
        assert!(!s.calls.iter().any(|x|x.as_str()=="PATCH /api/v1/namespaces/customer/configmaps/runtime"));
        assert_eq!(s.objects["/api/v1/namespaces/customer/configmaps/runtime"]["data"]["runtime.json"],"{\"operator\":\"day2\"}");
        s.objects.get_mut(crd_path).unwrap()["metadata"]["uid"]=json!("replacement");
    }
    assert!(execute(&app,&mut job,&plan,&lease).await.is_err());
    lease.release().await.unwrap();drop(app);handle.abort();std::fs::remove_dir_all(dir).unwrap();
 }
 #[tokio::test]async fn normal_upgrade_and_explicit_creation_use_only_customer_authority(){
 let state=Arc::new(tokio::sync::Mutex::new(Api::default()));let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();let server=format!("http://{}",listener.local_addr().unwrap());let router=Router::new().fallback(api).with_state(state.clone());let handle=tokio::spawn(async move{axum::serve(listener,router).await.unwrap()});
 let mut base=json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","targetUID":"cluster","fieldManager":"pillars-installer","resources":[{"id":"app","path":"/apis/apps/v1/namespaces/customer/deployments/app","document":{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"namespace":"customer","name":"app"},"spec":{"replicas":1}},"expectedUID":"app-uid","ownership":"infra-managed","retain":false,"upgradePointers":["/spec/replicas"]}],"existingSecretRefs":[{"namespace":"customer","name":"identity","uid":"secret-uid","keys":["token"]}]});base["resources"].as_array_mut().unwrap().push(json!({"id":"system-namespace","path":"/api/v1/namespaces/kube-system","document":{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"kube-system"}},"expectedUID":"cluster","ownership":"init-once","retain":true,"upgradePointers":[]}));let baseline=recipe_sha256(&base);let mut next=base.clone();next["resources"][0]["document"]["spec"]["replicas"]=json!(2);next["resources"].as_array_mut().unwrap().push(json!({"id":"new-service","path":"/api/v1/namespaces/customer/services/new-api","document":{"apiVersion":"v1","kind":"Service","metadata":{"name":"new-api","namespace":"customer"},"spec":{"ports":[{"port":443}]}},"expectedUID":"","creation":"must-be-absent","ownership":"infra-managed","retain":false,"upgradePointers":[]}));let desired=recipe_sha256(&next);
 let dir=std::env::temp_dir().join(format!("customer-test-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();let file=dir.join("recipe.json");let old=dir.join("baseline.json");let catfile=dir.join("catalog.json");std::fs::write(&file,next.to_string()).unwrap();std::fs::write(&old,base.to_string()).unwrap();let cat=json!({"schemaVersion":1,"profile":"customer","recipeSha256":desired}).to_string();std::fs::write(&catfile,&cat).unwrap();
 {let mut s=state.lock().await;s.objects.insert("/api/v1/namespaces/kube-system".into(),json!({"metadata":{"uid":"cluster"}}));s.objects.insert(RECORD_PATH.into(),json!({"metadata":{"uid":"record-uid","resourceVersion":"1","annotations":{"infra.pillars.io/installation":"cluster","infra.pillars.io/managed-by":"pillars-installer"}},"data":{"installation.json":json!({"schemaVersion":1,"mode":"customer","targetUID":"cluster","fieldManager":"pillars-installer","state":"ready","recipeSha256":baseline,"uidMap":{"app":"app-uid"}}).to_string()}}));let mut live=base["resources"][0]["document"].clone();live["metadata"]["uid"]=json!("app-uid");live["metadata"]["resourceVersion"]=json!("1");live["metadata"]["annotations"]=json!({"infra.pillars.io/installation":"cluster","infra.pillars.io/ownership-mode":"customer"});s.objects.insert(base["resources"][0]["path"].as_str().unwrap().into(),live);s.objects.insert("/api/v1/namespaces/customer/secrets/identity".into(),json!({"metadata":{"uid":"secret-uid"},"data":{"token":"cHJpdmF0ZQ=="}}));}
 let mut p=crate::Plan{client:reqwest::Client::new(),server,target:"cluster".into(),docs:vec![],digest:"approved".into(),full:None,customer:None,enrollment:None};let cfg=Config{write_ids:None,target_uid:"cluster".into(),record:RecordRef{namespace:"kube-system".into(),name:"pillars-network-installation".into(),uid:"record-uid".into()},recipe_sha256:desired.clone(),recipe_file:file.to_str().unwrap().into(),baseline_recipe_file:old.to_str().unwrap().into(),catalog_file:catfile.to_str().unwrap().into(),catalog_sha256:format!("sha256:{}",crate::hash(cat.as_bytes()))};let prepared=prepare(&p,&cfg,&load_files(&cfg).unwrap()).await.unwrap();assert!(guard_default(&p).await.is_err());{let mut state=state.lock().await;state.objects.get_mut(RECORD_PATH).unwrap()["metadata"]["uid"]=json!("replacement");}assert!(check(&p,&prepared).await.is_err());{let mut state=state.lock().await;state.objects.get_mut(RECORD_PATH).unwrap()["metadata"]["uid"]=json!("record-uid");state.objects.insert("/api/v1/namespaces/customer/services/new-api".into(),json!({"metadata":{"uid":"foreign"}}));}assert!(check(&p,&prepared).await.is_err());{state.lock().await.objects.remove("/api/v1/namespaces/customer/services/new-api");}p.customer=Some(prepared);let app=crate::app_state(dir.join("state")).await.unwrap();let mut job=crate::Job{job_id:"fixture".into(),status:"running".into(),completed:0,total:2,error:None,receipt:json!({}),plan_id:"plan".into()};let lease=crate::cluster_lease::ClusterLease::acquire(p.client.clone(),&p.server,"cluster","test").await.unwrap();state.lock().await.conflict=true;assert!(execute(&app,&mut job,&p,&lease).await.is_err());assert_eq!(job.completed,2);let(_,failed_record)=record(&p).await.unwrap();assert!(failed_record.get("runtimeReceipt").is_none());state.lock().await.conflict=false;execute(&app,&mut job,&p,&lease).await.unwrap();lease.release().await.unwrap();assert_eq!(job.completed,3);let(_,record)=record(&p).await.unwrap();assert_eq!(record["recipeSha256"],desired);assert_eq!(record["runtimeReceipt"]["outcome"],"applied");assert_eq!(record["runtimeReceipt"]["verification"],"not_inferred");assert_eq!(record["uidMap"]["new-service"],"new-new-api");let repeated=prepare(&p,&cfg,&load_files(&cfg).unwrap()).await.unwrap();assert_eq!(repeated.baseline_sha,desired);p.customer=Some(repeated);job.completed=0;let second_lease=crate::cluster_lease::ClusterLease::acquire(p.client.clone(),&p.server,"cluster","second").await.unwrap();execute(&app,&mut job,&p,&second_lease).await.unwrap();second_lease.release().await.unwrap();assert!(record.get("recipe").is_none());let s=state.lock().await;assert_eq!(s.calls.iter().filter(|x|x.as_str()=="POST /api/v1/namespaces/customer/services").count(),2);assert!(s.calls.iter().all(|x|!x.contains("state-networking")&&!x.contains("/nodes")&&!x.contains("/daemonsets")&&!x.contains("contracts")));assert_eq!(s.objects["/api/v1/namespaces/customer/secrets/identity"]["metadata"]["uid"],"secret-uid");drop(s);
 let mut scoped=cfg.clone();
 scoped.write_ids=Some(vec!["app".into()]);
 p.customer=Some(prepare(&p,&scoped,&load_files(&scoped).unwrap()).await.unwrap());
 let start=state.lock().await.calls.len();
 job.completed=0;
 let third=crate::cluster_lease::ClusterLease::acquire(p.client.clone(),&p.server,"cluster","scoped").await.unwrap();
 execute(&app,&mut job,&p,&third).await.unwrap();
 third.release().await.unwrap();
 assert_eq!(job.completed,1);
 let calls=&state.lock().await.calls[start..];
 assert!(calls.iter().any(|v|v=="PATCH /apis/apps/v1/namespaces/customer/deployments/app"));
 assert!(calls.iter().any(|v|v=="GET /api/v1/namespaces/customer/services/new-api"));
 assert!(!calls.iter().any(|v|v.starts_with("PATCH /api/v1/namespaces/customer/services")));
 handle.abort();std::fs::remove_dir_all(dir).unwrap();
 }
}

#[cfg(test)]mod remote_path_tests{use super::*;#[tokio::test]async fn remote_customer_paths_are_never_opened(){let dir=std::env::temp_dir().join(format!("remote-customer-{}",uuid::Uuid::new_v4()));let app=crate::app_state(dir.clone()).await.unwrap();let r:crate::Request=serde_json::from_value(json!({"kubeconfig":"not credentials","profile":"customer","customer":{"targetUID":"cluster","record":{"namespace":"kube-system","name":"pillars-network-installation","uid":"record"},"recipeSha256":"sha256:invalid","catalogSha256":"sha256:invalid","recipeFile":"/etc/passwd","baselineRecipeFile":"/etc/passwd","catalogFile":"/etc/passwd"}})).unwrap();let result=crate::plan_customer(app,r).await;assert!(result.is_err());assert!(result.err().unwrap().1.0.to_string().contains("inline hash-locked artifacts"));std::fs::remove_dir_all(dir).unwrap();}}

#[path="pod_defaults.rs"]
mod pod_defaults;

#[path="customer_scope.rs"]
mod scope;
impl Prepared {
    pub fn writes(&self) -> impl Iterator<Item=&Resource> {
        self.recipe.resources.iter().filter(|r| self.write_ids.as_ref().is_none_or(|ids| ids.contains(&r.id)))
    }
}
