"""Phase: 홈택스 접수증·신고서 PDF저장/출력 (납부서 제외) — 작업 대장 순회(일괄) + 단일 폴백.

일괄 모드(기본): 대장에서 '홈택스 신고됨 & 서류 미출력' 업체를 순회 — 업체별로 신고내역
조회(사업자번호) → 대장의 접수번호 링크 → 개인정보 공개여부 적용 → 접수증 + 신고서를
{저장폴더}\\{업체명}\\ 에 저장 → 대장에 기록. 다시 실행하면 미출력분만 한다.
대장에 대상이 없으면 사업자번호 칸에 넣은 업체 1곳만 처리한다.
"""
from __future__ import annotations

from pathlib import Path

from .. import browser as B
from .. import hometax as H
from .. import pdf_save
from .. import roster
from .base import Inputs, PhaseResult

KEY = "hometax_docs"
LABEL = "홈택스 접수증·신고서 출력"
SITE = "홈택스"


def _company_dir(base: Path, name: str) -> Path:
    sub = pdf_save.sanitize_filename(name or "업체").replace(".pdf", "")
    d = base / sub
    d.mkdir(parents=True, exist_ok=True)
    return d


async def _print_one(ctx, page, inp: Inputs, out_dir: Path, name: str, bizno: str,
                     receipt: str, log) -> tuple[bool, list, list]:
    """업체 1곳 접수증·신고서 출력. (전부 성공 여부, 저장 파일, 실패 항목)."""
    keep = [p for p in ctx.pages if p is page or "hometax.go.kr" not in (p.url or "")]
    try:
        if not await H.navigate_to_inquiry(page, log):
            return False, [], ["신고내역 조회 화면 진입 실패"]
        if not await H.open_receipt_docs(ctx, page, bizno, log, receipt=receipt):
            return False, [], ["접수번호 링크 열기 실패"]
        summary = await H.print_documents(
            ctx, page, out_dir, name, disclose=inp.disclose_personal_info,
            output_mode=inp.output_mode, include_name=inp.include_name, log=log)
    finally:
        await H.close_extra_pages(ctx, keep, log)
    saved, failed = summary.get("saved", []), summary.get("failed", [])
    # 하나라도 실패하면 실패다 — 일부만 저장된 걸 성공으로 넘기면 빠진 서류를 모르고 지나간다.
    return bool(saved) and not failed, saved, failed


async def run(ctx, inp: Inputs, emit, stop_check=None) -> PhaseResult:
    log = lambda m: emit("log", text=m)
    res = PhaseResult(KEY, LABEL)

    out_base = Path(inp.output_dir) if inp.output_dir else (Path.home() / "Downloads")
    page = B.find_page(ctx, "hometax.go.kr")
    if page is None:
        res.reason = "홈택스 페이지를 찾을 수 없음"
        log(f"[!] {res.reason}")
        return res
    await page.bring_to_front()
    verb = "저장" if inp.output_mode == "pdf" else "출력"

    ym, entries, pending = roster.pending("ht", "docs", need_bizno=True, run_id=inp.scope())
    if not pending:
        digits = "".join(c for c in (inp.biz_no or "") if c.isdigit())
        if inp.run_scoped:
            res.ok = True
            res.reason = "이번 실행에서 홈택스 신고된 업체 없음"
            log(f"[i] {res.reason}")
            return res
        if len(digits) != 10:
            res.ok = True
            res.reason = "대장에 출력할 업체 없음(모두 완료 또는 신고 기록 없음)"
            log(f"[i] {res.reason}")
            return res
        ok, saved, failed = await _print_one(
            ctx, page, inp, _company_dir(out_base, inp.name_label), inp.name_label, digits, "", log)
        res.ok, res.outputs = ok, saved
        res.reason = f"{len(saved)}건 {verb}" + (f", 실패: {failed}" if failed else " 완료")
        return res

    scope = "이번 실행 신고분" if inp.run_scoped else f"{ym} 대장 미출력분"
    log(f"[i] (홈택스) 접수증·신고서 출력 대상 {len(pending)}곳 ({scope})")
    done = failed_n = 0
    for i, (key, e) in enumerate(pending, 1):
        if stop_check and stop_check():
            log("[i] 중단됨 — 지금까지 결과는 대장에 저장됨")
            break
        name = e.get("name") or e.get("bizno")
        log(f"[i] (홈택스) [{i}/{len(pending)}] {name}")
        ok, saved, failed = await _print_one(
            ctx, page, inp, _company_dir(out_base, name), name, e["bizno"],
            e["ht"].get("receipt", ""), log)
        res.outputs += saved
        if ok:
            e["ht"]["docs"] = "done"
            entries[key] = e
            roster.save_ledger(entries, ym)   # 건별 저장 — 중단돼도 진행 보존
            done += 1
        else:
            failed_n += 1
            log(f"[!] (홈택스) {name} — 실패: {failed}")

    res.ok = failed_n == 0
    res.reason = f"완료 {done} / 실패 {failed_n} (총 {len(pending)})"
    if failed_n:
        res.reason += " — 실패분은 다시 실행하면 재시도됩니다"
    return res
