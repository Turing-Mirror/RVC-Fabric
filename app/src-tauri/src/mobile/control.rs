//! Serialized product writes use this authority immediately before execution.
use super::*;
use serde::{Deserialize, Serialize};
use std::{collections::VecDeque, time::Duration};
use trm_app_protocol::lan::lease::{ControlCaller, Holder, LeaseConfig, LeaseManager};

#[derive(Clone, Deserialize, Serialize)]
#[serde(default, rename_all = "camelCase")]
pub struct Settings {
    pub port: u16,
    pub allow_http: bool,
    pub lease_ttl_ms: u64,
    pub renew_interval_ms: u64,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            port: 8787,
            allow_http: false,
            lease_ttl_ms: 30_000,
            renew_interval_ms: 10_000,
        }
    }
}
impl Settings {
    pub fn open(root: &std::path::Path) -> Result<Self, String> {
        let path = root.join("User_Data/mobile/lan-settings.json");
        if path.is_file() {
            serde_json::from_slice(&std::fs::read(path).map_err(|e| e.to_string())?)
                .map_err(|e| e.to_string())
        } else {
            let value = Self::default();
            std::fs::write(
                path,
                serde_json::to_vec_pretty(&value).map_err(|e| e.to_string())?,
            )
            .map_err(|e| e.to_string())?;
            Ok(value)
        }
    }
}
struct Cached {
    session: String,
    id: String,
    request: Value,
    result: Value,
}
pub struct Authority {
    pub leases: LeaseManager,
    pub revision: AtomicU64,
    cache: Mutex<VecDeque<Cached>>,
}
impl Authority {
    pub fn new(settings: &Settings) -> Result<Self, String> {
        Ok(Self {
            leases: LeaseManager::new(LeaseConfig {
                ttl: Duration::from_millis(settings.lease_ttl_ms),
                renew_interval: Duration::from_millis(settings.renew_interval_ms),
                ..LeaseConfig::default()
            })
            .map_err(|e| e.to_string())?,
            revision: AtomicU64::new(0),
            cache: Mutex::new(VecDeque::new()),
        })
    }
    pub fn snapshot(&self, caller: Option<&Holder>) -> Value {
        match self.leases.current() {
            Some(active) => json!({"holder":active.holder,"mine":caller==Some(&active.holder),
                "lease":active.lease.id,"generation":active.lease.generation,"expiresAt":active.lease.expires_at}),
            None => {
                json!({"holder":null,"mine":false,"lease":null,"generation":null,"expiresAt":null})
            }
        }
    }
    pub fn check(&self, holder: &Holder, request: &Value) -> Result<(), String> {
        self.leases
            .check_caller(ControlCaller::Remote {
                holder,
                lease_id: string(request, "lease"),
                generation: request["generation"].as_u64().unwrap_or(0),
            })
            .map_err(|e| e.code().to_string())
    }
    pub fn begin(&self, holder: &Holder, request: &Value) -> Result<Option<Value>, String> {
        self.check(holder, request)?;
        let id = string(request, "requestId");
        if id.is_empty() || id.len() > 128 {
            return Err("invalid_request_id".into());
        }
        if let Some(cached) = lock(&self.cache)
            .iter()
            .find(|c| c.session == holder.session_id && c.id == id)
        {
            return if cached.request == *request {
                Ok(Some(cached.result.clone()))
            } else {
                Err("request_id_conflict".into())
            };
        }
        if request["expectedRevision"].as_u64() != Some(self.revision.load(Ordering::Acquire)) {
            return Err("revision_conflict".into());
        }
        Ok(None)
    }
    pub fn commit(&self, holder: &Holder, request: Value, result: Value) {
        let mut cache = lock(&self.cache);
        if cache.len() >= 256 {
            cache.pop_front();
        }
        cache.push_back(Cached {
            session: holder.session_id.clone(),
            id: string(&request, "requestId").into(),
            request,
            result,
        });
    }
    pub fn local(&self) {
        self.leases.revoke_remote();
    }
    pub fn changed(&self) {
        self.revision.fetch_add(1, Ordering::AcqRel);
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum Input {
    Computer {
        #[serde(rename = "endpointId")]
        endpoint_id: String,
    },
    Mobile {
        #[serde(rename = "deviceId")]
        device_id: String,
    },
}
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Output {
    pub kind: String,
    #[serde(default)]
    pub endpoint_id: String,
    #[serde(default)]
    pub device_id: String,
    pub enabled: bool,
    #[serde(default = "unit_gain")]
    pub gain: f32,
}
fn unit_gain() -> f32 {
    1.0
}
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Route {
    pub input: Input,
    pub outputs: Vec<Output>,
}
impl Default for Route {
    fn default() -> Self {
        Self {
            input: Input::Computer {
                endpoint_id: String::new(),
            },
            outputs: vec![],
        }
    }
}
impl Route {
    pub fn validate(&self) -> Result<(), String> {
        let mut keys = std::collections::HashSet::new();
        let mut native_endpoints = std::collections::HashSet::new();
        for output in &self.outputs {
            if !matches!(
                output.kind.as_str(),
                "computer" | "monitor" | "mobileMonitor" | "mobileInject"
            ) || !output.gain.is_finite()
                || !(0.0..=2.0).contains(&output.gain)
                || !keys.insert((
                    output.kind.as_str(),
                    if output.kind.starts_with("mobile") {
                        output.device_id.as_str()
                    } else {
                        ""
                    },
                ))
            {
                return Err("invalid_route".into());
            }
            if output.kind.starts_with("mobile") && output.device_id.is_empty() {
                return Err("invalid_route".into());
            }
            if output.enabled
                && matches!(output.kind.as_str(), "computer" | "monitor")
                && !output.endpoint_id.is_empty()
                && !native_endpoints.insert(output.endpoint_id.as_str())
            {
                return Err("invalid_route".into());
            }
        }
        Ok(())
    }
    pub fn mobile_input(&self) -> Option<&str> {
        match &self.input {
            Input::Mobile { device_id } => Some(device_id),
            _ => None,
        }
    }
    pub fn mobile_gain(&self, id: &str) -> Option<f32> {
        self.outputs
            .iter()
            .find(|o| o.enabled && o.device_id == id && o.kind.starts_with("mobile"))
            .map(|_| 1.0)
    }
}
pub fn resource_check(converting: bool, switching: bool, ready: bool) -> Result<(), String> {
    if converting {
        Err("conversion_busy".into())
    } else if switching {
        Err("input_switching".into())
    } else if !ready {
        Err("device_not_ready".into())
    } else {
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn caller_generation_revision_and_replay_are_enforced() {
        let a = Authority::new(&Settings::default()).unwrap();
        let first = Holder {
            device_id: "one".into(),
            session_id: "tab-1".into(),
        };
        let other = Holder {
            device_id: "one".into(),
            session_id: "tab-2".into(),
        };
        assert_eq!(a.check(&first, &json!({})).unwrap_err(), "control_required");
        let lease = a.leases.acquire(first.clone(), false).unwrap();
        assert_eq!(
            a.leases
                .acquire(other.clone(), false)
                .unwrap_err()
                .code()
                .to_string(),
            "control_busy"
        );
        let request = json!({"lease":lease.id,"generation":lease.generation,"requestId":"r1","expectedRevision":0});
        assert!(a.begin(&other, &request).is_err());
        assert!(a.begin(&first, &request).unwrap().is_none());
        a.changed();
        a.commit(&first, request.clone(), json!({"ok":true}));
        assert_eq!(a.begin(&first, &request).unwrap(), Some(json!({"ok":true})));
        let mut stale = request.clone();
        stale["requestId"] = json!("r2");
        assert_eq!(a.begin(&first, &stale).unwrap_err(), "revision_conflict");
        a.leases.acquire(other, true).unwrap();
        assert!(a.begin(&first, &request).is_err());
        a.local();
        assert!(a.leases.current().is_none());
    }
    #[test]
    fn resource_conflicts_are_specific_and_computer_input_is_not_busy() {
        assert_eq!(
            resource_check(true, false, true).unwrap_err(),
            "conversion_busy"
        );
        assert_eq!(
            resource_check(false, true, true).unwrap_err(),
            "input_switching"
        );
        assert_eq!(
            resource_check(false, false, false).unwrap_err(),
            "device_not_ready"
        );
        assert!(resource_check(false, false, true).is_ok());
    }

    #[test]
    fn enabled_native_outputs_must_use_distinct_endpoints() {
        let mut route: Route = serde_json::from_value(json!({
            "input": {"kind":"computer", "endpointId":""},
            "outputs": [
                {"kind":"computer", "endpointId":"speakers", "enabled":true},
                {"kind":"monitor", "endpointId":"speakers", "enabled":true}
            ]
        }))
        .unwrap();
        assert_eq!(route.validate().unwrap_err(), "invalid_route");
        route.outputs[1].enabled = false;
        assert!(route.validate().is_ok());
        route.outputs[1].enabled = true;
        route.outputs[1].endpoint_id = "headphones".into();
        assert!(route.validate().is_ok());
    }
}
