"""Phase: 위택스 지방세(특별징수) 신고서 PDF저장/출력 (납부서 제외) — 작업 대장 순회 + 단일 폴백.

일괄 모드(기본): 대장에서 '위택스 신고됨 & 서류 미출력' 업체를 순회 — 납세자명으로 검색해
(이름+신고일자) 행의 발급출력 팝오버 → [신고서] → OZ 뷰어 → {저장폴더}\\{업체명}\\ 저장.
공용 인증서라 다른 직원 신고와 섞이므로 대장의 납세자명·신고일자로 행을 특정한다.
대장에 대상이 없으면 사업자번호 칸에 넣은 업체 1곳만 처리한다.
"""
from __future__ import annotations

from pathlib import Path

from .. import browser as B
from .. import pdf_save
from .. import roster
from .. import wetax as W
from .base import Inputs, PhaseResult

KEY = "wetax_docs"
LABEL = "위택스 신고서 출력"
SITE = "위택스"


def _company_dir(base: Path, name: str) -> Path:
    sub = pdf_save.sanitize_filename(name or "업체").replace(".pdf", "")
    d = base / sub
    d.mkdir(parents=True, exist_ok=True)
    return d


async def run(ctx, inp: Inputs, emit, stop_check=None) -> PhaseResult:
    log = lambda m: emit("log", text=m)
    res = PhaseResult(KEY, LABEL)

    out_base = Path(inp.output_dir) if inp.output_dir else (Path.home() / "Downloads")
    page = B.find_page(ctx, "wetax.go.kr")
    if page is None:
        res.reason = "위택스 페이지를 찾을 수 없음"
        log(f"[!] {res.reason}")
        return res
    await page.bring_to_front()
    verb = "저장" if inp.output_mode == "pdf" else "출력"

    ym, entries, pending = roster.pending("wt", "docs", run_id=inp.scope())
    if not pending:
        digits = "".join(c for c in (inp.biz_no or "") if c.isdigit())
        if inp.run_scoped:
            res.ok = True
            res.reason = "이번 실행에서 위택스 신고된 업체 없음"
            log(f"[i] {res.reason}")
            return res
        if len(digits) != 10:
            res.ok = True
            res.reason = "대장에 출력할 업체 없음(모두 완료 또는 위택스 신고 기록 없음)"
            log(f"[i] {res.reason}")
            return res
        summary = await W.print_singo(
            ctx, page, _company_dir(out_base, inp.name_label), digits, inp.name_label,
            output_mode=inp.output_mode, include_name=inp.include_name, log=log)
        res.outputs = summary.get("saved", [])
        failed = summary.get("failed", [])
        res.ok = bool(res.outputs) and not failed
        res.reason = f"{len(res.outputs)}건 {verb}" + (f", 실패: {failed}" if failed else " 완료")
        return res

    scope = "이번 실행 신고분" if inp.run_scoped else f"{ym} 대장 미출력분"
    log(f"[i] (위택스) 신고서 출력 대상 {len(pending)}곳 ({scope})")
    done = failed_n = 0
    for i, (key, e) in enumerate(pending, 1):
        if stop_check and stop_check():
            log("[i] 중단됨 — 지금까지 결과는 대장에 저장됨")
            break
        wt = e["wt"]
        name = e.get("name") or wt.get("wt_name", "")
        wt_name = wt.get("wt_name") or e.get("ceo") or name
        log(f"[i] (위택스) [{i}/{len(pending)}] {name} (납세자명 {wt_name})")
        fname = pdf_save.doc_name("신고서", ["지방세"], inp.include_name, name)
        outcome = await W.print_report_for(
            ctx, page, _company_dir(out_base, name), wt_name, wt.get("filed_at", ""),
            fname, "신고서", output_mode=inp.output_mode, log=log,
            biz_no=e.get("bizno") or roster.guess_bizno(wt_name, entries),
            amount=wt.get("amount", ""))
        if outcome == "done":
            res.outputs.append(fname)
            log(f"[v] (위택스) 신고서 {verb}: {fname}")
            wt["docs"] = "done"
            entries[key] = e
            roster.save_ledger(entries, ym)   # 건별 저장 — 중단돼도 진행 보존
            done += 1
        else:
            failed_n += 1

    res.ok = failed_n == 0
    res.reason = f"완료 {done} / 실패 {failed_n} (총 {len(pending)})"
    if failed_n:
        res.reason += " — 실패분은 다시 실행하면 재시도됩니다"
    return res
