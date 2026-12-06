"""교대일지 API 진단 (1회성). TM 내용·이름은 출력하지 않고 구조·건수만 출력."""
import builtins, os, re, json
from collections import Counter
_print = builtins.print
import tm_bco2 as m

DATES = (os.environ.get("DIAG_DATES") or "2026-01-05,2026-03-10,2026-06-15,2026-07-20,2026-08-10").split(",")

def main():
    tok = m.get_auth_token()
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    for d in DATES:
        for sh in ("DS", "NS"):
            r = m._req("GET", f"{m.API_BASE}/shift-logs", params={"date": d, "shift": sh}, headers=h)
            if r is None:
                _print(f"[진단] {d} {sh} 응답 없음"); continue
            try:
                j = r.json()
            except Exception:
                _print(f"[진단] {d} {sh} HTTP {r.status_code} JSON 아님 len={len(r.text)}"); continue
            logs = j.get("logs") or []
            _print(f"[진단] {d} {sh} HTTP {r.status_code} ok={j.get('ok')} keys={sorted(j.keys())} logs={len(logs)}")
            _print(f"        roles={dict(Counter(l.get('role') for l in logs))} status={dict(Counter(l.get('status') for l in logs))} dates={dict(Counter(str(l.get('date'))[:10] for l in logs))}")
            for l in logs[:1]:
                _print(f"        logkeys={sorted(l.keys())}")
            for l in logs:
                ents = l.get("entries") or []
                _print(f"        - role={l.get('role')} status={l.get('status')} tmEntries={len(l.get('tmEntries') or [])} entries={len(ents)} cats={dict(Counter(e.get('category') for e in ents))} source={l.get('source') or l.get('legacy') or ''}")
            if not logs:
                _print(f"        raw(앞 300자, 구조만)={re.sub(r'[가-힣]+', '가', r.text[:300])}")
    # 사이트 JS 에서 API 경로 수집
    r = m._req("GET", "https://gs-shift-log.pages.dev/")
    if r is not None:
        srcs = re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', r.text)
        paths = set(re.findall(r'/api/[A-Za-z0-9_\-/]+', r.text))
        for s in srcs[:10]:
            u = s if s.startswith("http") else "https://gs-shift-log.pages.dev/" + s.lstrip("/")
            rr = m._req("GET", u)
            if rr is not None:
                paths |= set(re.findall(r'/api/[A-Za-z0-9_\-/]+', rr.text))
        _print(f"[진단] JS {srcs[:10]}")
        _print(f"[진단] API 경로 {sorted(paths)}")

if __name__ == "__main__":
    main()
