(() => {
  const panel = document.querySelector('#scan-list')
  if (!panel) return
  const files = [...document.querySelectorAll('[data-scan]')]
  const button = panel.querySelector('button')
  const progress = panel.querySelector('output')
  const token = panel.dataset.token
  let running = false
  button.onclick = async () => {
    if (running) return
    const chosen = files.filter(box => box.checked)
    if (!chosen.length || chosen.length > 20) {
      progress.textContent = 'Markera 1–20 dokument.'
      return
    }
    running = true
    button.disabled = true
    let completed = 0
    for (const box of chosen) {
      const card = box.closest('section')
      const result = card.querySelector('output')
      progress.textContent = 'Läser ' + (completed+1) + ' av ' + chosen.length
      result.textContent = 'Läser…'
      try {
        const response = await fetch('/arkiv/tolka', {method:'POST',
          body:new URLSearchParams({token, digest:box.dataset.scan})})
        const data = await response.json()
        if (!response.ok) throw Error()
        result.textContent = ['Förslag',data.provider, data.count+' rader',...data.years,...data.assets].join(' · ')
        const meta = card.querySelector('[name=provider]').form.elements
        if (!meta.provider.value) meta.provider.value = data.provider
        if (!meta.docyear.value && data.years.length===1) meta.docyear.value = data.years[0]
        if (!meta.docasset.value && data.assets.length===1) meta.docasset.value = data.assets[0]
      } catch {
        result.textContent = 'Tolkningen misslyckades. Kontrollera filen eller läs den separat.'
      }
      completed++
    }
    progress.textContent = 'Klart. Granska förslagen på korten. Inga ändringar sparades.'
    running = false
    button.disabled = false
  }
  panel.querySelector('input').onchange = e => files.forEach((box,i) => { box.checked = i<20 && e.target.checked })
})()
