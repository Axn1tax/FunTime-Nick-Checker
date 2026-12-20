const $ = id => document.getElementById(id);
let api, running = false, found = [], seen = new Set(), toastTimer, polling = false;
function toast(message) {
  $("toast").textContent = message;
  $("toast").style.display = "block";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").style.display = "none", 4000);
}
function addFound(nick) {
  if (!nick || seen.has(nick)) return;
  seen.add(nick); found.push(nick);
  const list = $("foundList");
  list.querySelector(".empty")?.remove();
  const chip = document.createElement("button");
  chip.className = "chip"; chip.textContent = nick;
  chip.title = "Скопировать ник";
  chip.onclick = () => copy(nick);
  list.prepend(chip);
}
function addRow(nick, result) {
  $("emptyRow")?.remove();
  const row = document.createElement("tr");
  const name = document.createElement("td"), state = document.createElement("td");
  name.textContent = nick; state.textContent = result;
  if (result === "не найден") state.className = "good";
  row.append(name, state); $("rows").prepend(row);
  while ($("rows").children.length > 200) $("rows").lastChild.remove();
}
async function copy(text) {
  if (!text) return toast("Пока нечего копировать");
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const el = document.createElement("textarea");
    el.value = text; document.body.append(el); el.select();
    const ok = document.execCommand("copy"); el.remove();
    if (!ok) return toast("Не удалось скопировать");
  }
  toast("Скопировано");
}
function setRunning(value) {
  running = value;
  $("start").disabled = value; $("stop").disabled = !value;
  $("badge").classList.toggle("active", value);
  $("badge").innerHTML = value ? "<i></i> Проверка" : "<i></i> Ожидание";
}
async function poll() {
  if (!api || polling) return;
  polling = true;
  try {
    const s = await api.poll();
    for (const e of s.events) {
      if (e.type === "result") {
        addRow(e.nick, e.result);
        if (e.result === "не найден") addFound(e.nick);
      } else if (e.type === "done") {
        if (e.error) toast("Ошибка: " + e.error.slice(0, 170));
        else toast("Проверка завершена");
      }
    }
    setRunning(s.running);
    $("checked").textContent = s.checked;
    $("found").textContent = s.found;
    $("bar").style.width = (s.total ? Math.min(100, 100*s.checked/s.total) : 0) + "%";
    $("status").textContent = s.failure ? s.status + " · " + s.failure.slice(0, 250) : s.status;
  } catch (e) { console.error(e); }
  finally { polling = false; }
}
$("mode").onchange = () => {
  const hints = {
    "Содержит": "Ник содержит введённую фразу подряд.",
    "Все буквы в нике": "Каждая введённая буква должна встречаться в нике.",
    "Шаблон": "? заменяет один символ. Длина берётся из шаблона."
  };
  $("hint").textContent = hints[$("mode").value];
  $("length").disabled = $("mode").value === "Шаблон";
};
$("start").onclick = async () => {
  if (!api) return toast("Интерфейс ещё загружается");
  try {
    const r = await api.start($("mode").value, $("query").value, $("length").value, $("limit").value);
    if (r.error) return toast(r.error);
    $("rows").replaceChildren();
    setRunning(true); await poll();
  } catch (e) { toast("Не удалось запустить поиск"); }
};
$("stop").onclick = async () => { if (api) await api.stop(); };
$("copy").onclick = () => copy(found.join("\n"));
$("save").onclick = async () => {
  if (!found.length) return toast("Пока нечего сохранять");
  if (api && await api.export(found.join("\n") + "\n")) toast("Список сохранён");
};
window.addEventListener("pywebviewready", async () => {
  api = window.pywebview.api;
  try { for (const nick of await api.history()) addFound(nick); } catch {}
  await poll();
  setInterval(poll, 500);
});
