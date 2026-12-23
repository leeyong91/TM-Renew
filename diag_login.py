"""로그인 화면 진단: 경로·상태코드·시간·화면 상태만 출력 (내용·이름 없음), 동기화는 하지 않음"""
import os, time, re
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
B="https://gs-shift-log.pages.dev/"
T0=time.time()
def log(*a): print(f"{time.time()-T0:6.1f}",*a,flush=True)
JS="""()=>{const b=document.getElementById('syncCurrentLegacyShiftButton');const c=[];
for(let e=b;e;e=e.parentElement){const s=getComputedStyle(e);if(s.display==='none'||s.position==='fixed'||e.hidden)c.push(e.tagName+'#'+e.id+'.'+String(e.className).slice(0,60)+':'+s.display+','+s.position+',hidden='+e.hidden)}
const l=document.getElementById('loginError');
return {path:location.pathname,exists:!!b,btnHidden:b&&b.hidden,offsetParent:!!(b&&b.offsetParent),chain:c,
submit:document.querySelector('#loginForm button[type=submit]')?.textContent.trim(),loginErrHidden:l&&l.hidden,loginErrLen:l&&l.textContent.length,
loginHidden:document.getElementById('loginScreen')?.hidden,appHidden:document.getElementById('appShell')?.hidden,
dialogs:[...document.querySelectorAll('dialog[open],[role=dialog]:not([hidden]),.modal:not([hidden])')].filter(e=>e.offsetWidth).map(e=>e.id+'.'+String(e.className).slice(0,60)).slice(0,8)}}"""
with sync_playwright() as pw:
    br=pw.chromium.launch(); c=br.new_context(viewport={"width":1440,"height":900},timezone_id="Asia/Seoul",locale="ko-KR"); p=c.new_page()
    start={}
    ok=lambda u:"/api/" in u or urlparse(u).path.endswith(".js")
    def rq(r):
        start[r]=time.time()
        if "/api/" in r.url: log("REQ",r.method,urlparse(r.url).path)
    def rs(r):
        if "/api/" in r.url or r.status>=400: log("RES",r.status,urlparse(r.url).path,f"{time.time()-start.get(r.request,T0):.1f}s")
    p.on("request",rq); p.on("response",rs)
    p.on("requestfailed",lambda r:log("FAIL",urlparse(r.url).netloc+urlparse(r.url).path,r.failure))
    p.on("pageerror",lambda e:log("PAGEERROR",re.sub(r"[가-힣]+","가",str(e))[:200]))
    p.on("dialog",lambda d:(log("DIALOG",d.type,len(d.message)),d.dismiss()))
    p.on("framenavigated",lambda f:log("NAV",urlparse(f.url).path) if f==p.main_frame else None)
    p.goto(B,wait_until="domcontentloaded",timeout=60000)
    p.wait_for_selector("#loginForm",state="visible",timeout=45000); log("login form")
    p.fill("#loginEmployeeId",os.environ.get("SHIFT_ACCOUNT_ID","2022008")); p.fill("#loginPassword",os.environ["SHIFT_PASSWORD"]); p.click("#loginForm button[type=submit]"); log("clicked")
    for w in (3,10,25,30):
        p.wait_for_timeout(w*1000)
        try: log("STATE",p.evaluate(JS))
        except Exception as e: log("STATE ERR",str(e)[:150])
    br.close()
