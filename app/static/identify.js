(() => {
  const panel = document.querySelector('#scan')
  const form = document.querySelector('#keys')
  const list = form.elements.addresses
  const original = list.value
  const cards = [...form.querySelectorAll('fieldset')]
  const quick = panel.querySelector('#quick')
  const deep = panel.querySelector('#deep')
  const stop = panel.querySelector('#stop')
  const progress = panel.querySelector('progress')
  const status = panel.querySelector('[role=status]')
  const choices = card => [...card.querySelectorAll('input[type=radio]')]
  let controller

  function clearSuggestions() {
    for (const card of cards) {
      card.querySelector('.result').textContent = ''
      for (const radio of choices(card)) {
        if (radio.dataset.suggested) radio.checked = false
        delete radio.dataset.suggested
        radio.closest('label').querySelector('small').textContent = ''
      }
    }
  }

  function controls(busy) {
    quick.disabled = deep.disabled = busy || original !== list.value
    list.readOnly = busy
    stop.hidden = progress.hidden = !busy
    for (const field of form.querySelectorAll('button,fieldset')) field.disabled = busy
    form.elements.confirm_keys.disabled = busy || original !== list.value
  }

  async function check(card, radio, step, signal) {
    const body = new URLSearchParams({
      token: form.elements.token.value, addresses: original,
      index: card.dataset.index, purpose: radio.value, step
    })
    const response = await fetch(panel.dataset.url, {method: 'POST', body, signal})
    if ([403,409].includes(response.status)) throw new Error('expired')
    if (!response.ok) throw new Error()
    const {state} = await response.json()
    if (!['confirmed','pending','empty'].includes(state)) throw new Error()
    return state
  }

  async function scan(limit) {
    if (controller || list.value !== original) return
    controller = new AbortController()
    const {signal} = controller
    clearSuggestions()
    controls(true)
    progress.value = 0
    progress.max = cards.reduce((n, card) => n + choices(card).length, 0)
    let suggested = 0
    try {
      for (const [i, card] of cards.entries()) {
        const hits = []
        const result = card.querySelector('.result')
        for (const radio of choices(card)) {
          const note = radio.closest('label').querySelector('small')
          let state = 'empty'
          for (let step = 0; step < limit; step++) {
            status.textContent = `Konto ${i+1} av ${cards.length} · BIP${radio.value} · adress ${step+1} av ${limit}`
            const answer = await check(card, radio, step, signal)
            if (answer !== 'empty') state = answer
            if (state === 'confirmed') break
          }
          note.textContent = {confirmed:'Bekräftad historik', pending:'Enbart obekräftad aktivitet',
                              empty:'Ingen träff i sökningen'}[state]
          if (state !== 'empty') hits.push({radio, state})
          progress.value++
        }
        result.className = 'result warn'
        if (hits.length === 1 && hits[0].state === 'confirmed') {
          const radio = hits[0].radio
          const current = card.querySelector(':checked')
          if (current && current !== radio) {
            result.textContent = 'Historiken pekar på BIP' + radio.value + '. Kontrollera ditt tidigare val.'
          } else {
            if (!current) {
              radio.checked = true
              radio.dataset.suggested = 'yes'
            }
            result.textContent = 'Förslag · BIP' + radio.value + ' · kontrollera första adressen'
            result.className = 'result ok'
            suggested++
          }
        } else if (hits.length > 1) {
          result.textContent = 'Flera format har aktivitet. Kontrollera adresserna och välj själv.'
        } else if (hits.length) {
          result.textContent = 'Bara obekräftad aktivitet. Kontrollera adressen manuellt.'
        } else {
          result.textContent = limit === 4 ? 'Ingen träff. Prova utökad sökning eller välj själv.'
                                          : 'Ingen träff. Kontrollera första adressen manuellt.'
        }
      }
      status.textContent = `Klart · ${suggested} av ${cards.length} konton med entydigt förslag. Inget har sparats.`
    } catch (error) {
      status.textContent = signal.aborted ? 'Sökningen avbröts. Inget har sparats.'
        : error.message === 'expired' ? 'Kontrollera listan igen innan du söker.'
        : 'Sökningen blev ofullständig. Kontrollera anslutningen till BTC-noden och försök igen.'
    } finally {
      controller = null
      controls(false)
    }
  }

  form.addEventListener('change', e => {
    if (e.target.type === 'radio') {
      for (const radio of choices(e.target.closest('fieldset'))) delete radio.dataset.suggested
    }
  })
  list.addEventListener('input', () => {
    clearSuggestions()
    controls(false)
    status.textContent = 'Kontrollera listan igen innan du söker.'
  })
  quick.onclick = () => scan(4)
  deep.onclick = () => scan(40)
  stop.onclick = () => controller?.abort()
  panel.hidden = false
  if (panel.dataset.auto === 'yes') scan(4)
})()
