//! Match Kubernetes PodSpec fieldRef defaults in outgoing customer writes only.
use serde_json::{json,Value};
pub fn normalize(document:&mut Value) {
 let pointer=match (document["apiVersion"].as_str(),document["kind"].as_str()) {
  (Some("v1"),Some("Pod"))=>"/spec",
  (Some("v1"),Some("ReplicationController"))|
  (Some("apps/v1"),Some("Deployment"|"DaemonSet"|"StatefulSet"|"ReplicaSet"))|
  (Some("batch/v1"),Some("Job"))=>"/spec/template/spec",
  (Some("batch/v1"),Some("CronJob"))=>"/spec/jobTemplate/spec/template/spec",
  _=>return,
 };
 let Some(spec)=document.pointer_mut(pointer) else{return};
 for list in ["containers","initContainers","ephemeralContainers"] {
  let Some(containers)=spec.get_mut(list).and_then(Value::as_array_mut) else{continue};
  for container in containers {
   let Some(env)=container.get_mut("env").and_then(Value::as_array_mut) else{continue};
   for variable in env {
    if let Some(field)=variable.pointer_mut("/valueFrom/fieldRef").and_then(Value::as_object_mut) {
     if !field.contains_key("apiVersion") {field.insert("apiVersion".into(),json!("v1"));}
    }
   }
  }
 }
}
#[cfg(test)]mod tests {
 use super::*;
 fn spec()->Value {json!({"containers":[{"name":"app","env":[{"name":"NODE","valueFrom":{"fieldRef":{"fieldPath":"spec.nodeName"}}},{"name":"EXPLICIT","valueFrom":{"fieldRef":{"apiVersion":"custom/v2","fieldPath":"metadata.name"}}},{"name":"LITERAL","value":"unchanged"},{"name":"SECRET","valueFrom":{"secretKeyRef":{"name":"identity","key":"token"}}}]}]})}
 #[test]fn normalizes_known_pod_paths_and_is_idempotent(){for (api,kind,path) in [("v1","Pod","/spec"),("v1","ReplicationController","/spec/template/spec"),("apps/v1","Deployment","/spec/template/spec"),("apps/v1","DaemonSet","/spec/template/spec"),("apps/v1","StatefulSet","/spec/template/spec"),("apps/v1","ReplicaSet","/spec/template/spec"),("batch/v1","Job","/spec/template/spec"),("batch/v1","CronJob","/spec/jobTemplate/spec/template/spec")] {let mut d=json!({"apiVersion":api,"kind":kind,"spec":{"template":{"spec":{}},"jobTemplate":{"spec":{"template":{"spec":{}}}}}});*d.pointer_mut(path).unwrap()=spec();let mut expected=d.clone();expected.pointer_mut(path).unwrap()["containers"][0]["env"][0]["valueFrom"]["fieldRef"]["apiVersion"]=json!("v1");normalize(&mut d);assert_eq!(d,expected,"{kind}");normalize(&mut d);assert_eq!(d,expected);}}
 #[test]fn handles_init_and_ephemeral_containers(){let mut d=json!({"apiVersion":"v1","kind":"Pod","spec":{}});for list in ["initContainers","ephemeralContainers"]{d["spec"][list]=spec()["containers"].clone();}normalize(&mut d);for list in ["initContainers","ephemeralContainers"]{assert_eq!(d["spec"][list][0]["env"][0]["valueFrom"]["fieldRef"]["apiVersion"],"v1");}}
 #[test]fn leaves_custom_resources_crd_schemas_and_config_data_untouched(){for (api,kind) in [("custom/v1","Deployment"),("apiextensions.k8s.io/v1","CustomResourceDefinition"),("v1","ConfigMap")] {let mut d=json!({"apiVersion":api,"kind":kind,"spec":{"template":{"spec":spec()}},"data":{"fieldRef":{"fieldPath":"x"}}});let before=d.clone();normalize(&mut d);assert_eq!(d,before);}}
 #[test]fn absent_or_malformed_podspec_fields_are_unchanged(){for mut d in [json!({"apiVersion":"v1","kind":"Pod","spec":4}),json!({"apiVersion":"v1","kind":"Pod","spec":{"containers":[{"name":"app","image":"image"}]}})] {let before=d.clone();normalize(&mut d);assert_eq!(d,before);}}
 #[test]fn preserves_explicit_null_or_empty_api_version(){for value in [Value::Null,json!("")] {let mut d=json!({"apiVersion":"v1","kind":"Pod","spec":spec()});d["spec"]["containers"][0]["env"][0]["valueFrom"]["fieldRef"]["apiVersion"]=value.clone();normalize(&mut d);assert_eq!(d["spec"]["containers"][0]["env"][0]["valueFrom"]["fieldRef"]["apiVersion"],value);}}
}
