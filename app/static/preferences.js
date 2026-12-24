(() => {
  const root = document.documentElement
  const get = key => {
    try { return localStorage.getItem('k4.' + key) } catch { return null }
  }
  const save = (key, value) => {
    try { localStorage.setItem('k4.' + key, value) }
    catch {
      const notice = document.querySelector('#local-notice')
      if (notice) notice.hidden = false
    }
  }
  function coverScreen(on) {
    if (on) document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close())
    root.toggleAttribute('data-private', on)
  }
  const apply = () => {
    root.dataset.accent = get('accent') || ''
    coverScreen(get('private') === '1')
  }
  apply()
  addEventListener('pageshow', apply)
  addEventListener('storage', apply)
  window.k4prefs = {get,save}
  document.addEventListener('DOMContentLoaded', () => {
    const header = document.querySelector('header')
    if (!header) return
    const hide = document.createElement('button')
    hide.type = 'button'
    hide.className = 'shield'
    hide.textContent = 'Dölj'
    hide.title = 'Integritetsläge · dölj sidan'
    const cover = document.createElement('div')
    cover.id = 'curtain'
    cover.innerHTML = '<img src="/static/ikon.png" width="64" alt="K4Flow"><h1>Integritetsläge</h1><p>Innehållet är dolt på skärmen. Du är fortfarande inloggad.</p><button class="primary">Visa innehåll</button>'
    const reveal = cover.querySelector('button')
    function privacy(on) {
      coverScreen(on)
      save('private', on ? '1' : '0')
      ;(on ? reveal : hide).focus()
    }
    hide.onclick = () => privacy(true)
    reveal.onclick = () => privacy(false)
    header.append(hide)
    const mobile = document.querySelector('.mobilebar')
    const quick = hide.cloneNode(true)
    quick.className = 'quick-hide'
    quick.onclick = hide.onclick
    if (mobile) mobile.append(quick)
    else if ('IntersectionObserver' in window) {
      quick.hidden = true
      document.body.append(quick)
      new IntersectionObserver(([entry]) => { quick.hidden = entry.isIntersecting }).observe(header)
    }
    const full = document.querySelector('#full-privacy')
    if (full) full.onclick = hide.onclick
    document.body.append(cover)
    for (const select of document.querySelectorAll('select[data-pref]')) {
      const key = select.dataset.pref
      select.value = get(key) || ''
      if (select.selectedIndex < 0) select.selectedIndex = 0
      select.onchange = () => {
        save(key, select.value)
        if (key === 'accent') root.dataset.accent = select.value
      }
    }
  })
})()
