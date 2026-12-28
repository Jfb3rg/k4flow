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

// Only request visible previews. The amount stays in the browser.
async function previewPurchase(node) {
  const {fx: currency, day, value, booked} = node.dataset
  node.textContent = 'Hämtar dagskurs…'
  try {
    if (!/^\d{1,16}(\.\d{1,2})?$/.test(value)) throw Error()
    const {rate, observed} = await loadRate(currency, day)
    const sek = convert(value, rate)
    const source = 'Riksbanken ' + observed +
      ' · ' + rate.replace('.', ',') + ' SEK per ' + currency +
      (observed !== day ? ' · Senaste tidigare notering' : '')
    if (node.hasAttribute('data-primary')) {
      const amount = document.createElement('strong')
      amount.textContent = '≈ ' + sek + ' kr'
      const note = document.createElement('small')
      note.textContent = source
      note.style.display = 'block'
      node.replaceChildren(amount, note)
      return
    }
    node.textContent = 'Utan växling · ' + sek + ' kr · ' + source
    if (booked && convert(booked, '1') !== sek) {
      node.classList.add('warn')
      node.textContent += ' · Skiljer sig från journalen. Kontrollera faktisk växling.'
    }
  } catch {
    node.classList.add('warn')
    node.textContent = 'Kurs saknas för ' + day + '. Försök igen eller kontrollera faktiskt SEK.'
  }
}

if (document.querySelector('[data-fx]')) {
  const visible = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting) {
      visible.unobserve(entry.target)
      previewPurchase(entry.target)
    }
  })
  document.querySelectorAll('[data-fx]').forEach(node => visible.observe(node))
}
