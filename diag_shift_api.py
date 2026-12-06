"""교대일지 API 진단 (1회성). TM 내용·이름은 출력하지 않고 구조·건수만 출력."""
import builtins, os, re, json
from collections import Counter
_print = builtins.print
import tm_bco2 as m

DATES = (os.environ.get("DIAG_DATES") or "2026-01-05,2026-03-10,2026-06-15,2026-07-20,2026-08-10").split(",")

def struct(o, depth=0):
    """값 대신 구조(키·타입·길이)만"""
    if depth > 3: return "…"
    if isinstance(o, dict): return {k: struct(v, depth+1) for k, v in list(o.items())[:40]}
    if isinstance(o, list): return [f"list[{len(o)}]"] + ([struct(o[0], depth+1)] if o else [])
    if isinstance(o, str): return f"str{len(o)}"
    return type(o).__name__

def legacy_probe(h):
    import requests
    r = m._req("GET", "https://gs-shift-log.pages.dev/")
    srcs = re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', r.text) if r is not None else []
    for s in srcs:
        if "cdn." in s: continue
        u = s if s.startswith("http") else "https://gs-shift-log.pages.dev/" + s.lstrip("/")
        rr = m._req("GET", u.replace("&amp;", "&"))
        if rr is None: continue
        for mm in re.finditer(r'function\s+\w*[Ll]egacy\w*To\w*\(|function\s+\w*[Cc]onvertLegacy\w*\(', rr.text):
            _print(f"[JS] {s[:30]} " + rr.text[mm.start():mm.start()+6000].replace("\n\n", "\n").replace("\n", " ⏎ "))
        for mm in []:
            a = max(0, mm.start()-250); _print(f"[JS] {s[:40]} …{rr.text[a:mm.end()+350]!r}")
    if True:
        return
    for d in ("2025-12-31", "2026-01-01", "2026-03-10", "2026-06-30", "2026-07-15", "2026-07-25"):
        for sh in ("DS", "NS"):
            r = m._req("GET", f"{m.API_BASE}/legacy-logs", params={"date": d, "shift": sh}, headers=h)
            j = r.json() if r is not None and r.status_code == 200 else {}
            it = j.get("items") or []
            _print(f"[레거시] {d} {sh} items={len(it)} roles={dict(Counter(i.get('role') for i in it))} status={dict(Counter(i.get('status') for i in it))}")
            for i in it:
                if i.get("role") in ("BCO2", "BO2"):
                    ents = i.get("entries") or []
                    _print(f"         {i.get('role')} entries={len(ents)} keys={sorted(ents[0].keys()) if ents else []} cats={dict(Counter(e.get('category') for e in ents))} tm={len(i.get('tmEntries') or [])} legacyPos={i.get('legacyPosition')}")
    return
    for path in ("legacy-logs", "ois-legacy-logs"):
        for params in ({"date": "2026-03-10", "shift": "DS"}, {"date": "2026-03-10"}, {}):
            r = m._req("GET", f"{m.API_BASE}/{path}", params=params, headers=h)
            if r is None: _print(f"[진단] {path} {params} 응답 없음"); continue
            try: j = r.json()
            except Exception: _print(f"[진단] {path} {params} HTTP {r.status_code} 비JSON {len(r.text)}"); continue
            _print(f"[진단] {path} {params} HTTP {r.status_code} 구조={json.dumps(struct(j), ensure_ascii=False)[:1500]}")

def main():
    tok = m.get_auth_token()
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    legacy_probe(h)
    if os.environ.get("DIAG_LEGACY_ONLY") == "1": return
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
