"""
BCO2 / BO2 TM 1회성 백필 (기간 지정) → 노션 '#2 BLR Issue 현황'

- tm_bco2.py 를 그대로 불러와 '시작일'만 바꿔 실행한다. (tm_bco2.py 자체는 수정하지 않음)
  → 중복 판정(같은 날짜·같은 근무조, 설비번호 제거, 첫째 줄 80%), 노션 기존 항목 비교, 캐시 모두 동일
- 정기 예약 실행(tm-sync.yml)은 이 파일을 쓰지 않으므로 기존 방식 그대로 동작한다.

환경변수
  NOTION_TOKEN, SHIFT_PASSWORD   (필수, tm_bco2.py 와 동일)
  BACKFILL_START  시작일 YYYY-MM-DD (기본 2025-06-01)
  BACKFILL_END    종료일 YYYY-MM-DD (기본 오늘)
  DRY_RUN         1 이면 노션에 쓰지 않고 건수만 출력 (캐시도 저장하지 않음)
"""
import builtins
import os
from collections import Counter
from datetime import date

# tm_bco2 가 조용한 로그 모드에서 print 를 바꾸기 전에 원래 print 를 잡아 둔다 (건수 요약 출력용)
_print = builtins.print

import tm_bco2 as m  # noqa: E402

START   = date.fromisoformat(os.environ.get("BACKFILL_START") or "2025-06-01")
END     = date.fromisoformat(os.environ.get("BACKFILL_END") or date.today().isoformat())
DRY_RUN = os.environ.get("DRY_RUN", "1") == "1"


def _monthly(records):
    c = Counter(r["date"][:7] for r in records)
    return ", ".join(f"{k}:{c[k]}" for k in sorted(c)) or "없음"


# ── 기간 바꾸기 ───────────────────────────────
m.get_start_date = lambda: START

_orig_fetch = m.fetch_tm_records


def fetch_in_range(token):
    recs = _orig_fetch(token)
    recs = [r for r in recs if START.isoformat() <= r["date"][:10] <= END.isoformat()]
    _print(f"[백필] 크롤링(기간 내) {len(recs)}건 | 월별 {_monthly(recs)}")
    return recs


m.fetch_tm_records = fetch_in_range

_orig_dedupe = m.dedupe_across_positions


def dedupe_logged(records):
    out = _orig_dedupe(records)
    _print(f"[백필] 보직간 중복 제거 후 {len(out)}건 | 월별 {_monthly(out)}")
    return out


m.dedupe_across_positions = dedupe_logged

_orig_filter = m.filter_new_records


def filter_logged(records, existing, cache):
    _print(f"[백필] 노션 기존 항목 {len(existing)}건 (발행일자 {START} -3일 이후, 완료 포함)")
    out = _orig_filter(records, existing, cache)
    _print(f"[백필] 노션/캐시 중복 제외 후 신규 {len(out)}건 | 월별 {_monthly(out)}")
    return out


m.filter_new_records = filter_logged

if DRY_RUN:
    m.save_cache = lambda cache: None

    def _no_insert(records, cache):
        _print(f"[백필] DRY-RUN: 노션에 쓰지 않음. 실제 실행 시 {len(records)}건 입력 예정")
        sh = Counter(r["shift"] for r in records)
        po = Counter(r["position"] for r in records)
        _print(f"[백필] 근무조별 {dict(sh)} / 보직별 {dict(po)}")

    m.insert_to_notion = _no_insert


if __name__ == "__main__":
    _print(f"[백필] 기간 {START} ~ {END} | {'DRY-RUN (쓰기 없음)' if DRY_RUN else '실제 입력'}")
    m.main()
