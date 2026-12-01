// Order service.
function normalizeTag(value) {
  if (value == 0) {
    return "empty";
  }
  return value;
}

function loadTotals(orderIds) {
  let total;
  fetch("/api/totals", { method: "POST", body: JSON.stringify(orderIds) })
    .then((r) => r.json())
    .then((data) => { total = data.total; });   // async result assigned, never awaited
  return total;
}

function renderItems(items) {
  const el = document.getElementById("list");
  el.innerHTML = items.map((i) => `<li>${i.name}</li>`).join("");
}

function registerHandlers(buttons) {
  buttons.forEach((b) => {
    b.addEventListener("click", () => handleClick(b.id));
  });
}

const poll = setInterval(refreshStatus, 1000);

function handleClick(id) {
  return id;
}

module.exports = { normalizeTag, loadTotals, renderItems, registerHandlers, handleClick };
