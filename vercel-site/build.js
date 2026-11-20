const fs = require('fs');
const path = require('path');

const engineUrl = (process.env.ENGINE_URL || '').trim();
const src = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const out = src.replace(/%%ENGINE_URL%%/g, engineUrl);

fs.mkdirSync(path.join(__dirname, 'dist'), { recursive: true });
fs.writeFileSync(path.join(__dirname, 'dist', 'index.html'), out);
fs.copyFileSync(path.join(__dirname, 'sitemap.xml'),  path.join(__dirname, 'dist', 'sitemap.xml'));
fs.copyFileSync(path.join(__dirname, 'robots.txt'),   path.join(__dirname, 'dist', 'robots.txt'));
fs.copyFileSync(path.join(__dirname, 'about.html'),   path.join(__dirname, 'dist', 'about.html'));
console.log(`Built. ENGINE_URL injected: ${engineUrl ? 'yes' : 'NO - empty!'}`);
