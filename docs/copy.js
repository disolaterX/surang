for (const box of document.querySelectorAll(".code")) {
  const button = document.createElement("button")
  button.textContent = "Copy"
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(box.querySelector("pre").textContent.trim())
      button.textContent = "Copied"
    } catch {
      getSelection().selectAllChildren(box.querySelector("pre"))
      button.textContent = "Selected"
    }
    setTimeout(() => { button.textContent = "Copy" }, 1600)
  }
  box.append(button)
}
