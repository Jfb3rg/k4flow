const measure = document.getElementById('measure')
function showChart() {
  for (const chart of document.querySelectorAll('[data-chart]')) {
    chart.hidden = measure.value !== chart.dataset.chart
  }
}
measure.onchange = showChart
showChart()
for (const button of document.querySelectorAll('.column')) {
  button.onclick = () => {
    const chart = button.closest('[data-chart]')
    chart.querySelector('[aria-pressed=true]').setAttribute('aria-pressed', 'false')
    button.setAttribute('aria-pressed', 'true')
    chart.querySelector('output').textContent = button.getAttribute('aria-label')
  }
}
const market = document.getElementById('market')
let expiry, requestId = 0
async function refreshMarket() {
  if (document.hidden) return
  const id = ++requestId
  try {
    const response = await fetch('/marknad', {signal: AbortSignal.timeout(12000)})
    if (!response.ok) throw Error()
    const html = await response.text()
    if (id !== requestId) return
    market.innerHTML = html
    clearTimeout(expiry)
    const ttl = Number(market.querySelector('[data-ttl]').dataset.ttl)
    expiry = setTimeout(() => {
      market.textContent = 'Kursen har gått ut. Väntar på nästa uppdatering.'
    }, ttl * 1000)
  } catch {
    if (id !== requestId) return
    market.textContent = 'Kunde inte hämta marknadsvärdet. Försöker igen om fem minuter.'
  }
}
if (market) {
  refreshMarket()
  setInterval(refreshMarket, 300000)
  document.addEventListener('visibilitychange', refreshMarket)
}
