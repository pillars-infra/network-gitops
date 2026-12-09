//! Short-lived native installation tasks. Never log tokens or HTTP response bodies.
use anyhow::{ensure, Context, Result};
use base64::Engine;
use reqwest::{Client, Method, Url};
use serde::Deserialize;
use serde_json::{json, Value};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

#[derive(Deserialize)]
#[serde(rename_all="camelCase", deny_unknown_fields)]
struct Config {
    endpoint: String,
    tenant: Option<String>, namespace: Option<String>, secret_name: Option<String>,
    #[serde(rename="expectedSecretUID",alias="expectedSecretUid")]
    expected_secret_uid: Option<String>,
    product: Option<String>,
    #[serde(rename="expectedTargetUID",alias="expectedTargetUid")]
    expected_target_uid: Option<String>,
    #[serde(default)] require_subjects: bool,
    #[serde(default)] expected_nodes: Vec<String>,
    dns_host: Option<String>, dns_port: Option<u16>,
    #[serde(default="default_require_idle")]
    require_idle: bool,
}
fn default_require_idle()->bool{true}
fn endpoint(s: &str, https: bool) -> Result<Url> {
    let u=Url::parse(s).context("invalid endpoint")?;
    ensure!(u.scheme()==if https{"https"}else{"http"},"endpoint scheme rejected");
    ensure!(u.host_str().is_some()&&u.username().is_empty()&&u.password().is_none()&&u.query().is_none()&&u.fragment().is_none()&&(u.path()=="/"||u.path().is_empty()),"endpoint must be an origin without credentials, query, or path");
    Ok(u)
}
fn client(ca: Option<&str>) -> Result<Client> {
    let mut b=Client::builder().redirect(reqwest::redirect::Policy::none()).timeout(Duration::from_secs(15));
    if let Some(path)=ca {
        b=b.https_only(true).tls_built_in_root_certs(false).min_tls_version(reqwest::tls::Version::TLS_1_3).max_tls_version(reqwest::tls::Version::TLS_1_3);
        let bytes=std::fs::read(path).context("CA file unavailable")?;
        let certificates=reqwest::Certificate::from_pem_bundle(&bytes).context("CA bundle invalid")?;
        ensure!(!certificates.is_empty(),"CA bundle empty");
        for c in certificates {b=b.add_root_certificate(c);}
    }
    Ok(b.build()?)
}
fn token(path:&str)->Result<String>{
    let t=std::fs::read_to_string(path).context("token file unavailable")?;
    let t=t.trim();ensure!(!t.is_empty()&&!t.chars().any(char::is_control),"invalid token file");Ok(t.into())
}
fn prepared(c:&Client,m:Method,u:Url,auth:Option<&str>,body:Option<&Value>,patch:bool)->Result<reqwest::RequestBuilder>{
    let mut r=c.request(m,u);
    if let Some(t)=auth{r=r.bearer_auth(t)}
    if let Some(v)=body{r=if patch{r.header("content-type","application/merge-patch+json").body(serde_json::to_vec(v)?)}else{r.json(v)}}
    Ok(r)
}
async fn request(c:&Client,m:Method,u:Url,auth:Option<&str>,body:Option<&Value>,patch:bool)->Result<Value>{
    let r=prepared(c,m,u,auth,body,patch)?;
    let response=r.send().await.context("HTTP transport failed")?;
    ensure!(response.status().is_success(),"HTTP status {}",response.status().as_u16());
    ensure!(response.content_length().unwrap_or(0)<=2*1024*1024,"HTTP response too large");
    let b=response.bytes().await?;ensure!(b.len()<=2*1024*1024,"HTTP response too large");
    Ok(serde_json::from_slice(&b).context("invalid JSON response")?)
}
fn dns_label(s:&str)->bool{!s.is_empty()&&s.len()<=63&&s.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||b==b'-')&&s.as_bytes()[0].is_ascii_alphanumeric()&&s.as_bytes()[s.len()-1].is_ascii_alphanumeric()}
fn secret_name(s:&str)->bool{s.len()<=253&&s.split('.').all(dns_label)}
fn field<'a>(v:&'a Option<String>,name:&str)->Result<&'a str>{v.as_deref().with_context(||format!("missing {name}"))}

async fn invitation(c:Config)->Result<Value>{
    let hub=endpoint(&c.endpoint,true)?;
    let ns=field(&c.namespace,"namespace")?;let name=field(&c.secret_name,"secretName")?;
    ensure!(dns_label(ns)&&secret_name(name),"invalid Secret target");
    let expected=field(&c.expected_secret_uid,"expectedSecretUID")?;ensure!(!expected.is_empty(),"empty expected Secret UID");
    let tenant=field(&c.tenant,"tenant")?;ensure!(dns_label(tenant),"invalid tenant");
    let kube=endpoint("https://kubernetes.default.svc:443",true)?;
    let path=format!("/api/v1/namespaces/{ns}/secrets/{name}");
    let kc=client(Some("/var/run/pillars-kubernetes/ca.crt"))?;
    let jwt=token("/var/run/pillars-kubernetes/token")?;
    let current=request(&kc,Method::GET,kube.join(&path)?,Some(&jwt),None,false).await.context("kubernetes_secret_read")?;
    ensure!(current["metadata"]["uid"]==expected,"Secret target identity changed");
    ensure!(current["metadata"]["resourceVersion"].as_str().is_some_and(|s|!s.is_empty()),"Secret resource version absent");
    let present=|key:&str| current["data"][key].as_str().is_some_and(|s|!s.is_empty());
    let (id,secret)=(present("invitation-id"),present("token"));
    if id&&secret{return Ok(json!({"passed":true,"task":"invitation","secretUID":expected,"retained":true}))}
    ensure!(!id&&!secret,"partial invitation Secret requires owner review; no overwrite");
    let hc=client(Some("/tls/ca.crt"))?;let admin=token("/auth/token")?;
    let response=request(&hc,Method::POST,hub.join("/v1/invitations")?,Some(&admin),Some(&json!({"tenant":tenant,"ttlSeconds":900,"capabilities":["service","quic-mtls"]})),false).await.context("hub_invitation_request")?;
    let id=response["invitationID"].as_str().filter(|s|!s.is_empty()).context("invitation response lacks identity")?;
    let secret=response["token"].as_str().filter(|s|!s.is_empty()).context("invitation response lacks token")?;
    let enc=base64::engine::general_purpose::STANDARD;
    let patch=json!({"metadata":{"uid":expected,"resourceVersion":current["metadata"]["resourceVersion"]},"data":{"invitation-id":enc.encode(id),"token":enc.encode(secret)}});
    // Reread the projected JWT/CA: rotation may occur during the Hub operation.
    let kc=client(Some("/var/run/pillars-kubernetes/ca.crt"))?;let jwt=token("/var/run/pillars-kubernetes/token")?;
    let written=request(&kc,Method::PATCH,kube.join(&path)?,Some(&jwt),Some(&patch),true).await.context("kubernetes_secret_patch")?;
    ensure!(written["metadata"]["uid"]==expected&&written["data"]["invitation-id"]==patch["data"]["invitation-id"]&&written["data"]["token"]==patch["data"]["token"],"invitation persistence mismatch");
    Ok(json!({"passed":true,"task":"invitation","secretUID":expected,"retained":false}))
}
async fn api(c:Config)->Result<Value>{
    let url=endpoint(&c.endpoint,true)?;let client=client(Some("/tls/ca.crt"))?;let auth=token("/auth/token")?;
    let product=field(&c.product,"product")?;ensure!(["publicedge","fabric","among"].contains(&product),"unknown product");
    let status=request(&client,Method::GET,url.join("/v1/status")?,Some(&auth),None,false).await.context("product_api_status")?;
    ensure!(status["product"]==product&&status["apiVersion"]=="v1","API product/schema mismatch");
    if let Some(uid)=&c.expected_target_uid{
        ensure!(!uid.is_empty(),"empty expected target UID");
        let matches=if product=="among"{status["targets"].as_array().is_some_and(|a|a.iter().any(|v|v["uid"]==*uid||v["target"]["uid"]==*uid))}else{status["target"]["uid"]==*uid};
        ensure!(matches,"API target identity mismatch");
    }
    let mut evidence=json!({"passed":true,"task":"api","product":product,"statusRead":true,"expectedTargetChecked":c.expected_target_uid.is_some(),"mutation":false,"trafficQualification":false});
    if c.require_subjects||!c.expected_nodes.is_empty(){
        ensure!(product=="fabric","subjects supported only for Fabric");
        let v=request(&client,Method::GET,url.join("/v1/subjects")?,Some(&auth),None,false).await.context("fabric_subjects")?;
        let items=v["data"]["items"].as_array().context("Fabric subjects shape mismatch")?;
        let nodes:Vec<&Value>=items.iter().filter(|v|v["kind"]=="Node"&&v["name"].as_str().is_some_and(|s|!s.is_empty())).collect();
        ensure!(!nodes.is_empty(),"no observed Node subjects");
        ensure!(c.expected_nodes.iter().all(|name|nodes.iter().any(|n|n["name"]==*name)),"expected Node subjects missing");
        evidence["nodeSubjects"]=json!(nodes.len());evidence["expectedNodesMatched"]=json!(true);
        evidence["observationReady"]=status["observationReady"].clone();
        evidence["trackingReadySubjects"]=json!(nodes.iter().filter(|n|n["state"]=="Ready").count());
    }
    Ok(evidence)
}
fn word(b:&[u8],i:usize)->Result<u16>{ensure!(i+2<=b.len(),"short DNS response");Ok(u16::from_be_bytes([b[i],b[i+1]]))}
fn skip_name(b:&[u8],mut i:usize)->Result<usize>{
    for _ in 0..128 {ensure!(i<b.len(),"invalid DNS name");let n=b[i];if n==0{return Ok(i+1)}if n&0xc0==0xc0{ensure!(i+1<b.len(),"short DNS pointer");return Ok(i+2)}ensure!(n<=63,"invalid DNS label");i+=1+n as usize;}
    anyhow::bail!("DNS name too long")
}
fn no_a(response:&[u8],query:&[u8])->Result<u16>{
    ensure!(response.len()>=query.len()&&response[..2]==query[..2],"DNS transaction mismatch");
    let flags=word(response,2)?;let rcode=flags&15;
    ensure!(flags&0x8000!=0&&flags&0x0200==0&&[0,3,5].contains(&rcode),"DNS error/truncated response");
    ensure!(word(response,4)?==1&&response[12..query.len()]==query[12..],"DNS question mismatch");
    let mut i=query.len();
    for _ in 0..word(response,6)?{i=skip_name(response,i)?;let typ=word(response,i)?;let len=word(response,i+8)? as usize;ensure!(typ!=1,"unexpected A record in idle DNS response");i+=10+len;ensure!(i<=response.len(),"short DNS record");}
    Ok(rcode)
}
async fn dns(host:&str,port:u16,tcp:bool,name:&str)->Result<u16>{
    let addr=tokio::net::lookup_host((host,port)).await?.next().context("DNS service address unavailable")?;
    let id=uuid::Uuid::new_v4();let mut q=vec![id.as_bytes()[0],id.as_bytes()[1],1,0,0,1,0,0,0,0,0,0];
    for label in name.split('.'){ensure!(!label.is_empty()&&label.len()<=63,"invalid DNS probe label");q.push(label.len() as u8);q.extend_from_slice(label.as_bytes());}
    q.extend_from_slice(&[0,0,1,0,1]);
    let data=if tcp{
        let mut s=tokio::net::TcpStream::connect(addr).await?;s.write_all(&(q.len() as u16).to_be_bytes()).await?;s.write_all(&q).await?;
        let n=s.read_u16().await? as usize;ensure!(n>=12&&n<=4096,"invalid DNS TCP length");let mut b=vec![0;n];s.read_exact(&mut b).await?;b
    }else{
        let s=tokio::net::UdpSocket::bind(if addr.is_ipv4(){"0.0.0.0:0"}else{"[::]:0"}).await?;s.connect(addr).await?;s.send(&q).await?;let mut b=vec![0;4096];let n=s.recv(&mut b).await?;b.truncate(n);b
    };
    no_a(&data,&q)
}
async fn publicedge(c:Config)->Result<Value>{
    let url=endpoint(&c.endpoint,false)?;let client=client(None)?;
    let status=request(&client,Method::GET,url.join("/v1/status")?,None,None,false).await?;
    authority_state(&status,c.require_idle)?;
    let host=field(&c.dns_host,"dnsHost")?;ensure!(!host.is_empty()&&host.len()<=253&&!host.chars().any(char::is_control),"invalid DNS service host");let port=c.dns_port.unwrap_or(53);ensure!(port>0,"invalid DNS port");
    let probe=format!("fixture-{}.invalid",uuid::Uuid::new_v4().simple());
    let udp=tokio::time::timeout(Duration::from_secs(5),dns(host,port,false,&probe)).await.context("UDP DNS timeout")??;
    let tcp=tokio::time::timeout(Duration::from_secs(5),dns(host,port,true,&probe)).await.context("TCP DNS timeout")??;
    Ok(json!({"passed":true,"task":"publicedge","mode":status["mode"],"activeServices":status["activeServices"],"requireIdle":c.require_idle,"udpDNS":true,"tcpDNS":true,"udpRcode":udp,"tcpRcode":tcp,"unexpectedARecords":0,"publicDelegationVerified":false,"businessDNSVerified":false}))
}
fn authority_state(status:&Value,require_idle:bool)->Result<()>{
    let count=status["activeServices"].as_u64().context("invalid authority service count")?;
    ensure!((count==0&&status["mode"]=="managed-idle")||(count>0&&status["mode"]=="active"),"inconsistent authority mode/service count");
    ensure!(!require_idle||count==0,"PublicEdge is not in expected initial managed idle state");
    Ok(())
}
#[tokio::main]
async fn main(){
    let mode=std::env::args().nth(1).unwrap_or_default();
    let result=async{
        let bytes=std::fs::read("/config/task.json").context("configuration_read")?;ensure!(bytes.len()<=65536,"configuration_size");let c:Config=serde_json::from_slice(&bytes).context("configuration_parse")?;
        match mode.as_str(){"invitation"=>invitation(c).await,"api"=>api(c).await,"publicedge"=>publicedge(c).await,_=>anyhow::bail!("unknown task mode")}
    }.await;
    match result{Ok(v)=>println!("{v}"),Err(e)=>{
        let label=e.to_string();
        let stage=if ["configuration_read","configuration_size","configuration_parse","kubernetes_secret_read","hub_invitation_request","kubernetes_secret_patch","product_api_status","fabric_subjects"].contains(&label.as_str()){label.as_str()}else{"task_validation"};
        let status=e.chain().find_map(|cause|cause.to_string().strip_prefix("HTTP status ").and_then(|s|s.parse::<u16>().ok()));
        let code=if status.is_some(){"http_status_rejected"}else if stage=="configuration_parse"{"configuration_invalid"}else if e.chain().any(|cause|cause.downcast_ref::<reqwest::Error>().is_some()){"transport_failed"}else{"validation_failed"};
        eprintln!("{}",json!({"passed":false,"task":if ["invitation","api","publicedge"].contains(&mode.as_str()){mode.as_str()}else{"unknown"},"stage":stage,"code":code,"httpStatus":status,"error":"task failed; response bodies and credentials are suppressed"}));std::process::exit(1)
    }}
}

#[cfg(test)]mod tests{
    use super::*;
    #[test]fn rejects_forged_dns_and_unapproved_origins(){let q=b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07fixture\x07invalid\x00\x00\x01\x00\x01";let mut r=q.to_vec();r[2]=0x85;r[3]=3;assert_eq!(no_a(&r,q).unwrap(),3);r[0]=0;assert!(no_a(&r,q).is_err());assert!(endpoint("https://user:secret@example.invalid",true).is_err());assert!(endpoint("http://example.invalid",true).is_err());}
    #[test]fn accepts_contract_uid_fields_and_rejects_unknown_spellings(){
        let c:Config=serde_json::from_value(json!({"endpoint":"https://hub.invalid","expectedSecretUID":"secret-fixture","expectedTargetUID":"target-fixture"})).unwrap();
        assert_eq!(c.expected_secret_uid.as_deref(),Some("secret-fixture"));assert_eq!(c.expected_target_uid.as_deref(),Some("target-fixture"));
        let c:Config=serde_json::from_value(json!({"endpoint":"https://hub.invalid","expectedSecretUid":"alias-fixture","expectedTargetUid":"alias-target"})).unwrap();assert_eq!(c.expected_secret_uid.as_deref(),Some("alias-fixture"));assert_eq!(c.expected_target_uid.as_deref(),Some("alias-target"));
        assert!(serde_json::from_value::<Config>(json!({"endpoint":"https://hub.invalid","expectedSecretId":"typo"})).is_err());
    }
    #[test]fn merge_patch_has_exactly_one_correct_content_type(){
        let c=Client::new();let body=json!({"data":{"fixture":"eA=="}});
        let r=prepared(&c,Method::PATCH,Url::parse("https://kubernetes.default.svc/api/v1/namespaces/fixture/secrets/fixture").unwrap(),None,Some(&body),true).unwrap().build().unwrap();
        assert_eq!(r.headers().get_all(reqwest::header::CONTENT_TYPE).iter().count(),1);
        assert_eq!(r.headers()[reqwest::header::CONTENT_TYPE],"application/merge-patch+json");
        assert_eq!(r.body().unwrap().as_bytes().unwrap(),serde_json::to_vec(&body).unwrap());
    }
    #[test]fn operator_services_survive_verification_without_claiming_idle(){
        let active=json!({"mode":"active","activeServices":1});
        assert!(authority_state(&active,false).is_ok());assert!(authority_state(&active,true).is_err());
        assert!(authority_state(&json!({"mode":"managed-idle","activeServices":0}),true).is_ok());
        assert!(authority_state(&json!({"mode":"active","activeServices":0}),false).is_err());
    }
}
