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
import re
from collections import Counter
from datetime import date, timedelta

# tm_bco2 가 조용한 로그 모드에서 print 를 바꾸기 전에 원래 print 를 잡아 둔다 (건수 요약 출력용)
_print = builtins.print

import tm_bco2 as m  # noqa: E402

START   = date.fromisoformat(os.environ.get("BACKFILL_START") or "2026-01-01")
END     = date.fromisoformat(os.environ.get("BACKFILL_END") or date.today().isoformat())
DRY_RUN = os.environ.get("DRY_RUN", "1") == "1"


def _monthly(records):
    c = Counter(r["date"][:7] for r in records)
    return ", ".join(f"{k}:{c[k]}" for k in sorted(c)) or "없음"


# ── 기간 바꾸기 ───────────────────────────────
m.get_start_date = lambda: START

# ── 이전 업무일지(legacy) ─────────────────────
#   2026-07 이전 일지는 /api/shift-logs 에 없고 /api/legacy-logs 에만 있다.
#   사이트 변환 규칙: 일반 보직 body index 1 = 'TM 발행 내역' (한 칸에 여러 건이 줄바꿈으로 들어 있음)
#   → 같은 날짜·근무조에 신규 일지(BCO2/BO2)가 있으면 신규 일지를, 없으면 이전 일지를 쓴다.
LEGACY_STATUSES = {"결재완료", "결재요청", "작성중", "임시저장"}
EMPTY_RE  = re.compile(r'^[\s\-–—.·:]*(없음|특이사항\s*없음|해당\s*없음|무|none|n/?a)?[\s\-–—.·:]*$', re.I)
NUM_RE    = re.compile(r'^\s*\d+\s*[.)]\s*')
CONT_RE   = re.compile(r'^\s*[-–—·*>※ㄴ→]')


def split_legacy_tm(text: str) -> list:
    """'1. A\n- 보충\n2. B' → ['1. A\n- 보충', '2. B'].  번호가 없으면 '-'로 시작하지 않는 줄마다 1건"""
    lines = [ln.rstrip() for ln in (text or "").replace("\r", "").split("\n") if ln.strip()]
    numbered = any(NUM_RE.match(ln) for ln in lines)
    items = []
    for ln in lines:
        new_item = NUM_RE.match(ln) if numbered else not CONT_RE.match(ln)
        if new_item or not items:
            items.append(ln.strip())
        else:
            items[-1] += "\n" + ln.strip()
    return [t for t in items if not EMPTY_RE.match(t) and not EMPTY_RE.match(NUM_RE.sub("", t))]


def fetch_with_legacy(token):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    records, src = [], Counter()
    _print(f"[백필] 일지 수집 {START} ~ {END} (신규 일지 우선, 없으면 이전 일지)")
    cur = START
    while cur <= END:
        ds = cur.isoformat()
        for shift in ("DS", "NS"):
            got_new, recs = False, []
            r = m._req("GET", f"{m.API_BASE}/shift-logs", params={"date": ds, "shift": shift}, headers=headers)
            if r is not None and r.status_code == 200 and r.json().get("ok"):
                for log in r.json().get("logs", []):
                    role = log.get("role", "")
                    if role not in m.TARGET_POSITIONS:
                        continue
                    got_new = True
                    if log.get("status") not in m.ALLOWED_STATUSES:
                        continue
                    tms = log.get("tmEntries") or [e for e in log.get("entries", []) if e.get("category") == "TM 발행"]
                    for e in tms:
                        c = (e.get("content") or "").strip()
                        if not c:
                            continue
                        tag = (e.get("tag") or "").strip()
                        recs.append({"date": log.get("date", ds), "content": f"[{tag}] {c}" if tag and tag not in c else c,
                                     "position": role, "shift": shift})
            if got_new:
                src["신규"] += 1
            else:
                r = m._req("GET", f"{m.API_BASE}/legacy-logs", params={"date": ds, "shift": shift}, headers=headers)
                if r is not None and r.status_code == 200:
                    for it in (r.json().get("items") or []):
                        role = it.get("role", "")
                        if role not in m.TARGET_POSITIONS or it.get("status") not in LEGACY_STATUSES:
                            continue
                        for e in it.get("entries") or []:
                            if e.get("index") != 1:
                                continue
                            for c in split_legacy_tm(e.get("content") or ""):
                                recs.append({"date": (it.get("date") or ds)[:10], "content": c,
                                             "position": role, "shift": shift})
                    src["이전"] += 1
                else:
                    src["실패"] += 1
            for rec in recs:
                records += m.split_record(rec)      # 설비태그로 시작하는 줄은 별도 TM
        cur += timedelta(days=1)
    _print(f"[백필] 근무조 출처 {dict(src)} | 크롤링 {len(records)}건 | 월별 {_monthly(records)}")
    return records


def fetch_in_range(token):
    return fetch_with_legacy(token)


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
