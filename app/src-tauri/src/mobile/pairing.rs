//! Adapter for shared LAN identity; legacy hashes and instance IDs are preserved.
use serde_json::{json, Value};
use std::{
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};
pub use trm_app_protocol::lan::devices::Device;
use trm_app_protocol::lan::{
    devices::{validate_device, DeviceKind, DeviceStore},
    invite::InviteManager,
    tls::TlsIdentity,
};

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}
pub fn secret() -> String {
    hex::encode(rand::random::<[u8; 32]>())
}

pub struct Pairing {
    pub devices: DeviceStore,
    invites: InviteManager,
    pub tls: TlsIdentity,
}
impl Pairing {
    pub fn open(root: &Path) -> Result<Self, String> {
        let directory = root.join("User_Data/mobile");
        std::fs::create_dir_all(&directory).map_err(|e| e.to_string())?;
        let path = directory.join("pairing.json");
        if path.is_file() {
            let bytes = std::fs::read(&path).map_err(|e| e.to_string())?;
            let mut old: Value = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
            let devices = old["devices"].as_array_mut().ok_or("storage_failed")?;
            let mut migrated = false;
            for device in devices {
                if device.get("kind").is_none() {
                    device["kind"] = json!("app");
                    device["last_seen"] = device["paired_at"].clone();
                    migrated = true;
                }
            }
            if migrated {
                let temporary = directory.join("pairing-migration.json");
                std::fs::write(
                    &temporary,
                    serde_json::to_vec(&old).map_err(|e| e.to_string())?,
                )
                .map_err(|e| e.to_string())?;
                drop(DeviceStore::open(&temporary).map_err(|e| e.to_string())?);
                std::fs::rename(temporary, &path).map_err(|e| e.to_string())?;
            }
        }
        let devices = DeviceStore::open(path).map_err(|e| e.to_string())?;
        let invites = InviteManager::new(devices.instance());
        let tls =
            TlsIdentity::open(directory.join("tls-identity.json")).map_err(|e| e.to_string())?;
        Ok(Self {
            devices,
            invites,
            tls,
        })
    }
    pub fn invite(&self, endpoint: &str, name: &str) -> Result<Value, String> {
        let fingerprint = self.tls.fingerprint();
        let invite = self
            .invites
            .create(Some(fingerprint.clone()))
            .map_err(|e| e.to_string())?;
        Ok(
            json!({"kind":"rvc-fabric-pairing","version":2,"endpoint":endpoint,
            "instance":invite.instance,"name":name,"ticket":invite.ticket,"code":invite.code,
            "expires_at":invite.expires_at,"fingerprint":fingerprint.base64,"tls":true}),
        )
    }
    pub fn pair(&self, request: &Value, source: &str) -> Result<Value, String> {
        let id = super::string(request, "device_id");
        let name = super::string(request, "name");
        validate_device(id, name).map_err(|e| e.to_string())?;
        let kind: DeviceKind =
            serde_json::from_value(request.get("kind").cloned().unwrap_or(json!("app")))
                .map_err(|_| "invalid_device")?;
        let proof = if let Some(code) = request["code"].as_str() {
            self.invites.redeem_code(code, source)
        } else {
            self.invites
                .redeem_ticket(super::string(request, "ticket"), source)
        }
        .map_err(|e| e.code().to_string())?;
        let credential = self
            .devices
            .pair(proof, id, name, kind)
            .map_err(|e| e.code.to_string())?;
        Ok(json!({"token":credential.token,"instance":credential.instance,"protocol":2}))
    }
    pub fn authorize(&self, token: &str) -> Option<Device> {
        let caller = self.devices.authorize(token)?;
        self.devices
            .list()
            .into_iter()
            .find(|d| d.id == caller.device_id)
    }
    pub fn revoke(&self, id: &str) -> Result<(), String> {
        self.devices.revoke(id).map_err(|e| e.to_string())
    }
    pub fn public_devices(&self) -> Value {
        json!(self.devices.list())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    #[test]
    fn legacy_identity_and_credentials_survive_migration_and_revocation() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("target/lan-tests")
            .join(format!("pair-{}", secret()));
        let directory = root.join("User_Data/mobile");
        std::fs::create_dir_all(&directory).unwrap();
        let token = secret();
        let instance = secret();
        std::fs::write(directory.join("pairing.json"), json!({"instance":instance,"devices":[{
            "id":"old-phone","name":"Phone","token_hash":hex::encode(Sha256::digest(token.as_bytes())),"paired_at":123
        }]}).to_string()).unwrap();
        let pairing = Pairing::open(&root).unwrap();
        assert_eq!(pairing.devices.instance(), instance);
        assert_eq!(pairing.authorize(&token).unwrap().paired_at, 123);
        let invite = pairing.invite("https://127.0.0.1:8787", "PC").unwrap();
        assert_eq!(invite["version"], 2);
        assert_eq!(invite["tls"], true);
        let request = json!({"code":invite["code"],"device_id":"tool","name":"Tool","kind":"tool"});
        let credential = pairing.pair(&request, "127.0.0.1").unwrap();
        assert!(pairing
            .pair(
                &json!({"ticket":invite["ticket"],"device_id":"other","name":"Other"}),
                "127.0.0.1"
            )
            .is_err());
        assert!(pairing
            .authorize(credential["token"].as_str().unwrap())
            .is_some());
        assert!(!std::fs::read_to_string(directory.join("pairing.json"))
            .unwrap()
            .contains(&token));
        pairing.revoke("old-phone").unwrap();
        drop(pairing);
        assert!(Pairing::open(&root).unwrap().authorize(&token).is_none());
        std::fs::remove_dir_all(root).unwrap();
    }
}
