// Display the fields only where applicable. Calendar arithmetic uses the entered Swedish date.
for (const box of document.querySelectorAll('.fx-fields')) {
  const form = box.closest('form')
  const fields = form.elements
  const hint = document.createElement('p')
  hint.className = 'warn'
  box.append(hint)
  function show() {
    const sale = fields.kind.value === 'Sälj'
    const foreign = sale && fields.currency.value !== 'SEK'
    box.hidden = !foreign
    for (const input of box.querySelectorAll('input')) input.disabled = !foreign
    const basis = fields.sale_basis
    if (basis) {
      const visible = sale && (!fields.fee || Number(fields.fee.value.replace(',', '.')) > 0)
      const area = form.querySelector('#sale-basis') || basis.closest('label')
      area.hidden = !visible
      basis.disabled = !visible
      basis.required = visible
    }
    const day = form.dataset.day || fields.stamp?.value.slice(0,10)
    hint.textContent = ''
    fields.verified.required = false
    if (!foreign || !day) return
    const limit = new Date(day + 'T00:00:00Z')
    if (isNaN(limit)) return
    limit.setUTCDate(limit.getUTCDate()+30)
    const deadline = limit.toISOString().slice(0,10)
    const converted = fields.fx_date.value
    fields.fx_date.min = day
    if (converted && converted <= deadline) {
      fields.verified.required = true
      hint.textContent = 'Inom 30 dagar. Ange faktiskt SEK från växlingen.'
    } else if (converted) {
      hint.textContent = 'Efter 30 dagar. Kontrollera valutavinsten separat.'
    } else if (!fields.fx_later.checked) {
      hint.textContent = 'Sista dagen för 30-dagarsregeln är ' + deadline + '.'
    }
  }
  form.addEventListener('change',show)
  form.addEventListener('input',show)
  show()
}
