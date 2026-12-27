(() => {
  const panel = document.querySelector('#scan-list')
  if (!panel) return
  const files = [...document.querySelectorAll('[data-scan]')]
  const button = panel.querySelector('button')
  const progress = panel.querySelector('output')
  const token = panel.dataset.token
  let running = false
  function suggestions(card, digest, matches, existing) {
    const list = card.querySelector('.matches')
    if (!list) return
    list.replaceChildren()
    if (existing.length) {
      list.textContent = 'Redan kopplat till ' + existing.map(id => '#' + id).join(', ') + '.'
      return
    }
    const label = document.createElement('p')
    label.textContent = matches.length > 1 ? 'Flera möjliga poster. Kontrollera vilken som stämmer.' :
      matches.length ? 'Kontrollera förslaget innan du kopplar kvittot.' : 'Inga nya träffar. Välj en post manuellt vid behov.'
    list.append(label)
    for (const hit of matches) {
      const form = document.createElement('form')
      form.method = 'post'
      const link = document.createElement('a')
      link.href = '/?asset=' + hit.asset + '&year=' + hit.stamp.slice(0,4) + '&post=' + hit.id + '#affar-' + hit.id
      link.textContent = hit.stamp + ' · ' + hit.asset + ' · ' + hit.kind + ' #' + hit.id + ' · ' + hit.sek + ' kr'
      const why = document.createElement('p')
      why.textContent = hit.reason + (hit.verified ? ' Kopplingen kräver ny granskning.' : '')
      for (const [name,value] of Object.entries({token,digest,action:'suggested',event:hit.id,snapshot:hit.snapshot})) {
        const input = document.createElement('input')
        Object.assign(input,{type:'hidden',name,value})
        form.append(input)
      }
      const save = document.createElement('button')
      save.textContent = 'Koppla till ' + link.textContent
      form.append(save)
      form.onsubmit = async event => {
        event.preventDefault()
        const body = new FormData(form)
        body.set('inline','1')
        const buttons = list.querySelectorAll('button')
        buttons.forEach(b => { b.disabled = true })
        try {
          const response = await fetch('/arkiv', {method:'POST', body})
          const result = await response.json()
          if (!response.ok || result.linked !== hit.id) throw Error()
          // Only advance suggestions based on exactly the version we just linked.
          for (const other of document.querySelectorAll('.matches form')) {
            if (other.elements.event.value === String(hit.id) &&
                other.elements.snapshot.value === body.get('snapshot')) {
              other.elements.snapshot.value = result.snapshot
            }
          }
          card.querySelector('.unlinked')?.remove()
          const saved = document.createElement('p')
          saved.append('Kopplat till ', link)
          list.replaceChildren()
          list.after(saved)
        } catch {
          label.textContent = 'Kunde inte bekräfta kopplingen. Uppdatera arkivet och kontrollera posten.'
        }
      }
      list.append(link,why,form)
    }
  }
  async function scan(chosen) {
    if (running) return
    if (!chosen.length || chosen.length > 20) {
      progress.textContent = 'Markera 1–20 dokument.'
      return
    }
    running = true
    panel.parentElement.querySelectorAll("[data-match]").forEach(b => { b.disabled = true })
    button.disabled = true
    let completed = 0
    for (const box of chosen) {
      const card = box.closest('section')
      const result = card.querySelector('output')
      progress.textContent = 'Läser ' + (completed+1) + ' av ' + chosen.length
      result.textContent = 'Läser…'
      card.querySelector('.matches')?.replaceChildren()
      try {
        const response = await fetch('/arkiv/tolka', {method:'POST',
          body:new URLSearchParams({token, analyze:"1", digest:box.dataset.scan})})
        const data = await response.json()
        if (!response.ok) throw Error()
        suggestions(card,box.dataset.scan,data.matches,data.existing)
        result.textContent = ['Förslag',data.provider,data.analysis?.role,data.analysis?.status, data.count+(data.count === 1 ? ' rad' : ' rader'),...data.years,...data.assets].filter(Boolean).join(' · ')
        const meta = card.querySelector('[name=provider]').form.elements
        if (!meta.provider.value && data.provider !== 'Okänd') meta.provider.value = data.provider
        if (!meta.docyear.value && data.years.length===1) meta.docyear.value = data.years[0]
        if (!meta.docasset.value && data.assets.length===1) meta.docasset.value = data.assets[0]
      } catch {
        result.textContent = 'Tolkningen misslyckades. Kontrollera filen eller läs den separat.'
      }
      completed++
    }
    progress.textContent = 'Läsningen är klar. Granska förslagen på korten.'
    running = false
    panel.parentElement.querySelectorAll("[data-match]").forEach(b => { b.disabled = false })
    button.disabled = false
  }
  button.onclick = () => scan(files.filter(box => box.checked))
  for (const box of files) {
    const match = box.closest("section").querySelector("[data-match]")
    if (match) match.onclick = () => scan([box])
  }
  const added = files.filter(box => box.hasAttribute("data-auto"))
  if (added.length) scan(added)
  panel.querySelector('input').onchange = e => files.forEach((box,i) => { box.checked = i<20 && e.target.checked })
})()
