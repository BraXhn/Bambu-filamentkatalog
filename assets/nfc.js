// Spolar: skriv spolens adress till en egen NFC-tagg (Chrome på Android). När taggen läses med telefonen
// öppnas spolen direkt, även på iPhone, som läser NFC-länkar utan app.
(function () {
  if (!('NDEFReader' in window)) return;
  document.querySelectorAll('.nfc-write').forEach(b => {
    b.hidden = false;
    b.addEventListener('click', async () => {
      const text = b.textContent;
      b.disabled = true;
      b.textContent = 'Håll telefonen mot taggen…';
      try {
        await new NDEFReader().write({ records: [{ recordType: 'url', data: location.origin + '/spolar#s' + b.dataset.id }] },
          { signal: AbortSignal.timeout(30000) });
        b.textContent = 'Taggen är skriven';
      } catch {
        b.textContent = 'Kunde inte skriva taggen';
      }
      setTimeout(() => { b.textContent = text; b.disabled = false; }, 4000);
    });
  });
})();
