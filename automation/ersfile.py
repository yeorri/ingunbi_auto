"""세무사랑 원천세 평문 변환파일(.01)에서 업체 명단 읽기.

고정길이 CP949 레코드. 업체마다 '21' 레코드가 하나씩 있다 (2026-11 실파일로 확인):
    [9:19] 사업자등록번호, [129:159] 상호, [361:369] 납부기한(YYYYMMDD)
위택스·간이지급명세서 파일은 암호화라 읽을 수 없다. 평문이 없으면 명단 없이 진행한다.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

# .enc를 다시 만들 때 예전 평문이 남아 있으면 다른 명단을 읽게 되므로 제작 시각 차이를 본다.
MAX_PLAIN_ENC_GAP_SEC = 600


def parse_companies(path) -> list[dict]:
    """평문 파일의 업체 목록 [{name, bizno, due}]. 사업자번호 기준 중복 제거."""
    out: dict[str, dict] = {}
    for rec in Path(path).read_bytes().replace(b"\r\n", b"\n").split(b"\n"):
        if rec[:2] != b"21":
            continue
        bizno = rec[9:19].decode("ascii", "replace")
        if not bizno.isdigit():
            continue
        out.setdefault(bizno, {
            "bizno": bizno,
            "name": rec[129:159].decode("cp949", "replace").strip(),
            "due": rec[361:369].decode("ascii", "replace"),
        })
    return list(out.values())


def companies_for(selected) -> tuple[list[dict], str]:
    """선택한 파일(.enc 또는 .01)에 대응하는 업체 목록과 안내문을 반환.

    명단을 못 읽어도 신고는 진행해야 하므로 예외를 던지지 않고 빈 목록을 돌려준다.
    """
    p = Path(selected or "")
    plain = p.with_suffix("") if p.suffix.lower() == ".enc" else p
    try:
        if not plain.is_file():
            return [], ""
        if plain != p and p.is_file() \
                and abs(p.stat().st_mtime - plain.stat().st_mtime) > MAX_PLAIN_ENC_GAP_SEC:
            return [], f"평문 파일 {plain.name}이(가) 암호화 파일과 제작 시각이 달라 명단을 읽지 않았습니다."
        return parse_companies(plain), ""
    except OSError as e:
        return [], f"평문 파일을 읽지 못했습니다: {str(e)[:60]}"


KIND_NAMES = {"hometax": "홈택스 원천세", "wetax": "위택스 특별징수", "jigup": "간이지급명세서"}


def file_kind(path) -> str:
    """세무사랑 파일 이름으로 종류 판별: hometax | wetax | jigup | ''(모르는 이름).

    칸에 다른 종류 파일을 넣고 제출하는 실수를 막는 용도. 모르는 이름은 막지 않는다.
    """
    name = Path(str(path or "").strip()).name
    if re.fullmatch(r"\d{8}C\d+\.\d+(\.enc)?", name, re.I):
        return "hometax"
    if re.fullmatch(r"\d{8}A\d+\.\d+", name, re.I):
        return "wetax"
    if _JIGUP_RE.fullmatch(name):
        return "jigup"
    return ""


# 간이지급명세서 파일 이름 앞 두 글자 → 홈택스 '명세서 종류' 드롭다운 표기 (2026-12 실파일로 확인).
# 사무소 사업자번호 뒤 7자리 + .433 은 같고 앞 글자만 다르다. 확인된 것만 넣는다 —
# 모르는 접두어는 종류를 비워 두고 사람이 고르게 한다(잘못된 종류로 제출되면 안 되므로).
JIGUP_PREFIX = {
    "SF": "간이지급명세서(거주자의 사업소득)",
    "SE": "간이지급명세서(거주자의 기타소득)",
}
_JIGUP_RE = re.compile(r"(?:%s)\d+\.\d+" % "|".join(JIGUP_PREFIX), re.I)


def jigup_type_for(path) -> str:
    """간이지급명세서 파일명으로 알 수 있는 종류(드롭다운 표기). 모르면 ''."""
    name = Path(str(path or "").strip()).name
    return JIGUP_PREFIX.get(name[:2].upper(), "") if _JIGUP_RE.fullmatch(name) else ""


def wrong_kind(path, want: str) -> str:
    """path가 want가 아닌 다른 종류로 판별되면 그 종류 이름, 아니면 ''."""
    kind = file_kind(path)
    return KIND_NAMES[kind] if kind and kind != want else ""


def find_today_files(folder, today: date | None = None) -> dict[str, list[Path]]:
    """폴더에서 오늘 만든 세무사랑 변환파일을 종류별로 찾는다.

    원천세·위택스는 파일명 앞의 날짜로, 날짜가 없는 간이지급명세서(SF 사업·SE 기타)는 수정일로 오늘 것만 고른다.
    고른 파일이 그대로 제출되므로 지난 파일과 양도세 파일은 후보에 넣지 않는다.
    원천세는 같은 번호의 .enc와 평문이 함께 있으면 .enc 하나로 센다.
    """
    today = today or date.today()
    day = today.strftime("%Y%m%d")
    found: dict[str, list[Path]] = {"hometax": [], "wetax": [], "jigup": []}
    root = Path(folder)
    if not root.is_dir():
        return found
    for p in sorted(root.iterdir()):
        if not p.is_file():
            continue
        if re.fullmatch(rf"{day}C\d+\.\d+(\.enc)?", p.name, re.I):
            found["hometax"].append(p)
        elif re.fullmatch(rf"{day}A\d+\.\d+", p.name, re.I):
            found["wetax"].append(p)
        elif _JIGUP_RE.fullmatch(p.name) \
                and date.fromtimestamp(p.stat().st_mtime) == today:
            found["jigup"].append(p)
    encrypted = {p.with_suffix("") for p in found["hometax"] if p.suffix.lower() == ".enc"}
    found["hometax"] = [p for p in found["hometax"] if p not in encrypted]
    return found


def common_due(companies: list[dict]) -> str:
    """전 업체의 납부기한이 같고 유효한 날짜면 YYYYMMDD, 아니면 ''(칸 하나로 표현 불가)."""
    dues = {c.get("due", "") for c in companies}
    if len(dues) != 1:
        return ""
    due = dues.pop()
    try:
        datetime.strptime(due, "%Y%m%d")
    except ValueError:
        return ""
    return due


def format_due_like(yyyymmdd: str, sample: str = "") -> str:
    """납부기한을 sample과 같은 표기로. 2026-10-12 / 26.10.12 / 10.12 / 20261012 등.

    파일명에 그대로 들어가는 값이라 사용자가 쓰던 형식을 유지한다. 모르는 형식이면 YY.MM.DD.
    """
    y, m, d = yyyymmdd[:4], yyyymmdd[4:6], yyyymmdd[6:8]
    pat = re.fullmatch(r"(\d{2}|\d{4})?(\D?)(\d{2})(\D?)(\d{2})", (sample or "").strip())
    if not pat:
        return f"{y[2:]}.{m}.{d}"
    year = {4: y, 2: y[2:]}.get(len(pat.group(1) or ""), "")
    return f"{year}{pat.group(2)}{m}{pat.group(4)}{d}"


def missing_companies(expected: list[dict], filed_rows: list[dict]) -> list[dict]:
    """파일 명단 중 신고내역에서 확인되지 않은 업체."""
    filed = {r.get("bizno") for r in filed_rows}
    return [c for c in expected if c["bizno"] not in filed]
