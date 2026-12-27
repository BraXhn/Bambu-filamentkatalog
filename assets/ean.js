// EAN-13/UPC-A/EAN-8 ur en kamerabild, för webbläsare utan BarcodeDetector (t.ex. Safari på iPhone).
// Läser flera vågräta linjer genom bilden, gör om dem till svart/vitt och tolkar streckbredderna.
(function () {
  const L = ['3211', '2221', '2122', '1411', '1132', '1231', '1114', '1312', '1213', '3112'].map(s => [...s].map(Number));
  const G = L.map(p => [...p].reverse());
  const FIRST = ['LLLLLL', 'LLGLGG', 'LLGGLG', 'LLGGGL', 'LGLLGG', 'LGGLLG', 'LGGGLL', 'LGLGLG', 'LGLGGL', 'LGGLGL'];

  function digit(runs, sets) {
    const sum = runs[0] + runs[1] + runs[2] + runs[3];
    const w = runs.map(r => r * 7 / sum);
    let best = null, bestD = 9;
    for (const [name, pats] of sets) {
      pats.forEach((p, d) => {
        const dist = Math.abs(w[0] - p[0]) + Math.abs(w[1] - p[1]) + Math.abs(w[2] - p[2]) + Math.abs(w[3] - p[3]);
        if (dist < bestD) { bestD = dist; best = [d, name]; }
      });
    }
    return bestD < 1.6 ? best : null;
  }

  function guardOk(runs, unit) {
    return runs.every(r => r > unit * 0.4 && r < unit * 1.9);
  }

  function checksum(digits) {
    let s = 0;
    for (let i = 0; i < digits.length - 1; i++) s += digits[digits.length - 2 - i] * (i % 2 === 0 ? 3 : 1);
    return (10 - s % 10) % 10 === digits[digits.length - 1];
  }

  function tryAt(runs, i, half) {
    const n = 3 + half * 4 + 5 + half * 4 + 3, modules = 3 + half * 7 + 5 + half * 7 + 3;
    if (i + n > runs.length) return null;
    const win = runs.slice(i, i + n), total = win.reduce((a, b) => a + b, 0), unit = total / modules;
    // Tyst zon före och efter (minst ca 3 moduler ljust)
    if (i > 0 && runs[i - 1] < unit * 3) return null;
    if (i + n < runs.length && runs[i + n] < unit * 3) return null;
    if (!guardOk(win.slice(0, 3), unit) || !guardOk(win.slice(3 + half * 4, 8 + half * 4), unit) || !guardOk(win.slice(n - 3), unit)) return null;
    const left = [], parity = [], right = [];
    for (let k = 0; k < half; k++) {
      const r = digit(win.slice(3 + k * 4, 7 + k * 4), half === 6 ? [['L', L], ['G', G]] : [['L', L]]);
      if (!r) return null;
      left.push(r[0]); parity.push(r[1]);
    }
    for (let k = 0; k < half; k++) {
      const o = 8 + half * 4 + k * 4, r = digit(win.slice(o, o + 4), [['R', L]]);
      if (!r) return null;
      right.push(r[0]);
    }
    let digits;
    if (half === 6) {
      const first = FIRST.indexOf(parity.join(''));
      if (first < 0) return null;
      digits = [first, ...left, ...right];
    } else {
      digits = [...left, ...right];
    }
    return checksum(digits) ? digits.join('') : null;
  }

  function decodeRuns(runs) {
    // runs[0] är ljust (före koden); udda index är mörka streck
    for (let i = 1; i < runs.length; i += 2) {
      const r = tryAt(runs, i, 6) || tryAt(runs, i, 4);
      if (r) return r;
    }
    return null;
  }

  function rowRuns(px, width, y) {
    const g = new Float32Array(width);
    let min = 255, max = 0;
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4, v = 0.299 * px[o] + 0.587 * px[o + 1] + 0.114 * px[o + 2];
      g[x] = v; if (v < min) min = v; if (v > max) max = v;
    }
    if (max - min < 40) return null;
    const t = (min + max) / 2, runs = [];
    let dark = false, len = 0;
    for (let x = 0; x < width; x++) {
      const d = g[x] < t;
      if (d === dark) len++; else { runs.push(len); dark = d; len = 1; }
    }
    runs.push(len);
    if (dark) runs.push(0);          // sluta på ljust så att index 0, 2, 4 … alltid är ljust
    return runs;
  }

  window.eanDecode = function (image) {
    const { data, width, height } = image;
    for (const f of [0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82]) {
      const runs = rowRuns(data, width, Math.floor(height * f));
      if (!runs) continue;
      const r = decodeRuns(runs) || decodeRuns([...runs].reverse());
      if (r) return r;
    }
    return null;
  };
})();
