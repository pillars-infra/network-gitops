//! Browser-facing single-user boundary. This is not protection against other
//! processes running as the same OS user, which can already read that user's files.
use axum::{
    extract::{Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    Json,
};
use serde_json::json;
use std::{collections::HashSet, sync::Arc, time::{Duration, Instant}};

#[derive(Clone)]
pub struct LocalSecurity(Arc<Policy>);
struct Policy { origins: HashSet<String>, hosts: HashSet<String>, token: String, expires: Instant }

impl LocalSecurity {
    pub fn new(origins: &str) -> anyhow::Result<Self> {
        let mut allowed = HashSet::new();
        let mut hosts = HashSet::new();
        for value in origins.split(',').map(str::trim).filter(|x| !x.is_empty()) {
            let url = reqwest::Url::parse(value)?;
            anyhow::ensure!(url.scheme() == "http" && matches!(url.host_str(),Some("localhost" | "127.0.0.1" | "[::1]" | "::1")), "only loopback HTTP UI origins are supported");
            anyhow::ensure!(url.username().is_empty() && url.password().is_none() && url.path() == "/" && url.query().is_none() && url.fragment().is_none(), "UI origin must contain only scheme, loopback host and port");
            let origin = url.origin().ascii_serialization();
            anyhow::ensure!(origin == value, "UI origin must use its canonical form without a trailing slash");
            hosts.insert(origin.strip_prefix("http://").unwrap().to_string());
            allowed.insert(origin);
        }
        anyhow::ensure!(!allowed.is_empty(), "at least one local UI origin is required");
        Ok(Self(Arc::new(Policy { origins:allowed, hosts, token:format!("{}{}",uuid::Uuid::new_v4().simple(),uuid::Uuid::new_v4().simple()), expires:Instant::now()+Duration::from_secs(8*3600) })))
    }

    fn authorize(&self, headers:&HeaderMap, path:&str, method:&Method) -> Result<(), (StatusCode,&'static str)> {
        let single = |name:&str| -> Option<&str> {
            let mut values=headers.get_all(name).iter();
            let value=values.next()?.to_str().ok()?;
            if values.next().is_some() {return None} Some(value)
        };
        let host=single("host").ok_or((StatusCode::FORBIDDEN,"local Host required"))?;
        if !self.0.hosts.contains(&host.to_ascii_lowercase()) {return Err((StatusCode::FORBIDDEN,"untrusted Host"))}
        if headers.contains_key("origin") && !single("origin").map(|x|self.0.origins.contains(x)).unwrap_or(false) {return Err((StatusCode::FORBIDDEN,"untrusted Origin"))}
        if let Some(site)=single("sec-fetch-site") {if site != "same-origin" && site != "none" {return Err((StatusCode::FORBIDDEN,"cross-site browser request rejected"))}}
        if path == "/v1/session" {
            if method != Method::POST || single("origin").is_none() || single("x-pillars-client") != Some("local-ui") || !single("content-type").map(|x|x.split(';').next()==Some("application/json")).unwrap_or(false) {return Err((StatusCode::FORBIDDEN,"same-origin local UI session request required"))}
        } else if path.starts_with("/v1/") {
            let candidate=single("x-pillars-session").unwrap_or("").as_bytes();
            let expected=self.0.token.as_bytes();
            let matches=candidate.len()==expected.len() && candidate.iter().zip(expected).fold(0u8,|acc,(a,b)|acc|(a^b))==0;
            if !matches || Instant::now()>=self.0.expires {return Err((StatusCode::UNAUTHORIZED,"local UI session required or expired"))}
        }
        Ok(())
    }
}

pub async fn session(State(policy):State<LocalSecurity>) -> Response {
    if Instant::now()>=policy.0.expires {return (StatusCode::UNAUTHORIZED,Json(json!({"error":"local session expired; restart the installer"}))).into_response()}
    Json(json!({"sessionToken":policy.0.token,"expiresInSeconds":policy.0.expires.saturating_duration_since(Instant::now()).as_secs()})).into_response()
}

pub async fn guard(State(policy):State<LocalSecurity>, request:Request, next:Next) -> Response {
    let mut response=match policy.authorize(request.headers(),request.uri().path(),request.method()) {
        Ok(())=>next.run(request).await,
        Err((code,message))=>(code,Json(json!({"error":message}))).into_response(),
    };
    for (name,value) in [
        ("cache-control","no-store"),
        ("x-content-type-options","nosniff"),
        ("referrer-policy","no-referrer"),
        ("x-frame-options","DENY"),
        ("content-security-policy","default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"),
    ] {response.headers_mut().insert(name,HeaderValue::from_static(value));}
    response
}

#[cfg(test)]
mod tests {
    use super::*;
    fn headers()->HeaderMap {let mut h=HeaderMap::new();h.insert("host",HeaderValue::from_static("127.0.0.1:17900"));h}
    #[test] fn prevents_rebinding_cross_origin_and_simple_bootstrap(){
        let p=LocalSecurity::new("http://127.0.0.1:17900").unwrap();let mut h=headers();
        assert!(p.authorize(&h,"/openapi.json",&Method::GET).is_ok());
        assert_eq!(p.authorize(&h,"/v1/jobs",&Method::GET).unwrap_err().0,StatusCode::UNAUTHORIZED);
        h.insert("origin",HeaderValue::from_static("http://evil.test"));
        assert_eq!(p.authorize(&h,"/openapi.json",&Method::GET).unwrap_err().0,StatusCode::FORBIDDEN);
        assert_eq!(p.authorize(&h,"/v1/session",&Method::POST).unwrap_err().0,StatusCode::FORBIDDEN);
        h.insert("origin",HeaderValue::from_static("http://127.0.0.1:17900"));
        assert!(p.authorize(&h,"/v1/session",&Method::POST).is_err());
        h.insert("x-pillars-client",HeaderValue::from_static("local-ui"));h.insert("content-type",HeaderValue::from_static("application/json"));
        assert!(p.authorize(&h,"/v1/session",&Method::POST).is_ok());
        h.insert("x-pillars-session",HeaderValue::from_str(&p.0.token).unwrap());
        assert!(p.authorize(&h,"/v1/jobs",&Method::GET).is_ok());
        h.insert("host",HeaderValue::from_static("evil.test:17900"));assert!(p.authorize(&h,"/v1/jobs",&Method::GET).is_err());
    }
    #[test] fn allows_only_explicit_loopback_origins(){
        assert!(LocalSecurity::new("http://0.0.0.0:17900").is_err());
        assert!(LocalSecurity::new("https://example.com").is_err());
        assert!(LocalSecurity::new("http://localhost:17900/path").is_err());
    }
}
