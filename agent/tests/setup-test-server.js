// Local HTTPS server for agent\tests\Test-SetupBuild.ps1 (loopback only, stops by itself after 2 minutes).
// It serves a test ECDSA chain like Caddy's (root -> intermediate -> leaf "orbit") from a PFX, so Orbit Setup's
// pinned TLS and HTTP client are checked for real without the Orbit server.
// Usage: node setup-test-server.js <pfx> [<release folder>]
// With a release folder (signed.json + signed.sig, tampered.json, old.json + old.sig, made by the test script with a
// test key), the setup information offers the test package with a signed release (code SIGNED01), without one
// (UNSIGNED1), with release.json changed after signing (TAMPERED1), signed but then sends other bytes (SWAPPED01), or
// signed as version 0.0.1, older than any Orbit Setup (OLDREL01).
// Enroll: code IDCHECK1 answers with the Authorization header it received (the PC's identity), MISMATCH1 refuses it
// like Orbit does (403 agent_identity_mismatch), no code at all (null) answers "code=none"; any other code echoes the
// JSON body.
// The install code switch: /api/setup/info without a code is 403 code_required, like Orbit while the switch is on;
// POST /test/no-code?on=1 switches codes off (the information then comes without a code), ?on=0 back on.
'use strict';
const https = require('https');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const send = (res, code, obj, extra) => {
  const b = JSON.stringify(obj);
  res.writeHead(code, Object.assign({ 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(b) }, extra || {}));
  res.end(b);
};

const pattern = (mod) => {
  const buf = Buffer.alloc(1500000);
  for (let i = 0; i < buf.length; i++) buf[i] = i % mod;
  return buf;
};
const pkg = pattern(251);
const swapped = pattern(241);

const relDir = process.argv[3];
const rel = relDir
  ? {
      signed: fs.readFileSync(path.join(relDir, 'signed.json')),
      sig: fs.readFileSync(path.join(relDir, 'signed.sig'), 'utf8'),
      tampered: fs.readFileSync(path.join(relDir, 'tampered.json')),
      old: fs.readFileSync(path.join(relDir, 'old.json')),
      oldSig: fs.readFileSync(path.join(relDir, 'old.sig'), 'utf8'),
    }
  : null;

let noCode = false;

const setupInfo = (code) => {
  const p = {
    version: '9.9.9',
    sha256: crypto.createHash('sha256').update(pkg).digest('hex'),
    size_bytes: pkg.length,
    filename: 'Orbit-Agent-Installer-9.9.9.zip',
  };
  if (code === 'SIGNED01' || code === 'SWAPPED01') p.release = { json_b64: rel.signed.toString('base64'), sig: rel.sig };
  if (code === 'TAMPERED1') p.release = { json_b64: rel.tampered.toString('base64'), sig: rel.sig };
  if (code === 'OLDREL01') {
    p.version = '0.0.1';
    p.filename = 'Orbit-Agent-Installer-0.0.1.zip';
    p.release = { json_b64: rel.old.toString('base64'), sig: rel.oldSig };
  }
  return {
    orbit: { version: '9.9.9' },
    code_required: true,
    code: { label: 'Test', expires_at: '2030-01-01T00:00:00Z', uses_left: 5 },
    branches: [{ id: 1, name: 'Head office', code: 'HO', rooms: [{ id: 10, name: 'Server room', code: 'SR' }] }],
    defaults: { branch_id: 1, room_id: 10 },
    consent: { version: '2026-09-30', title: 'Test', sections: [], text: ['Test'], agree: 'I agree.' },
    limits: { alias: 64 },
    package: p,
  };
};

const srv = https.createServer({ pfx: fs.readFileSync(process.argv[2]), passphrase: 'orbit-test', minVersion: 'TLSv1.2' }, (req, res) => {
  const url = new URL(req.url, 'https://orbit');
  const code = url.searchParams.get('code');
  if (req.url === '/api/health') {
    return send(res, 200, { status: 'ok', version: '9.9.9', sni: req.socket.servername || null, host: req.headers.host, tls: req.socket.getProtocol() });
  }
  if (url.pathname === '/test/no-code' && req.method === 'POST') {
    noCode = url.searchParams.get('on') === '1';
    return send(res, 200, { no_code: noCode });
  }
  if (url.pathname === '/api/setup/info' && !code) {
    if (!noCode || !rel) return send(res, 403, { detail: 'Orbit Setup needs an install code.', code: 'code_required' });
    return send(res, 200, Object.assign(setupInfo('SIGNED01'), { code: null, code_required: false }));
  }
  if (url.pathname === '/api/setup/info' && rel && ['SIGNED01', 'UNSIGNED1', 'TAMPERED1', 'SWAPPED01', 'OLDREL01'].includes(code)) {
    return send(res, 200, setupInfo(code));
  }
  if (req.url.startsWith('/api/setup/package')) {
    // No Content-Length: chunked, like an answer passed on by a proxy.
    res.writeHead(200, { 'Content-Type': 'application/zip' });
    const buf = code === 'SWAPPED01' ? swapped : pkg;
    let off = 0;
    const w = () => {
      while (off < buf.length) {
        const c = buf.subarray(off, off + 65536);
        off += c.length;
        if (!res.write(c)) return res.once('drain', w);
      }
      res.end();
    };
    return w();
  }
  if (req.url === '/api/setup/enroll' && req.method === 'POST') {
    let d = '';
    req.setEncoding('utf8');
    req.on('data', (c) => { d += c; });
    req.on('end', () => {
      const got = JSON.parse(d);
      const auth = req.headers.authorization || '';
      if (got.code === null) return send(res, 200, { state: 'waiting', message: 'code=none' });
      if (got.code === 'IDCHECK1') return send(res, 200, { state: 'waiting', message: 'auth=' + auth });
      if (got.code === 'MISMATCH1') {
        return send(res, 403, {
          detail: "This PC's Orbit identity does not match the one Orbit already has for it. A super admin can reset it.",
          code: 'agent_identity_mismatch',
        });
      }
      return send(res, 200, { ok: true, got, ctype: req.headers['content-type'], auth: auth || null });
    });
    return undefined;
  }
  if (req.url === '/redirect') {
    res.writeHead(302, { Location: 'https://example.invalid/', 'Content-Length': 0 });
    return res.end();
  }
  return send(res, 404, { detail: 'This code is not right', code: 'code_unknown' });
});

srv.listen(0, '127.0.0.1', () => console.log('PORT ' + srv.address().port));
setTimeout(() => process.exit(0), 120000);
