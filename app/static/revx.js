for (const form of document.querySelectorAll("form.decision")) {
  const choice = form.elements.choice;
  function showFields() {
    for (const box of form.querySelectorAll("[data-for]")) {
      box.hidden = !box.dataset.for.split(" ").includes(choice.value);
      for (const input of box.querySelectorAll("input:not([type=radio])")) input.disabled = box.hidden;
    }
  }
  choice.addEventListener("change", showFields);
  showFields();
}
