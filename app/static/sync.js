(() => {
  const panel = document.querySelector('#sync')
  const byId = id => document.getElementById(id)
  async function refresh() {
    let delay = 8000
    try {
      if (document.hidden) return
      const response = await fetch('/synk/' + panel.dataset.asset, {cache:'no-store'})
      if (!response.ok) throw Error()
      const data = await response.json()
      if (data.running) delay = 2000
      byId('running').textContent = data.running
      byId('feedback').textContent = data.message
      byId('cache').hidden = !data.cached
      byId('pending-count').textContent = data.pending.length
      byId('pending').replaceChildren(...data.pending.map(tx => {
        const p = document.createElement('p')
        const code = document.createElement('code')
        code.textContent = tx
        p.append(code)
        return p
      }))
      for (const field of document.querySelectorAll('[data-account]')) {
        const status = data.accounts[field.dataset.account] || {}
        field.textContent = (status.paused ? 'Pausad' : status.queued ? 'Köad' : 'Aktiv') +
          (status.last ? ' · Senast ' + status.last : ' · Inväntar synk') +
          (status.used === 0 ? ' · Ingen aktivitet hittad' : '')
      }
    } catch {
      byId('running').textContent = 'Kunde inte uppdatera status. Kontrollera anslutningen eller logga in igen.'
    } finally { setTimeout(refresh, delay) }
  }
  setTimeout(refresh, 1200)
})()
