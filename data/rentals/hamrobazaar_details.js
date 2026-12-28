// Hamrobazaar rental detail pages: posted time, price, listing type, size, whether parking is
// mentioned, and the known place names found in the text (names.json). The seller's name, phone
// number and the description itself are never written out.
// Usage: node hamrobazaar_details.js <urls.txt> <places.json> <out.jsonl>
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const [urlFile, placeFile, outFile] = process.argv.slice(2);
  const urls = fs.readFileSync(urlFile, 'utf8').trim().split('\n').filter(Boolean);
  const places = JSON.parse(fs.readFileSync(placeFile, 'utf8'));
  const out = fs.createWriteStream(outFile);
  const b = await chromium.launch({ executablePath: process.env.EXE });
  const p = await b.newPage({ userAgent: 'Mozilla/5.0 (research crawler; contact via github.com/biggyatz)' });
  for (const url of urls) {
    try {
      await p.goto(url, { waitUntil: 'networkidle', timeout: 45000 });
      await p.waitForTimeout(1000);
      const L = (await p.evaluate(() => document.body.innerText)).split('\n').map(s => s.trim()).filter(Boolean);
      const at = k => { const i = L.indexOf(k); return i >= 0 ? L[i + 1] : null; };
      const hi = L.findIndex(x => /^HB-[0-9A-F]+$/i.test(x));
      const title = hi > 0 ? L[hi - 1] : '';
      const ai = L.indexOf('About this listing'), si = L.indexOf('Specifications');
      const blob = title + ' ' + (ai >= 0 ? L.slice(ai + 1, si > ai ? si : ai + 8).join(' ') : '');
      const words = ' ' + blob.toLowerCase().replace(/[^a-z]+/g, ' ') + ' ';
      const found = places.filter(n => words.includes(' ' + n + ' ')).sort((x, y) => y.length - x.length);
      out.write(JSON.stringify({ url, posted: L.find(s => /^Posted /.test(s)) || null, type: at('Type'),
        sqft: (blob.match(/([\d,]{3,7}(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sq\.?\s*feet|square\s*f(?:ee|oo)t)/i) || [])[1] || null,
        land: (blob.match(/(\d+(?:\.\d+)?\s*(?:ropani|aana|ana|anna|kattha|dhur)\b)/i) || [])[1] || null,
        parking: /parking/i.test(blob), place: found[0] || null, scraped: new Date().toISOString() }) + '\n');
    } catch (e) { console.error('ERR', url, e.message); }
    await p.waitForTimeout(1500);
  }
  out.end(); await b.close();
})();
