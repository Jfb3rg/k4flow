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
    const route = form.querySelector('[data-route]')
    if (route) {
      route.hidden = kind !== 'Egen flytt'
      for (const field of route.querySelectorAll('input')) field.disabled = route.hidden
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

// One history request per page, only after opening a recent deposit.
let pandaCheck
for (const box of document.querySelectorAll('[data-panda]')) {
  const panel = box.closest('details')
  async function checkDeposit() {
    if (!panel.open || box.dataset.checked) return
    box.dataset.checked = '1'
    const message = box.querySelector('span')
    message.textContent = 'Kontrollerar uttag från Bitpanda…'
    try {
      const {token, txid, panda: asset} = box.dataset
      pandaCheck ||= fetch('/borskop/kontroll', {
        method: 'POST', body: new URLSearchParams({token, txid, asset})
      }).then(response => response.json())
      const result = await pandaCheck
      const card = result.cards?.[panel.id.slice(5)]
      if (card && !panel.querySelector('[data-classify]').value) {
        box.innerHTML = card
        const classification = panel.querySelector('.classification')
        classification.hidden = true
        const separate = document.createElement('button')
        separate.type = 'button'
        separate.textContent = 'Hantera separat'
        separate.onclick = () => {
          classification.hidden = false
          box.hidden = true
        }
        box.append(separate)
        return
      }
      const warning = result.warnings?.[panel.id.slice(5)]
      message.textContent = warning || result.error || ''
      box.querySelector('form').hidden = !warning
      if (result.unique?.includes(panel.id.slice(5)) && !txid.startsWith('fil-')) {
        const select = panel.querySelector('[data-classify]')
        if (!select.value) {
          select.value = 'move'
          select.dispatchEvent(new Event('change'))
        }
      }
    } catch {
      message.textContent = 'Kunde inte kontrollera Bitpanda.'
    }
  }
  panel.addEventListener('toggle', checkDeposit)
  checkDeposit()
}
