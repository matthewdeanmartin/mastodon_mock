const copy = document.querySelector(".command button");
copy.addEventListener("click", async () => {
  const command = document.querySelector(".command code");
  try {
    await navigator.clipboard.writeText(command.textContent);
    copy.textContent = "Copied!";
  } catch {
    window.getSelection().selectAllChildren(command);
    copy.textContent = "Selected";
  }
  setTimeout(() => {
    copy.textContent = "Copy";
  }, 2000);
});

const preview = document.querySelector(".screen");
const views = document.querySelectorAll("[data-view]");
views.forEach((button) =>
  button.addEventListener("click", () => {
    views.forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
    const image = preview.querySelector("img");
    image.src = preview.href = "_product/" + button.dataset.view + ".png";
    image.alt = "Mock Console " + button.dataset.view + " screen";
  }),
);
