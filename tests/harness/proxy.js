// CONNECT-only proxy with a host allowlist: the one way out of the harness
// container, which sits on an internal network with no route to the LAN or
// the internet. Plain HTTP requests are refused.
'use strict';
const http = require('http');
const net = require('net');

const allow = new Set((process.env.ALLOW_HOSTS || '').split(',').filter(Boolean));

const server = http.createServer((req, res) => {
  console.log(`deny http ${req.method} ${req.url}`);
  res.writeHead(403).end();
});

server.on('connect', (req, client, head) => {
  // A client may reset the socket at any point, a refused one included.
  client.on('error', () => client.destroy());
  const m = /^([A-Za-z0-9.-]+):(\d+)$/.exec(req.url);
  if (!m || m[2] !== '443' || !allow.has(m[1].toLowerCase())) {
    console.log(`deny ${req.url}`);
    client.end('HTTP/1.1 403 Forbidden\r\n\r\n');
    return;
  }
  console.log(`allow ${req.url}`);
  const upstream = net.connect(443, m[1], () => {
    client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
    if (head.length) upstream.write(head);
    upstream.pipe(client);
    client.pipe(upstream);
  });
  upstream.setTimeout(600000, () => upstream.destroy());
  upstream.on('error', () => client.destroy());
  client.on('close', () => upstream.destroy());
});

server.on('clientError', (err, sock) => sock.destroy());

server.listen(3128, () => console.log(`proxy up, allow ${[...allow].join(',')}`));
