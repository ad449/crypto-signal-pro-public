#!/usr/bin/env node
/**
 * update-server/server.js
 * Local HTTP server that serves Firefox extension updates.
 * Run: node server.js
 * Firefox will check http://localhost:8731/updates.json for new versions.
 */
const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = 8731;
const BASE = __dirname;

const MIME = {
  '.json': 'application/json',
  '.xpi':  'application/x-xpinstall',
  '.zip':  'application/zip',
};

const server = http.createServer((req, res) => {
  const url = req.url.split('?')[0];
  const filePath = path.join(BASE, url);

  // Security: only serve files inside BASE directory
  if (!filePath.startsWith(BASE)) {
    res.writeHead(403); res.end('Forbidden'); return;
  }

  fs.readFile(filePath, (err, data) => {
    if (err) {
      console.log(`[404] ${url}`);
      res.writeHead(404); res.end('Not found'); return;
    }
    const ext = path.extname(filePath);
    const mime = MIME[ext] || 'application/octet-stream';
    res.writeHead(200, {
      'Content-Type': mime,
      'Content-Length': data.length,
      'Access-Control-Allow-Origin': '*',
    });
    res.end(data);
    console.log(`[200] ${url} (${Math.round(data.length/1024)}KB)`);
  });
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`\n🚀 Update server running at http://localhost:${PORT}`);
  console.log(`   Serving: ${BASE}`);
  console.log(`   updates.json: http://localhost:${PORT}/updates.json`);
  console.log(`   Press Ctrl+C to stop\n`);
});

server.on('error', (e) => {
  if (e.code === 'EADDRINUSE') {
    console.error(`Port ${PORT} already in use. Kill with: kill $(lsof -t -i:${PORT})`);
  } else {
    console.error('Server error:', e);
  }
  process.exit(1);
});
