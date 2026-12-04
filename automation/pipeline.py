"""파이프라인 — 브라우저 세션 유지 + 선택한 phase들을 순서대로 실행.

브라우저는 BrowserSession으로 GUI 수명 동안 유지된다: 첫 실행에서 launch+로그인하고,
실행이 끝나도 닫지 않아 다음 업체를 로그인 없이 이어서 처리할 수 있다.
phase는 서로 독립이라 한쪽 실패가 다음 phase를 자동으로 막지는 않는다(계속 진행, 결과만 기록).
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Callable

from playwright.async_api import async_playwright

from . import browser as B
from .phases import ALL_PHASES
from .phases.base import Inputs, PhaseResult

Emit = Callable[..., None]

SITE_SUB = {"홈택스": "hometax.go.kr", "위택스": "wetax.go.kr"}
# 여는 순서: 홈택스 먼저 → 위택스 나중(새 탭이 맨 앞 = 위택스부터 로그인 유도)
OPEN_ORDER = {"홈택스": 0, "위택스": 1}


# 실패하면 전체를 멈추는 신고 단계 (yangdo_auto #20과 같은 규칙)
FILING_KEYS = {"hometax_filing", "wetax_filing", "jigup_filing"}


def ordered_selected(selected_keys: list[str]):
    """선택된 key를 기본 순서(ALL_PHASES)대로 정렬해 phase 모듈 리스트 반환."""
    sel = set(selected_keys)
    return [p for p in ALL_PHASES if p.KEY in sel]


# 로그인 판정: 글자 전체가 '로그아웃'인 '보이는' 버튼/링크가 있어야 한다.
# 본문에 '로그아웃'이 있는지로 보면 안 된다 — 홈택스 로그인 화면에도 안내문
# "…반드시 [로그아웃]을 하시기 바랍니다"가 있어 로그인 전인데 통과해버린다(2026-12-04 실제 발생).
_LOGOUT_BTN_JS = """() => [...document.querySelectorAll('a, button, li, span, input')].some(e => {
    const t = ((e.innerText || e.value || '') + '').replace(/\\s+/g, '');
    if (!/^\\[?로그아웃\\]?$/.test(t)) return false;
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
})"""


async def _logged_in(page) -> bool:
    for frame in page.frames:
        try:
            if await frame.evaluate(_LOGOUT_BTN_JS):
                return True
        except Exception:
            continue
    return False


async def wait_logins(site_pages: dict, emit: Emit,
                      stop_check: Callable[[], bool] | None = None,
                      timeout: int = 600) -> bool:
    """필요한 사이트가 '전부' 로그인될 때까지 대기(2초 polling, 보이는 [로그아웃] 버튼 감지).

    이미 로그인된 사이트(세션 유지)는 첫 폴링에서 즉시 통과한다.
    하나라도 로그인 전이면 phase를 시작하지 않는다. 모두 완료 시 True.
    """
    def log(m):
        emit("log", text=m)

    pending = dict(site_pages)  # 사이트명 -> Page
    if not pending:
        return True
    emit("status", text="로그인 확인 중…")
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    notified = False
    while pending and loop.time() < deadline:
        if stop_check and stop_check():
            log("[i] 로그인 대기 중단됨.")
            return False
        for site, page in list(pending.items()):
            if await _logged_in(page):
                del pending[site]
                log(f"[v] {site} 로그인 확인")
        if not pending:
            log("[v] 모든 사이트 로그인 완료 — 자동 진행 시작")
            emit("status", text="실행 중…")
            return True
        if not notified:
            log(f"[i] 로그인 대기 — {', '.join(pending)} 에 각각 로그인하세요. "
                f"(최대 {timeout // 60}분, 자동 감지)")
            notified = True
        await asyncio.sleep(2)
    log(f"[!] 로그인 미완료: {', '.join(pending)} — 시작하지 않습니다.")
    return False


class BrowserSession:
    """GUI 수명 동안 유지되는 브라우저 세션.

    - ensure(): (필요 시) launch + 필요한 사이트 탭 확보 + 로그인 대기
    - 실행 사이에 브라우저를 닫지 않아 재로그인이 필요 없다
    - 서류 처리 모드(pdf/print)가 바뀌면 프린터 sticky 재설정을 위해 재시작
    """

    def __init__(self):
        self.pw = None
        self.ctx = None
        self.dialog_msgs: list = []
        self.output_mode: str | None = None

    def _alive(self) -> bool:
        if self.ctx is None:
            return False
        try:
            return bool(self.ctx.pages)  # 사용자가 창을 닫았으면 False/예외
        except Exception:
            return False

    async def ensure(self, sites_needed: list[str], output_mode: str, emit: Emit,
                     stop_check: Callable[[], bool] | None = None) -> dict | None:
        """브라우저·탭·로그인 준비. 성공 시 {사이트명: Page}, 실패/중단 시 None."""
        def log(m):
            emit("log", text=m)

        if self._alive() and self.output_mode != output_mode:
            log("[i] 서류 처리 모드 변경 감지 — 프린터 설정을 위해 브라우저를 재시작합니다.")
            await self.close()

        if not self._alive():
            # 브라우저 시작 구간은 취소(즉시 중단)로부터 보호 — 도중에 끊기면
            # 브라우저 프로세스가 고아로 남아 프로필 잠금이 걸릴 수 있다.
            await asyncio.shield(self._startup(output_mode, log))

        # 필요한 사이트 탭 확보 — 이미 열려 있으면 재사용(로그인 유지)
        pages: dict = {}
        to_open: list[str] = []
        for site in sorted(sites_needed, key=lambda s: OPEN_ORDER.get(s, 99)):
            p = B.find_page(self.ctx, SITE_SUB.get(site, site))
            if p is None:
                to_open.append(site)
            else:
                pages[site] = p
        if to_open:
            opened = await B.open_homepages(self.ctx, to_open, log=log)
            pages.update(opened)

        if not await wait_logins(pages, emit, stop_check):
            return None
        return pages

    async def _startup(self, output_mode: str, log) -> None:
        """브라우저 실행 — 잔재 정리 + sticky 프린터 설정 + launch."""
        await self.close()
        # 인쇄 대상(sticky)은 launch 전에만 적용 가능 — 모드에 맞게 설정
        if output_mode == "pdf":
            B.ensure_pdf_sticky_settings()
        else:
            prn = B.default_printer_name()
            if prn:
                B.ensure_sticky_printer(prn)
                log(f"[i] 인쇄 대상: 기본 프린터 '{prn}'")
            else:
                log("[!] 기본 프린터 조회 실패 — 이전 인쇄 대상이 그대로 사용될 수 있음")
        self.pw = await async_playwright().start()
        self.ctx = await B.launch(self.pw)
        await B.setup_context(self.ctx, self.dialog_msgs)
        self.output_mode = output_mode
        log("[i] Chromium 실행됨.")

    async def close(self):
        try:
            if self.ctx:
                await self.ctx.close()
        except Exception:
            pass
        try:
            if self.pw:
                await self.pw.stop()
        except Exception:
            pass
        self.ctx = None
        self.pw = None
        self.output_mode = None


async def run_phases(session: BrowserSession, selected_keys: list[str], inp: Inputs,
                     emit: Emit, stop_check: Callable[[], bool] | None = None
                     ) -> list[PhaseResult]:
    """세션 브라우저에서 선택 phase들을 실행. 끝나도 브라우저는 유지."""
    def log(msg: str):
        emit("log", text=msg)

    phases = ordered_selected(selected_keys)
    if not phases:
        log("[!] 실행할 phase가 없습니다.")
        emit("done", results=[])
        return []

    if inp.output_dir:
        Path(inp.output_dir).mkdir(parents=True, exist_ok=True)

    # 이번 실행 표시 — 신고 단계가 대장에 이 번호를 찍고, 같은 실행의 출력 단계는
    # 이 번호가 찍힌 업체만 돈다(이번 달 다른 업체까지 출력하지 않도록).
    inp.run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    inp.run_scoped = any(p.KEY in FILING_KEYS for p in phases)
    if inp.run_scoped:
        log("[i] 출력 단계는 이번 실행에서 신고한 업체만 처리합니다.")

    sites_needed: list[str] = []
    for mod in phases:
        s = getattr(mod, "SITE", None)
        if s and s not in sites_needed:
            sites_needed.append(s)

    results: list[PhaseResult] = []
    pages = await session.ensure(sites_needed, inp.output_mode, emit, stop_check)
    if pages is None:
        emit("done", results=results)
        return results

    ctx = session.ctx
    stopped = False
    for mod in phases:
        if stop_check and stop_check():
            log("[i] 중단됨.")
            break
        emit("phase", key=mod.KEY, status="run")
        log(f"[i] ===== {mod.LABEL} 시작 =====")
        try:
            res = await mod.run(ctx, inp, emit, stop_check=stop_check)
        except Exception as e:  # noqa: BLE001
            res = PhaseResult(mod.KEY, mod.LABEL, ok=False, reason=f"예외: {e}")
            log(f"[!] {mod.LABEL} 예외: {e}")
        results.append(res)
        emit("phase", key=mod.KEY, status="ok" if res.ok else "fail")
        tail = (f" / 접수 {res.receipt_no}" if res.receipt_no else "") + \
               (f" / {res.reason}" if res.reason else "")
        log(f"[{'v' if res.ok else '!'}] {mod.LABEL}: {'성공' if res.ok else '실패'}{tail}")

        # 신고가 실패하면 뒤의 신고·출력을 하지 않는다 — 계속 가면 한쪽 세금만 접수된 상태가
        # 남거나, 신고가 안 된 건의 납부서를 찾느라 헛돈다. 출력 단계 실패는 계속 진행한다.
        if mod.KEY in FILING_KEYS and not res.ok:
            stopped = True
            log(f"[!] 신고 단계 실패 — 이후 단계를 모두 멈춥니다. 원인을 고친 뒤 다시 시작하세요.")
            done = [r.label for r in results if r.key in FILING_KEYS and r.ok]
            if done:
                log(f"[!] 이미 제출된 신고: {done} — 금액이 바뀌면 이쪽도 다시 신고해야 합니다.")
            break

    if not stopped:
        log("[i] 전체 단계 종료 — 브라우저는 유지됩니다. 다음 업체를 입력하고 다시 시작하세요.")
    emit("done", results=results, stopped=stopped)
    return results


async def run_pipeline(selected_keys: list[str], inp: Inputs, emit: Emit,
                       stop_check: Callable[[], bool] | None = None) -> list[PhaseResult]:
    """1회성 실행(브라우저 종료까지) — 세션을 쓰지 않는 호출용 호환 래퍼."""
    session = BrowserSession()
    try:
        return await run_phases(session, selected_keys, inp, emit, stop_check)
    finally:
        await session.close()
