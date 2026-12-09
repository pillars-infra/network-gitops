//! Narrow init-once API identities, independent of Hub enrollment and legacy state.
use anyhow::{ensure,Context,Result};
use serde::{Deserialize,Serialize};
use serde_json::{json,Value};
use base64::Engine;
use std::collections::{HashMap,HashSet};
const OWNER:&str="infra.pillars.io/installation";
#[derive(Clone,Debug,Serialize,Deserialize)]
#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct ApiRequest {
 pub component:String,pub namespace:String,pub namespace_uid:String,
 pub ca_secret:String,pub tls_secret:String,pub auth_secret:String,pub service:String,
 #[serde(default)]pub client_token_secret:Option<String>,
 #[serde(default)]pub public_ca_secret:Option<String>,
 #[serde(default,skip_serializing_if="Vec::is_empty")]pub dns_names:Vec<String>,
}
#[derive(Clone,Debug,Serialize,Deserialize,PartialEq)]
#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct Pin {pub namespace:String,pub name:String,pub uid:Option<String>,pub data_sha256:Option<String>}
#[derive(Clone,Debug,Serialize,Deserialize)]
#[serde(rename_all="camelCase",deny_unknown_fields)]
pub struct IdentityPlan {pub digest:String,pub target_uid:String,pub requests:Vec<ApiRequest>,pub pins:Vec<Pin>}
fn names(r:&ApiRequest)->Vec<&str>{let mut n=vec![r.ca_secret.as_str(),r.tls_secret.as_str(),r.auth_secret.as_str()];if let Some(s)=&r.client_token_secret{n.push(s)}if let Some(s)=&r.public_ca_secret{n.push(s)}n}
pub(crate) fn validate(rs:&[ApiRequest])->Result<()> {
 ensure!(!rs.is_empty()&&rs.len()<=3,"one to three explicit component API requests required");
 let mut components=HashSet::new();let mut slots=HashSet::new();
 for r in rs {
  ensure!(matches!(r.component.as_str(),"fabric"|"among"|"publicedge"),"unknown API component");
  ensure!(components.insert(&r.component),"duplicate API component");
  ensure!(crate::profiles::namespace_ok(&r.namespace)&&crate::profiles::namespace_ok(&r.service)&&!r.namespace_uid.is_empty(),"invalid namespace/service or namespace UID");
  ensure!(r.dns_names.len()<=16,"at most sixteen explicit API DNS names allowed");
  let mut dns=HashSet::new();
  for name in &r.dns_names {
   ensure!(name.contains('.') && crate::identity::domain_ok(name) && name.parse::<std::net::IpAddr>().is_err()
       && dns.insert(name),"API DNS names must be unique explicit DNS hostnames, without wildcards or IP literals");
  }
  ensure!((r.component=="publicedge")==r.client_token_secret.is_some(),"client token Secret is required only for PublicEdge");
  let prefix=format!("{}-api-",r.component);
  for name in [&r.ca_secret,&r.tls_secret,&r.auth_secret]{ensure!(name.starts_with(&prefix),"only dedicated component-api Secret names allowed; control identities cannot be reused");}
  if let Some(name)=&r.public_ca_secret{ensure!(name.starts_with(&prefix),"public CA must use dedicated component API namespace");}
  if let Some(name)=&r.client_token_secret{ensure!(name.starts_with("publicedge-client-"),"PublicEdge client token must use dedicated client namespace");}
  for name in names(r){ensure!(crate::identity::domain_ok(name),"invalid Secret name");ensure!(slots.insert((r.namespace.as_str(),name)),"API identity Secret names must be distinct");}
 }
 Ok(())
}
async fn get(p:&crate::Plan,path:&str)->Result<Option<Value>> {
 ensure!(!crate::stopping(),"installer stopping");
 let r=p.client.get(format!("{}{path}",p.server.trim_end_matches('/'))).timeout(std::time::Duration::from_secs(5)).send().await?;
 if r.status()==reqwest::StatusCode::NOT_FOUND{return Ok(None)}
 ensure!(r.status().is_success(),"identity read rejected (status {}; private response suppressed)",r.status());
 Ok(Some(r.json().await?))
}
fn secret_path(ns:&str,name:&str)->String{format!("/api/v1/namespaces/{ns}/secrets/{name}")}
fn pin(ns:&str,name:&str,s:Option<&Value>,target:&str)->Result<Pin>{
 if let Some(s)=s {
  ensure!(s["metadata"]["annotations"][OWNER]==target,"API identity name belongs to another owner");
  ensure!(s["metadata"]["deletionTimestamp"].is_null(),"API identity terminating");
  let uid=s["metadata"]["uid"].as_str().filter(|x|!x.is_empty()).context("identity UID absent")?;
  ensure!(s["data"].is_object(),"identity data missing");
  return Ok(Pin{namespace:ns.into(),name:name.into(),uid:Some(uid.into()),data_sha256:Some(crate::hash(&serde_json::to_vec(&s["data"])?))})
 }
 Ok(Pin{namespace:ns.into(),name:name.into(),uid:None,data_sha256:None})
}
fn digest(target:&str,requests:&[ApiRequest],pins:&[Pin])->Result<String>{Ok(crate::hash(&serde_json::to_vec(&json!({"protocol":"component-api-identities/v1","targetUID":target,"requests":requests,"pins":pins}))?))}
pub async fn plan(p:&crate::Plan,requests:&[ApiRequest])->Result<IdentityPlan>{
 validate(requests)?;
 let target=get(p,"/api/v1/namespaces/kube-system").await?.context("target namespace absent")?;
 ensure!(target["metadata"]["uid"]==p.target,"API identity target changed");
 let mut pins=vec![];
 for r in requests {
  let ns=get(p,&format!("/api/v1/namespaces/{}",r.namespace)).await?.context("API namespace absent; explicit resource creation required")?;
  ensure!(ns["metadata"]["uid"]==r.namespace_uid&&ns["metadata"]["deletionTimestamp"].is_null(),"API namespace identity changed");
  for name in names(r){let s=get(p,&secret_path(&r.namespace,name)).await?;pins.push(pin(&r.namespace,name,s.as_ref(),&p.target)?);}
 }
 Ok(IdentityPlan{digest:digest(&p.target,requests,&pins)?,target_uid:p.target.clone(),requests:requests.to_vec(),pins})
}
async fn ensure_secret<F>(p:&crate::Plan,ip:&IdentityPlan,ns:&str,name:&str,kind:&str,generate:F,lease:&crate::cluster_lease::ClusterLease)->Result<Value>
where F:FnOnce()->Result<HashMap<String,String>> {
 ensure!(lease.healthy()&&!crate::stopping(),"identity coordination lost");
 let expected=ip.pins.iter().find(|x|x.namespace==ns&&x.name==name).context("identity pin absent")?;
 let live=get(p,&secret_path(ns,name)).await?;
 ensure!(pin(ns,name,live.as_ref(),&p.target)?==*expected,"API identity changed after approval; replan required");
 if let Some(s)=live{return Ok(s)}
 let data=generate()?.into_iter().map(|(k,v)|(k,base64::engine::general_purpose::STANDARD.encode(v.as_bytes()))).collect::<HashMap<_,_>>();
 let body=json!({"apiVersion":"v1","kind":"Secret","metadata":{"name":name,"namespace":ns,"annotations":{OWNER:p.target}},"type":kind,"data":data});
 ensure!(lease.healthy()&&!crate::stopping(),"identity coordination lost before creation");
 let response=p.client.post(format!("{}/api/v1/namespaces/{ns}/secrets",p.server.trim_end_matches('/'))).json(&body).timeout(std::time::Duration::from_secs(5)).send().await?;
 ensure!(lease.healthy(),"identity coordination lost during creation; reobserve before retry");
 ensure!(response.status()==reqwest::StatusCode::CREATED,"identity atomic creation rejected (status {}; replan required; private response suppressed)",response.status());
 let actual:Value=response.json().await?;
 let actual_pin=pin(ns,name,Some(&actual),&p.target)?;
 ensure!(actual_pin.data_sha256==Some(crate::hash(&serde_json::to_vec(&body["data"])?)),"created identity differs from approved generated data");
 Ok(actual)
}
/// Retaining a valid key pair must not silently accept a certificate for the
/// wrong public endpoint. Identity rotation stays an explicit separate action.
fn check_dns_names(certificate: &str, requested: &[String]) -> Result<()> {
 if requested.is_empty() { return Ok(()); }
 let (_,pem)=x509_parser::pem::parse_x509_pem(certificate.as_bytes()).map_err(|_|anyhow::anyhow!("API TLS certificate PEM invalid"))?;
 let (_,cert)=x509_parser::parse_x509_certificate(&pem.contents).map_err(|_|anyhow::anyhow!("API TLS certificate invalid"))?;
 let sans=cert.subject_alternative_name().map_err(|_|anyhow::anyhow!("API TLS subject names invalid"))?.context("API TLS subject names absent")?;
 for name in requested {
  ensure!(sans.value.general_names.iter().any(|san|matches!(san,x509_parser::extensions::GeneralName::DNSName(value) if value.eq_ignore_ascii_case(name))),
      "retained API TLS certificate lacks an explicitly requested DNS name; no identity was rotated");
 }
 Ok(())
}

pub async fn execute(p:&crate::Plan,ip:&IdentityPlan,lease:&crate::cluster_lease::ClusterLease)->Result<Value>{
 ensure!(ip.target_uid==p.target&&ip.digest==digest(&ip.target_uid,&ip.requests,&ip.pins)?,"identity plan commitment invalid");
 let current=plan(p,&ip.requests).await?;ensure!(current.digest==ip.digest,"identity preconditions changed; replan required");
 let mut receipts=vec![];
 for r in &ip.requests {
  let ca=ensure_secret(p,ip,&r.namespace,&r.ca_secret,"Opaque",crate::identity::ca,lease).await?;
  let cert=crate::identity::value(&ca,"ca.crt")?;let key=crate::identity::value(&ca,"ca.key")?;
  if let Some(name)=&r.public_ca_secret {
   let public=ensure_secret(p,ip,&r.namespace,name,"Opaque",||Ok(HashMap::from([("ca.crt".into(),cert.clone())])),lease).await?;
   ensure!(public["data"].as_object().is_some_and(|m|m.len()==1)&&crate::identity::value(&public,"ca.crt")?==cert&&!cert.contains("PRIVATE KEY"),"public CA Secret must contain only matching public certificate");receipts.push(pin(&r.namespace,name,Some(&public),&p.target)?);
  }
  let mut sans=vec![r.service.clone(),format!("{}.{}.svc",r.service,r.namespace),format!("{}.{}.svc.cluster.local",r.service,r.namespace),"localhost".into(),"127.0.0.1".into()];
  for name in &r.dns_names { if !sans.contains(name) { sans.push(name.clone()); } }
  let tls=ensure_secret(p,ip,&r.namespace,&r.tls_secret,"kubernetes.io/tls",||crate::identity::leaf(&cert,&key,sans),lease).await?;
  ensure!(crate::identity::value(&tls,"ca.crt")?==cert,"retained API TLS issuer mismatch");
  check_dns_names(&crate::identity::value(&tls,"tls.crt")?,&r.dns_names)?;
  reqwest::Identity::from_pem(format!("{}{}",crate::identity::value(&tls,"tls.crt")?,crate::identity::value(&tls,"tls.key")?).as_bytes()).context("retained API TLS identity invalid")?;
  let auth=if let Some(client_name)=&r.client_token_secret {
   let client=ensure_secret(p,ip,&r.namespace,client_name,"Opaque",||Ok(HashMap::from([("token".into(),crate::identity::token()?)])),lease).await?;
   let raw=crate::identity::value(&client,"token")?;ensure!(raw.len()>=32,"API client token too short");
   receipts.push(pin(&r.namespace,client_name,Some(&client),&p.target)?);
   let auth=ensure_secret(p,ip,&r.namespace,&r.auth_secret,"Opaque",||Ok(HashMap::from([("auth.json".into(),json!({"tokens":[{"sha256":crate::hash(raw.as_bytes()),"subject":"customer-operator","role":"operator"}]}).to_string())])),lease).await?;
   let config:Value=serde_json::from_str(&crate::identity::value(&auth,"auth.json")?)?;
   ensure!(config["tokens"].as_array().is_some_and(|a|a.iter().any(|x|x["sha256"]==crate::hash(raw.as_bytes())&&x["role"]=="operator")),"retained PublicEdge auth does not match client token");auth
  }else{
   let auth=ensure_secret(p,ip,&r.namespace,&r.auth_secret,"Opaque",||Ok(HashMap::from([("token".into(),crate::identity::token()?)])),lease).await?;
   ensure!(crate::identity::value(&auth,"token")?.len()>=32,"retained API token too short");auth
  };
  for(name,s)in [(&r.ca_secret,&ca),(&r.tls_secret,&tls),(&r.auth_secret,&auth)]{receipts.push(pin(&r.namespace,name,Some(s),&p.target)?);}
 }
 Ok(json!({"state":"api_identities_initialized_or_retained","targetUID":p.target,"planDigest":ip.digest,"identities":receipts,"privateMaterial":"not included"}))
}
#[cfg(test)]mod tests{
 use super::*;
 fn request()->ApiRequest{ApiRequest{component:"among".into(),namespace:"among-clusters".into(),namespace_uid:"namespace-uid".into(),ca_secret:"among-api-ca".into(),tls_secret:"among-api-tls".into(),auth_secret:"among-api-auth".into(),service:"among-api-among-api".into(),client_token_secret:None,public_ca_secret:None,dns_names:vec![]}}
 #[test]fn rejects_aliasing_and_unrelated_enrollment(){let mut r=request();assert!(validate(&[r.clone()]).is_ok());r.tls_secret=r.auth_secret.clone();assert!(validate(&[r.clone()]).is_err());r=request();r.ca_secret="among-hub-ca".into();assert!(validate(&[r.clone()]).is_err());r=request();r.component="hub-enrollment".into();assert!(validate(&[r]).is_err());}
 #[test]fn dns_names_are_explicit_bounded_and_preserve_legacy_serialization(){
  let mut r=request();assert!(serde_json::to_value(&r).unwrap().get("dnsNames").is_none());
  let wire=serde_json::to_value(&r).unwrap();let parsed:ApiRequest=serde_json::from_value(wire).unwrap();assert!(parsed.dns_names.is_empty());
  r.dns_names=vec!["api.customer.invalid".into()];assert!(validate(&[r.clone()]).is_ok());
  let pins=vec![];let before=digest("target",&[r.clone()],&pins).unwrap();r.dns_names=vec!["other.customer.invalid".into()];assert_ne!(before,digest("target",&[r.clone()],&pins).unwrap());
  for value in ["*.customer.invalid","https://customer.invalid","localhost","127.0.0.1","UPPER.customer.invalid","bad..invalid"]{r.dns_names=vec![value.into()];assert!(validate(&[r.clone()]).is_err());}
  r.dns_names=(0..16).map(|i|format!("api-{i}.customer.invalid")).collect();assert!(validate(&[r.clone()]).is_ok());
  r.dns_names.push("overflow.customer.invalid".into());assert!(validate(&[r.clone()]).is_err());
  r.dns_names=vec!["api.customer.invalid".into();2];assert!(validate(&[r]).is_err());
 }
 #[test]fn generated_and_retained_tls_must_cover_explicit_public_dns_names(){
  let ca=crate::identity::ca().unwrap();let leaf=crate::identity::leaf(&ca["ca.crt"],&ca["ca.key"],vec!["localhost".into(),"api.customer.invalid".into()]).unwrap();
  assert!(check_dns_names(&leaf["tls.crt"],&["api.customer.invalid".into()]).is_ok());
  assert!(check_dns_names(&leaf["tls.crt"],&["other.customer.invalid".into()]).is_err());
  let local=crate::identity::leaf(&ca["ca.crt"],&ca["ca.key"],vec!["localhost".into()]).unwrap();assert!(check_dns_names(&local["tls.crt"],&["api.customer.invalid".into()]).is_err());
 }
 #[test]fn retained_identity_is_uid_and_data_bound_and_foreign_refused(){let s=json!({"metadata":{"uid":"original","annotations":{OWNER:"target"}},"data":{"token":"YWJj"}});let before=pin("ns","name",Some(&s),"target").unwrap();assert!(pin("ns","name",Some(&s),"other").is_err());let mut changed=s.clone();changed["metadata"]["uid"]=json!("replacement");assert_ne!(before,pin("ns","name",Some(&changed),"target").unwrap());changed=s;changed["data"]["token"]=json!("ZGVm");assert_ne!(before,pin("ns","name",Some(&changed),"target").unwrap());assert_ne!(before,pin("ns","name",None,"target").unwrap());}
}
