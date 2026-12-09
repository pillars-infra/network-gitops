//! Read-only bootstrap boundary. Existing CNIs are never migrated implicitly.
use anyhow::{ensure,Context,Result};
use serde_json::Value;
fn family(v:&str)->Option<&'static str>{
 let s=v.to_ascii_lowercase();
 if s=="cilium"||s.starts_with("cilium-"){Some("cilium")}
 else if s.contains("flannel"){Some("flannel")}
 else if s=="calico"||s.starts_with("calico-"){Some("calico")}
 else if s=="canal"||s.starts_with("canal-"){Some("canal")}
 else if s=="weave"||s.starts_with("weave-"){Some("weave")}
 else if s=="antrea"||s.starts_with("antrea-"){Some("antrea")}
 else if s.contains("ovnkube")||s.starts_with("kube-ovn")||s=="ovn"||s.starts_with("ovn-"){Some("ovn")}
 else if s=="kube-router"{Some("kube-router")}else{None}
}
pub fn check(daemonsets:&Value,nodes:&Value,target:&str)->Result<()>{
 let sets=daemonsets["items"].as_array().context("DaemonSet inventory absent; CNI eligibility cannot be established")?;
 let mut owned_cilium=false;
 for ds in sets{
  let mut found=vec![];if let Some(kind)=family(ds["metadata"]["name"].as_str().context("DaemonSet name absent")?){found.push(kind);}
  if let Some(labels)=ds["metadata"]["labels"].as_object(){for key in ["k8s-app","app","app.kubernetes.io/name","app.kubernetes.io/part-of"]{if let Some(v)=labels.get(key).and_then(Value::as_str){if let Some(f)=family(v){found.push(f);}}}}
  for kind in found{
   let owned=ds["metadata"]["annotations"]["infra.pillars.io/installation"]==target;
   ensure!(kind=="cilium"&&owned,"foreign CNI detected ({kind}); only no-CNI bootstrap or this product's owned Cilium is supported; automatic CNI migration is disabled");
   if ds["metadata"]["name"]=="cilium"&&ds["metadata"]["namespace"]=="kube-system"{owned_cilium=true;}
  }
 }
 let ready=nodes["items"].as_array().context("Node inventory absent")?.iter().any(|n|n["status"]["conditions"].as_array().is_some_and(|cs|cs.iter().any(|c|c["type"]=="Ready"&&c["status"]=="True")));
 ensure!(owned_cilium||!ready,"Ready nodes without this product's owned Cilium are unsupported; only no-CNI bootstrap or owned Cilium is allowed, with no automatic CNI migration");
 Ok(())
}
#[cfg(test)]mod tests{use super::*;use serde_json::json;
 fn nodes(ready:bool)->Value{json!({"items":[{"status":{"conditions":[{"type":"Ready","status":if ready{"True"}else{"False"}}]}}]})}
 fn ds(name:&str,owned:bool)->Value{json!({"metadata":{"name":name,"namespace":"kube-system","annotations":{"infra.pillars.io/installation":if owned{"owner"}else{"foreign"}}}})}
 #[test]fn bootstrap_owned_and_proxy_boundaries(){
  assert!(check(&json!({"items":[ds("kube-proxy",false)]}),&nodes(false),"owner").is_ok());
  assert!(check(&json!({"items":[]}),&nodes(true),"owner").is_err());
  assert!(check(&json!({"items":[ds("cilium",true)]}),&nodes(true),"owner").is_ok());
  assert!(check(&json!({"items":[ds("cilium",false)]}),&nodes(false),"owner").is_err());
 }
 #[test]fn foreign_primary_cnis_and_labels_are_rejected(){
  for name in ["kube-flannel-ds","calico-node","canal","weave-net","antrea-agent","ovnkube-node","ovn-controller","kube-ovn-cni","kube-router"]{assert!(check(&json!({"items":[ds(name,false)]}),&nodes(false),"owner").is_err(),"{name}");}
  let mut conflict=ds("kube-flannel-ds",true);conflict["metadata"]["labels"]=json!({"app":"cilium"});assert!(check(&json!({"items":[ds("cilium",true),conflict]}),&nodes(true),"owner").is_err());
  let mut v=ds("custom-agent",false);v["metadata"]["labels"]=json!({"k8s-app":"calico-node"});assert!(check(&json!({"items":[v]}),&nodes(false),"owner").is_err());
 }
}
