(() => {
  const panel = document.querySelector('#package')
  const output = document.querySelector('#selected')
  function count() {
    const chosen = Array.from(panel.querySelectorAll('input[name=original]:checked'))
    const size = chosen.reduce((bytes, el) => bytes + Number(el.dataset.size), 0) / 1048576
    const limit = chosen.length > 100 || size > 100
    output.textContent = chosen.length ? chosen.length + ' original valda · ' +
      size.toLocaleString('sv-SE', {maximumFractionDigits:2}) + ' MB' +
      (limit ? ' · Välj högst 100 filer och 100 MB.' : '') : 'Inga original valda'
    output.classList.toggle('loss',limit)
    panel.querySelector('button').disabled = limit
  }
  panel.addEventListener('change',count)
  window.addEventListener('pageshow',count)
  count()
})()
