//! Windows firewall inspection is informational and never changes rules.
#[cfg(windows)]
pub fn warning(port: u16) -> Option<String> {
    use std::os::windows::process::CommandExt;
    let script=format!(
        "$rules=Get-NetFirewallRule -Enabled True -Direction Inbound -Action Allow -ErrorAction Stop | Where-Object {{ ($_.Profile -match 'Private|Any') }}; $found=$false; foreach($r in $rules) {{ $p=$r | Get-NetFirewallPortFilter; if (($p.Protocol -eq 'TCP' -or $p.Protocol -eq 'Any') -and ($p.LocalPort -contains '{port}' -or $p.LocalPort -contains 'Any')) {{ $a=$r | Get-NetFirewallApplicationFilter; if ($a.Program -eq 'Any' -or $a.Program -eq $env:RVC_LAN_FIREWALL_APP) {{ $found=$true; break }} }} }}; if($found) {{'allowed'}}"
    );
    let exe = std::env::current_exe().ok()?;
    let output = std::process::Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .env("RVC_LAN_FIREWALL_APP", exe)
        .creation_flags(0x08000000)
        .output();
    match output {
        Ok(output)
            if output.status.success()
                && String::from_utf8_lossy(&output.stdout).trim() == "allowed" =>
        {
            None
        }
        Ok(output) if output.status.success() => {
            Some(crate::i18n::te("s.mobileFirewallRuleMissing", &port))
        }
        _ => Some(crate::i18n::t("s.mobileFirewallRulesUnavailable")),
    }
}
#[cfg(not(windows))]
pub fn warning(_port: u16) -> Option<String> {
    None
}
