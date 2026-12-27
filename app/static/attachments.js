document.querySelectorAll('.attachments form').forEach(form => {
  const input = form.elements.original;
  const output = form.querySelector('output');
  const save = form.querySelector('[type=submit]');
  input.addEventListener('change', () => {
    const files = Array.from(input.files);
    const bytes = files.reduce((total, file) => total + file.size, 0);
    const error = files.length > 20 || bytes > 8 * 1024 * 1024
      ? 'Välj högst 20 filer och 8 MB totalt. Dela upp större uppladdningar.'
      : files.some(file => !/\.(jpe?g|png|pdf)$/i.test(file.name))
        ? 'Välj bara JPG, PNG eller PDF.' : '';
    save.disabled = Boolean(error);
    output.classList.toggle('warn', Boolean(error));
    output.textContent = error || files.map(file => file.name).join('\n');
  });
  form.addEventListener('reset', () => {
    output.textContent = '';
    save.disabled = false;
  });
});

// Keep the open transaction when the browser restores the previous page.
document.querySelectorAll('#journal details[id^="affar-"], details.case').forEach(row => {
  row.querySelector('summary').addEventListener('click', () => {
    const url = new URL(location.href);
    const journal = row.id.startsWith('affar-');
    if (!row.open) {
      url.hash = row.id;
      if (journal) url.searchParams.set('post', row.id.slice(6));
    } else if (url.hash === '#' + row.id) {
      url.hash = '';
      if (journal) url.searchParams.delete('post');
    } else return;
    history.replaceState(history.state, '', url);
  });
});
