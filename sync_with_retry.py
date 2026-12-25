#!/usr/bin/env python3
"""
동기화 실행 순서 관리 (tm-sync.yml 에서 호출)

  1) 지난 실행에서 실패해 '미완료 목록'에 남은 근무를 먼저 한 번 더 동기화
  2) 결과와 상관없이 이번 근무를 동기화
  성공한 근무는 목록에서 지우고, 실패한 근무는 다음 실행 때 다시 시도한다.

예약 실행의 대상 근무는 '실제 시작 시각'이 아니라 '예약된 시각'으로 정한다 (자정을 넘겨 시작해도 동일).
  오전(05:37 KST) 예약 → 예약일 전날 NS / 오후(17:37 KST) 예약 → 예약일 DS

환경변수 (모두 선택)
  SCHEDULE   예약 cron 문자열 (예약 실행일 때만)
  SLOT       외부 예약 서비스 호출일 때: morning(전날 NS) / evening(당일 DS)
  IN_DATE, IN_SHIFT   수동 실행 대상
  IN_RETRY   수동 실행: 다시 동기화할 근무 목록  예) 2026-12-21:DS,2026-12-22:DS
종료 코드: 0 모두 성공 / 1 하나라도 실패
"""
import json, os, re, subprocess, sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

KST          = ZoneInfo("Asia/Seoul")
PENDING_FILE = os.environ.get("PENDING_FILE", "pending_sync.json")
MAX_RETRY    = 4      # 한 번 실행에서 재시도할 최대 근무 수 (나머지는 다음 실행으로)
# 외부 호출의 기준 시각(UTC). 실제 호출보다 넉넉히 이르게 잡아, 호출 시각을 조금 바꿔도 같은 날짜로 잡힌다.
SLOT_CRON    = {"morning": "0 19 * * *",    # 04:00 KST
                "evening": "0 7 * * *"}     # 16:00 KST
KEY_RE       = re.compile(r"\d{4}-\d{2}-\d{2}:(DS|NS)")


def scheduled_target(cron, now):
    """예약 cron(UTC) → 대상 근무. now 이전의 가장 최근 예약 시각을 기준으로 한다."""
    minute, hour = (int(x) for x in cron.split()[:2])
    slot = now.astimezone(timezone.utc).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    kst = slot.astimezone(KST)
    if kst.hour < 12:
        return f"{kst - timedelta(days=1):%Y-%m-%d}:NS"
    return f"{kst:%Y-%m-%d}:DS"


def current_target(now):
    """수동 실행에서 날짜·근무를 비웠을 때: 지금 근무 (DS 07~19시 / NS 19~07시)"""
    kst = now.astimezone(KST)
    if 7 <= kst.hour < 19:
        return f"{kst:%Y-%m-%d}", "DS"
    if kst.hour < 7:
        kst -= timedelta(days=1)
    return f"{kst:%Y-%m-%d}", "NS"


def load_pending():
    try:
        with open(PENDING_FILE, encoding="utf-8") as f:
            return [k for k in json.load(f) if KEY_RE.fullmatch(k)]
    except FileNotFoundError:
        return []
    except (ValueError, TypeError) as e:
        print(f"⚠ 미완료 목록을 읽지 못해 빈 목록으로 시작합니다: {e}")
        return []


def save_pending(keys):
    with open(PENDING_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(set(keys)), f)


def label(key):
    d, s = key.split(":")
    return f"{d} {s[0]}/{s[1]}"


def run_sync(key):
    d, s = key.split(":")
    env = {**os.environ, "SYNC_SCREENSHOT": f"sync-failure-{d}-{s}.png"}
    return subprocess.run([sys.executable, "sync_legacy_shift.py", "--date", d, "--shift", s], env=env).returncode == 0


def plan(env, pending, now):
    """(먼저 재시도할 근무들, 이번 근무 또는 None)"""
    schedule = env.get("SCHEDULE", "").strip() or SLOT_CRON.get(env.get("SLOT", "").strip(), "")
    if schedule:
        target = scheduled_target(schedule, now)
        return [k for k in sorted(pending) if k != target][:MAX_RETRY], target

    retry = [k.strip() for k in env.get("IN_RETRY", "").split(",") if k.strip()]
    d, s = env.get("IN_DATE", "").strip(), env.get("IN_SHIFT", "").strip()
    target = None
    if d or s or not retry:
        cur_d, cur_s = current_target(now)
        target = f"{d or cur_d}:{s or cur_s}"
    for k in retry + ([target] if target else []):
        if not KEY_RE.fullmatch(k):
            raise SystemExit(f"근무 형식 오류: {k} (예: 2026-12-21:DS)")
    return [k for k in retry if k != target], target


def main():
    pending = set(load_pending())
    retries, target = plan(os.environ, pending, datetime.now(timezone.utc))
    jobs = [(k, "재시도") for k in retries] + ([(target, "이번 근무")] if target else [])
    print("동기화 순서: " + " → ".join(f"{label(k)} ({kind})" for k, kind in jobs), flush=True)

    # 중간에 중단돼도 다음 실행이 이어받도록, 먼저 모두 미완료로 적고 성공할 때마다 지운다
    pending |= {k for k, _ in jobs}
    save_pending(pending)

    lines, failed = [], False
    for key, kind in jobs:
        print(f"\n── {label(key)} ({kind}) ──", flush=True)
        ok = run_sync(key)
        if ok:
            pending.discard(key)
            save_pending(pending)
        failed |= not ok
        lines.append(f"{'✅ 성공' if ok else '❌ 실패'}  {label(key)} ({kind})")

    if pending:
        lines.append("다음 예약 때 재시도: " + ", ".join(label(k) for k in sorted(pending)))
    print("\n" + "\n".join(lines), flush=True)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("detail<<SYNC_EOF\n" + "\n".join(lines) + "\nSYNC_EOF\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
