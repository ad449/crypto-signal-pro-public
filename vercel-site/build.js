const fs   = require('fs');
const path = require('path');

const engineUrl = (process.env.ENGINE_URL || '').trim();
const src = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const out = src.replace(/%%ENGINE_URL%%/g, engineUrl);

fs.mkdirSync(path.join(__dirname, 'dist'), { recursive: true });

// Main page — inject ENGINE_URL
fs.writeFileSync(path.join(__dirname, 'dist', 'index.html'), out);

// Static pages — copy as-is
const staticPages = [
  'about.html',
  'signals.html',
  'strategy.html',
  'binance-futures.html',
  'how-it-works.html',
  'why-most-traders-lose.html',
  'bitcoin-crash-november-2026.html',
  'sitemap.xml',
  'robots.txt',
];

for (const file of staticPages) {
  const src = path.join(__dirname, file);
  const dst = path.join(__dirname, 'dist', file);
  if (fs.existsSync(src)) {
    fs.copyFileSync(src, dst);
  } else {
    console.warn(`Warning: ${file} not found, skipping`);
  }
}

console.log(`Built. ENGINE_URL injected: ${engineUrl ? 'yes (' + engineUrl.slice(0,30) + '…)' : 'NO — empty!'}`);
console.log(`Pages: ${staticPages.filter(f => fs.existsSync(path.join(__dirname, 'dist', f))).join(', ')}`);
