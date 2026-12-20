import itertools
import os
import queue
import threading
from pathlib import Path
import webview
import bot

os.chdir(Path(__file__).resolve().parent)
LOOKALIKE = str.maketrans("СсТРАХхКМЕОВН", "CcTPAXxKMEOBH")

def candidates(mode, text, length):
    if mode == "Шаблон":
        pools = [bot.CHARS if ch == "?" else ch for ch in text]
        for parts in itertools.product(*pools):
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
        self.events.put({"type": "result", "nick": nick, "result": result})
    def save_progress(self):
        pass
    def save_free(self, nick):
        with self._file_lock:
            with Path("free_nicks.txt").open("a", encoding="utf-8") as f:
                f.write(nick + "\n")


class Api:
    def __init__(self):
        self.events = queue.Queue()
        self.state = None
        self.running = False
        self.window = None

    def start(self, mode, text, length, limit):
        if self.running: return {"error": "Проверка уже запущена."}
        try:
            if mode not in ("Содержит", "Все буквы в нике", "Шаблон"):
                raise ValueError("Выберите режим.")
            text = str(text).strip().translate(LOOKALIKE).lower()
            length, limit = int(length), int(limit)
            if not 1 <= limit <= 100000: raise ValueError("Лимит должен быть от 1 до 100000.")
            if not text or any(c not in bot.CHARS + ("?" if mode == "Шаблон" else "") for c in text):
                raise ValueError("Введите латиницу, цифры и _. В шаблоне доступен ?.")
            if mode == "Шаблон": length = len(text)
            if not 2 <= length <= 16: raise ValueError("Длина ника должна быть от 2 до 16.")
            if mode == "Содержит" and len(text) > length: raise ValueError("Фраза длиннее ника.")
            if mode == "Все буквы в нике" and len(set(text)) > length:
                raise ValueError("Для всех букв нужна большая длина.")
            if mode == "Содержит" and len(text) == length:
                gen = iter([text] if bot._valid(text) else [])
            else:
                gen = candidates(mode, text, length)
            first = next(gen, None)
            if first is None: raise ValueError("Нет допустимых комбинаций.")
            gen = itertools.chain([first], gen)
        except (ValueError, TypeError) as e:
            return {"error": str(e)}
        self.state = GuiState(limit, self.events)
        self.running = True
        threading.Thread(target=self.run, args=(self.state, gen, limit), daemon=True).start()
        return {"ok": True}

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
            state.status = "Ошибка запуска браузера"
            state.log_error("browser", str(e))
        finally:
            state.stopped = True
            self.running = False
            self.events.put({"type": "done", "error": state.failure})

    def stop(self):
        if self.state: self.state.stopped = True

    def poll(self):
        events = []
        try:
            while len(events) < 500: events.append(self.events.get_nowait())
        except queue.Empty: pass
        s = self.state
        return {"events": events, "running": self.running, "status": s.status if s else "Готов к запуску",
                "failure": s.failure if s else "",
                "checked": s.checked if s else 0, "total": s.total if s else 0,
                "found": len(s.free) if s else 0}

    def history(self):
        try: return list(dict.fromkeys(Path("free_nicks.txt").read_text(encoding="utf-8-sig").splitlines()))
        except OSError: return []

    def export(self, text):
        try:
            path = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename="free_nicks.txt")
            if path:
                if isinstance(path, (tuple, list)): path = path[0]
                Path(path).write_text(text, encoding="utf-8")
                return True
        except Exception: return False
        return False


if __name__ == "__main__":
    try:
        api = Api()
        api.window = webview.create_window("FunTime · Nick Studio", str(Path("ui/index.html").resolve()),
            js_api=api, width=1040, height=740, min_size=(780, 560), background_color="#101421")
        webview.start()
    except Exception:
        import traceback
        import ctypes
        Path("gui-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        ctypes.windll.user32.MessageBoxW(None, "Ошибка запуска интерфейса. См. gui-error.log", "FunTime", 16)
