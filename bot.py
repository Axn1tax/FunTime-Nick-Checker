from __future__ import annotations

import itertools
import os
import queue
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from rich.align import Align
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"
FREE_FILE = Path("free_nicks.txt")
PROGRESS_FILE = Path("progress.txt")
ERROR_LOG = Path("errors.log")
SITE_URL = "https://funtime.su/"
NICK_MAX_RETRY = 2
THREAD_MAX_RESTART = 3
LIVE_REFRESH = 0.3
DDOS_GUARD_TIMEOUT = 30
THREAD_START_DELAY = 5

console = Console(highlight=False, markup=True)

RESULT_JS = """
() => {
    if (!document.querySelector('input[name="nick"]')) return 'redirected';
    const swal = document.querySelector('.swal2-popup');
    if (swal) {
        const s = window.getComputedStyle(swal);
        if (s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0')
            return 'swal2';
    }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        if (node.textContent.includes('\u0412\u044b \u043f\u043e\u043b\u0443\u0447\u0438\u0442\u0435')) {
            let el = node.parentElement;
            while (el) {
                const s = window.getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden') break;
                el = el.parentElement;
            }
            if (!el) return 'taken';
        }
    }
    return null;
}
"""


def clr() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def format_count(n: int) -> str:
    return "~" + f"{n:,}".replace(",", "\u202f")


def format_time(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}с"
    if s < 3600:
        m, sec = divmod(s, 60)
        return f"{m}м {sec}с"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}ч {m}м {sec}с"


def bar(pct: int, width: int = 20) -> str:
    filled = max(0, min(width, int(pct / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def _valid(nick: str) -> bool:
    return nick[0] != "_" and nick[-1] != "_"


def gen_all(length: int):
    for combo in itertools.product(CHARS, repeat=length):
        nick = "".join(combo)
        if _valid(nick):
            yield nick


def gen_phrase(length: int, phrase: str):
    k = len(phrase)
    free = length - k
    seen: set[str] = set()
    for pos in range(free + 1):
        left_len = pos
        right_len = free - pos
        for left in (itertools.product(CHARS, repeat=left_len) if left_len > 0 else [()]):
            for right in (itertools.product(CHARS, repeat=right_len) if right_len > 0 else [()]):
                nick = "".join(left) + phrase + "".join(right)
                if _valid(nick) and nick not in seen:
                    seen.add(nick)
                    yield nick


def gen_letters(length: int, key_chars: str):
    required = set(key_chars)
    for combo in itertools.product(CHARS, repeat=length):
        nick = "".join(combo)
        if _valid(nick) and required.issubset(set(nick)):
            yield nick


def estimate_count(length: int, mode: int, phrase: str = "") -> int:
    n = len(CHARS)
    n_v = n - 1

    if mode == 1:
        if length == 1:
            return n_v
        return n_v * n_v * n ** (length - 2)

    if mode == 2:
        k = len(phrase)
        free = length - k
        total = 0
        for pos in range(free + 1):
            left_len = pos
            right_len = free - pos
            valid_left = (0 if phrase[0] == "_" else 1) if left_len == 0 else n_v * (n ** (left_len - 1))
            valid_right = (0 if phrase[-1] == "_" else 1) if right_len == 0 else (n ** (right_len - 1)) * n_v
            total += valid_left * valid_right
        return total

    required = list(set(phrase))
    r = len(required)
    total = 0
    for mask in range(1 << r):
        excluded = {required[i] for i in range(r) if mask & (1 << i)}
        coeff = (-1) ** len(excluded)
        avail = n - len(excluded)
        avail_v = avail - (0 if "_" in excluded else 1)
        if avail_v < 0:
            continue
        count = avail_v if length == 1 else avail_v * avail_v * (avail ** (length - 2))
        total += coeff * count
    return max(0, total)


class State:
    def __init__(self, total_estimate: int):
        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._open_form_lock = threading.Lock()
        self.checked = 0
        self.free: list[str] = []
        self.total = total_estimate
        self.recent_results: list[tuple[str, str]] = []
        self.start_time = time.time()
        self.done = False
        self.stopped = False
        self.progress_index = 0

    def add_result(self, nick: str, result: str) -> None:
        with self._lock:
            self.recent_results.append((nick, result))
            if len(self.recent_results) > 500:
                del self.recent_results[:250]

    def inc_checked(self) -> None:
        with self._lock:
            self.checked += 1
            self.progress_index += 1

    def add_free(self, nick: str) -> None:
        with self._lock:
            self.free.append(nick)

    def save_free(self, nick: str) -> None:
        with self._file_lock:
            with FREE_FILE.open("a", encoding="utf-8") as f:
                f.write(nick + "\n")

    def save_progress(self) -> None:
        with self._file_lock:
            PROGRESS_FILE.write_text(str(self.progress_index), encoding="utf-8")

    def log_error(self, nick: str, err: str) -> None:
        with self._file_lock:
            with ERROR_LOG.open("a", encoding="utf-8") as f:
                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                f.write(f"[{ts}] nick={nick!r} err={err}\n")


def worker(tid: int, nick_queue: queue.Queue, state: State) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        console.print("[bold white]Ошибка: playwright не установлен.[/bold white]")
        return

    if tid > 0:
        time.sleep(tid * THREAD_START_DELAY)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            locale="ru-RU",
        )
        page = context.new_page()
        page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        def _wait_ddos_guard() -> float:
            t0 = time.time()
            deadline = t0 + DDOS_GUARD_TIMEOUT
            while time.time() < deadline:
                try:
                    if page.get_by_text("Токены", exact=True).first.is_visible():
                        return time.time() - t0
                except Exception:
                    pass
                time.sleep(0.3)
            raise TimeoutError(f"DDoS Guard не пройден за {DDOS_GUARD_TIMEOUT}с")

        def open_form() -> None:
            page.goto(SITE_URL, wait_until="domcontentloaded", timeout=30000)
            _wait_ddos_guard()
            page.get_by_text("Токены", exact=True).first.click()
            time.sleep(0.5)
            page.locator("button, a").filter(has_text="ПРИОБРЕСТИ").first.click()
            page.locator("input[name='nick']").wait_for(state="visible", timeout=10000)

        try:
            open_form()
        except Exception as e:
            state.log_error("open_form", str(e))
            browser.close()
            return

        nick_input = page.locator("input[name='nick']")
        amount_input = page.locator("input[name='amount']")
        check_btn = page.locator("button").filter(has_text="Проверить").first
        swal_popup = page.locator(".swal2-popup")
        swal_confirm = page.locator(".swal2-confirm")
        swal_content = page.locator("#swal2-html-container")

        def wait_result(timeout_ms: int = 12000) -> str:
            deadline = time.time() + timeout_ms / 1000
            while time.time() < deadline:
                val = page.evaluate(RESULT_JS)
                if val:
                    return val
                time.sleep(0.05)
            raise TimeoutError(f"result not detected within {timeout_ms}ms")

        def reload_locators() -> None:
            nonlocal nick_input, amount_input, check_btn
            nick_input = page.locator("input[name='nick']")
            amount_input = page.locator("input[name='amount']")
            check_btn = page.locator("button").filter(has_text="Проверить").first

        while not state.stopped:
            try:
                nick = nick_queue.get(timeout=2)
            except queue.Empty:
                if state.done:
                    break
                continue

            success = False

            for attempt in range(NICK_MAX_RETRY + 1):
                if state.stopped:
                    break
                try:
                    if not nick_input.is_visible():
                        with state._open_form_lock:
                            open_form()
                            reload_locators()

                    nick_input.click(click_count=3)
                    nick_input.fill(nick)
                    amount_input.click(click_count=3)
                    amount_input.fill("1000")
                    time.sleep(0.3)
                    check_btn.click()

                    kind = wait_result(12000)

                    if kind == "redirected":
                        with state._open_form_lock:
                            open_form()
                            reload_locators()
                        continue

                    if kind == "swal2":
                        content = swal_content.inner_text().lower()
                        if "не найден" in content:
                            state.add_free(nick)
                            state.save_free(nick)
                            state.add_result(nick, "свободно")
                        else:
                            state.add_result(nick, "занято")
                        swal_confirm.click()
                        swal_popup.wait_for(state="hidden", timeout=5000)
                    else:
                        state.add_result(nick, "занято")
                        nick_input.click(click_count=3)
                        nick_input.fill("")

                    success = True
                    break

                except Exception as e:
                    state.log_error(nick, f"attempt={attempt + 1} {e}")
                    if attempt < NICK_MAX_RETRY:
                        try:
                            if swal_popup.is_visible():
                                swal_confirm.click(timeout=2000)
                        except Exception:
                            pass
                        try:
                            with state._open_form_lock:
                                open_form()
                                reload_locators()
                        except Exception:
                            pass

            if not success:
                state.log_error(nick, "skipped after max retries")

            state.inc_checked()
            state.save_progress()
            nick_queue.task_done()

        browser.close()


def _header_panel() -> Panel:
    t = Text(justify="center")
    t.append("FunTime Nick Checker", style="bold white")
    t.append(" by github.com/Mutsukoo", style="dim white")
    return Panel(Align.center(t, vertical="middle"), border_style="white")


def build_display(state: State, cfg_info: dict) -> Layout:
    with state._lock:
        checked = state.checked
        total = state.total
        recent = list(state.recent_results[-100:])
        free_list = list(state.free)

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
    )
    layout["body"].split_row(
        Layout(name="settings", ratio=28),
        Layout(name="checking", ratio=36),
        Layout(name="free", ratio=36),
    )

    layout["header"].update(_header_panel())

    elapsed = time.time() - state.start_time
    pct = int(checked / total * 100) if total > 0 else 0
    speed = checked / elapsed if elapsed > 0 else 0
    remaining = (total - checked) / speed if speed > 0 else 0

    s = Text()
    s.append("Длина:     ", style="dim")
    s.append(f"{cfg_info['length']}\n", style="white")
    s.append("Режим:     ", style="dim")
    s.append(f"{cfg_info['mode_label']}\n", style="white")
    if cfg_info.get("phrase"):
        s.append("Фраза:     ", style="dim")
        s.append(f"{cfg_info['phrase']}\n", style="white")
    s.append("Потоков:   ", style="dim")
    s.append(f"{cfg_info.get('threads', 2)}\n", style="white")
    s.append("\n")
    s.append(f"  {bar(pct, 16)}\n", style="white")
    s.append("  ")
    s.append(f"{checked}", style="bold white")
    s.append(" / ", style="dim")
    s.append(f"{total}\n", style="white")
    s.append("  ")
    s.append(f"[{pct}%]\n", style="bold white")
    s.append("\n")
    s.append("Скорость:  ", style="dim")
    s.append(f"{speed:.1f} н/с\n" if speed > 0 else "—\n", style="white")
    s.append("Прошло:    ", style="dim")
    s.append(f"{format_time(elapsed)}\n", style="white")
    s.append("Осталось:  ", style="dim")
    s.append(f"~{format_time(remaining)}\n" if speed > 0 else "—\n", style="white")

    layout["settings"].update(
        Panel(s, title="[white]Настройки[/white]", border_style="white")
    )

    checking_t = Text()
    for nick, result in reversed(recent):
        if result == "свободно":
            checking_t.append(f"  {nick}", style="bold white")
            checking_t.append("  —  свободно\n", style="bold green")
        else:
            checking_t.append(f"  {nick}", style="white")
            checking_t.append("  —  занято\n", style="dim")
    if not recent:
        checking_t.append("  ожидание...", style="dim")

    layout["checking"].update(
        Panel(checking_t, title="[white]Проверяем[/white]", border_style="white")
    )

    free_t = Text()
    if free_list:
        for nick in reversed(free_list[-100:]):
            free_t.append(f"  {nick}\n", style="bold white")
    else:
        free_t.append("  пока нет...", style="dim")

    layout["free"].update(
        Panel(
            free_t,
            title=f"[white]Свободные ники[/white] [dim]({len(free_list)})[/dim]",
            border_style="white",
        )
    )

    return layout


class Cfg:
    def __init__(self) -> None:
        self.length: int | None = None
        self.mode: int | None = None
        self.phrase: str | None = None
        self.threads: int = 2
        self.resume: bool = False

    def mode_label(self) -> str:
        if self.mode == 1:
            return "все комбинации"
        if self.mode == 2:
            return f'фраза "{self.phrase}"' if self.phrase else "фраза"
        if self.mode == 3:
            return f'буквы "{self.phrase}"' if self.phrase else "буквы"
        return "—"

    def est(self) -> int | None:
        if self.length is None or self.mode is None:
            return None
        if self.mode in (2, 3) and not self.phrase:
            return None
        return estimate_count(self.length, self.mode, self.phrase or "")


def _cfg_panel(cfg: Cfg) -> Text:
    t = Text()
    t.append("Длина:     ", style="dim")
    t.append(f"{cfg.length}\n" if cfg.length is not None else "—\n", style="white")
    t.append("Режим:     ", style="dim")
    t.append(f"{cfg.mode_label()}\n" if cfg.mode is not None else "—\n", style="white")
    if cfg.phrase:
        t.append("Фраза:     ", style="dim")
        t.append(f"{cfg.phrase}\n", style="white")
    t.append("Потоков:   ", style="dim")
    t.append(f"{cfg.threads}\n", style="white")
    est = cfg.est()
    if est:
        t.append("\n")
        t.append("Комбинаций: ", style="dim")
        t.append(f"{format_count(est)}\n", style="white")
        t.append("Время ~:    ", style="dim")
        t.append(f"{format_time(est / (2.0 * cfg.threads))}\n", style="white")
    return t


def build_menu_layout(
    left_title: str,
    left_content: Text,
    cfg: Cfg | None = None,
    mid_content: Text | None = None,
    right_content: Text | None = None,
    footer_prompt: str = "",
) -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
        Layout(name="footer", size=3),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=28),
        Layout(name="middle", ratio=36),
        Layout(name="right", ratio=36),
    )

    layout["header"].update(_header_panel())
    layout["left"].update(
        Panel(left_content, title=f"[white]{left_title}[/white]", border_style="white")
    )

    middle = mid_content if mid_content is not None else (_cfg_panel(cfg) if cfg is not None else Text())
    layout["middle"].update(
        Panel(middle, title="[white]Настройки[/white]", border_style="white")
    )
    layout["right"].update(Panel(right_content or Text(), border_style="white"))

    footer_t = Text()
    footer_t.append("  ❯  ", style="bold white")
    footer_t.append(footer_prompt, style="white")
    layout["footer"].update(Panel(Align(footer_t, vertical="middle"), border_style="white"))

    return layout


def _print_menu(layout: Layout) -> None:
    size = console.size
    tmp = Console(highlight=False, markup=True, width=size.width, height=max(10, size.height - 1))
    tmp.print(layout)


def _error(msg: str) -> None:
    console.print(f"[white]  ! {msg}[/white]")
    console.print()


def _read_line(prompt: str = "> ") -> str:
    try:
        return input(f"  {prompt}").strip()
    except (EOFError, KeyboardInterrupt):
        sys.exit(0)


def _menu_items(items: list[str], back: bool = True) -> int:
    for i, item in enumerate(items, 1):
        console.print(f"[white]    {i}.  {item}[/white]")
    if back:
        console.print("[dim]    0.  ← назад[/dim]")
    console.print()
    while True:
        raw = _read_line("Выбор: ")
        if raw.isdigit():
            v = int(raw)
            if back and v == 0:
                return 0
            if 1 <= v <= len(items):
                return v
        _error(f"Введите число от {'0' if back else '1'} до {len(items)}")


def step_length(cfg: Cfg) -> None:
    while True:
        clr()
        left = Text()
        left.append("\n  Допустимо: от 2 до 16 символов\n", style="dim")
        _print_menu(build_menu_layout("Шаг 1/3: Длина ника", left, cfg,
                                      footer_prompt="Длина (2–16 символов)"))

        raw = _read_line()
        if raw.isdigit() and 2 <= int(raw) <= 16:
            length = int(raw)
            if length >= 5:
                est = estimate_count(length, 1)
                console.print()
                console.print(
                    f"[white]  Внимание: {length} символов = {format_count(est)} комбинаций"
                    f"  (~{format_time(est / 2.0)})[/white]"
                )
                console.print()
                if _menu_items(["Продолжить", "Изменить длину"], back=False) == 2:
                    continue
            cfg.length = length
            return
        _error("Введите целое число от 2 до 16")


def step_mode(cfg: Cfg) -> int:
    clr()
    left = Text()
    left.append("\n")
    left.append("  1.  Все комбинации\n", style="white")
    left.append("       полный перебор\n\n", style="dim")
    left.append("  2.  Ключевая фраза\n", style="white")
    left.append("       символы строго подряд\n\n", style="dim")
    left.append("  3.  Ключевые буквы\n", style="white")
    left.append("       символы в любом порядке\n\n", style="dim")
    left.append("  0.  ← назад\n", style="dim")
    _print_menu(build_menu_layout("Шаг 2/3: Режим поиска", left, cfg,
                                  footer_prompt="Номер режима (0 — назад)"))

    while True:
        raw = _read_line()
        if raw.isdigit():
            v = int(raw)
            if v == 0:
                return 0
            if 1 <= v <= 3:
                cfg.mode = v
                if v == 1:
                    cfg.phrase = None
                return 1
        _error("Введите число от 0 до 3")


def step_phrase(cfg: Cfg) -> int:
    clr()
    label = "фразу" if cfg.mode == 2 else "буквы"
    hint = "строго подряд" if cfg.mode == 2 else "в любом порядке"
    left = Text()
    left.append(f"\n  Символы {hint}\n", style="dim")
    left.append("  Допустимо: a-z, 0-9, _\n", style="dim")
    left.append(f"  Не длиннее {cfg.length - 1} симв.\n\n", style="dim")
    left.append("  0.  ← назад\n", style="dim")
    _print_menu(build_menu_layout("Шаг 3/3: Ключевые символы", left, cfg,
                                  footer_prompt=f"{label.capitalize()} (0 — назад)"))

    allowed = set(CHARS)
    while True:
        raw = _read_line().lower()
        if raw == "0":
            return 0
        if not raw:
            _error("Нельзя оставить пустым")
            continue
        if not all(c in allowed for c in raw):
            _error("Допустимы только a-z, 0-9, _")
            continue
        if cfg.mode == 2 and len(raw) >= cfg.length:
            _error(f"Фраза должна быть короче {cfg.length} символов")
            continue
        cfg.phrase = raw
        return 1


def step_confirm(cfg: Cfg) -> str:
    clr()
    has_progress = PROGRESS_FILE.exists()
    saved = 0
    saved_pct = 0
    if has_progress:
        try:
            est = cfg.est() or 0
            saved = int(PROGRESS_FILE.read_text(encoding="utf-8").strip())
            saved_pct = int(saved / est * 100) if est else 0
        except ValueError:
            has_progress = False

    items = ["Начать заново"]
    if has_progress:
        items.append("Продолжить с паузы")
    items.append("Изменить настройки")
    items.append("Выйти")

    left = Text()
    left.append("\n")
    for i, item in enumerate(items, 1):
        left.append(f"  {i}.  {item}\n", style="white")
    if has_progress:
        left.append(f"\n  Прогресс: {saved} ников  [{saved_pct}%]\n", style="dim")

    _print_menu(build_menu_layout("Готово к запуску", left, cfg, footer_prompt="Действие"))

    mapping = (
        {1: "start", 2: "resume", 3: "back", 4: "exit"}
        if has_progress
        else {1: "start", 2: "back", 3: "exit"}
    )
    while True:
        raw = _read_line()
        if raw.isdigit():
            v = int(raw)
            if 1 <= v <= len(items):
                return mapping.get(v, "exit")
        _error(f"Введите число от 1 до {len(items)}")


def run_menu() -> dict:
    cfg = Cfg()
    step_length(cfg)
    step = 2

    while True:
        if step == 2:
            if step_mode(cfg) == 0:
                step_length(cfg)
                continue
            step = 3 if cfg.mode in (2, 3) else 4

        elif step == 3:
            if step_phrase(cfg) == 0:
                step = 2
                continue
            step = 4

        elif step == 4:
            action = step_confirm(cfg)
            if action == "back":
                step = 3 if cfg.mode in (2, 3) else 2
                continue
            if action == "exit":
                sys.exit(0)
            cfg.resume = (action == "resume")
            break

    return {
        "length": cfg.length,
        "mode": cfg.mode,
        "phrase": cfg.phrase or "",
        "num_threads": cfg.threads,
        "resume": cfg.resume,
        "est": cfg.est() or 0,
        "mode_label": cfg.mode_label(),
    }


def feed_queue(generator, nick_queue: queue.Queue, state: State, skip: int) -> None:
    count = 0
    for nick in generator:
        if state.stopped:
            break
        if count < skip:
            count += 1
            continue
        nick_queue.put(nick)
        count += 1
    state.done = True


def worker_with_restart(tid: int, nick_queue: queue.Queue, state: State) -> None:
    for attempt in range(THREAD_MAX_RESTART):
        try:
            worker(tid, nick_queue, state)
            break
        except Exception as e:
            state.log_error(f"thread_{tid}", f"crash #{attempt + 1}: {e}")
            if attempt + 1 < THREAD_MAX_RESTART and not state.stopped:
                time.sleep(3)


def run_checker(cfg: dict) -> tuple[State, float]:
    mode = cfg["mode"]
    phrase = cfg["phrase"]

    if mode == 1:
        gen = gen_all(cfg["length"])
    elif mode == 2:
        gen = gen_phrase(cfg["length"], phrase)
    else:
        gen = gen_letters(cfg["length"], phrase)

    skip = 0
    if cfg["resume"] and PROGRESS_FILE.exists():
        try:
            skip = int(PROGRESS_FILE.read_text(encoding="utf-8").strip())
        except ValueError:
            skip = 0

    state = State(cfg["est"])
    state.progress_index = skip

    nick_queue: queue.Queue = queue.Queue(maxsize=200)

    def handle_sigint(sig, frame):
        state.stopped = True

    signal.signal(signal.SIGINT, handle_sigint)

    threading.Thread(
        target=feed_queue,
        args=(gen, nick_queue, state, skip),
        daemon=True,
        name="feeder",
    ).start()

    threads = [
        threading.Thread(
            target=worker_with_restart,
            args=(i, nick_queue, state),
            daemon=True,
            name=f"worker-{i}",
        )
        for i in range(cfg["num_threads"])
    ]
    for t in threads:
        t.start()

    cfg_info = {
        "length": cfg["length"],
        "mode_label": cfg["mode_label"],
        "phrase": cfg.get("phrase", ""),
        "threads": cfg["num_threads"],
    }

    clr()
    with Live(
        build_display(state, cfg_info),
        refresh_per_second=int(1 / LIVE_REFRESH),
        console=console,
        screen=True,
    ) as live:
        while not state.stopped and any(t.is_alive() for t in threads):
            live.update(build_display(state, cfg_info))
            time.sleep(LIVE_REFRESH)

    state.stopped = True
    for t in threads:
        t.join(timeout=8)

    state.save_progress()
    return state, time.time() - state.start_time


def show_post_run(state: State, cfg: dict, elapsed: float) -> str:
    clr()

    left = Text()
    left.append("\n")
    left.append("Проверено:  ", style="dim")
    left.append(f"{state.checked} ников\n", style="white")
    left.append("Время:      ", style="dim")
    left.append(f"{format_time(elapsed)}\n", style="white")
    left.append("Свободных:  ", style="dim")
    left.append(f"{len(state.free)}\n", style="white")
    left.append("Файл:       ", style="dim")
    left.append(f"{FREE_FILE}\n\n", style="white")
    left.append("  1.  Начать заново\n", style="white")
    left.append("  2.  Изменить настройки\n", style="white")
    left.append("  3.  Выйти\n", style="white")

    mid = Text()
    mid.append("Длина:     ", style="dim")
    mid.append(f"{cfg['length']}\n", style="white")
    mid.append("Режим:     ", style="dim")
    mid.append(f"{cfg['mode_label']}\n", style="white")
    if cfg.get("phrase"):
        mid.append("Фраза:     ", style="dim")
        mid.append(f"{cfg['phrase']}\n", style="white")
    mid.append("Потоков:   ", style="dim")
    mid.append(f"{cfg['num_threads']}\n", style="white")

    right = Text()
    if state.free:
        for nick in reversed(state.free[-100:]):
            right.append(f"  {nick}\n", style="bold white")
    else:
        right.append("  пока нет...", style="dim")

    _print_menu(build_menu_layout(
        "Результаты", left,
        mid_content=mid,
        right_content=right,
        footer_prompt="Действие",
    ))

    while True:
        raw = _read_line()
        if raw.isdigit() and 1 <= int(raw) <= 3:
            v = int(raw)
            if v == 1:
                return "restart"
            if v == 2:
                return "settings"
            return "exit"
        _error("Введите число от 1 до 3")


def main() -> None:
    cfg = run_menu()
    while True:
        state, elapsed = run_checker(cfg)
        action = show_post_run(state, cfg, elapsed)
        if action == "exit":
            sys.exit(0)
        elif action == "settings":
            cfg = run_menu()
        elif action == "restart":
            cfg["resume"] = False


if __name__ == "__main__":
    main()
