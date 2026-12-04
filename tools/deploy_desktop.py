"""지금 소스로 exe를 빌드해 바탕화면 실행 폴더에 덮어쓴다 (사무실 PC 로컬 갱신용).

사용:  python tools/deploy_desktop.py
- IngunbiAuto.exe가 실행 중이면 멈춘다(파일 잠금 → 반쯤 덮인 폴더 방지).
- _internal은 통째로 지우고 새로 넣는다(옛 파일 잔재 방지). 데이터(대장·설정)는
  exe 폴더가 아니라 %LOCALAPPDATA%\\IngunbiAuto 에 있어 건드리지 않는다.
- GitHub 릴리스와는 별개 — 직원 배포는 기존 절차(버전 올림 + gh release) 그대로.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist" / "IngunbiAuto"
TARGET = Path.home() / "OneDrive" / "바탕 화면" / "프로그램" / "IngunbiAuto"


def running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq IngunbiAuto.exe"],
                         capture_output=True, text=True, errors="replace").stdout
    return "IngunbiAuto.exe" in out


def main() -> int:
    if running():
        print("[!] IngunbiAuto.exe 실행 중 — 프로그램을 닫고 다시 실행하세요.")
        return 1
    print("[i] 빌드 중… (1~3분)")
    r = subprocess.run([sys.executable, "-m", "PyInstaller", "ingunbi_auto.spec",
                        "--noconfirm"], cwd=ROOT, capture_output=True, text=True,
                       errors="replace")
    if r.returncode != 0 or not (DIST / "IngunbiAuto.exe").is_file():
        print(r.stdout[-2000:], r.stderr[-3000:])
        print("[!] 빌드 실패 — 바탕화면 폴더는 그대로 둠")
        return 1
    if running():   # 빌드하는 사이에 켰을 수 있음
        print("[!] 빌드 중에 프로그램이 켜졌습니다 — 닫고 다시 실행하세요.")
        return 1
    TARGET.mkdir(parents=True, exist_ok=True)
    # OneDrive 폴더는 동기화 중 잠깐 잠길 수 있어 읽기전용 해제 + 몇 번 재시도
    def _onerr(fn, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            fn(path)
        except OSError:
            pass
    for _ in range(5):
        if not (TARGET / "_internal").exists():
            break
        shutil.rmtree(TARGET / "_internal", onerror=_onerr)
        time.sleep(2)
    if (TARGET / "_internal").exists():
        print("[!] 옛 _internal 폴더를 못 지움(OneDrive 잠금?) — 잠시 뒤 다시 실행하세요.")
        return 1
    shutil.copytree(DIST, TARGET, dirs_exist_ok=True)
    print(f"[v] 갱신 완료: {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
