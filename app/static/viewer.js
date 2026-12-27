(() => {
  const box = document.querySelector('#viewer');
  if (!box.showModal) return;
  const image = box.querySelector('img');
  const figure = box.querySelector('figure');
  const status = box.querySelector('[role=status]');
  const download = box.querySelector('a');
  const previous = box.querySelector('#prev-page');
  const next = box.querySelector('#next-page');
  const counter = box.querySelector('#page-count');
  const zoom = box.querySelector('#zoom');
  const retry = box.querySelector('#retry');
  const nav = box.querySelector('#file-nav');
  const [back, forward] = nav.querySelectorAll('button');
  let request, url, current, files, index, pages, start;

  function clear() {
    request?.abort();
    image.removeAttribute('src');
    if (url) URL.revokeObjectURL(url);
    url = null;
    image.hidden = zoom.hidden = retry.hidden = true;
    image.classList.remove('large');
    zoom.textContent = 'Förstora';
  }

  function controls() {
    counter.textContent = pages > 1 ? 'Sida ' + current + ' av ' + pages : '';
    previous.hidden = next.hidden = pages <= 1;
    previous.disabled = current <= 1;
    next.disabled = current >= pages;
  }

  async function show(page) {
    clear();
    current = page;
    controls();
    request = new AbortController();
    const {signal} = request;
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
      pages = Number(response.headers.get('X-Page-Count'));
      controls();
      status.hidden = true;
      image.hidden = zoom.hidden = false;
      figure.scrollTo(0, 0);
    } catch {
      if (signal.aborted) return;
      status.textContent = 'Sidan kunde inte visas. Ladda ner originalet eller försök igen.';
      retry.hidden = false;
    }
  }

  function select(i) {
    if (i < 0 || i >= files.length) return;
    index = i;
    const link = files[index];
    box.querySelector('strong').textContent = link.closest('.docs section')?.querySelector('h2')?.textContent || link.textContent;
    download.href = link.href;
    nav.hidden = files.length < 2;
    nav.querySelector('span').textContent = 'Fil ' + (index + 1) + ' av ' + files.length;
    back.disabled = index === 0;
    forward.disabled = index === files.length - 1;
    pages = 1;
    show(1);
  }

  // Load only expanded rows. Keep PDF rendering sequential on small servers.
  const queue = [];
  let loading = false;
  async function thumbnails(row) {
    queue.push(...row.querySelectorAll('img[data-thumb]'));
    if (loading) return;
    loading = true;
    while (queue.length) {
      const img = queue.shift();
      if (!img.dataset.thumb || img.closest('details:not([open])')) continue;
      const src = img.dataset.thumb;
      delete img.dataset.thumb;
      let thumb;
      try {
        let response = await fetch(src);
        if (response.status === 503) {
          await new Promise(resolve => setTimeout(resolve, 2100));
          response = await fetch(src);
        }
        if (response.status === 413) {
          img.src = src.split('?')[0];
        } else {
          if (!response.ok) throw Error();
          thumb = URL.createObjectURL(await response.blob());
          img.src = thumb;
        }
        await img.decode();
        img.hidden = false;
      } catch {
        img.hidden = true;
        img.dataset.thumb = src;
      } finally {
        if (thumb) URL.revokeObjectURL(thumb);
      }
    }
    loading = false;
  }

  document.querySelectorAll('#journal details[id^="affar-"], [data-gallery]').forEach(row => {
    if (row.matches('.docs')) {
      if ('IntersectionObserver' in window) {
        const observer = new IntersectionObserver(entries => {
          for (const entry of entries) if (entry.isIntersecting) {
            observer.unobserve(entry.target);
            thumbnails(entry.target);
          }
        }, {rootMargin:'240px'});
        row.querySelectorAll('.photo').forEach(link => observer.observe(link));
      } else thumbnails(row);
    } else if (row.open) thumbnails(row);
    row.addEventListener('toggle', () => { if (row.open) thumbnails(row); });
    row.querySelectorAll('[data-preview]').forEach(link => {
      link.addEventListener('click', event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        files = [...row.querySelectorAll('[data-preview]')];
        box.showModal();
        select(files.indexOf(link));
      });
    });
  });
  box.querySelector('button').onclick = () => box.close();
  box.addEventListener('close', clear);
  retry.onclick = () => show(current);
  back.onclick = () => select(index - 1);
  forward.onclick = () => select(index + 1);
  previous.onclick = () => show(current - 1);
  next.onclick = () => show(current + 1);
  box.addEventListener('keydown', e => {
    if (image.classList.contains('large')) return;
    if (e.key === 'ArrowLeft') select(index - 1);
    if (e.key === 'ArrowRight') select(index + 1);
  });
  figure.addEventListener('touchstart', e => {
    start = e.touches.length === 1 && !image.classList.contains('large') ? e.touches[0] : null;
  });
  figure.addEventListener('touchcancel', () => { start = null; });
  figure.addEventListener('touchend', e => {
    if (!start) return;
    const dx = e.changedTouches[0].clientX - start.clientX;
    const dy = e.changedTouches[0].clientY - start.clientY;
    start = null;
    if (Math.abs(dx) > Math.max(50, Math.abs(dy) * 1.5)) select(index - Math.sign(dx));
  });
  zoom.onclick = image.onclick = () => {
    zoom.textContent = image.classList.toggle('large') ? 'Förminska' : 'Förstora';
  };
})();
