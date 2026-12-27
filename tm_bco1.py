import os, re, time, threading, hashlib, json
from datetime import date, timedelta
from difflib import SequenceMatcher
from requests.exceptions import RequestException, SSLError
import requests

import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ─────────────────────────────────────────────
# ★ 설정  (토큰/비밀번호는 환경변수로 읽음)
#   NOTION_TOKEN, SHIFT_PASSWORD 를 환경변수에 등록하세요
# ─────────────────────────────────────────────
ACCOUNT_ID   = "2022008"
PASSWORD     = os.environ.get("SHIFT_PASSWORD", "")

NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "")
NOTION_DB_ID = "494541b2eba54f70a2aaab2f5df0955f"
NOTION_API   = "https://api.notion.com/v1"

API_BASE     = "https://gs-shift-log.pages.dev/api"

TARGET_POSITIONS = ["BCO1", "BO1"]   # BCO1가 상위 보직 → 우선 채택

# ── 중복 판정 기준 ─────────────────────────────
FULL_THRESHOLD     = 0.80   # 문장 전체 유사도
RESIDUAL_THRESHOLD = 0.65   # 공통 앞부분(설비명)을 뺀 '핵심 내용' 유사도

# 구버전 캐시(근무조 없는 70자 키)는 이전 ±1일 비교 때문에 '잘못 처리완료'로 기록된 건이 섞여 있음 → 사용 안 함
USE_LEGACY_CACHE = False

INCLUDE_DRAFT_LOGS = True
ALLOWED_STATUSES   = {"결재완료", "결재요청"} | ({"임시저장"} if INCLUDE_DRAFT_LOGS else set())

# ★ 이미 처리한 TM을 기록하는 로컬 캐시 (노션에서 수정/삭제해도 재입력 방지)
CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "processed_tm_bco1.json")

# ─────────────────────────────────────────────
# 조용한 로그 모드 (TM_LOG_QUIET=1)
#   공개 레포의 Actions 로그는 누구나 볼 수 있으므로 TM 내용·사람 이름이 담긴 줄은 숨기고
#   진행 단계와 건수만 출력한다. (TM_LOG_QUIET 미설정이면 기존처럼 전부 출력)
# ─────────────────────────────────────────────
if os.environ.get("TM_LOG_QUIET") == "1":
    import builtins
    _real_print = builtins.print
    _SAFE_LINE = re.compile(r"^\s*(=+|\[\d/5\]|크롤링 완료|보직간 중복 제거:|중복 스킵:|기존 항목|완료:|✅ 완료|✅ 새로운|⛔|⚠)")

    def _quiet_print(*args, **kwargs):
        text = " ".join(str(a) for a in args).lstrip("\n")
        if _SAFE_LINE.match(text):
            _real_print(*args, **kwargs)

    builtins.print = _quiet_print


# ─────────────────────────────────────────────
# requests 세션
# ─────────────────────────────────────────────
SESSION = requests.Session()
SESSION.mount("https://", requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=10))

REQ_LOCK    = threading.Lock()
LAST_REQ_TS = 0.0


def _rate_limit(gap=0.3):
    global LAST_REQ_TS
    with REQ_LOCK:
        now = time.time()
        if now - LAST_REQ_TS < gap:
            time.sleep(gap - (now - LAST_REQ_TS))
        LAST_REQ_TS = time.time()


def _req(method, url, retries=4, **kwargs):
    """네트워크 오류 / 429 / 5xx 는 재시도. 끝내 실패하면 None 반환."""
    kwargs.setdefault("verify", False)
    kwargs.setdefault("timeout", 60)
    for attempt in range(retries):
        try:
            _rate_limit()
            r = SESSION.request(method, url, **kwargs)
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", 2))
                print(f"  [429] {wait:.1f}s 대기")
                time.sleep(wait)
                continue
            if r.status_code >= 500:
                sl = 2.0 * (2 ** attempt)
                print(f"  [{r.status_code}] 서버 오류 → {sl:.1f}s 후 재시도")
                time.sleep(sl)
                continue
            return r
        except (RequestException, SSLError) as e:
            sl = 1.0 * (2 ** attempt)
            print(f"  [ERR] {type(e).__name__}: {e} → {sl:.1f}s 재시도")
            time.sleep(sl)
    print(f"  [ERR] {method} {url} 최종 실패 (재시도 소진)")
    return None


# ─────────────────────────────────────────────
# 로그인
# ─────────────────────────────────────────────
def get_auth_token() -> str:
    print("[1/5] 로그인 중...")
    r = _req("POST", f"{API_BASE}/login",
             json={"employeeNo": ACCOUNT_ID, "password": PASSWORD},
             headers={"Content-Type": "application/json", "Accept": "application/json"})
    if r is not None and r.status_code == 200:
        data = r.json()
        if data.get("ok"):
            user = data.get("user") or data.get("member") or data.get("data") or {}
            token = user.get("sessionToken") or user.get("session_token")
            if token:
                print(f"  ✅ 로그인 성공! ({user.get('name', '')})")
                return token
    detail = f"{r.status_code} / {r.text[:200]}" if r is not None else "no response"
    raise SystemExit(f"로그인 실패: {detail}")


# ─────────────────────────────────────────────
# TM 문장 비교
#  1) 설비번호([ ] ( ) 맨앞/맨뒤/중간 어디든)를 제거 → 번호 유무와 상관없이 비교
#  2) 70자 자르기 대신 문장 전체를 단어 단위로 비교
#  3) 공통 앞부분(설비명)을 뺀 '핵심 내용'을 따로 비교
#  4) #A/#B, A/B, #1/#2 같은 호기 구별 글자가 서로 다르면 별개
# ─────────────────────────────────────────────
# 설비번호 인식 (위치 상관없이 제거)
#  ① [ ] ( ) 안의 '번호처럼 생긴' 토큰: 영문 대문자+숫자 조합, 4~25자
#       예) [104HT10AT001] [ECY10AE001] [GMD26AP001] [BLF06] [000GHC10AP] (SUH-0412) [AHU-203]
#  ② 괄호 없이 적힌 긴 설비번호   예) 203HDB11AA101  ECY10AE001
#  ※ 문장 '맨 앞'의 [ ] ( ) 꼬리표는 종류와 상관없이 모두 제거: (정지중) (재발행) [TM발행] 등
#  ※ 괄호 없는 짧은 호기명(AHU-203, PAC-204, BE-601 ...)은 본문으로 보고 남김 (호기 구별에 사용)
BRACKET_RE   = re.compile(r'[\[(]\s*([^\[\]()\n]{2,30}?)\s*[\])]')
CODE_TOKEN   = re.compile(r'^[A-Z0-9][A-Z0-9\-_/.]{3,24}$')
UNIT_TOKEN   = re.compile(r'^\d+[A-Z]{1,3}$')                       # 10EA 같은 수량 표기는 번호 아님
BARE_CODE_RE = re.compile(r'(?<![A-Za-z0-9])(?:\d{3})?[A-Z]{2,4}\d{2}[A-Z]{2,3}\d{3,4}(?:[A-Z]{2}\d{2})?(?![A-Za-z0-9])')
NOISE_RE     = re.compile(r'[\[(][^\[\]()]*(?:TM|재발행|발행|종결|완료)[^\[\]()]*[\])]')   # [TM발행] (작업 완료) 등 메모
HYPHEN_ID_RE = re.compile(r'(?<![A-Za-z0-9])[A-Z]{2,4}-\d{2,4}(?![A-Za-z0-9])')           # AHU-203 SUH-0412 (호기 구별용)
LEAD_TAG_RE  = re.compile(r'^\s*(?:[\[(][^\])]*[\])]\s*)+')
TOKEN_RE     = re.compile(r'#?[A-Za-z0-9][A-Za-z0-9\-\./]*|[가-힣]+')
# 호기/계열 구별 토큰: #A  B  #23  A-4  AHU-203 ...
DISC_RE      = re.compile(r'^#?[a-z]?-?\d{1,3}$|^#?[a-z]$|^[a-z]{1,4}-\d{1,4}$')


def _is_code(t: str) -> bool:
    return bool(CODE_TOKEN.match(t) and re.search(r'[A-Z]', t) and re.search(r'\d', t)
                and not UNIT_TOKEN.match(t))


def hyphen_ids(s: str) -> set:
    """AHU-203, SUH-0412 같은 짧은 호기명 (괄호 안/밖 모두). 본문 비교에서는 빼고 구별용으로만 사용"""
    return {x.lower() for x in HYPHEN_ID_RE.findall(s)}


def normalize_text(s: str) -> str:
    s = re.sub(r'^\s*\d+\.\s*', '', s)                                  # 앞 번호 "1. "
    s = NOISE_RE.sub(' ', s)                                             # [TM발행] (작업 완료) 등 제외
    s = BRACKET_RE.sub(lambda m: ' ' if _is_code(m.group(1).strip()) else m.group(0), s)
    s = BARE_CODE_RE.sub(' ', s)
    s = HYPHEN_ID_RE.sub(' ', s)
    s = LEAD_TAG_RE.sub('', s)                                           # 맨 앞 꼬리표
    return re.sub(r'\s+', ' ', s).strip().lower()


def tokens(s: str) -> list:
    return TOKEN_RE.findall(normalize_text(s))


def _disc(ts: list) -> set:
    return {t.lstrip('#') for t in ts if DISC_RE.match(t)}


def compare(a: str, b: str):
    """(중복여부, (전체, 핵심, 비고)) 반환"""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False, (0.0, 0.0, "빈문장")
    full = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()

    n = 0
    while n < min(len(ta), len(tb)) and ta[n] == tb[n]:
        n += 1
    ra, rb = " ".join(ta[n:]), " ".join(tb[n:])
    if ra and rb:
        res = SequenceMatcher(None, ra, rb).ratio()
    elif not ra and not rb:               # 단어가 완전히 같음 (짧은 문장 포함)
        res = 1.0
    elif min(len(ta), len(tb)) >= 4:      # 한쪽이 다른 쪽의 요약본
        res = 1.0
    else:
        res = 0.0

    da, db = _disc(ta) | hyphen_ids(a), _disc(tb) | hyphen_ids(b)
    clash = bool(da and db and not (da <= db or db <= da))
    if not clash:   # SA↔IA, A↔B, 1↔2 처럼 짧은 영문/숫자 토큰이 서로 '교체'된 경우도 다른 설비로 본다
        for op, i1, i2, j1, j2 in SequenceMatcher(None, ta, tb).get_opcodes():
            if op == "replace":
                side = ta[i1:i2] + tb[j1:j2]
                if all(t.isascii() and len(t.lstrip('#')) <= 3 for t in side):
                    clash = True
                    break
    dup = full >= FULL_THRESHOLD and res >= RESIDUAL_THRESHOLD and not clash
    return dup, (round(full, 2), round(res, 2), "호기상이" if clash else "-")


def make_key(r: dict) -> str:
    """캐시 키: 날짜 + 근무조 + 설비번호 뗀 전체 문장 (DS/NS 같은 TM은 별개)"""
    base = (f"{r['date'][:10]}|{r.get('shift','')}|{' '.join(tokens(r['content']))}"
            f"|{','.join(sorted(hyphen_ids(r['content'])))}")
    return hashlib.sha1(base.encode("utf-8")).hexdigest()


def _legacy_key(r: dict) -> str:
    """구버전 캐시 키 (근무조 없음, 앞 70자). 기존 캐시 호환용"""
    s = re.sub(r'^\d+\.\s*', '', r["content"])
    s = re.sub(r'^((\[[^\]]*\]|\([^)]*\))\s*)+', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return hashlib.sha1(f"{r['date'][:10]}|{s[:70]}".encode("utf-8")).hexdigest()


# ─────────────────────────────────────────────
# 한 칸에 줄만 바꿔 쓴 여러 TM 분리
#   '[104HT21AA101] ...\n[104HT21AA201] ...' → 2건
#   - 설비태그로 시작하는 줄부터 새 TM. 태그 없는 줄('- 임시조치' 등)은 바로 위 TM의 보충설명
#   - '- [LBG51AB001] ...' 처럼 글머리표 뒤에 태그가 오는 줄은 보충설명으로 본다
#   - [금일완료] [BM발행] 같은 메모는 설비태그가 아니므로 나누지 않는다
# ─────────────────────────────────────────────
LINE_NUM_RE  = re.compile(r'^\s*(?:\d{1,2}\s*[.),]\s*)?')
LINE_NOTE_RE = re.compile(r'^(?:[\[(<][^\[\]()<>]*[가-힣][^\[\]()<>]*[\])>]\s*)+')     # 태그 앞의 [재발행] (정지중) 등
LINE_TAG_RE  = re.compile(r'^[\[(]\s*([^\[\]()\n]{2,60}?)\s*[\])]')


def _strip_line_tag(line: str):
    """줄 맨 앞이 설비태그면 태그를 뗀 나머지 글을, 아니면 None 반환"""
    s = LINE_NOTE_RE.sub('', LINE_NUM_RE.sub('', line, count=1))
    m = LINE_TAG_RE.match(s)
    if m:
        parts = [p for p in re.split(r'[,\s~&]+', m.group(1)) if p]      # [104HT21AA101, 102] 처럼 여러 개도 인정
        if parts and _is_code(parts[0]) and all(re.fullmatch(r'[A-Z0-9\-_/.]+', p) for p in parts):
            return s[m.end():].strip()
        return None
    m = BARE_CODE_RE.match(s)
    return s[m.end():].strip() if m else None


def split_tm(content: str) -> list[str]:
    items, open_tag = [], False          # open_tag: 지금 TM에 아직 태그만 있고 본문이 없음
    for line in (content or "").strip().splitlines():
        body = _strip_line_tag(line)
        if not items or (body is not None and not open_tag):
            items.append(line.strip())
            open_tag = body == ""
        else:
            items[-1] += "\n" + line.rstrip()
            open_tag = open_tag and body == ""
    if open_tag and len(items) > 1:      # 본문 없이 태그만 남은 마지막 줄은 윗줄에 붙인다
        last = items.pop()
        items[-1] += "\n" + last
    return [t.strip() for t in items]


def split_record(r: dict) -> list[dict]:
    """TM 1건 → 설비태그별 여러 건. merged_key: 나누기 전 내용의 캐시 키 (예전에 합쳐서 등록한 건 재입력 방지)"""
    parts = split_tm(r["content"])
    if len(parts) < 2:
        return [r]
    return [{**r, "content": p, "merged_key": make_key(r)} for p in parts]


# ─────────────────────────────────────────────
# 로컬 캐시
# ─────────────────────────────────────────────
CACHE_VERSION = 2   # 올리면 기존 캐시를 한 번 버리고 새로 시작 (잘못 기록된 캐시 초기화용)


def load_cache() -> set:
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return set()
    if isinstance(data, dict) and data.get("version") == CACHE_VERSION:
        return set(data.get("keys", []))
    print(f"  ♻ 캐시 버전 불일치 → 기존 캐시 초기화 (v{CACHE_VERSION}로 새로 시작)")
    return set()


def save_cache(cache: set):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": CACHE_VERSION, "keys": sorted(cache)}, f, ensure_ascii=False)
    except Exception as e:
        print(f"  [WARN] 캐시 저장 실패: {e}")


# ─────────────────────────────────────────────
# Notion
# ─────────────────────────────────────────────
def _n_headers() -> dict:
    return {
        "Authorization":  f"Bearer {NOTION_TOKEN}",
        "Notion-Version": "2022-06-28",
        "Content-Type":   "application/json",
    }


def get_start_date() -> date:
    """전월 28일 (기존 로직 유지)"""
    first_of_month = date.today().replace(day=1)
    return (first_of_month - timedelta(days=1)).replace(day=28)


def load_existing_records(since: str):
    """완료 처리된 항목 포함 전부 조회. 실패하면 None 반환 (★ 호출부에서 중단)."""
    print("  기존 Notion 항목 조회 중...")
    existing, cursor = [], None
    while True:
        body = {
            "page_size": 100,
            "filter": {"property": "발행일자", "date": {"on_or_after": since}},
        }
        if cursor:
            body["start_cursor"] = cursor
        r = _req("POST", f"{NOTION_API}/databases/{NOTION_DB_ID}/query",
                 json=body, headers=_n_headers())
        if r is None or r.status_code != 200:
            detail = f"{r.status_code} {r.text[:200]}" if r is not None else "연결 불가"
            print(f"  ❌ Notion 조회 실패: {detail}")
            return None
        data = r.json()
        for page in data.get("results", []):
            props = page.get("properties", {})
            title = "".join(t.get("plain_text", "")
                            for t in props.get("작업 이름", {}).get("title", [])).strip()
            d = ((props.get("발행일자", {}).get("date") or {}).get("start", ""))[:10]
            if title and d:
                existing.append({"date": d, "content": title})
        if data.get("has_more") and data.get("next_cursor"):
            cursor = data["next_cursor"]
        else:
            break
    print(f"  기존 항목 {len(existing)}건 로드 완료 (완료 처리 건 포함)")
    return existing


# ─────────────────────────────────────────────
# TM 내역 수집
# ─────────────────────────────────────────────
def fetch_tm_records(auth_token: str) -> list[dict]:
    today     = date.today()
    first_day = get_start_date()
    records   = []

    print(f"[2/5] TM 내역 수집 - {'/'.join(TARGET_POSITIONS)} ({first_day} ~ {today})")
    headers = {"Authorization": f"Bearer {auth_token}", "Accept": "application/json"}

    cur = first_day
    while cur <= today:
        date_str = cur.strftime("%Y-%m-%d")
        for shift in ["DS", "NS"]:
            r = _req("GET", f"{API_BASE}/shift-logs",
                     params={"date": date_str, "shift": shift}, headers=headers)
            if r is None or r.status_code != 200:
                continue
            data = r.json()
            if not data.get("ok"):
                continue

            for log in data.get("logs", []):
                role = log.get("role", "")
                if role not in TARGET_POSITIONS:
                    continue
                if log.get("status") not in ALLOWED_STATUSES:
                    print(f"  ⏭ 미결재 스킵 [{role}/{log.get('author','')}] status={log.get('status')}")
                    continue
                item_date = log.get("date", date_str)

                tm_entries = log.get("tmEntries") or []
                if not tm_entries:
                    tm_entries = [e for e in log.get("entries", [])
                                  if e.get("category") == "TM 발행"]
                for entry in tm_entries:
                    content = (entry.get("content") or "").strip()
                    if not content:
                        continue
                    tag = (entry.get("tag") or "").strip()
                    full_content = f"[{tag}] {content}" if (tag and tag not in content) else content
                    for rec in split_record({"date": item_date, "content": full_content,
                                             "position": role, "shift": shift}):
                        records.append(rec)
                        print(f"  📋 {item_date} [{shift}/{role}] {rec['content'][:60]}")
        cur += timedelta(days=1)

    print(f"  크롤링 완료: {len(records)}건")
    return records


# ─────────────────────────────────────────────
# 보직간 중복 제거 (같은 날짜 + 같은 근무조 안에서만, 서로 다른 보직끼리만)
#   DS / NS 는 서로 비교하지 않음 → 같은 TM이라도 둘 다 등록
# ─────────────────────────────────────────────
def first_line(s: str) -> str:
    """TM 첫째 줄 (줄바꿈 기준). 둘째 줄 이하는 보충설명으로 보고 동일 TM 판정에서 제외"""
    return (s or "").strip().split("\n", 1)[0].strip()


def dedupe_across_positions(records: list[dict]) -> list[dict]:
    print(f"[3/5] 보직간 중복 제거 (같은 날짜·같은 근무조 / 전체≥{FULL_THRESHOLD} & 핵심≥{RESIDUAL_THRESHOLD})")

    by_date_shift: dict[str, list[dict]] = {}
    for r in records:
        by_date_shift.setdefault(f"{r['date']}_{r['shift']}", []).append(r)

    priority      = {p: i for i, p in enumerate(TARGET_POSITIONS)}
    final_records = []
    removed_count = 0

    for _, items in by_date_shift.items():
        kept: list[dict] = []
        for item in items:
            dup_idx, dup_sc = None, None
            for i, k in enumerate(kept):
                if item["position"] == k["position"]:
                    continue
                is_dup, sc = compare(item["content"], k["content"])
                if not is_dup:                       # 첫째 줄만 비교 (같은 계열 보직: 둘째 줄 이하 보충설명은 달라도 동일 TM)
                    is_dup, sc = compare(first_line(item["content"]), first_line(k["content"]))
                    if is_dup:
                        sc = sc[:2] + ("첫줄일치",)
                if is_dup:
                    dup_idx, dup_sc = i, sc
                    break

            if dup_idx is None:
                kept.append(item)
            else:
                existing_item = kept[dup_idx]
                if len(item["content"]) > len(existing_item["content"]) and \
                        first_line(item["content"]) != item["content"]:
                    # 보충설명이 더 있는 쪽의 내용을 살리되, 보직은 상위 보직으로 맞춘다
                    top = min(item["position"], existing_item["position"], key=lambda p: priority.get(p, 999))
                    print(f"  🔄 보충설명 있는 내용 채택 ({existing_item['position']}/{item['position']}→{top}) {dup_sc}")
                    kept[dup_idx] = {**item, "position": top}
                    removed_count += 1
                    continue
                if len(existing_item["content"]) > len(item["content"]) and \
                        first_line(existing_item["content"]) != existing_item["content"]:
                    top = min(item["position"], existing_item["position"], key=lambda p: priority.get(p, 999))
                    kept[dup_idx] = {**existing_item, "position": top}   # 이미 보충설명 있는 쪽이 있으면 그 내용 유지
                    removed_count += 1
                    continue
                if priority.get(item["position"], 999) < priority.get(existing_item["position"], 999):
                    print(f"  🔄 {existing_item['position']}→{item['position']} 교체 {dup_sc}: {item['content'][:45]}")
                    kept[dup_idx] = item
                else:
                    print(f"  ⏭ 중복 스킵 ({item['position']} ≈ {existing_item['position']}) {dup_sc}: {item['content'][:45]}")
                removed_count += 1
        final_records.extend(kept)

    print(f"  보직간 중복 제거: {removed_count}건 → 최종 {len(final_records)}건")
    return final_records


# ─────────────────────────────────────────────
# Notion 기존 항목 / 로컬 캐시와 비교
#   - 같은 날짜의 노션 항목하고만 비교 (전날/다음날은 별개)
#   - 노션 항목 1개는 1건의 TM과만 매칭 (DS/NS 동일 TM이면 노션에 2건 필요)
# ─────────────────────────────────────────────
def filter_new_records(records: list[dict], existing: list[dict], cache: set) -> list[dict]:
    print("[4/5] Notion 기존 항목(같은 날짜만) / 로컬 캐시와 비교")

    pool: dict[str, list[str]] = {}
    for e in existing:
        pool.setdefault(e["date"], []).extend(split_tm(e["content"]))   # 예전에 합쳐서 등록된 항목도 태그별로 비교

    order = {"DS": 0, "NS": 1}
    ordered = sorted(records, key=lambda r: (r["date"][:10], order.get(r["shift"], 9),
                                              TARGET_POSITIONS.index(r["position"])
                                              if r["position"] in TARGET_POSITIONS else 9))

    new_records, skip = [], 0
    legacy_used: set = set()
    for r in ordered:
        d    = r["date"][:10]
        key  = make_key(r)
        lkey = _legacy_key(r)
        label = f"{d} [{r['shift']}/{r['position']}] {r['content'][:45]}"

        # 1) 같은 날짜 노션 항목과 비교 (가장 비슷한 1건을 소모)
        avail = pool.get(d, [])
        best_i, best_sc = None, None
        for i, c in enumerate(avail):
            is_dup, sc = compare(r["content"], c)
            if is_dup and (best_sc is None or sc[0] > best_sc[0]):
                best_i, best_sc = i, sc
        if best_i is not None:
            print(f"  ⏭ 노션 중복 {best_sc}: {label}  ≈  {avail[best_i][:45]}")
            avail.pop(best_i)
            cache.add(key)
            legacy_used.add(lkey)
            skip += 1
            continue

        # 2) 로컬 캐시 (노션에서 지웠거나 고친 건 재입력 방지)
        if key in cache or r.get("merged_key") in cache:
            print(f"  ⏭ 캐시 처리완료: {label}")
            skip += 1
            continue
        if USE_LEGACY_CACHE and lkey in cache and lkey not in legacy_used:     # 구버전 캐시 호환 (1건만 소모)
            legacy_used.add(lkey)
            cache.add(key)
            print(f"  ⏭ 캐시 처리완료(구버전): {label}")
            skip += 1
            continue

        new_records.append(r)

    print(f"  중복 스킵: {skip}건 / 신규 입력 대상: {len(new_records)}건")
    return new_records


# ─────────────────────────────────────────────
# Notion 입력
# ─────────────────────────────────────────────
def insert_to_notion(records: list[dict], cache: set):
    print(f"\n[5/5] Notion 입력 ({len(records)}건)")
    if not records:
        print("  ✅ 새로운 TM 내역 없음")
        return
    success = 0
    for i, r in enumerate(records, 1):
        body = {
            "parent": {"database_id": NOTION_DB_ID},
            "properties": {
                "작업 이름": {"title": [{"text": {"content": r["content"][:2000]}}]},
                "발행일자": {"date":  {"start": r["date"]}},
                "상태":     {"status": {"name": "시작 전"}},
            }
        }
        res = _req("POST", f"{NOTION_API}/pages", json=body, headers=_n_headers())
        ok  = res is not None and res.status_code == 200
        print(f"  {'✅' if ok else '❌'} [{i}/{len(records)}] {r['date']} [{r['shift']}/{r['position']}] | {r['content'][:50]}")
        if not ok:
            if res is None:
                print("     → 연결 실패(응답 없음)")
            else:
                print(f"     → {res.status_code}: {res.text[:150]}")
        else:
            success += 1
            cache.add(make_key(r))
            save_cache(cache)   # 건별로 저장
    print(f"\n완료: {success}/{len(records)}건 신규 입력 성공")


# ─────────────────────────────────────────────
# 메인
# ─────────────────────────────────────────────
def main():
    print("=" * 55)
    print(f"  TM 내역 → Notion 자동화 (BCO1: {'+'.join(TARGET_POSITIONS)})")
    print("=" * 55)

    missing = [n for n, v in (("NOTION_TOKEN", NOTION_TOKEN), ("SHIFT_PASSWORD", PASSWORD)) if not v]
    if missing:
        raise SystemExit(f"환경변수 누락: {', '.join(missing)}")

    token   = get_auth_token()
    records = fetch_tm_records(token)

    if not records:
        print(f"\n⚠ TM 내역 없음. TARGET_POSITIONS={TARGET_POSITIONS} 확인 필요")
        return

    records = dedupe_across_positions(records)

    since    = (get_start_date() - timedelta(days=3)).isoformat()
    existing = load_existing_records(since)
    if existing is None:
        print("\n⛔ Notion 기존 항목을 불러오지 못해 중복 방지가 불가능합니다. 입력을 중단합니다.")
        return

    cache       = load_cache()
    new_records = filter_new_records(records, existing, cache)
    save_cache(cache)
    insert_to_notion(new_records, cache)
    print("\n✅ 완료!")


if __name__ == "__main__":
    main()
