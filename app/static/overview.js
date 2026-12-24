const deck = document.getElementById('deck')
const list = document.getElementById('card-list')
const cards = [...deck.children]
const available = cards.filter(card => !card.hidden)
const ids = cards.map(card => card.dataset.card)
const prefs = window.k4prefs
function read(key) {
  try {
    return JSON.parse(prefs.get(key)).filter(id => ids.includes(id))
  } catch { return [] }
}
let order = [...new Set([...read('order'), ...ids])]
const hidden = new Set(read('hidden'))
function layout() {
  list.replaceChildren()
  const ordered = order.map(id => cards[ids.indexOf(id)]).filter(card => available.includes(card))
  ordered.forEach((card, index) => {
    const {card:id, title} = card.dataset
    deck.append(card)
    card.hidden = hidden.has(id)
    const row = document.createElement('div')
    const label = document.createElement('label')
    const box = document.createElement('input')
    box.type = 'checkbox'
    box.checked = !card.hidden
    box.onchange = () => {
      if (box.checked) hidden.delete(id)
      else hidden.add(id)
      card.hidden = !box.checked
      prefs.save('hidden', JSON.stringify([...hidden]))
      if (id === 'market' && box.checked && market) refreshMarket()
    }
    label.append(box, title)
    row.append(label)
    for (const step of [-1,1]) {
      const move = document.createElement('button')
      move.textContent = step < 0 ? '↑' : '↓'
      move.setAttribute('aria-label', 'Flytta ' + title + (step < 0 ? ' upp' : ' ned'))
      const target = ordered[index + step]
      move.disabled = !target
      move.onclick = () => {
        const a = order.indexOf(id)
        const b = order.indexOf(target.dataset.card)
        order[a] = order[b]
        order[b] = id
        prefs.save('order', JSON.stringify(order))
        layout()
        const controls = list.children[index+step].querySelectorAll('button')
        const same = controls[step < 0 ? 0 : 1]
        if (same.disabled) list.children[index+step].querySelector('input').focus()
        else same.focus()
      }
      row.append(move)
    }
    list.append(row)
  })
}
layout()
document.getElementById('reset-layout').onclick = () => {
  order = ids.slice()
  hidden.clear()
  prefs.save('order','[]')
  prefs.save('hidden','[]')
  layout()
  if (market) refreshMarket()
}
function showTarget() {
  const target = document.getElementById(location.hash.slice(1))
  const card = target?.closest('[data-card]')
  if (available.includes(card) && card.hidden) {
    card.hidden = false
    const index = [...deck.children].filter(c => available.includes(c)).indexOf(card)
    list.children[index].querySelector('input').checked = true
  }
  if (target === document.getElementById('personal')) target.open = true
  target?.scrollIntoView()
}
if (location.hash) showTarget()
addEventListener('hashchange', showTarget)

const trends = document.getElementById('trends')
const dialog = document.getElementById('full-chart')
const enlarge = document.getElementById('enlarge')
const placeholder = document.createComment('diagram')
enlarge.onclick = () => {
  if (dialog.open) return dialog.close()
  trends.replaceWith(placeholder)
  dialog.append(trends)
  enlarge.textContent = 'Stäng ×'
  dialog.showModal()
  enlarge.focus()
}
dialog.onclose = () => {
  placeholder.replaceWith(trends)
  enlarge.textContent = 'Helskärm ⤢'
  enlarge.focus()
}
const period = document.getElementById('period')
const measure = document.getElementById('measure')
function filterMonths(chart) {
  const buttons = [...chart.querySelectorAll('.column')]
  if (!buttons.length) return
  const q = period.value.startsWith('q')
  const start = q ? (Number(period.value[1])-1)*3 : Math.max(0, buttons.length-Number(period.value))
  const end = q ? start + 3 : buttons.length
  buttons.forEach((button,i) => {
    button.hidden = i < start || i >= end
  })
  const last = buttons.filter(button => !button.hidden).pop()
  chart.querySelector('.plot').hidden = !last
  if (last) last.click()
  else chart.querySelector('output').textContent = 'Inga avslutade månader i perioden.'
}
async function showChart() {
  for (const chart of document.querySelectorAll('[data-chart]')) {
    chart.hidden = measure.value !== chart.dataset.chart
    if (!chart.hidden) filterMonths(chart)
  }
  const historyPanel = document.querySelector('[data-chart=market]')
  if (measure.value === 'market' && !historyPanel.dataset.loaded) {
    historyPanel.dataset.loaded = '1'
    try {
      const response = await fetch('/historik?year=' + historyPanel.dataset.year)
      if (!response.ok) throw Error()
      historyPanel.innerHTML = await response.text()
      filterMonths(historyPanel)
    } catch {
      delete historyPanel.dataset.loaded
      historyPanel.textContent = 'Kunde inte hämta kurser. Välj diagrammet igen för att försöka på nytt.'
    }
  }
}
measure.onchange = period.onchange = showChart
document.addEventListener('click', event => {
  const button = event.target.closest('.column')
  if (!button) return
  const chart = button.closest('[data-chart]')
  chart.querySelector('[aria-pressed=true]').setAttribute('aria-pressed', 'false')
  button.setAttribute('aria-pressed', 'true')
  chart.querySelector('output').textContent = button.getAttribute('aria-label')
})
showChart()
const market = document.getElementById('market')
let expiry, requestId = 0
async function refreshMarket() {
  if (document.hidden || market.closest("[data-card]").hidden) return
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
