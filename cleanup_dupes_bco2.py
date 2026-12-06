"""
노션 '#2 BLR Issue 현황' 중복 TM 정리 (1회성, 수동)

- 상태가 완료 / 진행 중 / 시작 전 인 항목만 대상 (보관됨 제외)
- 같은 발행일자끼리만 비교. 판정은 tm_bco2.py 와 같은 compare() (설비번호 제거, 첫째 줄 80% 포함)
- DS/NS 에 같은 TM이 각각 발행된 경우는 정상(2건)이므로 지우지 않는다:
  교대일지에서 그날 그 TM이 몇 번(근무조별, 보직간 중복 제거 후) 나왔는지 세어서 그 수만큼은 남긴다.
- 남길 항목 우선순위: 완료 > 진행 중 > 시작 전 → 내용이 긴 쪽(보충설명) → 먼저 만든 쪽
- 삭제는 노션 휴지통 이동(archived) → 30일 안에 복구 가능

환경변수: NOTION_TOKEN, SHIFT_PASSWORD, DRY_RUN(기본 1)
로그(공개 레포)에는 TM 내용 없이 날짜·페이지 ID·상태·점수만 출력한다.
"""
import builtins
import os
from datetime import date

_print = builtins.print
import tm_bco2 as m  # noqa: E402

DRY_RUN = os.environ.get("DRY_RUN", "1") == "1"
STATUSES = {"완료", "진행 중", "시작 전"}
STATUS_RANK = {"완료": 0, "진행 중": 1, "시작 전": 2}


def same_tm(a: str, b: str):
    dup, sc = m.compare(a, b)
    if not dup:
        dup, sc = m.compare(m.first_line(a), m.first_line(b))
    return dup, sc


def load_pages():
    pages, cursor = [], None
    while True:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        r = m._req("POST", f"{m.NOTION_API}/databases/{m.NOTION_DB_ID}/query",
                   json=body, headers=m._n_headers())
        if r is None or r.status_code != 200:
            raise SystemExit(f"노션 조회 실패: {r.status_code if r is not None else '연결 불가'}")
        data = r.json()
        for p in data.get("results", []):
            props = p.get("properties", {})
            title = "".join(t.get("plain_text", "")
                            for t in props.get("작업 이름", {}).get("title", [])).strip()
            d = ((props.get("발행일자", {}).get("date") or {}).get("start", ""))[:10]
            st = ((props.get("상태", {}).get("status") or {}).get("name", ""))
            if title and d and st in STATUSES:
                pages.append({"id": p["id"], "date": d, "content": title, "status": st,
                              "created": p.get("created_time", "")})
        if data.get("has_more") and data.get("next_cursor"):
            cursor = data["next_cursor"]
        else:
            break
    return pages


def main():
    _print(f"[정리] {'DRY-RUN (삭제 없음)' if DRY_RUN else '실제 삭제(휴지통 이동)'}")
    pages = load_pages()
    if not pages:
        _print("[정리] 대상 항목 없음"); return
    start = min(p["date"] for p in pages)
    _print(f"[정리] 노션 대상 항목 {len(pages)}건 (발행일자 {start} ~)")

    # 교대일지에서 날짜별 TM (근무조별, 보직간 중복 제거 후)
    m.get_start_date = lambda: date.fromisoformat(start)
    token = m.get_auth_token()
    recs = m.dedupe_across_positions(m.fetch_tm_records(token))
    by_date_log = {}
    for r in recs:
        by_date_log.setdefault(r["date"][:10], []).append(r["content"])

    by_date = {}
    for p in pages:
        by_date.setdefault(p["date"], []).append(p)

    to_delete, groups = [], 0
    for d in sorted(by_date):
        clusters = []
        for p in sorted(by_date[d], key=lambda x: x["created"]):
            for c in clusters:
                if any(same_tm(p["content"], q["content"])[0] for q in c):
                    c.append(p); break
            else:
                clusters.append([p])
        for c in clusters:
            if len(c) < 2:
                continue
            keep_n = max(1, sum(1 for t in by_date_log.get(d, [])
                                if any(same_tm(t, q["content"])[0] for q in c)))
            if len(c) <= keep_n:
                _print(f"[정리] {d} 유사 {len(c)}건 = 일지 {keep_n}회(DS/NS 각각) → 유지")
                continue
            c.sort(key=lambda x: (STATUS_RANK.get(x["status"], 9), -len(x["content"]), x["created"]))
            keep, drop = c[:keep_n], c[keep_n:]
            groups += 1
            sc = same_tm(keep[0]["content"], drop[0]["content"])[1]
            _print(f"[정리] {d} 유사 {len(c)}건 / 일지 {keep_n}회 → 남김 "
                   f"{','.join(k['id'] + '(' + k['status'] + ')' for k in keep)} | 삭제 "
                   f"{','.join(x['id'] + '(' + x['status'] + ')' for x in drop)} | 점수 {sc}")
            to_delete += drop

    _print(f"[정리] 중복 묶음 {groups}개 / 삭제 대상 {len(to_delete)}건")
    if DRY_RUN or not to_delete:
        return
    ok = 0
    for x in to_delete:
        r = m._req("PATCH", f"{m.NOTION_API}/pages/{x['id']}", json={"archived": True},
                   headers=m._n_headers())
        good = r is not None and r.status_code == 200
        ok += good
        _print(f"[정리] {'✅' if good else '❌'} 휴지통 이동 {x['id']}")
    _print(f"[정리] 완료: {ok}/{len(to_delete)}건 휴지통 이동")


if __name__ == "__main__":
    missing = [n for n, v in (("NOTION_TOKEN", m.NOTION_TOKEN), ("SHIFT_PASSWORD", m.PASSWORD)) if not v]
    if missing:
        raise SystemExit(f"환경변수 누락: {', '.join(missing)}")
    main()
