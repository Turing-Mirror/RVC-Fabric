import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import { verifySetupSignature } from './verify_setup_signature.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const stable = value => /^\d+\.\d+\.\d+$/.test(value);
const DEFAULT_SIGNER_TIMEOUT_SECS = 120;

export function releaseManifest(file, version, packageType, minAppVersion) {
  if (!stable(version) || !stable(minAppVersion) || !['gui_patch', 'full_package'].includes(packageType)) {
    throw new Error('A stable version, minimum app version and supported package type are required.');
  }
  return { product: 'rvc-fabric', version, package_type: packageType,
    sha256: crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex'),
    min_app_version: minAppVersion };
}

export function verifyRelease(file, encodedPublicKey) {
  const entry = JSON.parse(fs.readFileSync(`${file}.release.json`, 'utf8'));
  const manifestFile = `${file}.manifest.json`;
  if (fs.readFileSync(manifestFile, 'utf8') !== entry.signed_manifest) throw new Error('Signed manifest mismatch.');
  const metadata = verifySetupSignature(manifestFile, encodedPublicKey);
  const payload = verifySetupSignature(file, encodedPublicKey);
  const manifest = JSON.parse(entry.signed_manifest);
  const expected = releaseManifest(file, entry.version, entry.package_type, entry.min_app_version);
  if (JSON.stringify(manifest) !== JSON.stringify(expected) || entry.sha256 !== payload.sha256
      || entry.signature !== payload.signature || entry.manifest_signature !== metadata.signature) {
    throw new Error('Release file, product, version or package type mismatch.');
  }
  return entry;
}

export function signRelease(file, version, packageType, minAppVersion) {
  if (!(process.env.TAURI_SIGNING_PRIVATE_KEY || process.env.TAURI_SIGNING_PRIVATE_KEY_PATH)
      || process.env.TAURI_SIGNING_PRIVATE_KEY_PASSWORD === undefined) {
    throw new Error('Set the existing Tauri signing key and password environment variables.');
  }
  const configuredTimeout = Number(process.env.TAURI_SIGNER_TIMEOUT_SECS ?? DEFAULT_SIGNER_TIMEOUT_SECS);
  const timeout = (Number.isInteger(configuredTimeout) && configuredTimeout > 0
    ? configuredTimeout : DEFAULT_SIGNER_TIMEOUT_SECS) * 1000;
  const config = JSON.parse(fs.readFileSync(path.join(root, 'app/src-tauri/tauri.conf.json')));
  const manifest = releaseManifest(file, version, packageType, minAppVersion);
  const manifestFile = `${file}.manifest.json`;
  fs.writeFileSync(manifestFile, JSON.stringify(manifest));
  for (const item of [file, manifestFile]) {
    const password = process.env.TAURI_SIGNING_PRIVATE_KEY_PASSWORD === '' ? ['--password', ''] : [];
    const result = spawnSync(process.execPath, [path.join(root, 'app/node_modules/@tauri-apps/cli/tauri.js'),
      'signer', 'sign', item, ...password], { cwd: root, env: process.env, stdio: 'pipe', timeout });
    // Never echo the signing process environment or command output.
    if (result.status !== 0) throw new Error('Tauri signing failed; check the release signing secrets.');
  }
  const entry = { version, package_type: packageType, min_app_version: minAppVersion,
    sha256: manifest.sha256, signature: fs.readFileSync(`${file}.sig`, 'utf8').trim(),
    signed_manifest: fs.readFileSync(manifestFile, 'utf8'),
    manifest_signature: fs.readFileSync(`${manifestFile}.sig`, 'utf8').trim() };
  fs.writeFileSync(`${file}.release.json`, JSON.stringify(entry, null, 2) + '\n');
  verifyRelease(file, config.plugins.updater.pubkey);
  return entry;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const [mode, file, version, type, minimum] = process.argv.slice(2);
    if (mode === 'sign') signRelease(path.resolve(file), version, type, minimum);
    else if (mode === 'verify') {
      const config = JSON.parse(fs.readFileSync(path.join(root, 'app/src-tauri/tauri.conf.json')));
      verifyRelease(path.resolve(file), config.plugins.updater.pubkey);
    } else throw new Error('Use sign <file> <version> <package_type> <min_app_version> or verify <file>.');
    console.log('Release signatures verified.');
  } catch (error) { console.error(error.message); process.exitCode = 1; }
}
