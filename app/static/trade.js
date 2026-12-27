// Only the currency and Stockholm date leave the browser for a preview.
const rates = new Map()
function loadRate(currency, day) {
  const url = '/kurs?' + new URLSearchParams({currency, day})
  if (!rates.has(url)) {
    const pending = fetch(url).then(async response => {
      if (!response.ok) throw Error()
      return response.json()
    }).catch(error => {
      rates.delete(url)
      throw error
    })
    rates.set(url, pending)
  }
  return rates.get(url)
}

// Multiply minor units by a decimal rate and round half up, as in the journal.
function convert(value, rate) {
  const [whole, fraction=''] = value.split('.')
  const cents = BigInt(whole + fraction.padEnd(2, '0'))
  const decimals = (rate.split('.')[1] || '').length
  const factor = 10n ** BigInt(decimals)
  const total = (cents * BigInt(rate.replace('.', '')) + factor / 2n) / factor
  return (total / 100n).toLocaleString('sv-SE') + ',' + String(total % 100n).padStart(2, '0')
}

for (const form of document.querySelectorAll('form.trade')) {
  const fields = form.elements
  const output = form.querySelector('output')
  const panel = form.closest('details')
  let timer, revision = 0
  function update() {
    clearTimeout(timer)
    const current = ++revision
    const kind = fields.kind.value
    const trade = kind === 'Köp' || kind === 'Sälj'
    const feeOnly = kind === 'Avgift' || kind === 'Egen flytt'
    if (fields.cash_charge) {
      fields.cash_charge.closest('details').hidden = !trade
      fields.cash_charge.disabled = !trade
    }
    if (fields.stamp) {
      for (const field of [fields.original, fields.units]) {
        field.closest('label').hidden = field.disabled = feeOnly
      }
      fields.currency.closest('label').hidden = !trade
      if (!trade) fields.currency.value = 'SEK'
      for (const field of [fields.fee, fields.fee_value]) {
        field.closest('label').hidden = field.disabled = !feeOnly && kind !== 'Sälj'
      }
    }
    const currency = fields.currency.value
    output.hidden = true
    if (!fields.verified) return
    const foreign = trade && currency !== 'SEK'
    fields.verified.closest('label').hidden = fields.verified.disabled = !foreign
    if (!foreign || !panel.open) return
    const day = form.dataset.day || fields.stamp.value.slice(0, 10)
    const value = fields.original.value.trim().replace(',', '.')
    if (!day || !/^\d{1,12}(\.\d{1,2})?$/.test(value)) return
    output.hidden = false
    if (fields.verified.value.trim()) {
      output.textContent = 'Ditt faktiska SEK-belopp används i stället för dagskursen.'
      return
    }
    output.textContent = 'Hämtar kurs…'
    timer = setTimeout(async () => {
      try {
        const {rate, observed} = await loadRate(currency, day)
        if (revision !== current) return
        output.textContent = convert(value, rate) + ' kr · 1 ' + currency + ' = ' +
          rate.replace('.', ',') + ' SEK · Riksbanken ' + observed
      } catch {
        if (revision === current) output.textContent = 'Kurs saknas. Ange faktiskt SEK eller försök igen.'
      }
    }, 350)
  }
  form.addEventListener('input', update)
  form.addEventListener('change', update)
  panel.addEventListener('toggle', update)
  update()
}

for (const select of document.querySelectorAll('select[data-classify]')) {
  const panel = select.closest('details')
  function showAction() {
    for (const section of panel.querySelectorAll('[data-action]')) {
      section.hidden = section.dataset.action !== select.value
    }
  }
  select.addEventListener('change', showAction)
  showAction()
}

// A review link opens the exact inbox item, including its collapsed parent.
function openInboxItem() {
  if (!/^#(post-[a-f0-9]{64}|affar-[0-9]+|excel-import)$/.test(location.hash)) return
  const item = document.getElementById(location.hash.slice(1))
  if (!item) return
  for (let parent = item.parentElement.closest('details'); parent; parent = parent.parentElement.closest('details')) {
    parent.open = true
  }
  item.open = true
  item.scrollIntoView()
}
window.addEventListener('hashchange', openInboxItem)
openInboxItem()
