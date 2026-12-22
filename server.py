"""One instance per local persistent volume. TLS terminates at the reverse proxy."""
import asyncio, hashlib, hmac, ipaddress, json, logging, os, re, secrets
import smtplib, sqlite3, ssl, time
from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from aiohttp import web

ROOT = Path(__file__).resolve().parent
MAIL = "info@uniumm.ru"
SERVICES = {"trial": "Пробный перевод", "project": "Обсуждение проекта",
            "199": "Перевод", "249": "Перевод с вёрсткой", "299": "С вёрсткой и аудитом"}
log = logging.getLogger("uniumm")
EMAIL = re.compile(r"[A-Za-z0-9_+%-]+(?:\.[A-Za-z0-9_+%-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")

def validate(d):
    if type(d) is not dict or set(d) != {"key","contact","service","count","website","consent"}:
        raise ValueError
    if d["website"] != "" or d["consent"] is not True:
        raise ValueError
    if not all(isinstance(d[k],str) for k in ("key","service","contact")):
        raise ValueError
    if not re.fullmatch("[a-f0-9]{32}",d["key"]) or d["service"] not in SERVICES:
        raise ValueError
    c = d["contact"].strip(" ")
    if len(c)>254 or not (EMAIL.fullmatch(c) or re.fullmatch(r"\+?[0-9]{10,15}",c)):
        raise ValueError
    n,s = d["count"],d["service"]
    if type(n) is not int or not (1<=n<=99999999 if s.isdigit() else n==0):
        raise ValueError
    price = max(2900,(n*int(s)+1799)//1800) if n else (0 if s=="trial" else None)
    return c,s,n,price

def db(path):
    con=sqlite3.connect(path,timeout=4)
    con.row_factory=sqlite3.Row
    con.execute("PRAGMA synchronous=FULL")
    return con

def setup(path):
    with closing(db(path)) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS leads(
          id TEXT PRIMARY KEY, token TEXT UNIQUE, created INTEGER NOT NULL,
          contact TEXT NOT NULL, service TEXT NOT NULL, chars INTEGER, price INTEGER,
          tries INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, sent INTEGER, error TEXT);
        CREATE INDEX IF NOT EXISTS pending ON leads(sent,retry);
        CREATE TABLE IF NOT EXISTS hits(source TEXT, ts INTEGER);
        CREATE INDEX IF NOT EXISTS recent ON hits(ts);
        """)

def save(path,source,d):
    values=validate(d)
    now=int(time.time())
    with closing(db(path)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT id,contact,service,chars,price FROM leads WHERE token=?",(d["key"],)).fetchone()
        if row:
            if tuple(row)[1:]!=values:
                return 409,{}
            return 200,{"id":row["id"]}
        con.execute("DELETE FROM hits WHERE ts<=?",(now-600,))
        if con.execute("SELECT count(*) FROM hits WHERE source=?",(source,)).fetchone()[0]>=5 or con.execute("SELECT count(*) FROM hits").fetchone()[0]>=100:
            return 429,{}
        ident="UN-"+time.strftime("%Y%m%d",time.gmtime(now))+"-"+secrets.token_hex(6).upper()
        con.execute("INSERT INTO hits VALUES(?,?)",(source,now))
        con.execute("INSERT INTO leads(id,token,created,contact,service,chars,price) VALUES(?,?,?,?,?,?,?)",
                    (ident,d["key"],now,*values))
    return 201,{"id":ident}

def message(row):
    m=EmailMessage()
    m["From"]=m["To"]=MAIL
    m["Subject"]="UNIUMM | "+row["id"]
    m["Message-ID"]="<"+row["id"]+"@uniumm.ru>"
    when=datetime.fromtimestamp(row["created"],timezone.utc).isoformat()
    cost="по согласованию" if row["price"] is None else str(row["price"])+" ₽"
    m.set_content(f"""Заявка {row['id']}
Принята (UTC) {when}
Контакт {row['contact']}
Услуга {SERVICES[row['service']]}
Знаков с пробелами {row['chars'] or 'не указано'}
Предварительная стоимость {cost}""")
    return m

def deliver(row):
    with smtplib.SMTP_SSL(os.getenv("SMTP_HOST","smtp.timeweb.ru"),465,
                           timeout=15,context=ssl.create_default_context()) as client:
        client.login(MAIL,os.environ["SMTP_PASSWORD"])
        client.send_message(message(row))

def tick(path,send=deliver):
    now=int(time.time())
    with closing(db(path)) as con:
        with con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT * FROM leads WHERE sent IS NULL AND retry<=? ORDER BY retry,created LIMIT 1",(now,)).fetchone()
            if not row:
                return False
            con.execute("UPDATE leads SET tries=tries+1,retry=? WHERE id=?",(now+300,row["id"]))
        try:
            send(row)
        except Exception as exc:
            err=type(exc).__name__
            log.warning("retry %s %s",row["id"],err)
            with con:
                con.execute("UPDATE leads SET error=?,retry=? WHERE id=?",
                            (err,now+min(3600,30*2**min(7,row["tries"])),row["id"]))
        else:
            with con:
                con.execute("UPDATE leads SET sent=?,error=NULL WHERE id=?",(int(time.time()),row["id"]))
        return True

def build(path,origin,secret,proxy=False,send=deliver):
    setup(path)
    def reply(code,obj):
        return web.json_response(obj,status=code,headers={"Cache-Control":"no-store",**({"Retry-After":"600"} if code==429 else {})})
    async def lead(req):
        if req.headers.get("Origin")!=origin:
            return reply(403,{})
        if req.content_type!="application/json" or "Content-Encoding" in req.headers:
            return reply(415,{})
        try:
            addr=ipaddress.ip_address(req.headers["X-Real-IP"] if proxy else req.remote)
            if addr.version==6:
                addr=ipaddress.ip_network(f"{addr}/64",strict=False).network_address
            source=hmac.new(secret,str(addr).encode(),hashlib.sha256).hexdigest()
            async with asyncio.timeout(6):
                d=json.loads((await req.read()).decode("utf-8"))
            result=await asyncio.to_thread(save,path,source,d)
            return reply(*result)
        except (ValueError,RecursionError,TimeoutError):
            return reply(400,{})
        except (KeyError,sqlite3.Error,OSError):
            log.error("intake unavailable")
            return reply(503,{})
    async def loop():
        while True:
            try:
                if await asyncio.to_thread(tick,path,send):
                    continue
            except Exception:
                log.error("queue unavailable")
            await asyncio.sleep(2)
    async def worker(app):
        task=asyncio.create_task(loop())
        yield
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    async def page(req):
        return web.FileResponse(ROOT/"public"/(req.path[1:] or "index.html"),
            headers={"Cache-Control":"no-cache","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"})
    app=web.Application(client_max_size=2048)
    app.cleanup_ctx.append(worker)
    app.router.add_post("/api/leads",lead)
    for url in ("/","/index.html","/UNIUMM_protocol.pdf","/spiral.svg"):
        app.router.add_get(url,page)
    return app

if __name__=="__main__":
    os.umask(0o077)
    data=Path(os.environ["DATA_DIR"]).resolve()
    origin=os.environ.get("SITE_ORIGIN","https://uniumm.ru")
    secret=os.environ["RATE_SECRET"].encode()
    if not data.is_dir() or data.is_relative_to(ROOT) or not os.getenv("SMTP_PASSWORD") or len(secret)<32:
        raise SystemExit("Check persistent DATA_DIR and SMTP_PASSWORD / RATE_SECRET")
    web.run_app(build(data/"leads.sqlite3",origin,secret,os.getenv("TRUST_PROXY")=="1"),
                host="127.0.0.1",port=int(os.getenv("PORT","8080")),access_log=None)
