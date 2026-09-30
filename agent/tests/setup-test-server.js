// Local HTTPS server for agent\tests\Test-SetupBuild.ps1 (loopback only, stops by itself after 2 minutes).
// It serves a test ECDSA chain like Caddy's (root -> intermediate -> leaf "orbit") from a PFX, so Orbit Setup's
// pinned TLS and HTTP client are checked for real without the Orbit server. Usage: node setup-test-server.js <pfx>
'use strict';
const https = require('https');
const fs = require('fs');

const send = (res, code, obj, extra) => {
  const b = JSON.stringify(obj);
  res.writeHead(code, Object.assign({ 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(b) }, extra || {}));
  res.end(b);
};

const srv = https.createServer({ pfx: fs.readFileSync(process.argv[2]), passphrase: 'orbit-test', minVersion: 'TLSv1.2' }, (req, res) => {
  if (req.url === '/api/health') {
    return send(res, 200, { status: 'ok', version: '9.9.9', sni: req.socket.servername || null, host: req.headers.host, tls: req.socket.getProtocol() });
  }
  if (req.url.startsWith('/api/setup/package')) {
    // No Content-Length: chunked, like an answer passed on by a proxy.
    res.writeHead(200, { 'Content-Type': 'application/zip' });
    const buf = Buffer.alloc(1500000);
    for (let i = 0; i < buf.length; i++) buf[i] = i % 251;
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
    req.on('end', () => send(res, 200, { ok: true, got: JSON.parse(d), ctype: req.headers['content-type'] }));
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
