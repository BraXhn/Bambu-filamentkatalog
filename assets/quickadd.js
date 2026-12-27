// Snabbinmatning: skanna streckkod/QR eller NFC-tagg, eller sök fram färgen, och lägg till spolar.
(function () {
  const $ = s => document.querySelector(s);
  const root = $('.qa');
  if (!root) return;
  const csrf = root.dataset.csrf;
  const hexOk = h => /^#[0-9A-Fa-f]{3,8}$/.test(h);
  let strict = true, catalog = [], pick = null, ctx = {}, stream = null, timer = null, nfcAbort = null, lastCode = '';

  const status = (text) => { $('#qaStatus').textContent = text || ''; };
  const keyOf = d => d.type + '|' + (d.code || d.name);
  const swatch = hex => {
    const hx = (hex || []).map(h => String(h).slice(0, 7)).filter(hexOk);
    return hx.length > 1 ? `linear-gradient(120deg,${hx.join(',')})` : hx[0] || '#ccc';
  };
  const label = d => `${d.type} ${d.name}`;

  fetch('/data.json', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : []).then(d => {
    catalog = d.map(x => ({ key: keyOf(x), type: x.type, name: x.name, code: x.code || '', hex: x.hex || [],
      text: [x.type, x.name, x.code, x.family].join(' ').toLowerCase() }));
    const q = new URLSearchParams(location.search).get('q');
    if (q) handleCode(q);
  }).catch(() => status('Katalogen kunde inte hämtas. Kontrollera anslutningen.'));

  // --- sökning (svenska färgord matchar katalogens engelska namn) ---
  const SV = { svart: 'black', vit: 'white', röd: 'red', blå: 'blue', grön: 'green', gul: 'yellow', grå: 'gr', rosa: 'pink',
    lila: 'purple', brun: 'brown', guld: 'gold', beige: 'beige', genomskinlig: 'clear', transparent: 'clear', turkos: 'turquoise',
    marinblå: 'navy', mörkgrå: 'dark gr', ljusgrå: 'light gr', ljusblå: 'light blue', mörkblå: 'dark blue', mörkgrön: 'dark green', kol: 'charcoal' };
  function search(q) {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean).map(w => [w, w.replace(/a$/, ''), w.replace(/t$/, ''), w.replace(/tt$/, '')].find(x => x in SV) || w);
    const list = $('#qaList');
    list.replaceChildren();
    if (!words.length) return;
    const hits = catalog.filter(d => words.every(w => d.text.includes(w) || (SV[w] && d.text.includes(SV[w])))).slice(0, 30);
    if (!hits.length) {
      const li = document.createElement('li');
      li.className = 'muted';
      li.textContent = 'Inga färger matchar.';
      list.append(li);
      return;
    }
    for (const d of hits) {
      const li = document.createElement('li'), b = document.createElement('button'), sw = document.createElement('span'),
        t = document.createElement('span'), small = document.createElement('small');
      b.type = 'button';
      sw.className = 'swatch-tile small';
      sw.style.background = swatch(d.hex);
      t.textContent = label(d);
      small.textContent = d.code;
      b.append(sw, t, small);
      b.addEventListener('click', () => choose(d));
      li.append(b);
      list.append(li);
    }
  }
  $('#qaSearch').addEventListener('input', e => search(e.target.value));

  // --- vald färg ---
  function choose(d, note) {
    pick = d;
    $('#qaSwatch').style.background = swatch(d.hex);
    $('#qaName').textContent = label(d);
    $('#qaMeta').textContent = d.code ? 'Färgnummer ' + d.code : '';
    const n = note || (ctx.code && ctx.foundKey === d.key ? 'Fel färg? Sök fram rätt färg ovan, så kopplas koden om.'
      : ctx.code ? `Koden ${ctx.code} kopplas till färgen, så känns den igen nästa gång.`
      : ctx.tag ? 'Taggen kopplas till spolen.' : '');
    $('#qaNote').textContent = n;
    $('#qaNote').hidden = !n;
    $('#qaCount').value = '1';
    $('#qaCount').disabled = $('#qaMinus').disabled = $('#qaPlus').disabled = !!ctx.tag;
    $('#qaPick').hidden = false;
    $('#qaList').replaceChildren();
    $('#qaPick').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function reset() {
    pick = null; ctx = {};
    $('#qaPick').hidden = true;
    $('#qaSearch').value = '';
    $('#qaList').replaceChildren();
  }
  const count = () => Math.max(1, Math.min(20, parseInt($('#qaCount').value, 10) || 1));
  $('#qaMinus').addEventListener('click', () => { $('#qaCount').value = String(Math.max(1, count() - 1)); });
  $('#qaPlus').addEventListener('click', () => { $('#qaCount').value = String(Math.min(20, count() + 1)); });
  $('#qaCancel').addEventListener('click', () => { reset(); status(''); });

  $('#qaAdd').addEventListener('click', async () => {
    if (!pick) return;
    const btn = $('#qaAdd'), n = ctx.tag ? 1 : count();
    btn.disabled = true;
    try {
      const body = { key: pick.key, count: n };
      if (ctx.code) body.code = ctx.code;
      if (ctx.tag) body.tag = ctx.tag;
      const r = await fetch('/api/spool', { method: 'PUT', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body) });
      if (r.status === 401) { location.href = '/login?next=/lagg-till'; return; }
      const res = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(res.error || 'Kunde inte spara.');
      const li = document.createElement('li'), a = document.createElement('a');
      a.href = '/spolar#s' + res.ids[0];
      a.textContent = `${n} × ${res.name}`;
      li.append(a);
      if (!res.new) li.append(' (fanns redan)');
      $('#qaDoneList').prepend(li);
      $('#qaDone').hidden = false;
      status(res.new ? `Tillagt: ${n} × ${res.name}.` : `${res.name} finns redan med den taggen.`);
      if (navigator.vibrate) navigator.vibrate(40);
      reset();
    } catch (ex) {
      status(ex.message);
    } finally {
      btn.disabled = false;
    }
  });

  // --- uppslagning av skannad kod eller tagg ---
  async function lookup(params) {
    const r = await fetch('/api/scan?' + new URLSearchParams(params), { credentials: 'same-origin' });
    if (r.status === 401) { location.href = '/login?next=/lagg-till'; return null; }
    return r.ok ? r.json() : null;
  }
  async function handleCode(raw) {
    reset();
    const res = await lookup({ q: raw });
    if (!res) { status('Koden kunde inte slås upp.'); return; }
    const d = res.item && catalog.find(x => x.key === res.item.key);
    if (res.found && d) { ctx = { code: res.code, foundKey: d.key }; status(`Hittade ${label(d)} via ${res.via}.`); choose(d); return; }
    ctx = { code: res.code };
    status(`Okänd kod: ${res.code}. Sök fram färgen nedan, så kopplas koden till den.`);
    $('#qaSearch').focus();
  }
  async function handleTag(serial) {
    reset();
    const res = await lookup({ tag: serial });
    if (!res || !res.tag) { status('Taggens id kunde inte läsas.'); return; }
    if (res.spool) {
      status(`Taggen hör till ${res.spool.name}, ${res.spool.remaining} g kvar.`);
      const d = res.item && catalog.find(x => x.key === res.item.key);
      if (d) choose(d, 'Vill du lägga till en ny spole av samma färg? Den nya spolen kopplas inte till taggen.');
      return;
    }
    ctx = { tag: res.tag };
    status('Ny tagg. Sök fram färgen nedan, så kopplas taggen till spolen.');
    $('#qaSearch').focus();
  }

  // --- kamera ---
  function stopCam() {
    clearInterval(timer); timer = null;
    if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
    $('#qaVideo').hidden = true;
    $('#qaCam').textContent = 'Skanna med kameran';
  }
  function found(code) {
    // Egen avkodare: kräv samma kod två gånger i rad, så att en felläsning inte går igenom.
    if (code !== lastCode) { lastCode = code; if (strict) return; }
    stopCam();
    if (navigator.vibrate) navigator.vibrate(40);
    handleCode(code);
  }
  $('#qaCam').addEventListener('click', async () => {
    if (stream) { stopCam(); status(''); return; }
    lastCode = '';
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment', width: { ideal: 1280 } } });
    } catch {
      status('Kameran kunde inte startas. Tillåt kameran för sidan, eller sök fram färgen nedan.');
      return;
    }
    const v = $('#qaVideo');
    v.srcObject = stream; v.hidden = false;
    await v.play().catch(() => {});
    $('#qaCam').textContent = 'Stäng kameran';
    status('Rikta kameran mot streckkoden eller QR-koden.');
    let det = null;
    if ('BarcodeDetector' in window) {
      try { det = new BarcodeDetector({ formats: ['qr_code', 'ean_13', 'ean_8', 'upc_a', 'code_128', 'code_39', 'data_matrix'] }); } catch { det = null; }
    }
    strict = !det;
    const canvas = document.createElement('canvas'), g = canvas.getContext('2d', { willReadFrequently: true });
    timer = setInterval(async () => {
      if (!stream || v.readyState < 2) return;
      try {
        if (det) {
          const r = await det.detect(v);
          if (r.length) found(r[0].rawValue);
        } else if (window.eanDecode) {
          const w = Math.min(960, v.videoWidth), h = Math.round(v.videoHeight * w / v.videoWidth);
          canvas.width = w; canvas.height = h;
          g.drawImage(v, 0, 0, w, h);
          const code = window.eanDecode(g.getImageData(0, 0, w, h));
          if (code) found(code);
        }
      } catch { /* nästa bild */ }
    }, det ? 300 : 200);
    if (!det) status('Rikta kameran mot streckkoden (EAN). QR-koder kan bara läsas i Chrome på Android.');
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopCam(); });

  // --- NFC (Chrome på Android) ---
  if ('NDEFReader' in window) {
    const b = $('#qaNfc');
    b.hidden = false;
    b.addEventListener('click', async () => {
      if (nfcAbort) { nfcAbort.abort(); nfcAbort = null; b.textContent = 'Läs NFC-tagg'; status(''); return; }
      try {
        const reader = new NDEFReader();
        nfcAbort = new AbortController();
        await reader.scan({ signal: nfcAbort.signal });
        b.textContent = 'Sluta läsa';
        status('Håll telefonen mot taggen.');
        reader.onreading = ev => {
          for (const rec of ev.message.records) {
            try {
              const text = new TextDecoder(rec.encoding || 'utf-8').decode(rec.data);
              if (rec.recordType === 'url' || rec.recordType === 'absolute-url') {
                const u = new URL(text, location.href);
                if (u.origin === location.origin && /^\/spolar$/.test(u.pathname)) { location.href = u.pathname + u.hash; return; }
              } else if (rec.recordType === 'text' && text.trim()) {
                handleCode(text.trim());
                return;
              }
            } catch { /* nästa post */ }
          }
          if (ev.serialNumber) handleTag(ev.serialNumber);
          else status('Taggen saknar id.');
        };
        reader.onreadingerror = () => status('Taggen gick inte att läsa. Bambus egna RFID-taggar är krypterade och kan inte läsas här.');
      } catch {
        nfcAbort = null;
        status('NFC kunde inte startas. Kontrollera att NFC är påslaget och att sidan får använda NFC.');
      }
    });
  }
})();
