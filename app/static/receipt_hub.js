(() => {
  const panel = document.querySelector('#drop');
  const input = panel.querySelector('input');
  const choose = panel.querySelector('button');
  const rescan = document.querySelector('#rescan');
  const progress = panel.querySelector('progress');
  const status = panel.querySelector('output');
  const errors = document.querySelector('#errors');
  const token = panel.dataset.token;
  for (const form of document.querySelectorAll('article form')) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const select = form.querySelector('select');
      if (select) form.elements.snapshot.value = select.selectedOptions[0].dataset.key || '';
      const save = form.querySelector('button');
      save.disabled = true;
      try {
        const response = await fetch(location.pathname + location.search, {method:'POST', body:new FormData(form)});
        if (!response.ok || !response.redirected) throw Error();
        history.replaceState(null, '', '#results');
        location.reload();
      } catch {
        save.textContent = 'Kontrollera kopplingen och ladda om sidan';
      }
    });
  }
  const summaryKey = 'k4-receipt-result';
  try {
    status.textContent = sessionStorage.getItem(summaryKey) || '';
    sessionStorage.removeItem(summaryKey);
  } catch {}
  for (const select of document.querySelectorAll('select[name=event]')) {
    select.closest('details').addEventListener('toggle', () => {
      const group = document.querySelector('#choices').content.querySelector('optgroup').cloneNode(true);
      const hits = new Set([...select.options].map(option => option.value));
      for (const option of group.querySelectorAll('option')) if (hits.has(option.value)) option.remove();
      if (group.children.length) select.append(group);
    }, {once:true});
  }
  async function post(url, body) {
    body.set('token', token);
    const response = await fetch(url, {method:'POST', body});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || 'Kunde inte behandla filen. Kontrollera inloggningen.');
    return result;
  }
  async function run(items, reread=false) {
    if (!items.length || choose.disabled) return;
    const buttons = document.querySelectorAll('main button');
    buttons.forEach(b => b.disabled = true);
    errors.replaceChildren();
    progress.hidden = false;
    progress.max = items.length;
    progress.value = 0;
    let linked = 0, existing = 0, review = 0, failed = 0;
    const seen = new Set();
    const deliveries = [];
    for (const item of items) {
      status.textContent = 'Läser ' + (progress.value + 1) + ' av ' + items.length + ' · Håll sidan öppen';
      let digest = item.key;
      try {
        if (!digest) {
          if (item.size > 8 * 1024 * 1024) throw Error('Över 8 MB');
          const body = new FormData();
          body.set('action', 'upload');
          body.set('original', item);
          digest = (await post('/underlag', body)).digest;
        }
        if (!digest) throw Error('Filen kunde inte sparas.');
        if (seen.has(digest)) { existing++; continue; }
        seen.add(digest);
        const data = await post('/arkiv/tolka', new URLSearchParams({digest, analyze:'1', central:reread?'0':'1', fx_refresh:reread?'1':'0'}));
        if (data.automatic) linked++;
        else if (data.existing?.length) existing++;
        else {
          review++;
          if (data.retry_delivery) deliveries.push({digest, name:item.name, last:data.retry_last});
        }
      } catch (error) {
        failed++;
        const p = document.createElement('p');
        p.textContent = item.name + ' · ' + (digest ? 'Finns i arkivet. ' : '') + error.message;
        errors.append(p);
      } finally { progress.value++; }
    }
    if (linked && deliveries.length) {
      status.textContent = 'Jämför kompletterande bilder med kopplade underlag';
      deliveries.sort((a,b) => Number(a.last) - Number(b.last));
      for (const {digest, name} of deliveries) {
        try {
          const data = await post('/arkiv/tolka', new URLSearchParams({digest, analyze:'1', central:'1'}));
          if (data.automatic) { linked++; review--; }
          else if (data.existing?.length) { existing++; review--; }
        } catch {
          const p = document.createElement('p');
          p.textContent = name + ' · Kunde inte kontrollera igen. Filen finns kvar i arkivet.';
          errors.append(p);
        }
      }
    }
    const summary = reread ? 'Valutakontroll · Lästa ' + (items.length - failed) + ' · Misslyckade ' + failed :
      'Automatiskt kopplade ' + linked + ' · Att kontrollera ' + review +
      ' · Redan kopplade eller dubbletter ' + existing + ' · Misslyckade ' + failed;
    status.textContent = summary;
    input.value = '';
    if (failed || errors.children.length) {
      const reload = document.createElement('button');
      reload.textContent = 'Visa uppdaterad lista';
      reload.onclick = () => location.reload();
      errors.append(reload);
      buttons.forEach(b => b.disabled = false);
      return;
    }
    try { sessionStorage.setItem(summaryKey, summary); } catch {}
    location.reload();
  }
  choose.onclick = () => input.click();
  input.onchange = () => run([...input.files]);
  panel.ondragover = event => { event.preventDefault(); panel.classList.add('drag'); };
  panel.ondragleave = () => panel.classList.remove('drag');
  panel.ondrop = event => {
    event.preventDefault();
    panel.classList.remove('drag');
    run([...event.dataTransfer.files]);
  };
  const fx = document.querySelector('#fx-scan');
  if (fx) fx.onclick = () => run(fx.dataset.keys.split(',').map(key => ({key, name:'Äldre underlag'})), true);
  if (rescan) rescan.onclick = () => run([...document.querySelectorAll('article[data-key]')].map(row =>
    ({key:row.dataset.key, name:row.querySelector('b').textContent})));
})();
