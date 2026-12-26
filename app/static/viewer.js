(() => {
  const box = document.querySelector('#viewer');
  if (!box.showModal) return;
  const image = box.querySelector('img');
  const status = box.querySelector('[role=status]');
  const download = box.querySelector('a');
  const previous = box.querySelector('#prev-page');
  const next = box.querySelector('#next-page');
  const counter = box.querySelector('#page-count');
  const zoom = box.querySelector('#zoom');
  let request, url, current;

  function clear() {
    request?.abort();
    image.removeAttribute('src');
    if (url) URL.revokeObjectURL(url);
    url = null;
    image.hidden = zoom.hidden = true;
    image.classList.remove('large');
    zoom.textContent = 'Förstora';
  }

  async function show(page) {
    clear();
    request = new AbortController();
    const {signal} = request;
    previous.disabled = next.disabled = true;
    status.textContent = 'Läser in…';
    status.hidden = false;
    try {
      const response = await fetch(download.href + '/visa/' + page, {signal});
      if (!response.ok || !response.headers.get('Content-Type')?.startsWith('image/')) throw Error();
      const blob = await response.blob();
      if (signal.aborted) return;
      url = URL.createObjectURL(blob);
      image.src = url;
      await image.decode();
      if (signal.aborted) return;
      const pages = Number(response.headers.get('X-Page-Count'));
      current = page;
      counter.textContent = pages > 1 ? 'Sida ' + page + ' av ' + pages : '';
      previous.hidden = next.hidden = pages <= 1;
      previous.disabled = page <= 1;
      next.disabled = page >= pages;
      status.hidden = true;
      image.hidden = zoom.hidden = false;
      image.parentElement.scrollTo(0, 0);
    } catch {
      if (signal.aborted) return;
      status.textContent = 'Sidan kunde inte visas. Ladda ner originalet eller försök igen.';
      counter.textContent = '';
      previous.hidden = next.hidden = true;
    }
  }

  document.querySelectorAll('#journal [data-preview]').forEach(link => {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      box.querySelector('strong').textContent = link.textContent;
      download.href = link.href;
      previous.hidden = next.hidden = true;
      counter.textContent = '';
      box.showModal();
      show(1);
    });
  });
  box.querySelector('button').onclick = () => box.close();
  box.addEventListener('close', clear);
  previous.onclick = () => show(current - 1);
  next.onclick = () => show(current + 1);
  zoom.onclick = image.onclick = () => {
    zoom.textContent = image.classList.toggle('large') ? 'Förminska' : 'Förstora';
  };
})();
