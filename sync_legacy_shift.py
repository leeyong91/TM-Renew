#!/usr/bin/env python3
"""
GS Shift Log '동기화' 버튼 자동 클릭

화면의 [현재 근무 ○○○○년 ○○월 ○○일 D/S(N/S)] 옆 '동기화' 버튼과 같은 동작을 한다.
  동기화 버튼 → 보직 선택창(기본: 전체 선택) → '선택 보직 동기화' → 확인창 → 이전일지 동기화

- 기본: 한국시간 기준 '현재 근무'(DS 07~19시 / NS 19~07시, 07시 이전은 전날 NS) 1건
- 수동 실행: --date YYYY-MM-DD --shift DS|NS  (그 날짜·근무 1건)

환경변수
  SHIFT_PASSWORD     (필수) 로그인 비밀번호
  SHIFT_ACCOUNT_ID   (선택) 기본 2022008
  SHIFT_BASE_URL     (선택) 테스트용 주소 교체
  PW_CHROME_PATH     (선택) 시스템 Chrome 경로 (없으면 Playwright 기본 Chromium)
종료 코드: 0 성공(자료 없음 포함) / 1 실패
"""
import argparse, json, os, re, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE       = os.environ.get("SHIFT_BASE_URL", "https://gs-shift-log.pages.dev").rstrip("/")
ACCOUNT_ID = os.environ.get("SHIFT_ACCOUNT_ID", "2022008")
PASSWORD   = os.environ.get("SHIFT_PASSWORD", "")
KST        = ZoneInfo("Asia/Seoul")
ALL_ROLES  = ["파트장", "TGO", "BCO1", "BCO2", "TO", "BO1", "BO2"]
SHOT_PATH  = os.environ.get("SYNC_SCREENSHOT", "sync-failure.png")

# 화면에 잠깐 떴다 사라지는 안내(토스트)를 기록해 두는 스크립트
INIT_JS = """
(() => {
  window.__toasts = [];
  const seen = new WeakSet();
  const grab = (el) => {
    if (!el || seen.has(el)) return;
    seen.add(el);
    window.__toasts.push((el.textContent || '').replace(/\\s+/g, ' ').trim());
  };
  new MutationObserver((muts) => {
    for (const m of muts) for (const n of m.addedNodes) {
      if (n.nodeType !== 1) continue;
      if (n.matches && n.matches('.center-toast')) grab(n);
      else if (n.querySelector) n.querySelectorAll('.center-toast').forEach(grab);
    }
  }).observe(document, { childList: true, subtree: true });

  // 동기화 버튼이 '...'(진행 중)로 바뀐 적이 있는지 기록 (짧게 지나가도 놓치지 않도록)
  window.__syncBusySeen = false;
  new MutationObserver(() => {
    const b = document.getElementById('syncCurrentLegacyShiftButton');
    if (b && b.textContent.trim() === '...') window.__syncBusySeen = true;
  }).observe(document, { childList: true, subtree: true, characterData: true });
})();
"""


class SyncError(Exception):
    pass


def kst_current_shift(now=None):
    """사이트의 getCurrentShiftContext 와 같은 규칙 (한국시간)"""
    now = (now or datetime.now(KST)).astimezone(KST)
    if 7 <= now.hour < 19:
        return now.strftime("%Y-%m-%d"), "DS"
    if now.hour < 7:
        now -= timedelta(days=1)
    return now.strftime("%Y-%m-%d"), "NS"


def log(msg):
    print(f"[{datetime.now(KST):%H:%M:%S}] {msg}", flush=True)


def submit_login(page, tries=8):
    """사번·비밀번호를 넣고 로그인 요청이 실제로 나갈 때까지 반복한다.

    사이트는 로고 설정(/api/brand-settings) 응답을 받은 뒤 로그인 칸을 비운다.
    그 전에 입력하면 값이 지워지고, 빈 필수 칸 때문에 로그인 버튼을 눌러도 요청이 나가지 않는다.
    """
    for n in range(1, tries + 1):
        page.fill("#loginEmployeeId", ACCOUNT_ID)
        page.fill("#loginPassword", PASSWORD)
        try:
            with page.expect_request(lambda r: "/api/login" in r.url and r.method == "POST", timeout=5_000):
                page.click("#loginForm button[type=submit]")
            return
        except PWTimeout:
            log(f"로그인 요청이 나가지 않아 다시 입력합니다 ({n}/{tries})")
    raise SyncError("로그인 요청을 보내지 못했습니다")


def run_once(pw, work_date, shift, roles, timeout_s):
    launch_kw = {"headless": True}
    if os.environ.get("PW_CHROME_PATH"):
        launch_kw["executable_path"] = os.environ["PW_CHROME_PATH"]
    browser = pw.chromium.launch(**launch_kw)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900},   # 900px 이하면 모바일 화면으로 이동됨
                              timezone_id="Asia/Seoul", locale="ko-KR")
    ctx.add_init_script(INIT_JS)
    page = ctx.new_page()
    page.set_default_timeout(45_000)

    api_results, console_errors, dialogs = [], [], []

    def on_response(resp):
        if "/api/legacy-import" in resp.url and resp.request.method == "POST":
            api_results.append(resp)

    def on_console(msg):
        if msg.type == "error" and "동기화" in msg.text:
            console_errors.append(msg.text)

    def on_dialog(d):
        dialogs.append(d.message)
        d.accept()

    page.on("response", on_response)
    page.on("console", on_console)
    page.on("dialog", on_dialog)

    try:
        # ── 1. 로그인 ─────────────────────────────────────────
        log(f"접속: {BASE}/")
        page.goto(f"{BASE}/", wait_until="domcontentloaded")
        page.wait_for_selector("#loginForm, #syncCurrentLegacyShiftButton", state="visible")
        if "/mobile" in page.url:
            raise SyncError("모바일 화면으로 이동되었습니다 (viewport 확인 필요)")

        if page.locator("#loginForm").is_visible():
            log(f"로그인 중 (사번 {ACCOUNT_ID})")
            submit_login(page)
            page.wait_for_function(
                """() => {
                    const b = document.getElementById('syncCurrentLegacyShiftButton');
                    const e = document.getElementById('loginError');
                    return (b && b.offsetParent !== null) || (e && !e.hidden && e.textContent.trim());
                }""", timeout=60_000)
            if page.locator("#loginError").is_visible():
                raise SyncError("로그인 실패: " + page.locator("#loginError").inner_text().strip())
        page.wait_for_selector("#syncCurrentLegacyShiftButton", state="visible")
        log("로그인 완료")

        # ── 2. 동기화 대상 날짜·근무 지정 (한국시간 기준) ───────────
        page.evaluate(
            """async ([d, s]) => {
                const [y, m, dd] = d.split('-').map(Number);
                appState.selectedDate  = new Date(y, m - 1, dd);
                appState.selectedShift = s;
                try { if (typeof renderSelectedDate === 'function') renderSelectedDate(); } catch (e) {}
                try { if (typeof loadLegacyLogsForSelectedDate === 'function') await loadLegacyLogsForSelectedDate(); } catch (e) {}
                try { if (typeof renderLogTable === 'function') renderLogTable(); } catch (e) {}
                try { if (typeof updateShiftMemberCardStates === 'function') updateShiftMemberCardStates(); } catch (e) {}
            }""", [work_date, shift])
        context = page.evaluate("getCurrentShiftLegacySyncContext()")
        if not context or context.get("workDate") != work_date or context.get("currentShift") != shift:
            raise SyncError(f"동기화 대상 지정 실패: 요청 {work_date} {shift} / 화면 {context}")
        log(f"대상: {context['workDate']} {context['shiftLabel']}  (이전일지 {context['legacyDate']} {context['legacyShift']})")

        # ── 3. 동기화 버튼 → 보직 선택 → 확인 ────────────────────
        page.click("#syncCurrentLegacyShiftButton")
        page.wait_for_selector("#currentShiftSyncRoleModal:not([hidden])", state="visible")
        if roles:
            for inp in page.locator("[data-current-shift-sync-role]").all():
                inp.set_checked(inp.get_attribute("value") in roles)
        selected = page.eval_on_selector_all(
            "[data-current-shift-sync-role]",
            "els => els.filter(e => e.checked).map(e => e.value)")
        if not selected:
            raise SyncError("선택된 보직이 없습니다")
        log(f"선택 보직: {', '.join(selected)}")
        page.click("#confirmCurrentShiftSyncRoleButton")

        # ── 4. 완료 대기 (버튼이 '...' 로 바뀌었다가 '동기화' 로 복귀) ──
        started = True
        try:
            page.wait_for_function("window.__syncBusySeen === true", timeout=20_000)
        except PWTimeout:
            started = False
        if started:
            page.wait_for_function(
                "document.getElementById('syncCurrentLegacyShiftButton').textContent.trim() !== '...'",
                timeout=timeout_s * 1000)
        page.wait_for_timeout(1500)

        # ── 5. 결과 판정 ──────────────────────────────────────
        toasts = page.evaluate("window.__toasts || []")
        api_summary = None
        if api_results:
            r = api_results[-1]
            try:
                body = r.json()
            except Exception:
                body = {}
            api_summary = {"status": r.status, "success": body.get("success"),
                           "fetched": body.get("fetchedCount"), "created": body.get("createdCount"),
                           "updated": body.get("updatedCount"), "message": body.get("message")}
        log(f"확인창: {dialogs[-1].splitlines()[0] if dialogs else '(없음)'}")
        log(f"서버 응답: {json.dumps(api_summary, ensure_ascii=False)}")
        log(f"화면 안내: {toasts}")

        if api_summary and (api_summary["status"] >= 400 or api_summary["success"] is False):
            raise SyncError(f"서버 오류 응답: {api_summary}")
        if console_errors:
            raise SyncError("동기화 중 오류: " + " | ".join(console_errors))
        joined = " / ".join(toasts)
        if "동기화 완료" in joined:
            return {"result": "ok", "toasts": toasts, "api": api_summary, "context": context}
        if "자료가 없습니다" in joined:
            return {"result": "no-data", "toasts": toasts, "api": api_summary, "context": context}
        raise SyncError(f"완료 안내를 확인하지 못했습니다 (안내: {toasts or '없음'}, 확인창: {bool(dialogs)})")
    except Exception:
        try:
            page.screenshot(path=SHOT_PATH, full_page=False)
            log(f"실패 화면 저장: {SHOT_PATH}")
        except Exception:
            pass
        raise
    finally:
        ctx.close()
        browser.close()


def main():
    ap = argparse.ArgumentParser(description="GS Shift Log 현재 근무 이전일지 동기화")
    ap.add_argument("--date",  help="동기화할 날짜 YYYY-MM-DD (미지정: 현재 근무)")
    ap.add_argument("--shift", choices=["DS", "NS"], help="DS/NS (미지정: 현재 근무)")
    ap.add_argument("--roles", help="콤마로 구분한 보직 (미지정: 전체 선택, 화면 기본값과 동일)")
    ap.add_argument("--attempts", type=int, default=2, help="실패 시 재시도 횟수(기본 2)")
    ap.add_argument("--timeout", type=int, default=300, help="동기화 완료 대기(초, 기본 300)")
    args = ap.parse_args()

    if not PASSWORD:
        raise SystemExit("환경변수 누락: SHIFT_PASSWORD")
    if bool(args.date) != bool(args.shift) and (args.date or args.shift):
        # 한쪽만 주면 나머지는 현재 근무 값으로 보충
        cur_d, cur_s = kst_current_shift()
        args.date, args.shift = args.date or cur_d, args.shift or cur_s
    elif not args.date:
        args.date, args.shift = kst_current_shift()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        raise SystemExit(f"날짜 형식 오류: {args.date}")

    roles = [r.strip() for r in args.roles.split(",")] if args.roles else []
    bad = [r for r in roles if r not in ALL_ROLES]
    if bad:
        raise SystemExit(f"알 수 없는 보직: {bad} (가능: {ALL_ROLES})")

    log(f"한국시간 {datetime.now(KST):%Y-%m-%d %H:%M} / 동기화 대상 {args.date} {args.shift}")
    last_err = None
    with sync_playwright() as pw:
        for attempt in range(1, args.attempts + 1):
            try:
                res = run_once(pw, args.date, args.shift, roles, args.timeout)
                label = "완료" if res["result"] == "ok" else "자료 없음(정상)"
                summary = f"동기화 {label}: {args.date} {args.shift} | {' / '.join(res['toasts'])}"
                log("✅ " + summary)
                if os.environ.get("GITHUB_STEP_SUMMARY"):
                    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                        f.write(f"### 이전일지 동기화\n- {summary}\n")
                return 0
            except Exception as e:
                last_err = e
                log(f"❌ 시도 {attempt}/{args.attempts} 실패: {type(e).__name__}: {e}")
                if attempt < args.attempts:
                    time.sleep(20)
    log(f"⛔ 동기화 최종 실패: {last_err}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
