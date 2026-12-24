(() => {
  const panel = document.querySelector('#column-options')
  const form = panel.closest('form')
  const fields = form.elements
  const inputs = panel.querySelectorAll('[data-column]')
  const box = document.querySelector('#fields')
  const status = document.querySelector('#col-status')
  let version = 0
  let templateKey = ''
  const options = [fields.provider, fields.fixed_currency, fields.fixed_asset, ...inputs]
  document.querySelector('#keep-cols').onclick = () => {
    try {
      if (!templateKey) throw Error()
      localStorage.setItem(templateKey, JSON.stringify(options.map(field => field.value)))
      status.textContent = 'Kolumnmall sparad i webbläsaren.'
    } catch { status.textContent = 'Kunde inte spara mallen.' }
  }
  document.querySelector('#forget-cols').onclick = () => {
    try {
      localStorage.removeItem(templateKey)
      status.textContent = 'Mallen är borttagen. Aktuella val finns kvar tills du läser in filen igen.'
    } catch { status.textContent = 'Kunde inte ta bort mallen.' }
  }
  function invalidate() {
    version++
    box.hidden = true
    for (const input of inputs) input.disabled = true
  }
  async function load() {
    invalidate()
    if (!fields.file.reportValidity()) return
    const id = version
    const sheet = fields.sheet.value
    panel.hidden = false
    status.textContent = 'Läser rubriker…'
    try {
      const response = await fetch('/kolumner', {method:'POST', body:new FormData(form)})
      const data = await response.json()
      if (version !== id) return
      if (data.error) { status.textContent = data.error; return }
      fields.sheet.replaceChildren(...data.sheets.map((s,i) => new Option(s, i)))
      fields.sheet.value = sheet
      for (const input of inputs) {
        input.replaceChildren(new Option('Välj kolumn…',''), ...data.labels.map((h,i) => new Option(h,i)))
        input.value = data.guesses[input.dataset.column] ?? ''
        input.disabled = false
      }
      status.textContent = ''
      const nextKey = 'k4.columns.' + data.signature
      if (templateKey && templateKey !== nextKey) {
        fields.provider.value = 'Tabell'
        fields.fixed_currency.value = fields.fixed_asset.value = ''
      }
      templateKey = nextKey
      try {
        const saved = JSON.parse(localStorage.getItem(templateKey))
        if (Array.isArray(saved) && saved.length === options.length &&
            options.every((f,i) => [...f.options].some(o => o.value === saved[i]))) {
          options.forEach((field,i) => {field.value = saved[i]})
          status.textContent = 'Sparad mall hittad. Kontrollera att kolumnerna stämmer.'
        }
      } catch {}
      box.hidden = false
    } catch {
      if (id === version) status.textContent = 'Rubrikerna kunde inte läsas. Kontrollera filen och ladda om sidan.'
    }
  }
  fields.file.onchange = () => {
    invalidate()
    fields.sheet.value = '0'
    fields.header.value = '1'
    fields.provider.value = 'Tabell'
    fields.fixed_currency.value = fields.fixed_asset.value = ''
    panel.hidden = true
  }
  fields.provider.onchange = () => {
    fields.fixed_asset.value = fields.provider.value === 'Proton Wallet' ? 'BTC' : ''
  }
  fields.sheet.onchange = load
  fields.header.oninput = invalidate
  document.querySelector('#adjust-cols').onclick = load
  document.querySelector('#load-cols').onclick = load
  invalidate()
})()
