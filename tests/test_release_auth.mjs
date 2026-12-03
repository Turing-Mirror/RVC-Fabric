import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { signer } from './release_fixture.mjs';
import { releaseManifest, verifyRelease } from '../scripts/sign_release.mjs';

test('signed file and manifest bind product, version, type, minimum and digest', t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'rvc-release-auth-'));
  t.after(() => fs.rmSync(directory, { recursive: true }));
  const file = path.join(directory, 'patch.zip');
  fs.writeFileSync(file, 'patch contents');
  const key = signer();
  const manifest = releaseManifest(file, '2.0.0', 'gui_patch', '1.9.0');
  const raw = JSON.stringify(manifest);
  fs.writeFileSync(`${file}.sig`, key.sign(fs.readFileSync(file)));
  fs.writeFileSync(`${file}.manifest.json`, raw);
  fs.writeFileSync(`${file}.manifest.json.sig`, key.sign(Buffer.from(raw)));
  const entry = { version: manifest.version, package_type: manifest.package_type, min_app_version: manifest.min_app_version,
    sha256: manifest.sha256, signed_manifest: raw, signature: fs.readFileSync(`${file}.sig`, 'utf8'),
    manifest_signature: fs.readFileSync(`${file}.manifest.json.sig`, 'utf8') };
  const write = value => fs.writeFileSync(`${file}.release.json`, JSON.stringify(value));
  write(entry);
  assert.deepEqual(verifyRelease(file, key.publicKey), entry);
  for (const [field, value] of [['version', '9.0.0'], ['package_type', 'full_package'], ['min_app_version', '1.0.0'],
    ['signature', ''], ['manifest_signature', '']]) {
    write({ ...entry, [field]: value });
    assert.throws(() => verifyRelease(file, key.publicKey));
  }
  write(entry);
  fs.appendFileSync(file, 'tampered');
  assert.throws(() => verifyRelease(file, key.publicKey));
});
