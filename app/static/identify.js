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
  const choices = card => [...card.querySelectorAll('.choice:not(.skip) input[type=radio]')]
  const skip = card => card.querySelector('.skip input')
  const bulk = document.querySelector('#skip-empty')
  const selection = document.querySelector('#selection')
  const emptyCards = () => cards.filter(c => c.dataset.empty && !c.querySelector(':checked'))

  function summary() {
    const skipped = cards.filter(c => skip(c).checked).length
    const missing = cards.filter(c => !c.querySelector(':checked')).length
    selection.textContent = `Valda konton · ${cards.length - skipped - missing} · Överhoppade · ${skipped} · Kvar att välja · ${missing}`
    bulk.hidden = !!controller || !emptyCards().length
    for (const card of cards) card.querySelector('.undo').hidden = !skip(card).checked
  }
  bulk.onclick = () => {
    for (const card of emptyCards()) skip(card).checked = true
    summary()
  }
  for (const card of cards) {
    card.querySelector('.undo').onclick = () => {
      skip(card).checked = false
      summary()
    }
  }
  const resume = panel.querySelector('#resume')
  const receiving = panel.querySelector('#receiving')
  const match = panel.querySelector('#match')
  const localResult = panel.querySelector('#local-result')
  const cache = new Map()
  let controller, paused, nextRequest = 0

  function wait(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) return reject(new Error())
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', cancel)
        resolve()
      }, ms)
      function cancel() {
        clearTimeout(timer)
        reject(new Error())
      }
      signal.addEventListener('abort', cancel, {once:true})
    })
  }

  function clearSuggestions() {
    for (const card of cards) {
      delete card.dataset.empty
      card.querySelector('.result').textContent = ''
      for (const radio of choices(card)) {
        if (radio.dataset.suggested) radio.checked = false
        delete radio.dataset.suggested
        radio.closest('label').querySelector('small').textContent = ''
      }
    }
  }

  function controls(busy) {
    receiving.disabled = match.disabled = quick.disabled = deep.disabled = busy || original !== list.value
    bulk.disabled = busy
    list.readOnly = busy
    stop.hidden = progress.hidden = !busy
    resume.hidden = busy || !paused || original !== list.value
    for (const field of form.querySelectorAll('button,fieldset')) field.disabled = busy
    form.elements.confirm_keys.disabled = busy || original !== list.value
  }

  async function check(card, radio, step, signal, label) {
    const key = [card.dataset.index, radio.value, step].join('/')
    if (cache.has(key)) return cache.get(key)
    const body = new URLSearchParams({
      token: form.elements.token.value, addresses: original,
      index: card.dataset.index, purpose: radio.value, step
    })
    for (let attempt = 0; ; attempt++) {
      while (nextRequest > Date.now()) {
        const ms = nextRequest - Date.now()
        if (ms > 600) status.textContent = label + ' · Väntar ' + Math.ceil(ms/1000) + ' s'
        await wait(Math.min(ms, 1000), signal)
      }
      status.textContent = label
      nextRequest = Date.now() + Number(panel.dataset.spacing)
      let response, data
      try {
        response = await fetch(panel.dataset.url, {method: 'POST', body, signal})
        data = await response.json()
      } catch {
        if (signal.aborted) throw new Error()
      }
      if ([403,409].includes(response?.status)) throw new Error('expired')
      if (response?.ok && ['confirmed','pending','empty'].includes(data?.state)) {
        cache.set(key, data.state)
        return data.state
      }
      const reason = data?.error || (response ? 'Fel vid kontrollen (HTTP ' + response.status + ').'
                                              : 'Anslutningen till K4Flow bröts.')
      const delay = Number(response?.headers.get('Retry-After'))
      const seconds = delay > 0 ? delay : (response?.status === 429 ? 10 : 2) * 2 ** attempt
      nextRequest = Date.now() + seconds * 1000
      if (data?.permanent || attempt >= 3 || seconds > 120) throw new Error(reason)
      const retry = reason + ' Nytt försök ' + (attempt + 1) + ' av 3 om '
      while (nextRequest > Date.now()) {
        const ms = nextRequest - Date.now()
        status.textContent = label + ' · ' + retry + Math.ceil(ms/1000) + ' s'
        await wait(Math.min(ms, 1000), signal)
      }
    }
  }

  async function scan(limit, continuing = false) {
    if (controller || list.value !== original) return
    controller = new AbortController()
    const {signal} = controller
    const active = cards.filter(card => !skip(card).checked)
    if (!active.length) {
      controller = null
      status.textContent = 'Alla konton är överhoppade. Ångra ett val för att söka.'
      return
    }
    if (!continuing && limit === 4) cache.clear()
    for (const card of active) delete card.dataset.empty
    paused = null
    controls(true)
    progress.value = 0
    progress.max = active.reduce((n, card) => n + choices(card).length, 0)
    let suggested = 0, currentCard, label
    try {
      for (const [i, card] of cards.entries()) {
        if (skip(card).checked) continue
        const hits = []
        currentCard = card
        const result = card.querySelector('.result')
        result.textContent = 'Kontrollerar konto…'
        for (const radio of choices(card)) {
          if (radio.dataset.suggested) radio.checked = false
          delete radio.dataset.suggested
          radio.closest('label').querySelector('small').textContent = ''
        }
        for (const radio of choices(card)) {
          const note = radio.closest('label').querySelector('small')
          let state = 'empty'
          for (let step = 0; step < limit; step++) {
            label = `Konto ${i+1} av ${cards.length} · BIP${radio.value} · adress ${step+1} av ${limit}`
            const answer = await check(card, radio, step, signal, label)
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
          card.dataset.empty = 'yes'
          result.textContent = limit === 4 ? 'Ingen träff. Prova utökad sökning eller välj själv.'
                                          : 'Ingen träff. Kontrollera första adressen manuellt.'
        }
      }
      status.textContent = `Klart · ${suggested} av ${active.length} konton med entydigt förslag. Inget har sparats.`
    } catch (error) {
      currentCard.querySelector('.result').textContent = 'Kontrollen är inte klar.'
      paused = error.message === 'expired' ? null : limit
      const reason = signal.aborted ? 'Sökningen pausad.' : error.message
      status.textContent = paused ? reason + ' ' + label + '. Fortsätt här utan att ladda om sidan.'
                                  : 'Kontrollera listan igen innan du söker.'
    } finally {
      controller = null
      controls(false)
      summary()
    }
  }

  form.addEventListener('change', e => {
    if (e.target.type === 'radio') {
      localResult.textContent = ''
      for (const radio of choices(e.target.closest('fieldset'))) delete radio.dataset.suggested
      summary()
    }
  })
  list.addEventListener('input', () => {
    paused = null
    localResult.textContent = ''
    cache.clear()
    clearSuggestions()
    controls(false)
    summary()
    status.textContent = 'Kontrollera listan igen innan du söker.'
  })
  receiving.addEventListener('input', () => { localResult.textContent = '' })
  match.onclick = async () => {
    const address = receiving.value.trim()
    if (!/^(1|3|bc1q|bc1p)[a-zA-Z0-9]{13,}$/.test(address)) {
      localResult.textContent = 'Ange en publik BTC-mottagaradress.'
      return
    }
    controls(true)
    stop.hidden = progress.hidden = true
    localResult.textContent = 'Jämför mottagaradresser…'
    try {
      const body = new URLSearchParams({token:form.elements.token.value, addresses:original, receiving:address})
      const response = await fetch(panel.dataset.url, {method:'POST', body})
      if (!response.ok) {
        localResult.textContent = response.status === 400 ? 'Kontrollera BTC-adressen.' : 'Kontrollera listan igen.'
        return
      }
      const {matches} = await response.json()
      if (matches.length !== 1) {
        localResult.textContent = matches.length ? 'Adressen finns på flera konton. Kontrollera listan.'
          : 'Ingen träff bland de första 20 mottagaradresserna. Prova en annan adress.'
        return
      }
      const {index, purpose, position} = matches[0]
      const card = cards.find(c => Number(c.dataset.index) === index)
      const radio = choices(card).find(r => Number(r.value) === purpose)
      const current = card.querySelector(':checked')
      const label = 'Konto ' + (cards.indexOf(card)+1) + ' · BIP' + purpose + ' · mottagaradress ' + (position+1)
      if (current && current !== radio && !current.dataset.suggested) {
        localResult.textContent = label + '. Kontrollera ditt tidigare val.'
        return
      }
      for (const r of choices(card)) delete r.dataset.suggested
      radio.checked = true
      delete card.dataset.empty
      summary()
      card.querySelector('.result').textContent = 'Exakt lokal träff · BIP' + purpose
      localResult.textContent = label + ' matchar. Valet är markerat.'
    } catch {
      localResult.textContent = 'Kunde inte slutföra den lokala kontrollen.'
    } finally {
      controls(false)
    }
  }
  quick.onclick = () => scan(4)
  deep.onclick = () => scan(40)
  resume.onclick = () => scan(paused, true)
  stop.onclick = () => controller?.abort()
  summary()
  panel.hidden = false
  if (panel.dataset.auto === 'yes') scan(4)
})()
