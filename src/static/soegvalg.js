/* Søgbar dropdown: <select class="soeg"> får et tekstfelt, hvor man skriver fx "t-sh" og ser kun de
   valg, der passer. Selve <select> bliver liggende skjult og sendes med formularen som før.
   Sæt man select.value fra kode, skal man sende et 'change'-event, så teksten følger med. */
(() => {
  const norm = s => (s || '').toLowerCase().normalize('NFKD').replace(/[^a-z0-9æøå]/g, '');
  const lav = sel => {
    if (sel.dataset.soeg) return; sel.dataset.soeg = '1';
    const boks = document.createElement('div'); boks.className = 'soegvalg';
    const inp = document.createElement('input'); inp.type = 'text'; inp.autocomplete = 'off'; inp.spellcheck = false;
    inp.placeholder = (sel.options[0] && !sel.options[0].value) ? sel.options[0].text : 'Søg ...';
    const liste = document.createElement('ul'); liste.hidden = true;
    sel.parentNode.insertBefore(boks, sel); boks.append(inp, liste, sel); sel.hidden = true; sel.tabIndex = -1;
    let aktiv = -1, vist = [];
    const tekst = () => { const o = sel.options[sel.selectedIndex]; inp.value = o && o.value ? o.text : ''; };
    const tegn = q => {
      const n = norm(q);
      vist = [...sel.options].filter(o => !n || norm(o.text).includes(n));
      vist.sort((a, b) => (norm(b.text).startsWith(n) ? 1 : 0) - (norm(a.text).startsWith(n) ? 1 : 0));
      liste.innerHTML = '';
      vist.forEach((o, i) => { const li = document.createElement('li'); li.textContent = o.text || '(ingen)';
        if (!o.value) li.className = 'tom'; if (o.value === sel.value) li.classList.add('valgt');
        li.addEventListener('mousedown', e => { e.preventDefault(); vaelg(o); }); liste.append(li); });
      if (!vist.length) { const li = document.createElement('li'); li.className = 'tom'; li.textContent = 'Ingen match'; liste.append(li); }
      aktiv = vist.length && n ? 0 : -1; marker(); liste.hidden = false;
    };
    const marker = () => [...liste.children].forEach((li, i) => { li.classList.toggle('aktiv', i === aktiv); if (i === aktiv) li.scrollIntoView({block: 'nearest'}); });
    const vaelg = o => { sel.value = o.value; sel.dispatchEvent(new Event('change', {bubbles: true})); tekst(); liste.hidden = true; };
    inp.addEventListener('focus', () => { inp.select(); tegn(''); });
    inp.addEventListener('input', () => tegn(inp.value));
    inp.addEventListener('blur', () => { liste.hidden = true; if (!inp.value.trim() && sel.options[0] && !sel.options[0].value) { if (sel.value) { sel.value = ''; sel.dispatchEvent(new Event('change', {bubbles: true})); } } tekst(); });
    inp.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') { e.preventDefault(); if (liste.hidden) tegn(''); aktiv = Math.min(aktiv + 1, vist.length - 1); marker(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); aktiv = Math.max(aktiv - 1, 0); marker(); }
      else if (e.key === 'Enter') { if (!liste.hidden && vist[aktiv]) { e.preventDefault(); vaelg(vist[aktiv]); } }
      else if (e.key === 'Escape') { liste.hidden = true; tekst(); }
      else if (e.key === 'Tab' && !liste.hidden && vist[aktiv] && inp.value.trim()) vaelg(vist[aktiv]);
    });
    sel.addEventListener('change', tekst);
    const laas = () => { inp.disabled = sel.matches(':disabled'); };
    laas(); tekst();
  };
  const alle = (rod = document) => rod.querySelectorAll('select.soeg').forEach(lav);
  window.soegvalg = alle;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => alle()); else alle();
})();
