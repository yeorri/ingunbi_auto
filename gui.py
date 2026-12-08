"""인건비(원천세·간이지급명세서) 홈택스+위택스 신고 자동화 — Tkinter GUI (모던 테마).

phase를 각각 켜고(선택 실행) 전부 켜서(연속 실행) 돌릴 수 있다. 기본 순서는 레지스트리 순.
순수 Tkinter Canvas로 그린 커스텀 테마(외부 의존성 없음): 다크 헤더 + 화이트 카드 +
인디고 액센트, iOS식 토글 스위치, 둥근 버튼, 상태 pill, 콘솔형 로그. (yangdo_auto와 동일)

실행:  python gui.py
"""
from __future__ import annotations

import os
import sys

# 배포(frozen exe)에서 Chromium 위치 결정 — 어떤 playwright import보다 먼저.
# 동봉 폴더가 있으면 그걸 쓰고(구버전 풀번들 하위호환), 없으면 Playwright 기본 위치
# (%LOCALAPPDATA%\ms-playwright)를 사용 — 첫 실행 때 browser_setup이 자동 설치한다.
if getattr(sys, "frozen", False):
    _base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
    _bundled = os.path.join(_base, "playwright-browsers")
    if os.path.isdir(_bundled):
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", _bundled)
    else:
        # ⚠ playwright-python은 frozen(exe)이면 드라이버에 PLAYWRIGHT_BROWSERS_PATH='0'
        # (= exe 내부 .local-browsers)을 강제 주입한다(_transport.py) → 분리 배포에선
        # 공용 위치(ms-playwright)를 명시해 선점해야 브라우저를 찾는다(v1.1.0 버그 수정).
        os.environ.setdefault(
            "PLAYWRIGHT_BROWSERS_PATH",
            os.path.join(os.environ.get("LOCALAPPDATA")
                         or os.path.expanduser("~\\AppData\\Local"), "ms-playwright"))

import asyncio
import base64
import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import browser_setup
import updater
from automation import ALL_PHASES, BrowserSession, Inputs, run_phases
from automation import ersfile, roster
from automation.browser import app_data_dir
from automation.hometax import JIGUP_TYPES

ERSDATA_DIR = r"C:\ERSDATA"   # 세무사랑 전자신고 파일 저장 폴더

# 사용자 설정(파일 비밀번호 등) — 개발: 프로젝트 폴더 / 배포: %LOCALAPPDATA%\IngunbiAuto
SETTINGS_PATH = app_data_dir() / "settings.json"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(d: dict) -> None:
    try:
        SETTINGS_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    except Exception:
        pass

# ─────────────────────────── 디자인 토큰 ───────────────────────────
FONT = "Malgun Gothic"        # 한글 선명
MONO = "Consolas"
BG = "#F1F5F9"                # slate-100  (앱 배경)
CARD = "#FFFFFF"              # 카드
HEAD = "#0F172A"              # slate-900  (헤더)
INK = "#0F172A"              # 본문 텍스트
MUTE = "#64748B"             # 보조 텍스트
BORDER = "#E2E8F0"           # 테두리
ACCENT = "#0EA5E9"           # sky-500 (양도세 앱과 색으로 구분)
ACCENT_DK = "#0284C7"        # hover
ACCENT_SOFT = "#E0F2FE"
TRACK = "#CBD5E1"            # 토글 off
CONSOLE_BG = "#0B1220"
CONSOLE_FG = "#E2E8F0"

SITE_BADGE = {
    "홈택스": ("#DBEAFE", "#1D4ED8"),
    "위택스": ("#DCFCE7", "#15803D"),
}


def round_rect(c: tk.Canvas, x1, y1, x2, y2, r, **kw):
    """Canvas에 둥근 사각형(smooth polygon)."""
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return c.create_polygon(pts, smooth=True, **kw)


# ─────────────────────────── 커스텀 위젯 ───────────────────────────
class Toggle(tk.Canvas):
    """iOS식 토글 스위치 (BooleanVar 바인딩)."""

    def __init__(self, parent, variable: tk.BooleanVar, bg, command=None):
        super().__init__(parent, width=46, height=26, bg=bg, highlightthickness=0, bd=0)
        self.var = variable
        self.command = command
        self.bind("<Button-1>", self._click)
        self.configure(cursor="hand2")
        self.var.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _draw(self):
        self.delete("all")
        on = bool(self.var.get())
        round_rect(self, 2, 3, 44, 23, 10, fill=ACCENT if on else TRACK, outline="")
        x = 26 if on else 4
        self.create_oval(x, 5, x + 16, 21, fill="#FFFFFF", outline="")

    def _click(self, _e):
        self.var.set(not self.var.get())
        if self.command:
            self.command()


class RButton(tk.Canvas):
    """둥근 버튼 (primary / ghost / mini) + hover."""

    def __init__(self, parent, text, command, *, kind="primary", bg,
                 width=128, height=44, font=None):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.text, self.command, self.kind = text, command, kind
        self.w, self.h = width, height
        self.font = font or (FONT, 11, "bold")
        self._hover = False
        self.enabled = True
        self.configure(cursor="hand2")
        self.bind("<Enter>", lambda e: self._set(True))
        self.bind("<Leave>", lambda e: self._set(False))
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _on_click(self, _e):
        if self.enabled and self.command:
            self.command()

    def set_enabled(self, b: bool):
        if b == self.enabled:
            return
        self.enabled = b
        self.configure(cursor="hand2" if b else "arrow")
        self._draw()

    def _set(self, h):
        if not self.enabled:
            return
        self._hover = h
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.w, self.h
        if self.kind == "primary":
            if not self.enabled:
                fill = "#CBD5E1"
            else:
                fill = ACCENT_DK if self._hover else ACCENT
            round_rect(self, 1, 1, w - 1, h - 1, 13, fill=fill, outline="")
            fg = "#FFFFFF" if self.enabled else "#EEF2F8"
        elif self.kind == "ghost":
            round_rect(self, 1, 1, w - 1, h - 1, 13, fill="#F8FAFC" if self._hover else CARD,
                       outline=BORDER, width=1)
            fg = INK
        else:  # mini
            round_rect(self, 1, 1, w - 1, h - 1, 9, fill=ACCENT_SOFT if self._hover else "#F1F5F9", outline="")
            fg = ACCENT
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=self.font)


class Segmented(tk.Canvas):
    """2지 세그먼트 컨트롤 (StringVar)."""

    def __init__(self, parent, variable: tk.StringVar, options, bg, width=190, height=36):
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.var = variable
        self.options = options  # [(value,label),(value,label)]
        self.w, self.h = width, height
        self.configure(cursor="hand2")
        self.bind("<Button-1>", self._click)
        self.var.trace_add("write", lambda *a: self._draw())
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.w, self.h
        round_rect(self, 1, 1, w - 1, h - 1, 11, fill="#F1F5F9", outline=BORDER, width=1)
        half = w / 2
        for i, (val, label) in enumerate(self.options):
            sel = self.var.get() == val
            cx = half * i + half / 2
            if sel:
                x1 = half * i + 3
                round_rect(self, x1, 3, x1 + half - 6, h - 3, 9, fill=ACCENT, outline="")
            self.create_text(cx, h / 2, text=label, fill="#FFFFFF" if sel else MUTE,
                             font=(FONT, 9, "bold"))

    def _click(self, e):
        self.var.set(self.options[0][0] if e.x < self.w / 2 else self.options[1][0])


class Pill(tk.Canvas):
    """상태 pill (대기/진행/완료/실패)."""

    STYLES = {
        "idle": ("대기", "#F1F5F9", "#64748B"),
        "run": ("진행 중", "#FEF3C7", "#B45309"),
        "ok": ("완료", "#DCFCE7", "#15803D"),
        "fail": ("실패", "#FEE2E2", "#B91C1C"),
    }

    def __init__(self, parent, bg):
        super().__init__(parent, width=64, height=24, bg=bg, highlightthickness=0, bd=0)
        self.set("idle")

    def set(self, status):
        t, fill, fg = self.STYLES.get(status, self.STYLES["idle"])
        self.delete("all")
        round_rect(self, 1, 1, 63, 23, 11, fill=fill, outline="")
        self.create_text(32, 12, text=t, fill=fg, font=(FONT, 8, "bold"))


# ─────────────────────────── 앱 ───────────────────────────
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("인건비 신고 자동화 (원천세·간이지급명세서)")
        root.geometry("1480x940")   # 왼쪽 '파일 속 업체' 패널(약 345px) 포함
        root.minsize(1280, 760)
        root.configure(bg=BG)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Vertical.TScrollbar", background=TRACK, troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTE, relief="flat")
        style.configure("Comp.Treeview", font=(FONT, 9), rowheight=26,
                        background="#FFFFFF", fieldbackground="#FFFFFF", bordercolor=BORDER)
        style.configure("Comp.Treeview.Heading", font=(FONT, 9, "bold"),
                        background="#F1F5F9", foreground=INK, relief="flat")

        self.events: queue.Queue = queue.Queue()
        # 브라우저 세션: GUI 수명 동안 유지되는 전용 이벤트 루프 스레드에서 관리 —
        # 실행이 끝나도 브라우저를 닫지 않아 다음 업체를 재로그인 없이 처리.
        self.session: BrowserSession | None = None
        self.session_loop: asyncio.AbstractEventLoop | None = None
        self._busy = False
        self._stop = False
        self._run_fut = None   # 실행 중인 asyncio task — 중단 시 즉시 취소용
        self._phase_vars: dict[str, tk.BooleanVar] = {}
        self._phase_pills: dict[str, Pill] = {}

        self._browsers_ready = browser_setup.browsers_ready()
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll)
        updater.check_async(self._on_update_available)
        if not self._browsers_ready:
            self._install_browsers_async()

    def _install_browsers_async(self):
        """첫 실행: Chromium 자동 다운로드(~150MB). 완료까지 시작 버튼 비활성."""
        self._append_log("[i] 첫 실행 준비 — 브라우저 구성요소(약 150MB)를 다운로드합니다. "
                         "인터넷 연결이 필요하며 몇 분 걸릴 수 있습니다…")

        def worker():
            ok = browser_setup.install_browsers(
                lambda m: self.events.put({"kind": "log", "text": m}))
            # 완료 메시지도 같은 큐로 — 다운로드 로그와 순서가 어긋나지 않게(FIFO)
            if ok:
                self.events.put({"kind": "log",
                                 "text": "[v] 브라우저 준비 완료 — 이제 시작할 수 있습니다."})

            def fin():
                self._browsers_ready = ok
                self._refresh_validation()
                if not ok:
                    messagebox.showerror(
                        "설치 실패",
                        "브라우저 구성요소 다운로드에 실패했습니다.\n"
                        "인터넷 연결을 확인한 뒤 프로그램을 다시 실행해주세요.")
            self.root.after(0, fin)

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_available(self, info: dict):
        """새 버전 알림 — background thread에서 호출되므로 Tk 조작은 after로 디스패치."""
        def ask():
            msg = (f"새 버전 v{info['latest']}이 있습니다. (현재 v{info['current']})\n\n"
                   + (f"{info['notes']}\n\n" if info.get("notes") else "")
                   + "다운로드 페이지를 열까요?")
            if messagebox.askyesno("업데이트 알림", msg):
                import webbrowser
                webbrowser.open(info["download_url"])
        try:
            self.root.after(0, ask)
        except Exception:
            pass

    def _ensure_session(self):
        """세션 루프 스레드 + BrowserSession 준비(최초 1회)."""
        if self.session_loop is not None:
            return
        self.session_loop = asyncio.new_event_loop()
        threading.Thread(target=self.session_loop.run_forever, daemon=True).start()
        self.session = BrowserSession()

    def _name_label(self) -> str:
        """단건 출력의 파일명·폴더 이름. 업체명이 비면 사업자번호로 구분해 서로 덮어쓰지 않게 한다."""
        biz = "".join(c for c in self.var_bizno.get() if c.isdigit())
        return self.var_name.get().strip() or biz or "업체"

    def _load_today_files(self):
        """ERSDATA에서 오늘 만든 변환파일로 칸을 채운다. 제출은 [시작]을 눌러야 진행된다."""
        if self._busy:
            messagebox.showinfo("실행 중", "진행 중에는 파일을 바꿀 수 없습니다.")
            return
        if not Path(ERSDATA_DIR).is_dir():
            self._append_log(f"[!] {ERSDATA_DIR} 폴더가 없습니다.")
            return
        found = ersfile.find_today_files(ERSDATA_DIR)
        self._ht_previewed = ""

        # 후보가 1개일 때만 채운다. 여러 개면 어느 묶음인지 짐작하면 안 되고,
        # 이전 파일이 칸에 남아 있으면 그대로 제출될 수 있으므로 비운다.
        for var, label, files in ((self.var_wt_file, "위택스", found["wetax"]),
                                  (self.var_ht_file, "홈택스 원천세", found["hometax"])):
            if len(files) == 1:
                var.set(str(files[0]))
                self._append_log(f"[i] {label}: {files[0].name}")
            else:
                var.set("")
                why = f"오늘 파일이 {len(files)}개라 직접 골라주세요" if files else "오늘 만든 파일 없음"
                self._append_log(f"[!] {label}: {why}")

        for r in self._jigup_rows[1:]:
            r["frame"].destroy()
        del self._jigup_rows[1:]
        self._jigup_rows[0]["type"].set("")
        self._jigup_rows[0]["file"].set("")
        for i, f in enumerate(found["jigup"]):
            if i:
                self._add_jigup_row()
            self._jigup_rows[i]["file"].set(str(f))
        if found["jigup"]:
            # 파일 칸을 채우면 on_file 트레이스가 이름(SF/SE)으로 종류를 맞춘다
            desc = [f"{f.name} → {ersfile.jigup_type_for(f) or '종류 직접 선택'}"
                    for f in found["jigup"]]
            self._append_log(f"[i] 간이지급명세서 {len(found['jigup'])}개: {desc}")
        else:
            self._append_log("[!] 간이지급명세서: 오늘 만든 파일 없음")
        self._refresh_validation()

    def _build_company_panel(self, parent):
        """왼쪽 '파일 속 업체' 패널 — 원천세 파일을 고르면 자동으로 채워진다."""
        wrap = tk.Frame(parent, bg=BG, width=345)
        wrap.pack(side="left", fill="y", padx=(20, 0), pady=(12, 0))
        wrap.pack_propagate(False)
        c = tk.Frame(wrap, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        c.pack(fill="both", expand=True)
        head = tk.Frame(c, bg=CARD)
        head.pack(fill="x", padx=14, pady=(11, 2))
        tk.Label(head, text="원천세 파일 속 업체", bg=CARD, fg=INK,
                 font=(FONT, 11, "bold")).pack(side="left")
        self._comp_count = tk.StringVar()
        tk.Label(head, textvariable=self._comp_count, bg=CARD, fg=ACCENT,
                 font=(FONT, 11, "bold")).pack(side="left", padx=(6, 0))
        self._comp_sub = tk.StringVar()
        tk.Label(c, textvariable=self._comp_sub, bg=CARD, fg=MUTE, font=(FONT, 8),
                 wraplength=310, justify="left").pack(anchor="w", padx=14, pady=(0, 6))

        tw = tk.Frame(c, bg=CARD)
        tw.pack(fill="both", expand=True, padx=(12, 6), pady=(0, 12))
        tv = ttk.Treeview(tw, columns=("name", "bizno", "due"), show="headings",
                          style="Comp.Treeview", selectmode="none")
        for col, title, width, anchor in (("name", "상호", 136, "w"),
                                          ("bizno", "사업자번호", 96, "center"),
                                          ("due", "납부기한", 68, "center")):
            tv.heading(col, text=title)
            tv.column(col, width=width, minwidth=40, anchor=anchor, stretch=(col == "name"))
        sb = ttk.Scrollbar(tw, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._comp_tv = tv
        self._fill_company_panel("")

    def _fill_company_panel(self, path: str):
        """패널 내용 갱신. 평문 .01이 없으면 이유만 표시(위택스·간이 파일은 암호화라 못 읽음)."""
        tv = self._comp_tv
        tv.delete(*tv.get_children())
        if not path or not Path(path).is_file():
            self._comp_count.set("")
            self._comp_sub.set("홈택스 원천세 변환파일을 고르면 들어 있는 업체가 여기 표시됩니다.")
            return
        rows, note = ersfile.companies_for(path)
        if not rows:
            self._comp_count.set("")
            self._comp_sub.set(note or "평문 원천세 파일(.01)이 없어 업체를 읽을 수 없습니다. "
                                       "신고 후 [명부·대장]에서 확인하세요.")
            return
        self._comp_count.set(f"{len(rows)}곳")
        due = ersfile.common_due(rows)
        self._comp_sub.set(f"{Path(path).name}"
                           + (f"  ·  납부기한 {due[:4]}-{due[4:6]}-{due[6:8]}" if due else
                              "  ·  납부기한이 업체마다 다름"))
        for r in rows:
            d = r["due"]
            tv.insert("", "end", values=(r["name"], self._fmt_bizno(r["bizno"]),
                                         f"{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d))

    def _preview_ht_file(self):
        """원천세 파일을 고르면 왼쪽 패널을 채우고, 평문본 명단·납부기한을 로그에 남긴다."""
        path = self.var_ht_file.get().strip()
        self._fill_company_panel(path)
        if path == getattr(self, "_ht_previewed", "") or not Path(path).is_file():
            return
        self._ht_previewed = path
        rows, note = ersfile.companies_for(path)
        if note:
            self._append_log(f"[i] {note}")
        if rows:
            self._append_log(f"[i] 원천세 파일 내 업체 {len(rows)}곳: "
                             f"{[r['name'] for r in rows]}")
            due = ersfile.common_due(rows)
            if due:
                self.var_napbu_due.set(ersfile.format_due_like(due, self.var_napbu_due.get()))
                self._append_log(f"[i] 납부기한 자동 입력: {self.var_napbu_due.get()}")
            else:
                self._append_log("[!] 파일 내 납부기한이 업체별로 달라 자동 입력하지 않았습니다 "
                                 "— 납부기한 칸을 확인하세요.")
        elif not note:
            self._append_log("[i] 평문 원천세 파일이 없어 업체 명단은 신고 후에 확인합니다. "
                             "납부기한 칸은 이전 값 그대로이니 확인하세요.")

    # ── 거래처 명부 · 작업 대장 창 ──
    @staticmethod
    def _fmt_bizno(b: str) -> str:
        d = "".join(c for c in str(b) if c.isdigit())
        return f"{d[:3]}-{d[3:5]}-{d[5:]}" if len(d) == 10 else str(b)

    def _open_roster(self):
        if getattr(self, "_roster_win", None) is not None:
            try:
                if self._roster_win.winfo_exists():
                    self._roster_win.lift()
                    return
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        self._roster_win = win
        win.title("거래처 명부 · 작업 대장")
        win.geometry("1060x680")
        win.configure(bg=BG)

        # ── 명부 (담당 거래처 — 엑셀/CSV 가져오기) ──
        tk.Label(win, text="거래처 명부", bg=BG, fg=INK,
                 font=(FONT, 11, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=14)
        tv = ttk.Treeview(win, columns=("name", "bizno", "ceo"), show="headings", height=8)
        for c, t, w in (("name", "업체명", 340), ("bizno", "사업자등록번호", 150),
                        ("ceo", "대표자명", 130)):
            tv.heading(c, text=t)
            tv.column(c, width=w, anchor="w")

        def refresh_clients():
            tv.delete(*tv.get_children())
            for r in roster.load_clients():
                tv.insert("", "end", values=(r["name"], self._fmt_bizno(r["bizno"]),
                                             r.get("ceo", "")))

        def do_import():
            p = filedialog.askopenfilename(
                title="명부 파일 선택 (엑셀/CSV)", parent=win,
                filetypes=[("Excel/CSV", "*.xlsx *.csv"), ("모든 파일", "*.*")])
            if not p:
                return
            try:
                rows = roster.import_table(p)
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("가져오기 실패", str(e)[:200], parent=win)
                return
            if not rows:
                messagebox.showwarning(
                    "가져오기", "인식된 행이 없습니다.\n"
                    "열 제목에 '업체명'과 '사업자등록번호'가 있는지 확인해주세요.", parent=win)
                return
            roster.save_clients(rows)
            refresh_clients()
            messagebox.showinfo("가져오기 완료", f"{len(rows)}개 업체를 등록했습니다.", parent=win)

        def do_delete():
            sel = tv.selection()
            if not sel:
                return
            drop = {"".join(c for c in str(tv.item(i)["values"][1]) if c.isdigit())
                    for i in sel}
            rows = [r for r in roster.load_clients() if r["bizno"] not in drop]
            roster.save_clients(rows)
            refresh_clients()

        # 수기 신고분 등록 — 명부에서 선택한 업체를 납부서 출력 대기열(대장)에 추가
        v_add_ht = tk.BooleanVar(value=True)
        v_add_wt = tk.BooleanVar(value=True)

        def add_to_ledger():
            sel = tv.selection()
            if not sel:
                messagebox.showinfo("추가", "명부에서 업체를 먼저 선택하세요.", parent=win)
                return
            if not (v_add_ht.get() or v_add_wt.get()):
                messagebox.showinfo("추가", "홈택스/위택스 중 하나 이상 체크하세요.", parent=win)
                return
            picked_biz = {"".join(c for c in str(tv.item(i)["values"][1]) if c.isdigit())
                          for i in sel}
            clients_sel = [c for c in roster.load_clients() if c["bizno"] in picked_biz]
            from datetime import date as _d
            n = roster.add_manual(clients_sel, ht=v_add_ht.get(), wt=v_add_wt.get(),
                                  filed_at=_d.today().strftime("%Y-%m-%d"))
            refresh_ledger()
            messagebox.showinfo("추가 완료",
                                f"{n}개 업체를 출력 대기로 등록했습니다.\n"
                                "납부서 단계(⑥⑦)를 실행하면 처리됩니다.", parent=win)

        RButton(bar, "엑셀/CSV 가져오기", do_import, kind="mini", bg=BG,
                width=130, height=30, font=(FONT, 9, "bold")).pack(side="left")
        RButton(bar, "선택 삭제", do_delete, kind="mini", bg=BG,
                width=80, height=30, font=(FONT, 9, "bold")).pack(side="left", padx=6)
        RButton(bar, "선택 업체를 출력 대기로 추가 →", add_to_ledger, kind="mini", bg=BG,
                width=190, height=30, font=(FONT, 9, "bold")).pack(side="left", padx=(12, 4))
        tk.Checkbutton(bar, text="홈택스", variable=v_add_ht, bg=BG,
                       font=(FONT, 9)).pack(side="left")
        tk.Checkbutton(bar, text="위택스", variable=v_add_wt, bg=BG,
                       font=(FONT, 9)).pack(side="left")
        tk.Label(bar, text="(수기 신고분용)", bg=BG, fg=MUTE,
                 font=(FONT, 8)).pack(side="left", padx=4)
        tv.pack(fill="x", padx=14, pady=(4, 12))

        # ── 이번 달 작업 대장 ──
        tk.Label(win, text=f"작업 대장 ({roster.current_ym()})", bg=BG, fg=INK,
                 font=(FONT, 11, "bold")).pack(anchor="w", padx=14, pady=(2, 2))
        bar2 = tk.Frame(win, bg=BG)
        bar2.pack(fill="x", padx=14)
        lv = ttk.Treeview(win, columns=("name", "bizno", "ht", "wt", "htn", "wtn", "htd", "wtd"),
                          show="headings", height=14)
        for c, t, w in (("name", "업체명", 210), ("bizno", "사업자번호", 105),
                        ("ht", "원천세 신고", 120), ("wt", "지방세 신고", 90),
                        ("htn", "홈택스 납부서", 90), ("wtn", "위택스 납부서", 90),
                        ("htd", "홈택스 접수증·신고서", 120), ("wtd", "위택스 신고서", 90)):
            lv.heading(c, text=t)
            lv.column(c, width=w, anchor="w")
        MARK = {"done": "✓ 출력됨", "none": "— 없음", "skip": "건너뜀", "": "미출력"}

        def mark(side: dict, field: str) -> str:
            return MARK.get(side.get(field, ""), "미출력") if side.get("filed_at") else "-"

        def refresh_ledger():
            lv.delete(*lv.get_children())
            entries = roster.load_ledger()
            for key, e in sorted(entries.items(), key=lambda kv: kv[1].get("name", "")):
                ht, wt = e.get("ht", {}), e.get("wt", {})
                lv.insert("", "end", iid=key, values=(
                    e.get("name", ""), self._fmt_bizno(e.get("bizno", "")),
                    ("✓ " + str(ht.get("filed_at", ""))[:16]) if ht.get("filed_at") else "-",
                    ("✓ " + str(wt.get("filed_at", ""))[:10]) if wt.get("filed_at") else "-",
                    mark(ht, "napbu"), mark(wt, "napbu"), mark(ht, "docs"), mark(wt, "docs"),
                ))

        def clear_print_marks():
            sel = lv.selection()
            if not sel:
                messagebox.showinfo("재출력", "재출력할 행을 먼저 선택하세요.", parent=win)
                return
            entries = roster.load_ledger()
            for key in sel:
                if key in entries:
                    for side in ("ht", "wt"):
                        s = entries[key].setdefault(side, {})
                        s["napbu"] = ""
                        s["docs"] = ""
            roster.save_ledger(entries)
            refresh_ledger()

        def skip_rows():
            sel = lv.selection()
            if not sel:
                messagebox.showinfo("건너뛰기", "건너뛸 행을 먼저 선택하세요.", parent=win)
                return
            entries = roster.load_ledger()
            for key in sel:
                if key in entries:
                    for side in ("ht", "wt"):
                        s = entries[key].setdefault(side, {})
                        for field in ("napbu", "docs"):
                            if s.get("filed_at") and not s.get(field):
                                s[field] = "skip"
            roster.save_ledger(entries)
            refresh_ledger()

        RButton(bar2, "새로고침", refresh_ledger, kind="mini", bg=BG,
                width=80, height=30, font=(FONT, 9, "bold")).pack(side="left")
        RButton(bar2, "선택행 출력기록 지우기(재출력)", clear_print_marks, kind="mini", bg=BG,
                width=200, height=30, font=(FONT, 9, "bold")).pack(side="left", padx=6)
        RButton(bar2, "선택행 건너뛰기", skip_rows, kind="mini", bg=BG,
                width=120, height=30, font=(FONT, 9, "bold")).pack(side="left")
        tk.Label(bar2, text="신고하면 자동 기입되고, 출력 단계(④~⑦)는 '미출력' 칸만 처리합니다",
                 bg=BG, fg=MUTE, font=(FONT, 8)).pack(side="left", padx=8)
        lv.pack(fill="both", expand=True, padx=14, pady=(4, 14))

        refresh_clients()
        refresh_ledger()

    def _on_close(self):
        """창 닫기 — 세션 브라우저 정리 후 종료."""
        try:
            if self.session_loop is not None and self.session is not None:
                fut = asyncio.run_coroutine_threadsafe(self.session.close(), self.session_loop)
                fut.result(timeout=5)
        except Exception:
            pass
        self.root.destroy()

    # ── UI ──
    def _build_ui(self):
        # 헤더
        head = tk.Frame(self.root, bg=HEAD)
        head.pack(fill="x", side="top")
        hin = tk.Frame(head, bg=HEAD)
        hin.pack(fill="x", padx=24, pady=(18, 16))
        tk.Label(hin, text="인건비 신고 자동화", bg=HEAD, fg="#FFFFFF",
                 font=(FONT, 18, "bold")).pack(anchor="w")
        tk.Label(hin, text="홈택스 · 위택스   |   원천세 파일변환 신고 → 간이지급명세서 제출 → 납부서·서류 PDF·출력",
                 bg=HEAD, fg="#94A3B8", font=(FONT, 9)).pack(anchor="w", pady=(3, 0))
        tk.Frame(self.root, bg=ACCENT, height=3).pack(fill="x", side="top")

        # 푸터(버튼) — 하단 고정
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", side="bottom", padx=20, pady=(8, 14))
        self.start_btn = RButton(footer, "▶  시작", self._start, kind="primary", bg=BG, width=130)
        self.start_btn.pack(side="left")
        RButton(footer, "■  중단", self._stop_clicked, kind="ghost", bg=BG, width=110).pack(side="left", padx=8)
        RButton(footer, "명부·대장", self._open_roster, kind="ghost", bg=BG, width=110).pack(side="left")
        RButton(footer, "오늘 파일 불러오기", self._load_today_files, kind="ghost", bg=BG,
                width=160).pack(side="left", padx=(8, 0))
        self.status_var = tk.StringVar(value="대기 중")
        tk.Label(footer, textvariable=self.status_var, bg=BG, fg=MUTE,
                 font=(FONT, 9)).pack(side="right", pady=4)
        self.hint_var = tk.StringVar()
        tk.Label(footer, textvariable=self.hint_var, bg=BG, fg="#B45309",
                 font=(FONT, 9), wraplength=420, justify="left").pack(side="left", padx=14)

        # 로그 — 푸터 위 고정
        logwrap = tk.Frame(self.root, bg=BG)
        logwrap.pack(fill="x", side="bottom", padx=20, pady=(0, 0))
        tk.Label(logwrap, text="실행 로그", bg=BG, fg=MUTE, font=(FONT, 9, "bold")).pack(anchor="w", pady=(0, 4))
        lt = tk.Frame(logwrap, bg=CONSOLE_BG, highlightbackground=BORDER, highlightthickness=1)
        lt.pack(fill="both")
        self.log_text = tk.Text(lt, height=6, wrap="word", bg=CONSOLE_BG, fg=CONSOLE_FG,
                                relief="flat", font=(MONO, 9), insertbackground=CONSOLE_FG,
                                padx=12, pady=8, borderwidth=0)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(lt, orient="vertical", command=self.log_text.yview)
        lsb.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=lsb.set)
        self.log_text.tag_config("ok", foreground="#4ADE80")
        self.log_text.tag_config("fail", foreground="#F87171")
        self.log_text.tag_config("info", foreground="#7DD3FC")
        self.log_text.tag_config("accent", foreground="#A5B4FC")

        # 왼쪽 — 원천세 파일 속 업체 (입력칸보다 먼저 만들어야 파일 칸 trace가 패널을 찾는다)
        self._build_company_panel(self.root)

        # 중앙 — 스크롤 영역
        scroll = tk.Frame(self.root, bg=BG)
        scroll.pack(fill="both", expand=True, side="left")
        canvas = tk.Canvas(scroll, bg=BG, highlightthickness=0)
        vsb = ttk.Scrollbar(scroll, orient="vertical", command=canvas.yview)
        body = tk.Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        # 위: [실행 단계 | 옵션] 같은 높이로 나란히. 아래: [입력 정보] 전체 폭(긴 경로 잘 보이게).
        top = tk.Frame(body, bg=BG)
        top.pack(fill="x")
        top.columnconfigure(0, weight=1, uniform="t")
        top.columnconfigure(1, weight=1, uniform="t")
        top.rowconfigure(0, weight=1)
        tl = tk.Frame(top, bg=BG)
        tl.grid(row=0, column=0, sticky="nsew", padx=(20, 8))
        tr = tk.Frame(top, bg=BG)
        tr.grid(row=0, column=1, sticky="nsew", padx=(8, 20))
        self._build_phase_card(tl, expand=True)
        self._build_option_card(tr, expand=True)

        bottom = tk.Frame(body, bg=BG)
        bottom.pack(fill="x", padx=20)
        self._build_input_card(bottom)
        self._setup_validation()

    def _card(self, parent, title, subtitle=None, expand=False):
        fill = "both" if expand else "x"
        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill=fill, expand=expand, padx=0, pady=(12, 0))
        c = tk.Frame(wrap, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        c.pack(fill=fill, expand=expand)
        head = tk.Frame(c, bg=CARD)
        head.pack(fill="x", padx=16, pady=(11, 4))
        tk.Label(head, text=title, bg=CARD, fg=INK, font=(FONT, 11, "bold")).pack(side="left")
        if subtitle:
            tk.Label(head, text=subtitle, bg=CARD, fg=MUTE, font=(FONT, 8)).pack(side="left", padx=(8, 0))
        return c

    def _build_phase_card(self, parent, expand=False):
        c = self._card(parent, "실행 단계", "전부 체크 = 연속 실행 · 일부만 체크 = 선택 실행", expand=expand)
        for i, mod in enumerate(ALL_PHASES, 1):
            row = tk.Frame(c, bg=CARD)
            row.pack(fill="x", padx=16, pady=2)
            # 기본 선택: 신고 3종 + 납부서 2종. 접수증·신고서 출력(4·5)은 실무상 드물어 OFF.
            var = tk.BooleanVar(value=mod.KEY not in ("hometax_docs", "wetax_docs"))
            self._phase_vars[mod.KEY] = var
            Toggle(row, var, CARD).pack(side="left")
            site = getattr(mod, "SITE", "")
            if site in SITE_BADGE:
                bgc, fgc = SITE_BADGE[site]
                tk.Label(row, text=site, bg=bgc, fg=fgc, font=(FONT, 8, "bold"),
                         padx=7, pady=1).pack(side="left", padx=(12, 8))
            tk.Label(row, text=f"{i}.  {mod.LABEL}", bg=CARD, fg=INK,
                     font=(FONT, 10)).pack(side="left")
            pill = Pill(row, CARD)
            pill.pack(side="right")
            self._phase_pills[mod.KEY] = pill
        tk.Frame(c, bg=CARD, height=6).pack()

    def _build_input_card(self, parent):
        c = self._card(parent, "입력 정보")
        form = tk.Frame(c, bg=CARD)
        form.pack(fill="x", padx=16, pady=(2, 12))
        form.columnconfigure(1, weight=1)

        self.var_name = tk.StringVar()
        self.var_bizno = tk.StringVar()
        self.var_ht_file = tk.StringVar()
        self.var_wt_file = tk.StringVar()
        self.var_filepw = tk.StringVar()
        self.var_outdir = tk.StringVar()  # 기본값 비움 — PDF 모드에서 필수 검증 대상

        # 짧은 입력 4개(업체명·사업자번호·납부기한·비밀번호)를 한 줄에 — 세로 압축
        self.var_napbu_due = tk.StringVar()
        pair = tk.Frame(form, bg=CARD)
        pair.grid(row=form.grid_size()[1], column=0, columnspan=3, sticky="ew", pady=3)
        for col in (1, 3, 5, 7):
            pair.columnconfigure(col, weight=1)

        def _pair_label(col, title, hint):
            lab = tk.Frame(pair, bg=CARD)
            lab.grid(row=0, column=col, sticky="w", padx=(2 if col == 0 else 12, 8))
            tk.Label(lab, text=title, bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
            tk.Label(lab, text=hint, bg=CARD, fg=MUTE, font=(FONT, 8)).pack(anchor="w")

        def _pair_entry(col, var, secret=False):
            e = tk.Entry(pair, textvariable=var, font=(FONT, 10), bg="#FFFFFF", fg=INK,
                         relief="flat", highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=ACCENT, insertbackground=INK,
                         show=("●" if secret else ""))
            e.grid(row=0, column=col, sticky="ew", ipady=5)

        _pair_label(0, "업체명 (선택)", "접수증·단건 파일명용")
        _pair_entry(1, self.var_name)
        _pair_label(2, "사업자등록번호", "조회용 10자리 (- 없이)")
        _pair_entry(3, self.var_bizno)
        _pair_label(4, "납부기한 (선택)", "납부서 파일명용")
        _pair_entry(5, self.var_napbu_due)
        _pair_label(6, "파일 비밀번호", "세무사랑 공용")
        _pair_entry(7, self.var_filepw)   # 마스킹 없이 표시 (사용자 요청)

        # 저장된 설정 복원 — 납부기한(입력 형식 그대로)·파일 비밀번호는 실행 간 기억
        s = load_settings()
        try:
            self.var_filepw.set(
                base64.b64decode(s.get("file_password_b64", "")).decode("utf-8"))
        except Exception:
            pass
        self.var_napbu_due.set(s.get("napbu_due", ""))
        self._field(form, "홈택스 원천세 변환파일", self.var_ht_file, pick="file")
        self.var_ht_file.trace_add("write", lambda *a: self._preview_ht_file())
        self._field(form, "위택스 특별징수 파일", self.var_wt_file, pick="file")
        self._field(form, "PDF 저장 폴더", self.var_outdir, pick="dir")

        # 간이지급명세서 — 제목·종류 드롭다운·파일을 한 줄에 (동적 행, 종류 하나당 제출 1회)
        sec = tk.Frame(c, bg=CARD)
        sec.pack(fill="x", padx=16, pady=(4, 12))
        self._jigup_wrap = tk.Frame(sec, bg=CARD)
        self._jigup_wrap.pack(fill="x")
        self._jigup_wrap.columnconfigure(1, weight=1)
        jt = tk.Frame(self._jigup_wrap, bg=CARD)
        jt.grid(row=0, column=0, sticky="nw", padx=(2, 12), pady=3)
        tk.Label(jt, text="간이지급명세서", bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
        tk.Label(jt, text="종류마다 개별 제출", bg=CARD, fg=MUTE, font=(FONT, 8)).pack(anchor="w")
        self._jigup_rows: list[dict] = []
        self._jigup_row_seq = 0
        self._add_jigup_row()
        # 가로로 긴 '추가' 버튼 — 행들 아래 전체 폭
        addbtn = tk.Label(sec, text="＋  간이지급명세서 추가", bg="#F1F5F9", fg=ACCENT,
                          font=(FONT, 9, "bold"), pady=6, cursor="hand2")
        addbtn.pack(fill="x", pady=(6, 0))
        addbtn.bind("<Button-1>", lambda e: self._add_jigup_row())
        addbtn.bind("<Enter>", lambda e: addbtn.configure(bg=ACCENT_SOFT))
        addbtn.bind("<Leave>", lambda e: addbtn.configure(bg="#F1F5F9"))

    def _add_jigup_row(self):
        row = tk.Frame(self._jigup_wrap, bg=CARD)
        row.grid(row=self._jigup_row_seq, column=1, sticky="ew", pady=2)
        self._jigup_row_seq += 1
        tvar = tk.StringVar()
        fvar = tk.StringVar()
        cb = ttk.Combobox(row, textvariable=tvar, values=JIGUP_TYPES, state="readonly",
                          width=28, font=(FONT, 9))
        cb.pack(side="left")
        e = tk.Entry(row, textvariable=fvar, font=(FONT, 9), bg="#FFFFFF", fg=INK,
                     relief="flat", highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=ACCENT, insertbackground=INK)
        e.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)
        e.bind("<FocusOut>", lambda ev, ent=e: ent.xview_moveto(1.0))

        def pick(v=fvar, ent=e):
            self._pick_file(v)
            ent.xview_moveto(1.0)
        RButton(row, "파일", pick, kind="mini", bg=CARD, width=50, height=28,
                font=(FONT, 9, "bold")).pack(side="left", padx=(6, 0))

        entry = {"type": tvar, "file": fvar, "frame": row}

        def remove():
            if len(self._jigup_rows) <= 1:   # 마지막 행은 지우는 대신 비움
                tvar.set("")
                fvar.set("")
                return
            self._jigup_rows.remove(entry)
            row.destroy()
            self._refresh_validation()
        RButton(row, "✕", remove, kind="mini", bg=CARD, width=30, height=28,
                font=(FONT, 9, "bold")).pack(side="left", padx=(4, 0))

        self._jigup_rows.append(entry)

        def on_file(*_a):
            # 파일 이름으로 종류를 알 수 있으면(SF 사업·SE 기타) 드롭다운을 맞춰 둔다
            known = ersfile.jigup_type_for(fvar.get())
            if known and tvar.get() != known:
                tvar.set(known)
            self._refresh_validation()
        tvar.trace_add("write", lambda *a: self._refresh_validation())
        fvar.trace_add("write", on_file)
        self._refresh_validation()

    def _jigup_jobs(self) -> list[tuple[str, str]]:
        """완성된 (종류, 파일) 행 목록."""
        return [(r["type"].get().strip(), r["file"].get().strip())
                for r in self._jigup_rows
                if r["type"].get().strip() and r["file"].get().strip()]

    def _field(self, parent, label, var, pick=None, hint=None, secret=False, extra=None):
        r = parent.grid_size()[1]
        lab = tk.Frame(parent, bg=CARD)
        lab.grid(row=r, column=0, sticky="w", padx=(2, 12), pady=3)
        tk.Label(lab, text=label, bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
        if hint:
            tk.Label(lab, text=hint, bg=CARD, fg=MUTE, font=(FONT, 8)).pack(anchor="w")
        e = tk.Entry(parent, textvariable=var, font=(FONT, 10), bg="#FFFFFF", fg=INK,
                     relief="flat", highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=ACCENT, insertbackground=INK,
                     show=("●" if secret else ""))
        e.grid(row=r, column=1, sticky="ew", ipady=5, pady=3)
        # 긴 경로는 끝부분(파일명/마지막 폴더)이 보이도록 — 입력칸 떠날 때 끝으로 스크롤.
        e.bind("<FocusOut>", lambda ev, ent=e: ent.xview_moveto(1.0))
        if pick:
            btns = tk.Frame(parent, bg=CARD)
            btns.grid(row=r, column=2, padx=(8, 2))
            def mk(kind_label, fn, v=var, ent=e):
                def cmd():
                    fn(v)
                    ent.xview_moveto(1.0)
                RButton(btns, kind_label, cmd, kind="mini", bg=CARD, width=54, height=32,
                        font=(FONT, 9, "bold")).pack(side="left", padx=1)
            if pick == "file":
                mk("파일", self._pick_file)
            elif pick in ("files", "both"):
                mk("파일", self._pick_files)   # 다중 선택 → ';' 연결
            if pick in ("dir", "both"):
                mk("폴더", self._pick_dir)
            if extra:
                RButton(btns, extra[0], extra[1], kind="mini", bg=CARD, width=70, height=32,
                        font=(FONT, 9, "bold")).pack(side="left", padx=1)

    def _build_option_card(self, parent, expand=False):
        c = self._card(parent, "옵션", expand=expand)
        opt = tk.Frame(c, bg=CARD)
        opt.pack(fill="x", padx=16, pady=(2, 12))

        self.var_mode = tk.StringVar(value="pdf")
        self.var_incname = tk.BooleanVar(value=True)
        self.var_disclose = tk.BooleanVar(value=True)
        self.var_napbu_wait = tk.StringVar(value="0")

        seg = tk.Frame(opt, bg=CARD)
        seg.pack(fill="x", pady=(0, 4))
        tk.Label(seg, text="서류 처리", bg=CARD, fg=INK, font=(FONT, 10)).pack(side="left")
        Segmented(seg, self.var_mode, [("pdf", "PDF 저장"), ("print", "출력(인쇄)")], CARD).pack(side="right")

        # 간이지급명세서 제출구분 (정기신고 기본, 수정·기한후는 지급연월 필요)
        self.var_jigup_type = tk.StringVar(value="정기신고")
        self.var_jigup_ym = tk.StringVar()
        jrow = tk.Frame(opt, bg=CARD)
        jrow.pack(fill="x", pady=3)
        jtxt = tk.Frame(jrow, bg=CARD)
        jtxt.pack(side="left")
        tk.Label(jtxt, text="간이지급명세서 제출구분", bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
        tk.Label(jtxt, text="수정·기한후는 지급연월(YYYY-MM)도 입력", bg=CARD, fg=MUTE,
                 font=(FONT, 8)).pack(anchor="w")
        # 라벨은 짧게(정기/수정/기한후), 내부 값은 홈택스 화면 표기 그대로(정기신고 등)
        jsel = tk.Frame(jrow, bg=CARD)
        jsel.pack(side="right")
        for short, val in (("정기", "정기신고"), ("수정", "수정신고"), ("기한후", "기한후신고")):
            tk.Radiobutton(jsel, text=short, variable=self.var_jigup_type, value=val,
                           bg=CARD, fg=INK, font=(FONT, 9), selectcolor="#FFFFFF",
                           activebackground=CARD).pack(side="left", padx=1)
        tk.Entry(jsel, textvariable=self.var_jigup_ym, font=(FONT, 10), width=10,
                 justify="center", bg="#FFFFFF", fg=INK, relief="flat", highlightthickness=1,
                 highlightbackground=BORDER, highlightcolor=ACCENT).pack(side="left", padx=(8, 0), ipady=4)
        self._switch(opt, "파일명에 업체명 포함", "여러 업체 서류 구분이 필요할 때", self.var_incname)
        self._switch(opt, "서류 개인정보 공개", "출력 서류에 주민번호 등 공개 표시", self.var_disclose)

        wrow = tk.Frame(opt, bg=CARD)
        wrow.pack(fill="x", pady=3)
        wtxt = tk.Frame(wrow, bg=CARD)
        wtxt.pack(side="left")
        tk.Label(wtxt, text="위택스 납부서 대기", bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
        tk.Label(wtxt, text="지방세 가상계좌 생성 대기 시간 (납부서 출력 전)", bg=CARD, fg=MUTE,
                 font=(FONT, 8)).pack(anchor="w")
        wbox = tk.Frame(wrow, bg=CARD)
        wbox.pack(side="right")
        tk.Label(wbox, text="분", bg=CARD, fg=MUTE, font=(FONT, 9)).pack(side="right", padx=(4, 0))
        tk.Entry(wbox, textvariable=self.var_napbu_wait, font=(FONT, 10), width=4, justify="center",
                 bg="#FFFFFF", fg=INK, relief="flat", highlightthickness=1,
                 highlightbackground=BORDER, highlightcolor=ACCENT).pack(side="right", ipady=3)

    def _switch(self, parent, label, hint, var):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=3)
        Toggle(row, var, CARD).pack(side="right")
        txt = tk.Frame(row, bg=CARD)
        txt.pack(side="left", fill="x", expand=True)
        tk.Label(txt, text=label, bg=CARD, fg=INK, font=(FONT, 10)).pack(anchor="w")
        tk.Label(txt, text=hint, bg=CARD, fg=MUTE, font=(FONT, 8),
                 wraplength=380, justify="left").pack(anchor="w")

    def _napbu_wait_seconds(self) -> int:
        """'위택스 납부서 대기' 분 입력 → 초. 파싱 실패 시 기본 3분."""
        raw = (self.var_napbu_wait.get() or "").strip().replace(",", ".")
        try:
            return max(0, int(round(float(raw) * 60)))
        except ValueError:
            return 180

    # ── 필수 입력 검증 ──
    def _setup_validation(self):
        watch = [self.var_name, self.var_bizno, self.var_ht_file,
                 self.var_wt_file, self.var_filepw, self.var_outdir,
                 self.var_mode, self.var_incname]
        for v in watch:
            v.trace_add("write", lambda *a: self._refresh_validation())
        for v in self._phase_vars.values():
            v.trace_add("write", lambda *a: self._refresh_validation())
        self._refresh_validation()

    def _missing(self) -> list[str]:
        """현재 선택/입력 기준 부족한 필수 항목 라벨 목록(없으면 빈 리스트)."""
        if not self._browsers_ready:
            return ["브라우저 구성요소 다운로드 완료 대기"]
        sel = {k for k, v in self._phase_vars.items() if v.get()}
        if not sel:
            return ["실행 단계 선택"]
        miss: list[str] = []

        def need(var, label):
            if not var.get().strip():
                miss.append(label)

        if "wetax_filing" in sel:
            need(self.var_wt_file, "위택스 특별징수 파일")
        if "hometax_filing" in sel:
            need(self.var_ht_file, "원천세 변환파일")
        if "jigup_filing" in sel:
            rows = [(r["type"].get().strip(), r["file"].get().strip())
                    for r in self._jigup_rows]
            if not any(t and f for t, f in rows):
                miss.append("간이지급명세서(종류+파일) 1행 이상")
            if any(bool(t) != bool(f) for t, f in rows):
                miss.append("간이지급명세서 행 완성(종류·파일 짝 맞추기)")
            # 파일 이름이 말하는 종류와 고른 종류가 다르면 막는다(다른 종류로 제출되면 정정 신고 필요)
            for t, f in rows:
                known = ersfile.jigup_type_for(f)
                if t and known and t != known:
                    miss.append(f"간이지급명세서 {Path(f).name}은 '{known}' 파일인데 '{t}'가 선택됨")
        # 칸과 다른 종류의 파일이면 시작을 막는다(위택스 칸에 홈택스 파일을 넣은 일이 있었음).
        checks = []
        if "hometax_filing" in sel:
            checks.append(("hometax", "원천세 칸", self.var_ht_file.get()))
        if "wetax_filing" in sel:
            checks.append(("wetax", "위택스 칸", self.var_wt_file.get()))
        if "jigup_filing" in sel:
            checks += [("jigup", "간이지급명세서 칸", r["file"].get()) for r in self._jigup_rows]
        for want, field, raw in checks:
            for f in raw.split(";"):
                other = ersfile.wrong_kind(f, want)
                if other:
                    miss.append(f"{field}에 {other} 파일이 들어 있음")
        if sel & {"wetax_filing", "hometax_filing", "jigup_filing"}:
            need(self.var_filepw, "파일 비밀번호")
        # 사업자등록번호는 일괄 모드(작업 대장)에선 불필요 — 단일 폴백 시에만 쓰여 필수 아님
        if (sel & {"hometax_docs", "wetax_docs", "hometax_napbu", "wetax_napbu"}) \
                and self.var_mode.get() == "pdf":
            need(self.var_outdir, "PDF 저장 폴더")

        seen, out = set(), []
        for m in miss:
            if m not in seen:
                seen.add(m)
                out.append(m)
        return out

    def _refresh_validation(self):
        miss = self._missing()
        self.start_btn.set_enabled(not miss)
        self.hint_var.set(("필요: " + ", ".join(miss)) if miss else "")

    # ── 파일 선택 ──
    def _pick_file(self, var):
        p = filedialog.askopenfilename(
            title="파일 선택",
            initialdir=ERSDATA_DIR if Path(ERSDATA_DIR).is_dir() else None)
        if p:
            var.set(p)

    def _pick_files(self, var):
        ps = filedialog.askopenfilenames(title="파일 선택 (여러 개 가능)")
        if ps:
            var.set(";".join(ps))

    def _pick_dir(self, var):
        p = filedialog.askdirectory(title="폴더 선택")
        if p:
            var.set(p)

    # ── 실행 ──
    def _start(self):
        if self._busy:
            messagebox.showinfo("실행 중", "이미 진행 중입니다. 끝난 뒤 다시 시작하세요.")
            return

        selected = [k for k, v in self._phase_vars.items() if v.get()]
        if not selected:
            messagebox.showwarning("단계 없음", "실행할 단계를 하나 이상 켜세요.")
            return

        inp = Inputs(
            name_label=self._name_label(),
            biz_no="".join(c for c in self.var_bizno.get() if c.isdigit()),
            hometax_convert_file=self.var_ht_file.get().strip(),
            jigup_jobs=self._jigup_jobs(),
            jigup_report_type=self.var_jigup_type.get(),
            jigup_pay_ym=self.var_jigup_ym.get().strip(),
            wetax_convert_file=self.var_wt_file.get().strip(),
            file_password=self.var_filepw.get(),
            napbu_due=self.var_napbu_due.get().strip(),
            output_dir=self.var_outdir.get().strip(),
            output_mode=self.var_mode.get(),
            auto_submit=True,  # 제출까지 자동(토글 제거 — 전 phase 실전 검증 완료)
            disclose_personal_info=self.var_disclose.get(),
            include_name=self.var_incname.get(),
            napbu_wait_sec=self._napbu_wait_seconds(),
        )

        self._stop = False
        for k in self._phase_vars:
            self._set_phase(k, "idle")
        self.log_text.delete("1.0", "end")
        self.status_var.set("실행 중…")

        # 실행 로그 파일 (실행마다 새로)
        logdir = Path(__file__).resolve().parent / "logs"
        logdir.mkdir(exist_ok=True)
        self._logfile = str(logdir / "run.log")
        try:
            open(self._logfile, "w", encoding="utf-8").close()
        except Exception:
            self._logfile = None

        def emit(kind, **kw):
            self.events.put({"kind": kind, **kw})

        async def main():
            try:
                await run_phases(self.session, selected, inp, emit,
                                 stop_check=lambda: self._stop)
            except asyncio.CancelledError:
                # 중단 버튼 = 즉시 취소. 화면이 어중간해도 phase는 시작 시 하드 리셋(goto)
                # 하므로 다음 실행은 깨끗하게 시작된다. 브라우저는 유지.
                emit("log", text="[i] 중단됨 — 즉시 종료 (브라우저 유지, 다음 실행 시 화면 자동 리셋)")
                emit("done")
            except Exception as e:  # noqa: BLE001
                emit("log", text=f"[!] 예외: {e}")
                emit("done")

        # 다음 실행을 위해 기억: 파일 비밀번호(살짝 가림) + 납부기한(입력 형식 그대로)
        save_settings({
            "file_password_b64": base64.b64encode(
                self.var_filepw.get().encode("utf-8")).decode("ascii"),
            "napbu_due": self.var_napbu_due.get().strip(),
        })

        self._ensure_session()
        self._busy = True
        self._run_fut = asyncio.run_coroutine_threadsafe(main(), self.session_loop)

    def _stop_clicked(self):
        self._stop = True
        if self._run_fut is not None and not self._run_fut.done():
            self._run_fut.cancel()   # 실행 중인 태스크 즉시 취소 (await 지점에서 끊김)
        self.status_var.set("중단됨")

    # ── 큐 폴링 ──
    def _poll(self):
        try:
            while True:
                evt = self.events.get_nowait()
                kind = evt["kind"]
                if kind == "log":
                    self._append_log(evt["text"])
                elif kind == "phase":
                    self._set_phase(evt["key"], evt["status"])
                elif kind == "status":
                    self.status_var.set(evt.get("text", ""))
                elif kind == "done":
                    self._busy = False
                    self.status_var.set("신고 오류로 중단 — 로그를 확인하세요" if evt.get("stopped")
                                        else "완료 — 다음 업체 입력 후 바로 시작 가능")
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _append_log(self, text: str):
        tag = ""
        t = text.lstrip()
        if t.startswith("[v]") or "✓" in t or t.startswith("[결과]"):
            tag = "ok"
        elif t.startswith("[!]"):
            tag = "fail"
        elif t.startswith("[i]"):
            tag = "info"
        self.log_text.insert("end", text + "\n", tag)
        self.log_text.see("end")
        # 파일에도 기록 — 실행 후 문제 분석용 (logs/run.log, 실행마다 초기화)
        if getattr(self, "_logfile", None):
            try:
                with open(self._logfile, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
            except Exception:
                pass

    def _set_phase(self, key: str, status: str):
        pill = self._phase_pills.get(key)
        if pill:
            pill.set(status)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
