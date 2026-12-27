(() => {
  const panel = document.querySelector('#analysis');
  const start = panel.querySelector('#scan');
  const stop = panel.querySelector('#stop');
  const output = panel.querySelector('output');
  const queue = panel.dataset.queue.split(',').filter(Boolean);
  let paused = false, done = 0, failed = 0;
  async function run() {
    paused = false;
    if (start) start.hidden = true;
    if (stop) stop.hidden = false;
    while (queue.length && !paused) {
      output.textContent = 'Analyserar dokument · ' + queue.length + ' kvar';
      const digest = queue.shift();
      try {
        const response = await fetch('/arkiv/tolka', {method:'POST',
          body:new URLSearchParams({token:panel.dataset.token,digest,analyze:'1'})});
        if (!response.ok || !(await response.json()).analysis?.role) throw Error();
        done++;
      } catch { failed++; }
    }
    output.textContent = 'Analyserade · ' + done + ' · Misslyckade · ' + failed + ' ';
    if (stop) stop.hidden = true;
    if (queue.length && start) {
      start.hidden = false;
      start.textContent = 'Fortsätt analys';
    }
    const link = document.createElement('a');
    const year = panel.dataset.year || new URLSearchParams(location.search).get('year');
    link.href = start ? location.pathname + location.search :
      '/granskning' + (year ? '?year=' + encodeURIComponent(year) : '');
    if (!start && panel.dataset.event) link.href += '#post-' + panel.dataset.event;
    link.textContent = failed ? 'Visa resultat och försök igen' : 'Visa resultat';
    output.append(link);
  }
  start?.addEventListener('click',run);
  stop?.addEventListener('click',() => { paused = true; });
  if (panel.hasAttribute('data-auto')) { run(); return; }
  const filter = document.querySelector('#focus-only');
  const filterKey = 'review-only-' + new URLSearchParams(location.search).get('year');
  try { filter.checked = sessionStorage.getItem(filterKey) === '1'; } catch {}
  function filterRows() {
    try { sessionStorage.setItem(filterKey, filter.checked ? '1' : '0'); } catch {}
    document.querySelectorAll('details.case').forEach(row => {
      row.hidden = filter.checked && row.dataset.review === '0';
    });
  }
  function reveal() {
    const row = document.getElementById(location.hash.slice(1));
    if (!row?.matches('details[data-gallery]')) return;
    if (row.hidden) { filter.checked = false; filterRows(); }
    row.open = true;
    row.scrollIntoView();
  }
  filter.addEventListener('change',filterRows);
  window.addEventListener('hashchange',reveal);
  filterRows();
  reveal();
})();
