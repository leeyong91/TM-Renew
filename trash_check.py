"""
노션 휴지통 조회 (읽기 전용, 수동)

- 세 TM DB에서 휴지통에 있는 항목을 모두 찾아, 같은 발행일자에 같은 TM이 남아 있는지 대조한다.
- 노션에 쓰거나 복구하지 않는다. 공개 레포 로그에는 TM 내용 없이 페이지 ID·날짜·상태·판정만 출력한다.
환경변수: NOTION_TOKEN
"""
import builtins
_print = builtins.print
import tm_bco1, tm_bco2, tm_tgo_to  # noqa: E402

MODS = {"#1BLR": tm_bco1, "#2BLR": tm_bco2, "TBN": tm_tgo_to}
m = tm_bco2


def search_trash():
    """버전마다 filter.in_trash 지원 여부가 다를 수 있어 차례로 시도"""
    for ver in ("2022-06-28", "2025-09-03", "2026-03-11"):
        pages, cursor, n = [], None, 0
        while True:
            body = {"page_size": 100, "filter": {"in_trash": True}}
            if cursor:
                body["start_cursor"] = cursor
            r = m._req("POST", f"{m.NOTION_API}/search", json=body,
                       headers={**m._n_headers(), "Notion-Version": ver})
            if r is None or r.status_code != 200:
                _print(f"[휴지통] {ver}: 실패 {r.status_code if r is not None else '-'} {r.json().get('code') if r is not None else ''}")
                break
            d = r.json()
            n += 1
            pages += d.get("results", [])
            cursor = d.get("next_cursor")
            if not (d.get("has_more") and cursor):
                _print(f"[휴지통] {ver}: {len(pages)}개 ({n}쪽), in_trash={sum(bool(p.get('in_trash') or p.get('archived')) for p in pages)}")
                return pages
    return None


def main():
    pages = search_trash()
    if pages is None:
        raise SystemExit("휴지통 조회 불가")
    total = 0
    for name, mod in MODS.items():
        dbid = mod.NOTION_DB_ID.replace("-", "")
        rows = [p for p in pages if p.get("object") == "page"
                and dbid == ((p.get("parent") or {}).get("database_id") or "").replace("-", "")]
        live = {}
        for e in mod.load_existing_records("2000-01-01") or []:
            live.setdefault(e["date"], []).extend(mod.split_tm(e["content"]))
        _print(f"[휴지통] {name}: {len(rows)}건 / 살아있는 날짜 {len(live)}개")
        total += len(rows)
        for p in sorted(rows, key=lambda x: x.get("last_edited_time", "")):
            pr = p["properties"]
            title = "".join(t.get("plain_text", "") for t in pr.get("작업 이름", {}).get("title", [])).strip()
            d = ((pr.get("발행일자", {}).get("date") or {}).get("start") or "")[:10]
            st = (pr.get("상태", {}).get("status") or {}).get("name", "")
            parts = mod.split_tm(title)
            hit = [any(mod.compare(x, c)[0] or mod.compare(mod.first_line(x), mod.first_line(c))[0]
                       for c in live.get(d, [])) for x in parts]
            res = "빈제목" if not parts else "있음" if all(hit) else "없음" if not any(hit) else "일부"
            _print(f"[휴지통] {name} {res} {sum(hit)}/{len(parts)} {p['id']} 발행 {d or '-'} 상태 {st} 수정 {p.get('last_edited_time', '')[:16]}")
    others = [p for p in pages if p.get("object") != "page" or (p.get("parent") or {}).get("type") not in ("database_id", "data_source_id")]
    _print(f"[휴지통] TM DB 합계 {total}건 / 그 외 {len(pages) - total}개 (DB 항목 아닌 것 {len(others)}개)")


if __name__ == "__main__":
    main()
