// Ephemeral test keys stay in memory and are never serialized or logged.
import crypto from 'node:crypto';
import { pathToFileURL } from 'node:url';

export function signer() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
  const id = crypto.randomBytes(8);
  const packet = Buffer.concat([Buffer.from('Ed'), id,
    publicKey.export({ format: 'der', type: 'spki' }).subarray(-32)]);
  return {
    publicKey: Buffer.from(`untrusted comment: ephemeral test\n${packet.toString('base64')}\n`).toString('base64'),
    sign(bytes) {
      const hash = crypto.createHash('blake2b512').update(bytes).digest();
      const sig = crypto.sign(null, hash, privateKey);
      const comment = 'timestamp:1796256000\tfile:test';
      const global = crypto.sign(null, Buffer.concat([sig, Buffer.from(comment)]), privateKey);
      return Buffer.from(`untrusted comment: ephemeral test\n${Buffer.concat([Buffer.from('ED'), id, sig]).toString('base64')}\ntrusted comment: ${comment}\n${global.toString('base64')}\n`).toString('base64');
    },
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const key = signer();
  console.log(JSON.stringify({ publicKey: key.publicKey, manifestSignature: key.sign(Buffer.from(process.argv[2])),
    signature: key.sign(Buffer.from(process.argv[3])) }));
}
