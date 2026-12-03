# -*- coding: utf-8 -*-
# Read the maintainer-provided process environment, then run the existing uploads.
$ErrorActionPreference = "Stop"

if (-not $env:CNB_TOKEN) {
    throw "Set CNB_TOKEN in this process before running the upload script."
}

Set-Location $PSScriptRoot\..

# Assets to upload: tag, file path, corresponding yaml (optional)
$assets = @(
    # amd runtime (nvidia/nvidia50 already on Release, skip)
    @("RVC-runtime", "CNB-GIT-RELEASE\runtime\amd\runtime-amd-2026.07.21.tar", "CNB-GIT-RELEASE\catalog-src\runtimes\amd.yaml"),
    # engine-core
    @("engine-core", "CNB-GIT-RELEASE\assets\core\engine-core-260722.zip", "CNB-GIT-RELEASE\catalog-src\engine-core.yaml"),
    # setup
    @("setup", "CNB-GIT-RELEASE\setup\RVC_Fabric_Setup.exe", "CNB-GIT-RELEASE\catalog-src\setup.yaml"),
    # vbcable
    @("vbcable", "CNB-GIT-RELEASE\vbcable\vbcable-setup.zip", "CNB-GIT-RELEASE\catalog-src\vbcable.yaml")
)

foreach ($a in $assets) {
    $tag, $file, $yaml = $a
    if (-not (Test-Path $file)) { Write-Warning "Skipping $file (not found)"; continue }
    $cmd = "python scripts\publish_asset.py --tag $tag --file `"$file`""
    if ($yaml -and (Test-Path $yaml)) { $cmd += " --write-yaml `"$yaml`"" }
    Write-Output ""
    Write-Output "=== $tag : $(Split-Path $file -Leaf) ==="
    Invoke-Expression $cmd
    if ($LASTEXITCODE -ne 0) { Write-Error "$tag upload failed"; exit $LASTEXITCODE }
}

# Voice packs (each has its own yaml)
$voices = @(
    @("voices", "CNB-GIT-RELEASE\voices\Anon\Anon-v1.zip", "CNB-GIT-RELEASE\catalog-src\voices\Anon.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\Rana\Rana-v1.zip", "CNB-GIT-RELEASE\catalog-src\voices\Rana.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\Soyo\Soyo-v1.zip", "CNB-GIT-RELEASE\catalog-src\voices\Soyo.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\Taki\Taki-v1.zip", "CNB-GIT-RELEASE\catalog-src\voices\Taki.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\Tomori\Tomori-v1.zip", "CNB-GIT-RELEASE\catalog-src\voices\Tomori.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\guanguan\guanguan-v2.zip", "CNB-GIT-RELEASE\catalog-src\voices\guanguan.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\keruan\keruan-v2.zip", "CNB-GIT-RELEASE\catalog-src\voices\keruan.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\kiki\kiki-v2.zip", "CNB-GIT-RELEASE\catalog-src\voices\kiki.yaml"),
    @("voices", "CNB-GIT-RELEASE\voices\youzhanv2-xi\youzhanv2-xi-v2.zip", "CNB-GIT-RELEASE\catalog-src\voices\youzhanv2-xi.yaml")
)

foreach ($v in $voices) {
    $tag, $file, $yaml = $v
    $cmd = "python scripts\publish_asset.py --tag $tag --file `"$file`""
    if ($yaml -and (Test-Path $yaml)) { $cmd += " --write-yaml `"$yaml`"" }
    Write-Output ""
    Write-Output "=== $tag : $(Split-Path $file -Leaf) ==="
    Invoke-Expression $cmd
    if ($LASTEXITCODE -ne 0) { Write-Error "$(Split-Path $file -Leaf) upload failed"; exit $LASTEXITCODE }
}

# shell-patches (batch upload, no yaml)
$patches = Get-ChildItem "CNB-GIT-RELEASE\shell-patches\*.zip"
if ($patches) {
    $cmd = "python scripts\publish_asset.py --tag shell-patches"
    foreach ($p in $patches) { $cmd += " --file `"$p`"" }
    Write-Output ""
    Write-Output "=== shell-patches : $($patches.Count) files ==="
    Invoke-Expression $cmd
    if ($LASTEXITCODE -ne 0) { Write-Error "shell-patches upload failed"; exit $LASTEXITCODE }
}

Write-Output ""
Write-Output "=== All uploads complete ==="
Write-Output "Next steps:"
Write-Output "  python scripts\build_catalog.py check --strict"
Write-Output "  python scripts\build_catalog.py build --diff"
