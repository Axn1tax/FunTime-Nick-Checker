import itertools
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from pathlib import Path
import bot

os.chdir(Path(__file__).resolve().parent)
BG = "#f4f6fa"
FG = "#202c40"
MUTED = "#65738a"
ACCENT = "#3569d4"
LOOKALIKE = str.maketrans("СсТРАХхКМЕОВН", "CcTPAXxKMEOBH")


def candidates(mode, text, length):
    if mode == "Шаблон":
        pools = [bot.CHARS if ch == "?" else ch for ch in text]
        for parts in itertools.product(*pools):
            nick = "".join(parts)
            if bot._valid(nick):
                yield nick
    elif mode == "Из набора букв":
        alphabet = "".join(dict.fromkeys(text))
        for parts in itertools.product(alphabet, repeat=length):
            nick = "".join(parts)
            if bot._valid(nick):
                yield nick
    elif mode == "Содержит":
        for pos in range(length - len(text) + 1):
            right = length - len(text) - pos
            if (pos == 0 and text.startswith("_")) or (right == 0 and text.endswith("_")):
                continue
            for left_part in itertools.product(bot.CHARS, repeat=pos):
                if left_part and left_part[0] == "_": continue
                for right_part in itertools.product(bot.CHARS, repeat=right):
                    nick = "".join(left_part) + text + "".join(right_part)
                    if bot._valid(nick) and nick.find(text) == pos:
                        yield nick
    else:
        required = set(text)
        def walk(prefix, missing):
            remaining = length - len(prefix)
            if not remaining:
                if not missing and bot._valid(prefix):
                    yield prefix
                return
            choices = sorted(missing) if len(missing) == remaining else bot.CHARS
            for ch in choices:
                if ch == "_" and len(prefix) in (0, length - 1):
                    continue
                yield from walk(prefix + ch, missing - {ch})
        yield from walk("", required)


class GuiState(bot.State):
    def __init__(self, total, events):
        super().__init__(total)
        self.events = events
    def add_result(self, nick, result):
        super().add_result(nick, result)
        self.events.put(("result", (nick, result)))
    def save_progress(self):
        pass
    def save_free(self, nick):
        with self._file_lock:
            with Path("free_nicks.txt").open("a", encoding="utf-8") as f:
                f.write(nick + "\n")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FunTime • Поиск ников")
        self.geometry("760x690")
        self.minsize(630, 490)
        self.configure(bg=BG)
        self.events = queue.Queue()
        self.state = None
        self.running = False
        self.results = []
        self.seen = set()
        self.file_position = 0
        self.last_file_check = 0
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=BG, foreground=FG)
        style.configure("Card.TFrame", background="white")
        style.configure("Card.TLabel", background="white")
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 21))
        style.configure("Accent.TButton", background=ACCENT, foreground="white", padding=(18, 9))
        style.map("Accent.TButton", background=[("active", "#2858bb"), ("disabled", "#a9b8d5")])
        style.configure("TButton", padding=(12, 8))
        style.configure("Treeview", rowheight=27, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=("Segoe UI Semibold", 10))
        outer = ttk.Frame(self, padding=22)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Поиск ников", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="FunTime  /  Проверка игроков", style="Muted.TLabel").pack(anchor="w", pady=(1, 16))
        card = ttk.Frame(outer, style="Card.TFrame", padding=16)
        card.pack(fill="x")
        card.columnconfigure(1, weight=1)
        self.mode = tk.StringVar(value="Из набора букв")
        self.text = tk.StringVar(value="CTPAX")
        self.length = tk.StringVar(value="6")
        self.limit = tk.StringVar(value="100")
        self.hint = tk.StringVar()
        for row, label in enumerate(["Режим", "Буквы / шаблон", "Длина", "Лимит проверок"]):
            ttk.Label(card, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 20), pady=4)
        mode = ttk.Combobox(card, textvariable=self.mode, values=["Из набора букв", "Содержит", "Все буквы в нике", "Шаблон"], state="readonly")
        mode.grid(row=0, column=1, sticky="ew", pady=4)
        mode.bind("<<ComboboxSelected>>", self.update_hint)
        ttk.Entry(card, textvariable=self.text).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Spinbox(card, from_=2, to=16, textvariable=self.length, width=8).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Spinbox(card, from_=1, to=100000, textvariable=self.limit, width=10).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Label(outer, textvariable=self.hint, style="Muted.TLabel", wraplength=670).pack(anchor="w", pady=(8, 10))
        self.update_hint()
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(0, 12))
        self.start_btn = ttk.Button(bar, text="Запустить", style="Accent.TButton", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Остановить", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=8)
        ttk.Button(bar, text="Сохранить список", command=self.export).pack(side="right")
        self.status = tk.StringVar(value="Готов к запуску")
        ttk.Label(outer, textvariable=self.status, style="Muted.TLabel", wraplength=670).pack(anchor="w")
        self.progress = ttk.Progressbar(outer, mode="determinate")
        self.progress.pack(fill="x", pady=(6, 12))
        found = ttk.Frame(outer, style="Card.TFrame", padding=12)
        found.pack(fill="x", pady=(0, 12))
        found_head = ttk.Frame(found, style="Card.TFrame")
        found_head.pack(fill="x")
        self.found_title = tk.StringVar(value="Не найдено на FunTime · 0")
        ttk.Label(found_head, textvariable=self.found_title, style="Card.TLabel",
                  font=("Segoe UI Semibold", 11)).pack(side="left")
        ttk.Button(found_head, text="Копировать всё", command=self.copy_all).pack(side="right")
        self.found_list = tk.Listbox(found, height=5, bg="white", fg=FG,
            selectbackground=ACCENT, selectforeground="white", relief="flat",
            highlightthickness=1, highlightbackground="#dce2ed", font=("Consolas", 11))
        self.found_list.pack(fill="x", pady=(8, 0))
        self.found_list.bind("<Double-Button-1>", self.copy_selected)
        frame = ttk.Frame(outer)
        frame.pack(fill="both", expand=True)
        self.table = ttk.Treeview(frame, columns=("nick", "result"), show="headings", height=5)
        self.table.heading("nick", text="Ник")
        self.table.heading("result", text="Результат")
        self.table.column("nick", width=250)
        self.table.column("result", width=150)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(150, self.poll)

    def update_hint(self, *_):
        hints = {
            "Из набора букв": "Длина 2 и CTPAX дадут CC, CT, CP… Повторы разрешены.",
            "Содержит": "Ник содержит введённую фразу подряд.",
            "Все буквы в нике": "Все указанные буквы должны присутствовать. Длина не меньше числа разных букв.",
            "Шаблон": "Знак ? заменяет один символ. Длина берётся из шаблона.",
        }
        self.hint.set(hints.get(self.mode.get(), ""))

    def start(self):
        if self.running: return
        try:
            mode = self.mode.get()
            text = self.text.get().strip().translate(LOOKALIKE).lower()
            length, limit = int(self.length.get()), int(self.limit.get())
            if not 1 <= limit <= 100000: raise ValueError("Лимит должен быть от 1 до 100000.")
            if not text or any(c not in bot.CHARS + ("?" if mode == "Шаблон" else "") for c in text):
                raise ValueError("Используйте латиницу, цифры и _. В шаблоне доступен ?.")
            if mode == "Шаблон": length = len(text)
            if not 2 <= length <= 16: raise ValueError("Длина ника должна быть от 2 до 16.")
            if mode == "Содержит" and len(text) > length:
                raise ValueError("Фраза длиннее ника. Выберите «Из набора букв» для коротких ников.")
            if mode == "Все буквы в нике" and len(set(text)) > length:
                raise ValueError("Для всех букв нужна большая длина. Или выберите «Из набора букв».")
            if mode == "Содержит" and len(text) == length:
                gen = iter([text] if bot._valid(text) else [])
            else:
                gen = candidates(mode, text, length)
            first = next(gen, None)
            if first is None: raise ValueError("Нет допустимых комбинаций.")
            gen = itertools.chain([first], gen)
        except ValueError as e:
            messagebox.showwarning("Настройки", str(e)); return
        self.table.delete(*self.table.get_children())
        self.state = GuiState(limit, self.events)
        self.running = True
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.progress.configure(value=0, maximum=limit)
        self.status.set("Запуск браузера…")
        threading.Thread(target=self.run, args=(self.state, gen, limit), daemon=True).start()

    def run(self, state, gen, limit):
        q = queue.Queue(maxsize=1)
        def feed():
            try:
                for nick in itertools.islice(gen, limit):
                    while not state.stopped:
                        try: q.put(nick, timeout=0.2); break
                        except queue.Full: pass
                    if state.stopped: break
            finally: state.done = True
        threading.Thread(target=feed, daemon=True).start()
        try:
            bot.worker(0, q, state)
        except Exception as e:
            state.failure = str(e)
        finally:
            state.stopped = True
            self.events.put(("done", state.failure))

    def stop(self):
        if self.state:
            self.state.stopped = True
            self.status.set("Остановка…")
            self.stop_btn.configure(state="disabled")

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "result":
                    nick, result = data
                    self.table.insert("", 0, values=(nick, result))
                    if result == "не найден": self.add_found(nick)
                    children = self.table.get_children()
                    if len(children) > 500: self.table.delete(children[-1])
                elif kind == "done":
                    self.running = False
                    self.start_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    if data:
                        self.status.set("Ошибка. Подробности в errors.log")
                        messagebox.showerror("Проверка остановлена", data[:700])
                    else: self.status.set("Проверка завершена")
        except queue.Empty: pass
        if time.monotonic() - self.last_file_check > 1:
            self.read_found_file()
            self.last_file_check = time.monotonic()
        if self.running and self.state:
            s = self.state
            self.progress.configure(value=s.checked)
            self.status.set(f"{s.status}  •  Проверено {s.checked}  •  Не найдено {len(s.free)}")
        self.after(150, self.poll)

    def add_found(self, nick):
        if not nick or nick in self.seen: return
        self.seen.add(nick)
        self.results.append(nick)
        self.found_list.insert(0, nick)
        self.found_list.see(0)
        self.found_title.set(f"Не найдено на FunTime · {len(self.results)}")

    def read_found_file(self):
        path = Path("free_nicks.txt")
        try:
            if not path.exists(): return
            with path.open("rb") as f:
                if path.stat().st_size < self.file_position:
                    self.file_position = 0
                f.seek(self.file_position)
                data = f.read()
                end = data.rfind(b"\n") + 1
                self.file_position += end
            for line in data[:end].decode("utf-8-sig", errors="replace").splitlines():
                self.add_found(line.strip())
        except OSError:
            pass

    def copy_selected(self, *_):
        selection = self.found_list.curselection()
        if selection:
            self.clipboard_clear()
            self.clipboard_append(self.found_list.get(selection[0]))
            self.status.set("Ник скопирован")

    def copy_all(self):
        if self.results:
            self.clipboard_clear()
            self.clipboard_append("\n".join(self.results))
            self.status.set("Список скопирован")

    def export(self):
        if not self.results:
            messagebox.showinfo("Список", "Пока нет результатов для сохранения."); return
        name = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Текст", "*.txt")])
        if name: Path(name).write_text("\n".join(self.results) + "\n", encoding="utf-8")

    def close(self):
        if self.state: self.state.stopped = True
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
