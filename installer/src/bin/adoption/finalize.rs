//! One-time completion into the independent customer authority; never a daily controller.
use super::*;
use customer_recipe_schema::{Recipe,validate_recipe,recipe_sha256};
use std::{path::{Path,PathBuf},collections::{HashMap,BTreeMap},time::Duration};
const RECORD:&str="/api/v1/namespaces/kube-system/configmaps/pillars-network-installation";
const STANDARD:&str="pillars-installer";
const MIGRATION:&str="pillars-legacy-adoption";
#[derive(Serialize,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
struct MigrationRef{config_file:PathBuf,state_dir:PathBuf}
#[derive(Serialize,Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
struct Manifest{schema_version:u32,#[serde(rename="targetUID")]target_uid:String,migrations:Vec<MigrationRef>,recipe_file:PathBuf,catalog_file:PathBuf}
struct Migration{config:phases::Config,prepared:artifact::Prepared,snapshot:Snapshot,policy_sha:String,receipt_sha:String}
fn load(m:&Manifest)->Result<Vec<Migration>>{
 ensure!(m.schema_version==1&&!m.migrations.is_empty()&&m.migrations.len()<=16,"explicit migration manifest required");
 let mut migrations=vec![];let mut paths=BTreeSet::new();
 for r in &m.migrations{
  let config:phases::Config=serde_json::from_slice(&std::fs::read(&r.config_file)?)?;ensure!(config.profile=="legacy-adoption"&&config.policy.target_uid==m.target_uid,"migration target/profile differs");
  let config_sha=hash(&serde_json::to_vec(&config)?);let policy_sha=hash(&serde_json::to_vec(&config.policy)?);
  let raw=std::fs::read(r.state_dir.join(format!("reservation-{config_sha}.json")))?;let receipt_sha=format!("sha256:{}",hash(&raw));let receipt:Value=serde_json::from_slice(&raw)?;
  ensure!(receipt["policySHA256"]==policy_sha&&receipt["targetUID"]==m.target_uid&&receipt["state"]=="preserved-state-reconciled"&&receipt["ownershipTransferred"]==true,"migration has not completed verified preserving reconciliation");
  let plan:Value=serde_json::from_slice(&std::fs::read(r.state_dir.join(format!("plan-{config_sha}.json")))?)?;
  let file=PathBuf::from(plan["snapshotFile"].as_str().context("private migration snapshot missing")?);ensure!(file.canonicalize()?.starts_with(r.state_dir.canonicalize()?),"snapshot escaped state directory");
  let raw=std::fs::read(file)?;ensure!(plan["snapshotSHA256"]==hash(&raw),"approved migration snapshot changed");let snapshot:Snapshot=serde_json::from_slice(&raw)?;review(&config.policy,&snapshot)?;
  let original=artifact::load(&config.artifact,&config.policy)?;let prepared=config.effective(&original,&snapshot)?;
  for p in &config.policy.objects{ensure!(paths.insert(p.path.clone()),"overlapping migrations require explicit shared-resource resolution");}
  migrations.push(Migration{config,prepared,snapshot,policy_sha,receipt_sha});
 }
 Ok(migrations)
}
async fn optional(client:&reqwest::Client,server:&str,path:&str)->Result<Option<Value>>{let r=client.get(format!("{server}{path}")).timeout(Duration::from_secs(5)).send().await?;if r.status()==reqwest::StatusCode::NOT_FOUND{return Ok(None)}ensure!(r.status().is_success(),"customer authority read rejected (body suppressed): {}",r.status());Ok(Some(r.json().await?))}
async fn metadata(client:&reqwest::Client,server:&str,path:&str,body:&Value,dry:bool)->Result<Value>{let mut r=client.patch(format!("{server}{path}")).query(&[("fieldManager",STANDARD)]).header("content-type","application/json-patch+json").timeout(Duration::from_secs(5));if dry{r=r.query(&[("dryRun","All")]);}let r=r.json(body).send().await?;ensure!(r.status().is_success(),"customer metadata CAS rejected (body suppressed): {}",r.status());Ok(r.json().await?)}
fn normalized(mut v:Value,pin:&Pin,target:&str,recipe_sha:&str)->Result<Value>{
 let ann=&mut v["metadata"]["annotations"];
 if let Some(m)=ann.get("infra.pillars.io/ownership-mode"){ensure!(m=="customer","unexpected ownership mode");ann.as_object_mut().context("annotations invalid")?.remove("infra.pillars.io/ownership-mode");}
 if let Some(h)=ann.get("infra.pillars.io/recipe-sha256"){ensure!(h==recipe_sha,"another recipe owns resource");ann.as_object_mut().unwrap().remove("infra.pillars.io/recipe-sha256");}
 if ann.get("infra.pillars.io/installation").and_then(Value::as_str)==Some(target){match &pin.previous_installation{Some(old)=>{ann["infra.pillars.io/installation"]=json!(old)},None=>{ann.as_object_mut().context("annotations invalid")?.remove("infra.pillars.io/installation");}}}
 if ann.get("infra.pillars.io/adoption-target").is_none(){ann["infra.pillars.io/adoption-target"]=json!(target);}
 Ok(v)
}
fn preserved(pin:&Pin,v:&Value,target:&str,recipe_sha:&str)->Result<()>{let v=normalized(v.clone(),pin,target,recipe_sha)?;let mut p:Pin=serde_json::from_value(serde_json::to_value(pin)?)?;p.allowed_managers.insert(STANDARD.into());live::preserved(&p,&v,target)}
fn owner_patch(v:&Value,target:&str,sha:&str)->Result<Value>{let mut ops=vec![json!({"op":"test","path":"/metadata/uid","value":v["metadata"]["uid"]}),json!({"op":"test","path":"/metadata/resourceVersion","value":v["metadata"]["resourceVersion"]})];if v["metadata"].get("annotations").is_none(){ops.push(json!({"op":"add","path":"/metadata/annotations","value":{}}));}for(k,val)in [("installation",target),("ownership-mode","customer"),("recipe-sha256",sha)]{ops.push(json!({"op":"add","path":format!("/metadata/annotations/infra.pillars.io~1{k}"),"value":val}));}if v["metadata"]["annotations"].get("infra.pillars.io/adoption-target").is_some(){ops.push(json!({"op":"remove","path":"/metadata/annotations/infra.pillars.io~1adoption-target"}));}Ok(json!(ops))}
fn record_data(m:&Manifest,sha:&str,catalog:&str,uidmap:&BTreeMap<String,String>,transaction:&str,history:&[String],state:&str)->Value{json!({"schemaVersion":1,"mode":"customer","targetUID":m.target_uid,"recipeSha256":sha,"catalogSha256":catalog,"fieldManager":STANDARD,"state":state,"uidMap":uidmap,"migrationReceiptSha256":format!("sha256:{}",hash(&serde_json::to_vec(history).unwrap())),"transactionID":transaction})}
async fn preflight(client:&reqwest::Client,server:&str,m:&Manifest,recipe:&Recipe,migrations:&[Migration],sha:&str)->Result<(Value,BTreeMap<String,String>)>{
 ensure!(live::get(client,server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==m.target_uid&&recipe.target_uid==m.target_uid,"finalization actual target UID differs");
 let mut views=vec![];let mut uidmap=BTreeMap::new();
 for x in &recipe.resources{
  if x.creation=="must-be-absent"{ensure!(optional(client,server,&x.path).await?.is_none(),"new resource must be absent; conflicts never adopted");continue}
  let v=live::get(client,server,&x.path).await?;ensure!(v["metadata"]["uid"]==x.expected_uid,"recipe resource UID changed");
  if let Some((migration,pin))=migrations.iter().find_map(|g|g.config.policy.objects.iter().find(|p|p.path==x.path).map(|p|(g,p))){
   preserved(pin,&v,&m.target_uid,sha)?;
   let id=artifact::identity(&v)?;let desired=migration.prepared.objects.iter().find(|d|artifact::identity(d).ok().as_deref()==Some(&id)).context("original signed source resource missing")?;
   let mut doc=content(&x.document)?;if let Some(a)=doc.get_mut("metadata").and_then(|m|m.get_mut("annotations")).and_then(Value::as_object_mut){for k in ["infra.pillars.io/installation","infra.pillars.io/ownership-mode","infra.pillars.io/managed-by"]{a.remove(k);}}
   if doc["metadata"]["annotations"].as_object().is_some_and(|a|a.is_empty()){doc["metadata"].as_object_mut().unwrap().remove("annotations");}
   ensure!(artifact::subset(&doc,&content(desired)?),"baseline recipe imports values outside reviewed signed source; explicit review required");
   for k in ["spec","data","binaryData","rules","subjects","roleRef"]{if let Some(value)=desired.get(k){ensure!(doc.get(k).is_some_and(|d|artifact::subset(value,d)),"baseline recipe drops original value fields");}}
  }else if !x.retain&&x.ownership!="shared-crd"{ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"]==m.target_uid&&v["metadata"]["annotations"]["infra.pillars.io/ownership-mode"]=="customer","extra existing resource lacks explicit native ownership");}
  uidmap.insert(x.id.clone(),x.expected_uid.clone());views.push(json!({"path":x.path,"uid":x.expected_uid,"resourceVersion":v["metadata"]["resourceVersion"]}));
 }
 for g in migrations{live::held_handoff(client,server,&g.config.policy,&g.policy_sha).await?;ensure!(g.config.policy.objects.iter().all(|p|recipe.resources.iter().any(|x|x.path==p.path&&x.expected_uid==p.uid)),"final recipe omits migration resource");}
 for s in &recipe.existing_secret_refs{let v=live::get(client,server,&format!("/api/v1/namespaces/{}/secrets/{}",s.namespace,s.name)).await?;ensure!(v["metadata"]["uid"]==s.uid&&s.keys.iter().all(|k|v["data"].get(k).is_some()),"customer identity UID/key changed");}
 Ok((json!(views),uidmap))
}
async fn finish_resource(client:&reqwest::Client,server:&str,m:&Manifest,g:&Migration,pin:&Pin,x:&customer_recipe_schema::Resource,sha:&str,lease:&cluster_lease::ClusterLease)->Result<()>{
 live::held_handoff(client,server,&g.config.policy,&g.policy_sha).await?;
 let mut v=live::get(client,server,&pin.path).await?;preserved(pin,&v,&m.target_uid,sha)?;
 if x.retain||x.ownership=="shared-crd"{
  // Shared/system resources return to their original owners, not to this product.
  let original=g.snapshot.objects.iter().find(|o|o.path==pin.path).context("original retained snapshot absent")?;
  for manager in &pin.relinquish_managers{let mut d=live::retained_apply(&original.document,manager,&BTreeSet::new())?;d["metadata"]["uid"]=v["metadata"]["uid"].clone();d["metadata"]["resourceVersion"]=v["metadata"]["resourceVersion"].clone();let preview=live::ssa(client,server,&pin.path,&d,manager,true).await?;preserved(pin,&preview,&m.target_uid,sha)?;ensure!(lease.healthy(),"coordination lost before retained handback");v=live::ssa(client,server,&pin.path,&d,manager,false).await?;}
  let marker="f:metadata\0f:annotations\0f:infra.pillars.io/adoption-target";let native:BTreeSet<_>=live::manager_fields(&v,MIGRATION).into_iter().filter(|p|p!=marker).collect();let mut other=BTreeSet::new();for e in v["metadata"]["managedFields"].as_array().context("field ownership absent")?{if e["manager"]!=MIGRATION&&e["subresource"].as_str().unwrap_or("").is_empty(){other.extend(live::field_paths(&e["fieldsV1"]));}}ensure!(native.is_subset(&other),"retained handback leaves unprotected fields");
  let mut d=live::relinquish_apply(&v);d["metadata"]["annotations"]=json!({"infra.pillars.io/adoption-target":m.target_uid});let preview=live::ssa(client,server,&pin.path,&d,MIGRATION,true).await?;preserved(pin,&preview,&m.target_uid,sha)?;ensure!(lease.healthy(),"coordination lost before retained migration relinquish");v=live::ssa(client,server,&pin.path,&d,MIGRATION,false).await?;
  ensure!(live::manager_fields(&v,MIGRATION).iter().all(|p|p==marker),"retained migration ownership remains");let patch=json!([{"op":"test","path":"/metadata/uid","value":pin.uid},{"op":"test","path":"/metadata/resourceVersion","value":v["metadata"]["resourceVersion"]},{"op":"remove","path":"/metadata/annotations/infra.pillars.io~1adoption-target"}]);metadata(client,server,&pin.path,&patch,false).await?;return Ok(())
 }
 let desired=live::desired_apply(&g.prepared,&v,&m.target_uid)?;let preview=live::ssa(client,server,&pin.path,&desired,STANDARD,true).await?;preserved(pin,&preview,&m.target_uid,sha)?;ensure!(live::manager_fields(&preview,MIGRATION).is_subset(&live::manager_fields(&preview,STANDARD)),"standard owner does not protect every migration value field");
 ensure!(lease.healthy(),"coordination lost before standard coownership");v=live::ssa(client,server,&pin.path,&desired,STANDARD,false).await?;preserved(pin,&v,&m.target_uid,sha)?;
 let d=live::relinquish_apply(&v);let preview=live::ssa(client,server,&pin.path,&d,MIGRATION,true).await?;preserved(pin,&preview,&m.target_uid,sha)?;ensure!(live::manager_fields(&preview,MIGRATION).iter().all(|p|p=="f:metadata\0f:annotations\0f:infra.pillars.io/adoption-target"),"migration manager still owns value fields in dry-run");
 ensure!(lease.healthy(),"coordination lost before migration relinquish");v=live::ssa(client,server,&pin.path,&d,MIGRATION,false).await?;preserved(pin,&v,&m.target_uid,sha)?;ensure!(live::manager_fields(&v,MIGRATION).iter().all(|p|p=="f:metadata\0f:annotations\0f:infra.pillars.io/adoption-target"),"migration value-field ownership remains");
 let patch=owner_patch(&v,&m.target_uid,sha)?;metadata(client,server,&pin.path,&patch,true).await?;ensure!(lease.healthy(),"coordination lost before customer owner CAS");let v=metadata(client,server,&pin.path,&patch,false).await?;preserved(pin,&v,&m.target_uid,sha)?;ensure!(live::manager_fields(&v,MIGRATION).is_empty(),"migration marker ownership remains after customer CAS");
 Ok(())
}
fn parse(args:&[String])->Result<HashMap<String,String>>{let mut out=HashMap::new();let mut i=2;while i<args.len(){let key=args[i].clone();ensure!(["--config","--kubeconfig","--state-dir","--receipt","--output-dir","--approve","--expect-digest"].contains(&key.as_str()),"unknown finalization option");let val=if key=="--approve"{"true".into()}else{i+=1;args.get(i).context("option value missing")?.clone()};ensure!(out.insert(key,val).is_none(),"duplicate finalization option");i+=1;}Ok(out)}
pub async fn run(args:&[String])->Result<Option<Value>>{
 if !args.get(1).is_some_and(|s|s=="export-customer"||s=="finalize-plan"||s=="finalize"){return Ok(None)}
 let opts=parse(args)?;let required=|k:&str|opts.get(k).context("required finalization option missing");
 if args[1]=="export-customer"{return export_customer(&opts).await.map(Some)}
 let manifest_raw=std::fs::read(required("--config")?)?;let m:Manifest=serde_json::from_slice(&manifest_raw)?;
 let recipe_raw=std::fs::read(&m.recipe_file)?;ensure!(recipe_raw.len()<=16*1024*1024,"recipe too large");let recipe_value:Value=serde_json::from_slice(&recipe_raw)?;let recipe=validate_recipe(&recipe_value)?;let sha=recipe_sha256(&recipe_value);
 let catalog=std::fs::read(&m.catalog_file)?;ensure!(catalog.len()<=1024*1024,"catalog too large");let catalog_sha=format!("sha256:{}",hash(&catalog));
 let catalog_value:Value=serde_json::from_slice(&catalog)?;
 ensure!(catalog_value["schemaVersion"]==1&&catalog_value["profile"]=="customer"&&catalog_value["recipeSha256"]==sha,"customer catalog does not bind exact exported baseline recipe");
 let migrations=load(&m)?;
 let directory=PathBuf::from(required("--state-dir")?);std::fs::create_dir_all(&directory)?;let directory=directory.canonicalize()?;let _lock=state_lock::StateLock::acquire(&directory)?;
 let(client,server)=live::kube(&std::fs::read_to_string(required("--kubeconfig")?)?)?;
 let recipe_ref=recipe.resources.iter().map(|x|(x.path.clone(),x)).collect::<BTreeMap<_,_>>();
 let receipt_file=Path::new(required("--receipt")?);
 let plan_file=directory.join("customer-finalization-plan.json");
 if args[1]=="finalize-plan"{
  let(views,uidmap)=preflight(&client,&server,&m,&recipe,&migrations,&sha).await?;
  let existing=optional(&client,&server,RECORD).await?;
  // Existing clean installations need an explicit generation-extension plan;
  // this first completion must never overwrite an unrelated ready installation.
  ensure!(existing.is_none(),"customer record already exists; use its normal ownership transition, not another initial finalization");
  let plan=json!({"manifestSHA256":hash(&manifest_raw),"recipeSha256":sha,"catalogSha256":catalog_sha,"targetUID":m.target_uid,"resources":views,"uidMap":uidmap,"recordExpectedAbsent":true,"migrationReceiptSha256":migrations.iter().map(|g|g.receipt_sha.clone()).collect::<Vec<_>>()});
  let digest=hash(&serde_json::to_vec(&plan)?);let output=json!({"profile":"customer-finalization","status":"planned","digest":digest,"plan":plan,"legacyAuthorityUsedOnlyDuringMigration":true,"versionUpgraded":false});live::checkpoint(&plan_file,&output)?;live::private_json(receipt_file,&output)?;return Ok(Some(output));
 }
 let plan:Value=serde_json::from_slice(&std::fs::read(&plan_file).context("reviewed finalization plan missing")?)?;let digest=hash(&serde_json::to_vec(&plan["plan"])?);
 ensure!(plan["digest"]==digest&&opts.get("--approve").map(String::as_str)==Some("true")&&opts.get("--expect-digest")==Some(&digest),"explicit approval must bind exact finalization plan");
 ensure!(plan["plan"]["manifestSHA256"]==hash(&manifest_raw)&&plan["plan"]["recipeSha256"]==sha&&plan["plan"]["catalogSha256"]==catalog_sha,"approved export inputs changed");
 let lease=cluster_lease::acquire(client.clone(),&server,&m.target_uid,&uuid::Uuid::new_v4().to_string()).await?;
 let mut receipt=json!({"schemaVersion":1,"targetUID":m.target_uid,"digest":digest,"recipeSha256":sha,"catalogSha256":catalog_sha,"state":"finalizing","signedSourceProvenanceOnly":migrations.iter().any(|g|g.config.approved_live()),"versionUpgraded":false,"customerDailyReconcileVerified":false,"objectsCompleted":[]});live::private_json(receipt_file,&receipt)?;
 let result:Result<()>=async{
  let(_,uidmap)=preflight(&client,&server,&m,&recipe,&migrations,&sha).await?;
  let history=migrations.iter().map(|g|g.receipt_sha.clone()).collect::<Vec<_>>();let data=record_data(&m,&sha,&catalog_sha,&uidmap,&digest,&history,"finalizing");let text=serde_json::to_string(&data)?;ensure!(text.len()<=512*1024,"hash-only customer record exceeds small-inventory limit");
  let mut record=if let Some(v)=optional(&client,&server,RECORD).await?{let d:Value=serde_json::from_str(v["data"]["installation.json"].as_str().context("customer record payload absent")?)?;ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"]==m.target_uid&&d["transactionID"]==digest&&d["state"]=="finalizing"&&d["recipeSha256"]==sha,"preexisting customer record belongs to another transaction");v}else{
   let body=json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"kube-system","name":"pillars-network-installation","annotations":{"infra.pillars.io/installation":m.target_uid,"infra.pillars.io/managed-by":STANDARD,"infra.pillars.io/record-schema":"customer-installation/v1","infra.pillars.io/ownership-mode":"customer"}},"data":{"installation.json":text}});
   ensure!(lease.healthy(),"coordination lost before provisional customer authority");let r=client.post(format!("{server}/api/v1/namespaces/kube-system/configmaps")).query(&[("fieldManager",STANDARD)]).timeout(Duration::from_secs(5)).json(&body).send().await?;ensure!(r.status().is_success(),"customer record creation rejected; no foreign record adoption: {}",r.status());r.json().await?
  };
  receipt["recordUID"]=record["metadata"]["uid"].clone();receipt["state"]=json!("customer-authority-pending-fields");live::checkpoint(receipt_file,&receipt)?;
  for g in &migrations{for pin in &g.config.policy.objects{let x=recipe_ref.get(&pin.path).context("migration resource absent from customer recipe")?;live::held_handoff(&client,&server,&g.config.policy,&g.policy_sha).await?;finish_resource(&client,&server,&m,g,pin,x,&sha,&lease).await?;receipt["objectsCompleted"].as_array_mut().unwrap().push(json!(pin.path));live::checkpoint(receipt_file,&receipt)?;}}
  // Read back every managed customer marker/UID before declaring authority ready.
  for x in &recipe.resources{if x.creation=="must-be-absent"{continue}let v=live::get(&client,&server,&x.path).await?;ensure!(v["metadata"]["uid"]==x.expected_uid,"final customer UID drift");if !x.retain&&x.ownership!="shared-crd"{ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"]==m.target_uid&&v["metadata"]["annotations"]["infra.pillars.io/ownership-mode"]=="customer","customer owner/mode not established");}}
  record=live::get(&client,&server,RECORD).await?;let ready=record_data(&m,&sha,&catalog_sha,&uidmap,&digest,&history,"ready");let patch=json!([{"op":"test","path":"/metadata/uid","value":receipt["recordUID"]},{"op":"test","path":"/metadata/resourceVersion","value":record["metadata"]["resourceVersion"]},{"op":"replace","path":"/data/installation.json","value":serde_json::to_string(&ready)?}]);ensure!(lease.healthy(),"coordination lost before ready customer authority");metadata(&client,&server,RECORD,&patch,false).await?;
  // Legacy records remain fenced audit tombstones. Normal engine never reads them.
  for g in &migrations{let h=live::get(&client,&server,&g.config.policy.handoff.pin.path).await?;ensure!(h["metadata"]["uid"]==g.config.policy.handoff.pin.uid&&h["metadata"]["annotations"]["infra.pillars.io/adoption-handoff"]==g.policy_sha,"legacy fence changed before retirement");let patch=json!([{"op":"test","path":"/metadata/uid","value":h["metadata"]["uid"]},{"op":"test","path":"/metadata/resourceVersion","value":h["metadata"]["resourceVersion"]},{"op":"add","path":"/metadata/annotations/infra.pillars.io~1handoff-retired","value":"customer-authority"}]);ensure!(lease.healthy(),"coordination lost before legacy audit retirement");metadata(&client,&server,&g.config.policy.handoff.pin.path,&patch,false).await?;}
  let config=json!({"profile":"customer","inputs":{},"customer":{"targetUID":m.target_uid,"record":{"namespace":"kube-system","name":"pillars-network-installation","uid":receipt["recordUID"]},"recipeSha256":sha,"recipeFile":m.recipe_file,"baselineRecipeFile":m.recipe_file,"catalogFile":m.catalog_file,"catalogSha256":catalog_sha}});
  receipt["state"]=json!("customer-authority-ready");let config_file=directory.join("customer-config.json");
  if config_file.exists(){ensure!(serde_json::from_slice::<Value>(&std::fs::read(&config_file)?)?==config,"existing customer config output differs; never overwrite silently");}else{live::private_json(&config_file,&config)?;}
  receipt["customerConfig"]=config;receipt["customerConfigFile"]=json!(config_file);receipt["legacyAuthorityRequiredForDailyOperations"]=json!(false);receipt["migrationManagerRelinquished"]=json!(true);receipt["versionUpgraded"]=json!(false);receipt["cleanProductInstallationEstablished"]=json!(false);receipt["next"]=json!("Run ordinary customer plan/reconcile and approved new component artifact upgrade; remove retired old source/scheduler after read-back");live::checkpoint(receipt_file,&receipt)?;Ok(())
 }.await;
 if result.is_err(){receipt["state"]=json!("finalization-failed-or-unknown-authority-held");let _=live::checkpoint(receipt_file,&receipt);}
 let release=lease.release().await;result?;release?;Ok(Some(receipt))
}
#[cfg(test)]mod tests{
 use super::*;
 #[test]fn authority_record_is_hash_only_and_pending_until_transfer(){let m=Manifest{schema_version:1,target_uid:"target".into(),migrations:vec![],recipe_file:"customer.json".into(),catalog_file:"catalog.lock".into()};let v=record_data(&m,"sha256:recipe","sha256:catalog",&BTreeMap::from([("app".into(),"uid".into())]),"transaction",&["sha256:history".into()],"finalizing");assert!(v.get("recipe").is_none());assert_eq!(v["state"],"finalizing");assert_eq!(v["uidMap"]["app"],"uid");assert!(!v.to_string().contains("accepted-state"));}
 #[test]fn customer_owner_claim_is_uid_rv_metadata_cas_only(){let v=json!({"metadata":{"uid":"u","resourceVersion":"8","annotations":{"infra.pillars.io/adoption-target":"target"}},"spec":{"business":"keep"}});let p=owner_patch(&v,"target","sha256:recipe").unwrap();assert_eq!(p[0]["path"],"/metadata/uid");assert_eq!(p[1]["path"],"/metadata/resourceVersion");for x in p.as_array().unwrap(){assert!(x["path"].as_str().unwrap().starts_with("/metadata/"));}assert!(!p.to_string().contains("business"));}
 #[tokio::test]#[ignore="requires guarded dedicated kind and an absent customer installation record"]
 async fn actual_standard_owner_and_hash_only_customer_record()->Result<()>{
  let file=PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG").context("explicit kubeconfig required")?);let expected=std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID").context("exact test target UID required")?;let out=PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT").context("private fixture output required")?);std::fs::create_dir_all(&out)?;
  let(client,server)=live::kube(&std::fs::read_to_string(&file)?)?;ensure!(live::get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==expected,"test target UID differs");let nodes=live::get(&client,&server,"/api/v1/nodes").await?;ensure!(nodes["items"].as_array().is_some_and(|a|a.len()==1&&a[0]["metadata"]["name"]=="pillars-infra-acceptance-control-plane"),"dedicated single-node fixture required");ensure!(optional(&client,&server,RECORD).await?.is_none(),"do not replace any existing customer authority");
  let ns=format!("customer-finalize-{}",uuid::Uuid::new_v4().simple());let r=client.post(format!("{server}/api/v1/namespaces")).json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}})).send().await?;ensure!(r.status().is_success(),"fixture namespace create failed");
  let path=format!("/apis/apps/v1/namespaces/{ns}/deployments/example");let state_path=format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");
  let desired=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"namespace":ns,"name":"example"},"spec":{"replicas":0,"selector":{"matchLabels":{"app":"customer-fixture"}},"template":{"metadata":{"labels":{"app":"customer-fixture"}},"spec":{"containers":[{"name":"app","image":"example.invalid/app@sha256:1111111111111111111111111111111111111111111111111111111111111111","env":[{"name":"CONFIG","value":"preserve"}],"ports":[{"containerPort":8080}]}]}}}});
  live::ssa(&client,&server,&path,&desired,"legacy-ssa-test",false).await?;let mut object=live::get(&client,&server,&path).await?;for _ in 0..50{if object["status"]["observedGeneration"]==object["metadata"]["generation"]{break}tokio::time::sleep(Duration::from_millis(100)).await;object=live::get(&client,&server,&path).await?;}
  let state=live::ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":ns,"name":"synthetic-state","annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-finalize","acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic","suspended":true}).to_string()}}),"legacy-ssa-test",false).await?;
  let pin=|path:&str,v:&Value|Pin{path:path.into(),uid:v["metadata"]["uid"].as_str().unwrap().into(),resource_version:v["metadata"]["resourceVersion"].as_str().unwrap().into(),content_sha256:hash(&serde_json::to_vec(&content(v).unwrap()).unwrap()),previous_installation:None,allowed_managers:BTreeSet::from(["legacy-ssa-test".into(),"kube-controller-manager".into()]),relinquish_managers:BTreeSet::from(["legacy-ssa-test".into()])};
  let policy=Policy{target_uid:expected.clone(),objects:vec![pin(&path,&object)],handoff:Handoff{pin:pin(&state_path,&state),release_id:Some("synthetic-finalize".into()),accepted_digest:Some("sha256:synthetic".into()),applied_digest:Some("sha256:synthetic".into())}};
  let policy_sha=hash(&serde_json::to_vec(&policy)?);let snapshot=Snapshot{target_uid:expected.clone(),objects:vec![Observed{path:path.clone(),document:object.clone()}],handoff:Observed{path:state_path.clone(),document:state}};
  let receipt=out.join("migration.json");live::reserve(&policy,&file,&policy_sha,&receipt).await?;
  let prepared=artifact::Prepared{objects:vec![desired.clone()],rendered_sha256:"synthetic-real-API-only-not-a-signature-claim".into()};live::reconcile_preserved(&policy,&snapshot,&prepared,&file,&receipt).await?;
  let recipe_value=json!({"schemaVersion":1,"kind":"CustomerNetworkRecipe","targetUID":expected,"fieldManager":STANDARD,"resources":[{"id":"app","path":path,"document":desired,"expectedUID":object["metadata"]["uid"],"ownership":"infra-managed","retain":false,"upgradePointers":["/spec/template/spec/containers/0/image"]}],"existingSecretRefs":[]});let mut resource:customer_recipe_schema::Resource=serde_json::from_value(recipe_value["resources"][0].clone())?;resource.document["metadata"]["uid"]=object["metadata"]["uid"].clone();
  let exported=recipe_export::export_adoption_baseline(recipe_export::ApprovedExport{target_uid:expected.clone(),resources:vec![resource],existing_secret_refs:vec![],source_updates:BTreeMap::new(),migration_receipt_sha256:format!("sha256:{}",hash(&std::fs::read(&receipt)?)),prepared_source_sha256:vec![format!("sha256:{}","a".repeat(64))]})?;
  let recipe=validate_recipe(&exported.recipe)?;let sha=exported.recipe_sha256.clone();let catalog_sha=exported.catalog_sha256.clone();
  std::fs::write(out.join("customer-recipe.json"),&exported.recipe_bytes)?;std::fs::write(out.join("catalog.lock"),&exported.catalog_bytes)?;std::fs::write(out.join("component.bundle.json"),&exported.component_bundle_bytes)?;
  let m=Manifest{schema_version:1,target_uid:expected.clone(),migrations:vec![],recipe_file:out.join("customer-recipe.json"),catalog_file:out.join("catalog.lock")};
  // Synthetic source context bypasses ONLY signature preparation in this test;
  // public CLI always calls load() and admission. This tests real Kube SSA/CAS.
  let config=phases::Config{baseline_mode:None,profile:"legacy-adoption".into(),policy,artifact:artifact::Artifact{directory:"synthetic-unused".into(),reference:format!("oci://registry.example/test@sha256:{}","a".repeat(64)),oci_manifest_sha256:format!("sha256:{}","a".repeat(64)),payload_sha256:format!("sha256:{}","b".repeat(64)),layer_sha256:format!("sha256:{}","c".repeat(64)),certificate_source_commit:"synthetic-no-signature".into(),source_revision:"synthetic".into(),preparation_receipt_sha256:format!("sha256:{}","d".repeat(64)),materialized_objects_sha256:None}};
  let g=Migration{config,prepared,snapshot,policy_sha,receipt_sha:format!("sha256:{}",hash(&std::fs::read(&receipt)?))};let migrations=vec![g];let(_,uidmap)=preflight(&client,&server,&m,&recipe,&migrations,&sha).await?;
  let lease=cluster_lease::acquire(client.clone(),&server,&expected,&uuid::Uuid::new_v4().to_string()).await?;let data=record_data(&m,&sha,&catalog_sha,&uidmap,"synthetic-finalize-API-test",&[migrations[0].receipt_sha.clone()],"finalizing");
  let r=client.post(format!("{server}/api/v1/namespaces/kube-system/configmaps")).query(&[("fieldManager",STANDARD)]).json(&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"kube-system","name":"pillars-network-installation","annotations":{"infra.pillars.io/installation":expected,"infra.pillars.io/managed-by":STANDARD,"infra.pillars.io/ownership-mode":"customer"}},"data":{"installation.json":data.to_string()}})).send().await?;ensure!(r.status().is_success(),"synthetic provisional record create failed");let record:Value=r.json().await?;
  finish_resource(&client,&server,&m,&migrations[0],&migrations[0].config.policy.objects[0],&recipe.resources[0],&sha,&lease).await?;
  let final_object=live::get(&client,&server,&path).await?;ensure!(final_object["metadata"]["uid"]==object["metadata"]["uid"]&&final_object["spec"]==object["spec"]&&final_object["metadata"]["annotations"]["infra.pillars.io/ownership-mode"]=="customer"&&live::manager_fields(&final_object,MIGRATION).is_empty()&&!live::manager_fields(&final_object,STANDARD).is_empty(),"final standard field owner/configuration differs");
  let current=live::get(&client,&server,RECORD).await?;let ready=record_data(&m,&sha,&catalog_sha,&uidmap,"synthetic-finalize-API-test",&[migrations[0].receipt_sha.clone()],"ready");metadata(&client,&server,RECORD,&json!([{"op":"test","path":"/metadata/uid","value":record["metadata"]["uid"]},{"op":"test","path":"/metadata/resourceVersion","value":current["metadata"]["resourceVersion"]},{"op":"replace","path":"/data/installation.json","value":ready.to_string()}]),false).await?;lease.release().await?;
  live::private_json(&out.join("customer-config.json"),&json!({"profile":"customer","inputs":{},"customer":{"targetUID":expected,"record":{"namespace":"kube-system","name":"pillars-network-installation","uid":record["metadata"]["uid"]},"recipeSha256":sha,"recipeFile":out.join("customer-recipe.json"),"baselineRecipeFile":out.join("customer-recipe.json"),"catalogFile":out.join("catalog.lock"),"catalogSha256":catalog_sha}}))?;
  live::private_json(&out.join("summary.json"),&json!({"scope":"real dedicated kind synthetic Deployment finalization; no production source or signature acceptance claim","namespace":ns,"recordUID":record["metadata"]["uid"],"resourceUIDRetained":true,"specUnchanged":true,"standardManagerOwnsFields":true,"migrationManagerFieldsEmpty":true,"hashOnlyRecordReady":true,"legacySuspended":true,"productionMutationPerformed":false}))?;
  // Keep fixture explicitly for the normal-engine owner to run consecutive real
  // customer reconciliation and artifact upgrade, then UID-bound cleanup.
  Ok(())
 }
}
#[derive(Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
struct ResourcePolicy{id:String,path:String,ownership:String,retain:bool,upgrade_pointers:Vec<String>}
#[derive(Deserialize)]#[serde(rename_all="camelCase",deny_unknown_fields)]
struct ExportManifest{schema_version:u32,#[serde(rename="targetUID")]target_uid:String,migrations:Vec<MigrationRef>,resource_policies:Vec<ResourcePolicy>,existing_secret_refs:Vec<customer_recipe_schema::SecretRef>}
async fn export_customer(opts:&HashMap<String,String>)->Result<Value>{
 let req=|k:&str|opts.get(k).context("required export option missing");let config:ExportManifest=serde_json::from_slice(&std::fs::read(req("--config")?)?)?;ensure!(config.schema_version==1,"unsupported export manifest");
 let manifest=Manifest{schema_version:1,target_uid:config.target_uid,migrations:config.migrations,recipe_file:PathBuf::new(),catalog_file:PathBuf::new()};let migrations=load(&manifest)?;
 let(client,server)=live::kube(&std::fs::read_to_string(req("--kubeconfig")?)?)?;ensure!(live::get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==manifest.target_uid,"export actual cluster UID mismatch");
 let mut used=BTreeSet::new();let mut resources=vec![];
 for g in &migrations{live::held_handoff(&client,&server,&g.config.policy,&g.policy_sha).await?;for pin in &g.config.policy.objects{
  let p=config.resource_policies.iter().filter(|p|p.path==pin.path).collect::<Vec<_>>();ensure!(p.len()==1,"every source resource needs one explicitly reviewed export policy");let p=p[0];ensure!(used.insert(pin.path.clone()),"duplicate export source resource");
  let current=live::get(&client,&server,&pin.path).await?;live::preserved(pin,&current,&manifest.target_uid)?;let id=artifact::identity(&current)?;let source=g.prepared.objects.iter().find(|d|artifact::identity(d).ok().as_deref()==Some(&id)).context("source resource missing")?;
  // Source-shaped baseline, not a copy of API defaults or controller metadata.
  let mut document=source.clone();document["metadata"]["uid"]=current["metadata"]["uid"].clone();
  resources.push(customer_recipe_schema::Resource{id:p.id.clone(),path:pin.path.clone(),document,expected_uid:pin.uid.clone(),ownership:p.ownership.clone(),creation:String::new(),retain:p.retain,upgrade_pointers:p.upgrade_pointers.clone()});
 }}
 ensure!(used.len()==config.resource_policies.len(),"unmatched or duplicate export resource policies");
 for s in &config.existing_secret_refs{let v=live::get(&client,&server,&format!("/api/v1/namespaces/{}/secrets/{}",s.namespace,s.name)).await?;ensure!(v["metadata"]["uid"]==s.uid&&s.keys.iter().all(|k|v["data"].get(k).is_some()),"existing identity reference UID/key mismatch");}
 let history=migrations.iter().map(|g|g.receipt_sha.clone()).collect::<Vec<_>>();let input=recipe_export::ApprovedExport{target_uid:manifest.target_uid.clone(),resources,existing_secret_refs:config.existing_secret_refs,source_updates:BTreeMap::new(),migration_receipt_sha256:format!("sha256:{}",hash(&serde_json::to_vec(&history)?)),prepared_source_sha256:migrations.iter().map(|g|g.config.artifact.payload_sha256.clone()).collect()};
 let files=recipe_export::export_adoption_baseline(input)?;let output=PathBuf::from(req("--output-dir")?);ensure!(!output.exists(),"export directory must be new; no overwrite");std::fs::create_dir_all(&output)?;let output=output.canonicalize()?;
 #[cfg(unix)]{use std::os::unix::fs::PermissionsExt;std::fs::set_permissions(&output,std::fs::Permissions::from_mode(0o700))?;}
 fn write(path:&Path,b:&[u8])->Result<()>{use std::io::Write;let mut o=std::fs::OpenOptions::new();o.write(true).create_new(true);#[cfg(unix)]{use std::os::unix::fs::OpenOptionsExt;o.mode(0o600);}let mut f=o.open(path)?;f.write_all(b)?;f.sync_all()?;Ok(())}
 for(name,bytes)in [(recipe_export::RECIPE_FILE,&files.recipe_bytes),(recipe_export::CATALOG_FILE,&files.catalog_bytes),(recipe_export::BUNDLE_FILE,&files.component_bundle_bytes),(recipe_export::HISTORY_FILE,&files.historical_bytes)]{write(&output.join(name),bytes)?;}
 let next=json!({"schemaVersion":1,"targetUID":manifest.target_uid,"migrations":manifest.migrations,"recipeFile":output.join(recipe_export::RECIPE_FILE),"catalogFile":output.join(recipe_export::CATALOG_FILE)});live::private_json(&output.join("finalization.json"),&next)?;
 let result=json!({"signedSourceProvenanceOnly":migrations.iter().any(|g|g.config.approved_live()),"state":"customer-baseline-exported","targetUID":manifest.target_uid,"recipeSha256":files.recipe_sha256,"catalogSha256":files.catalog_sha256,"resources":files.recipe["resources"].as_array().map(Vec::len),"finalizationManifest":output.join("finalization.json"),"dailyLegacyDependency":false,"recordCreated":false,"versionUpgraded":false});live::private_json(Path::new(req("--receipt")?),&result)?;Ok(result)
}
