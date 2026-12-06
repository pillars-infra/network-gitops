use super::*;
use base64::Engine;
use std::{path::Path,time::Duration};
fn decode(s:&str)->Result<Vec<u8>>{Ok(base64::engine::general_purpose::STANDARD.decode(s)?)}
include!("kube.rs");
async fn get(client:&reqwest::Client,server:&str,path:&str)->Result<Value>{
 ensure!(path.starts_with("/api/")||path.starts_with("/apis/"),"exact Kubernetes API path required");
 ensure!(path.split('/').skip(1).all(|s|!s.is_empty()&&s!="."&&s!=".."&&s.bytes().all(|c|c.is_ascii_alphanumeric()||b"-._".contains(&c))),"unsafe API path");
 let r=client.get(format!("{server}{path}")).timeout(Duration::from_secs(5)).send().await?;
 ensure!(r.status().is_success(),"live API read rejected (body suppressed): {}",r.status());Ok(r.json().await?)
}
fn private_json(path:&Path,value:&Value)->Result<()> {
 use std::io::Write;
 let mut opts=std::fs::OpenOptions::new();opts.create_new(true).write(true);
 #[cfg(unix)]{use std::os::unix::fs::OpenOptionsExt;opts.mode(0o600);}
 let mut file=opts.open(path).context("private output must be new; never overwrite evidence")?;
 file.write_all(&serde_json::to_vec_pretty(value)?)?;file.sync_all()?;Ok(())
}
pub async fn plan(policy:&Policy,kubeconfig:&Path,snapshot_path:&Path)->Result<Value>{
 let(client,server)=kube(&std::fs::read_to_string(kubeconfig)?)?;
 let target=get(&client,&server,"/api/v1/namespaces/kube-system").await?;
 ensure!(target["metadata"]["uid"]==policy.target_uid,"actual target cluster UID differs from policy");
 let mut objects=vec![];
 for pin in &policy.objects{objects.push(Observed{path:pin.path.clone(),document:get(&client,&server,&pin.path).await?});}
 let snapshot=Snapshot{target_uid:policy.target_uid.clone(),objects,handoff:Observed{path:policy.handoff.pin.path.clone(),document:get(&client,&server,&policy.handoff.pin.path).await?}};
 let mut result=review(policy,&snapshot)?;
 // The private snapshot retains exact customer state; public result only commitments.
 private_json(snapshot_path,&serde_json::to_value(&snapshot)?)?;
 for(pin,actual)in policy.objects.iter().zip(snapshot.objects.iter()){
  let patch=claim_patch(pin,&actual.document,&policy.target_uid)?;
  let r=client.patch(format!("{server}{}?dryRun=All",pin.path)).timeout(Duration::from_secs(5)).header("Content-Type","application/json-patch+json").json(&patch).send().await?;
  ensure!(r.status().is_success(),"metadata-only server dry-run rejected (body suppressed): {}",r.status());
 }
 // Re-read every pin after dry-run to catch handoff/resource drift, not only before.
 check(&policy.handoff.pin,&Observed{path:policy.handoff.pin.path.clone(),document:get(&client,&server,&policy.handoff.pin.path).await?})?;
 for pin in &policy.objects{check(pin,&Observed{path:pin.path.clone(),document:get(&client,&server,&pin.path).await?})?;}
 result["metadataServerDryRunPassed"]=json!(true);result["state"]=json!("live_preflight_only");Ok(result)
}
// This phase records a reservation only. It deliberately does not set the normal
// installation owner: claiming that owner could unlock default catalog overwrite.
pub fn claim_patch(pin:&Pin,live:&Value,target:&str)->Result<Value>{
 check(pin,&Observed{path:pin.path.clone(),document:live.clone()})?;
 ensure!(live.pointer("/metadata/annotations/infra.pillars.io~1adoption-target").is_none(),"existing adoption reservation requires explicit recovery");
 let mut ops=vec![json!({"op":"test","path":"/metadata/uid","value":pin.uid}),json!({"op":"test","path":"/metadata/resourceVersion","value":pin.resource_version})];
 if live["metadata"].get("annotations").is_none(){ops.push(json!({"op":"add","path":"/metadata/annotations","value":{}}));}
 ops.push(json!({"op":"add","path":"/metadata/annotations/infra.pillars.io~1adoption-target","value":target}));Ok(json!(ops))
}
#[cfg(test)]mod tests{use super::*;#[test]fn metadata_reservation_is_cas_and_never_changes_normal_owner_or_live_config(){let(p,s)=super::super::tests::fixture();let patch=claim_patch(&p.objects[0],&s.objects[0].document,"cluster").unwrap();let ops=patch.as_array().unwrap();assert_eq!(ops[0]["path"],"/metadata/uid");assert_eq!(ops[1]["path"],"/metadata/resourceVersion");for op in &ops[2..]{assert!(op["path"].as_str().unwrap().starts_with("/metadata/annotations"));assert!(!op.to_string().contains("installation"));}}}

const HANDOFF_KEY:&str="infra.pillars.io/adoption-handoff";
fn handoff_patch(pin:&Pin,document:&Value,digest:&str)->Result<Value>{
 check(pin,&Observed{path:pin.path.clone(),document:document.clone()})?;
 ensure!(document["metadata"]["annotations"].get(HANDOFF_KEY).is_none(),"handoff already claimed; explicit receipt recovery required");
 let mut ops=vec![json!({"op":"test","path":"/metadata/uid","value":pin.uid}),json!({"op":"test","path":"/metadata/resourceVersion","value":pin.resource_version})];
 if document["metadata"].get("annotations").is_none(){ops.push(json!({"op":"add","path":"/metadata/annotations","value":{}}));}
 ops.push(json!({"op":"add","path":"/metadata/annotations/infra.pillars.io~1adoption-handoff","value":digest}));Ok(json!(ops))
}
async fn patch(client:&reqwest::Client,server:&str,path:&str,body:&Value,dry:bool)->Result<Value>{
 let response=client.patch(format!("{server}{path}{}",if dry{"?dryRun=All"}else{""})).timeout(Duration::from_secs(5)).header("Content-Type","application/json-patch+json").json(body).send().await?;
 ensure!(response.status().is_success(),"adoption metadata CAS rejected (body suppressed): {}",response.status());Ok(response.json().await?)
}
fn checkpoint(path:&Path,value:&Value)->Result<()> {
 let parent=path.parent().context("receipt parent absent")?;let tmp=parent.join(format!(".adoption-{}.tmp",uuid::Uuid::new_v4()));
 private_json(&tmp,value)?;std::fs::rename(&tmp,path)?;let dir=std::fs::File::open(parent)?;dir.sync_all()?;Ok(())
}
pub async fn reserve(policy:&Policy,kubeconfig:&Path,approved:&str,receipt_path:&Path)->Result<Value>{
 let digest=hash(&serde_json::to_vec(policy)?);ensure!(approved==digest,"explicit approval does not match full policy digest");
 // The marker protocol is supported only after reviewed old executors reject this
 // marker for EVERY write action including resume/reset; caller must approve that
 // production migration before invoking this command. No shared-v1 assumption.
 ensure!(policy.handoff.release_id.is_some(),"metadata reservation currently requires suspended SSA state authority");
 let(client,server)=kube(&std::fs::read_to_string(kubeconfig)?)?;
 let target=get(&client,&server,"/api/v1/namespaces/kube-system").await?;ensure!(target["metadata"]["uid"]==policy.target_uid,"actual cluster UID mismatch");
 let authority=get(&client,&server,&policy.handoff.pin.path).await?;
 ensure!(authority["metadata"]["annotations"]["infra.pillars.io/handoff-protocol"]=="suspended-state-cas-marker/v1","reviewed legacy handoff protocol not enabled");
 let lease=cluster_lease::acquire(client.clone(),&server,&policy.target_uid,&uuid::Uuid::new_v4().to_string()).await?;
 let mut receipt=json!({"schemaVersion":1,"policySHA256":digest,"targetUID":policy.target_uid,"state":"preflight","writesAttempted":false,"ownershipTransferred":false,"reconciled":false,"objects":[],"handoff":null});
 private_json(receipt_path,&receipt)?;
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
 if result.is_err(){receipt["state"]=json!("failed-or-unknown-manual-recovery-required");let _=checkpoint(receipt_path,&receipt);}
 let release=lease.release().await;result?;release?;Ok(receipt)
}
fn rollback_patch(pin:&Pin,live:&Value,key:&str,expected:&str)->Result<Option<Value>>{
 ensure!(live["metadata"]["uid"]==pin.uid,"rollback refuses replaced resource UID");
 let mut original=live.clone();let mut remove_map=false;let actual=original["metadata"]["annotations"].get(key).and_then(Value::as_str).map(str::to_owned);
 if actual.is_some(){ensure!(actual.as_deref()==Some(expected),"rollback reservation owned by another operation");original["metadata"]["annotations"].as_object_mut().context("annotations invalid")?.remove(key);}
 // Preserve absence vs an empty annotations map for policies without annotations.
 if original["metadata"]["annotations"].as_object().is_some_and(|v|v.is_empty()){
  let mut absent=original.clone();absent["metadata"].as_object_mut().unwrap().remove("annotations");
  if hash(&serde_json::to_vec(&content(&absent)?)?)==pin.content_sha256{original=absent;remove_map=true;}
 }
 ensure!(hash(&serde_json::to_vec(&content(&original)?)?)==pin.content_sha256,"rollback refuses declarative configuration drift; no spec restoration");
 if actual.is_none(){return Ok(None)}
 let escaped=key.replace('~',"~0").replace('/',"~1");let rv=live["metadata"]["resourceVersion"].as_str().context("rollback resourceVersion absent")?;
 Ok(Some(json!([{"op":"test","path":"/metadata/uid","value":pin.uid},{"op":"test","path":"/metadata/resourceVersion","value":rv},{"op":"test","path":format!("/metadata/annotations/{escaped}"),"value":expected},{"op":"remove","path":if remove_map{"/metadata/annotations".to_string()}else{format!("/metadata/annotations/{escaped}")}}])) )
}
pub async fn rollback(policy:&Policy,kubeconfig:&Path,approved:&str,receipt_path:&Path)->Result<Value>{
 let digest=hash(&serde_json::to_vec(policy)?);ensure!(approved==digest,"rollback approval differs from exact policy");
 let mut receipt:Value=serde_json::from_slice(&std::fs::read(receipt_path)?)?;
 ensure!(receipt["policySHA256"]==digest&&receipt["targetUID"]==policy.target_uid,"rollback receipt belongs to another policy/cluster");
 let(client,server)=kube(&std::fs::read_to_string(kubeconfig)?)?;
 ensure!(get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==policy.target_uid,"rollback target UID mismatch");
 let lease=cluster_lease::acquire(client.clone(),&server,&policy.target_uid,&uuid::Uuid::new_v4().to_string()).await?;
 let result:Result<()>=async {
  let authority=get(&client,&server,&policy.handoff.pin.path).await?;
  ensure!(authority["metadata"]["annotations"][HANDOFF_KEY]==digest,"rollback requires retained exact handoff marker");
  rollback_patch(&policy.handoff.pin,&authority,HANDOFF_KEY,&digest)?.context("handoff marker absent")?;
  let state:Value=serde_json::from_str(authority["data"]["accepted-state.json"].as_str().context("SSA state absent")?)?;ensure!(state["suspended"]==true,"old writer suspension changed");
  let mut patches=vec![];
  for pin in &policy.objects{
   let current=get(&client,&server,&pin.path).await?;
   if let Some(body)=rollback_patch(pin,&current,"infra.pillars.io/adoption-target",&policy.target_uid)?{patch(&client,&server,&pin.path,&body,true).await?;patches.push((pin.path.clone(),body));}
  }
  receipt["state"]=json!("rollback-outcome-pending");checkpoint(receipt_path,&receipt)?;
  for(path,body)in patches{ensure!(lease.healthy(),"coordination lost before rollback write");patch(&client,&server,&path,&body,false).await?;}
  // Verify every original declarative hash before unlocking the OLD writer.
  for pin in &policy.objects{let current=get(&client,&server,&pin.path).await?;ensure!(current["metadata"]["uid"]==pin.uid&&hash(&serde_json::to_vec(&content(&current)?)?)==pin.content_sha256,"post-rollback configuration drift; handoff remains held");}
  let authority=get(&client,&server,&policy.handoff.pin.path).await?;let body=rollback_patch(&policy.handoff.pin,&authority,HANDOFF_KEY,&digest)?.context("handoff disappeared")?;
  ensure!(lease.healthy(),"coordination lost before handoff release");patch(&client,&server,&policy.handoff.pin.path,&body,false).await?;
  receipt["state"]=json!("metadata-reservation-rolled-back-old-writer-still-suspended");receipt["oldWriterResumed"]=json!(false);checkpoint(receipt_path,&receipt)?;Ok(())
 }.await;
 if result.is_err(){receipt["state"]=json!("rollback-failed-or-unknown-manual-recovery-required");let _=checkpoint(receipt_path,&receipt);}
 let release=lease.release().await;result?;release?;Ok(receipt)
}
#[cfg(test)]mod rollback_tests{use super::*;#[test]fn rollback_never_reverts_live_spec_and_rejects_other_reservations(){let(p,s)=super::super::tests::fixture();let pin=&p.objects[0];let mut v=s.objects[0].document.clone();v["metadata"]["annotations"]=json!({"infra.pillars.io/adoption-target":"cluster"});let patch=rollback_patch(pin,&v,"infra.pillars.io/adoption-target","cluster").unwrap().unwrap();assert_eq!(patch[3]["op"],"remove");v["spec"]["business-config"]=json!("changed");assert!(rollback_patch(pin,&v,"infra.pillars.io/adoption-target","cluster").is_err());v=s.objects[0].document.clone();v["metadata"]["annotations"]=json!({"infra.pillars.io/adoption-target":"other-cluster"});assert!(rollback_patch(pin,&v,"infra.pillars.io/adoption-target","cluster").is_err());}}
