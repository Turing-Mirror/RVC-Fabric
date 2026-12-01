//! Desktop engine adapter. LAN policy is kept above this boundary.
use super::*;
pub(super) enum Backend {
    Desktop(AppHandle),
    #[cfg(test)]
    Simulated(Mutex<Value>),
}
impl Backend {
    pub fn app(&self) -> Result<&AppHandle, String> {
        match self {
            Self::Desktop(app) => Ok(app),
            #[cfg(test)]
            Self::Simulated(_) => Err("desktop_unavailable".into()),
        }
    }
    pub fn status(&self, root: &std::path::Path) -> Value {
        match self {
            Self::Desktop(_) => crate::worker::status_for_ui(root),
            #[cfg(test)]
            Self::Simulated(status) => lock(status).clone(),
        }
    }
    pub fn emit(&self, name: &str, value: Value) {
        match self {
            Self::Desktop(app) => {
                let _ = app.emit(name, value);
            }
            #[cfg(test)]
            Self::Simulated(_) => {}
        }
    }
    pub async fn start(&self) -> Result<Value, String> {
        match self {
            Self::Desktop(app) => crate::engine_start_vc_impl(app.state())
                .await
                .map_err(Into::into),
            #[cfg(test)]
            Self::Simulated(status) => {
                lock(status)["state"] = json!("running");
                Ok(lock(status).clone())
            }
        }
    }
    pub async fn stop(&self) -> Result<(), String> {
        match self {
            Self::Desktop(app) => {
                crate::engine_stop_vc_impl(app.state(), Some(false)).await?;
                Ok(())
            }
            #[cfg(test)]
            Self::Simulated(status) => {
                lock(status)["state"] = json!("idle");
                Ok(())
            }
        }
    }
    pub async fn settings(
        &self,
        root: &std::path::Path,
        patch: Map<String, Value>,
        on_hot_error: impl FnOnce() + Send + 'static,
    ) -> Result<(), String> {
        match self {
            Self::Desktop(app) => {
                crate::config_set_impl(app.clone(), app.state(), patch, on_hot_error).await?;
            }
            #[cfg(test)]
            Self::Simulated(_) => {
                crate::config::update(root, patch)?;
            }
        }
        let _ = root;
        Ok(())
    }
    pub async fn select(
        &self,
        root: &std::path::Path,
        model: &Value,
        profile: &str,
        running: bool,
    ) -> Result<(), String> {
        match self {
            Self::Desktop(app) => {
                crate::voices_select_impl(
                    app.clone(),
                    app.state(),
                    Some(string(model, "path").into()),
                    Some(string(model, "dir").into()),
                    Some(string(model, "name").into()),
                )
                .await?;
                if !profile.is_empty() {
                    crate::voices::set_active_profile(
                        root,
                        string(model, "dir"),
                        if profile == "__default__" {
                            ""
                        } else {
                            profile
                        },
                    )?;
                }
                if running {
                    crate::engine_swap_model_impl(app.state()).await?;
                }
                self.emit(
                    "config-changed",
                    json!({"config":crate::config::read(root)}),
                );
            }
            #[cfg(test)]
            Self::Simulated(_) => {
                let mut patch = Map::new();
                patch.insert("pth_path".into(), model["path"].clone());
                crate::config::update(root, patch)?;
            }
        }
        Ok(())
    }
    pub async fn preset(
        &self,
        root: &std::path::Path,
        model: &Value,
        preset: &str,
        running: bool,
    ) -> Result<(), String> {
        crate::voices::set_active_profile(
            root,
            string(model, "dir"),
            if preset == "__default__" { "" } else { preset },
        )?;
        match self {
            Self::Desktop(app) => {
                if running {
                    crate::engine_swap_model_impl(app.state()).await?;
                }
            }
            #[cfg(test)]
            Self::Simulated(_) => {}
        }
        Ok(())
    }
}
