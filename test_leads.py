import asyncio, tempfile, unittest, secrets, sqlite3
from pathlib import Path
from aiohttp.test_utils import TestClient,TestServer
from server import build,setup,tick,db,save,message,MAIL
from contextlib import closing

def payload():
    return dict(key=secrets.token_hex(16),service="249",count=36000,website="",consent=True,contact="user@example.com")

class Intake(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"test.sqlite3"
        self.client=TestClient(TestServer(build(self.path,"https://uniumm.ru",b"a"*32,send=lambda r:None)))
        await self.client.start_server()
    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()
    async def post(self,d,origin="https://uniumm.ru"):
        return await self.client.post("/api/leads",json=d,headers={"Origin":origin})
    async def test_replay(self):
        d=payload()
        rs=await asyncio.gather(*[self.post(d) for _ in range(8)])
        self.assertEqual(len({(await r.json())["id"] for r in rs}),1)
        self.assertEqual(sum(r.status==201 for r in rs),1)
        self.assertEqual((await self.post(dict(d,count=200))).status,409)
        with closing(db(self.path)) as c:
            r=c.execute("SELECT * FROM leads").fetchone()
            self.assertEqual(r["price"],4980)
            m=message(r)
            self.assertEqual(m["To"],MAIL)
            self.assertIn(r["contact"],m.get_content())
    async def test_invalid(self):
        for extra in [dict(service="invalid"),dict(contact="x\r\nBcc: spam"),dict(website="bot"),dict(consent=False),dict(count=True),dict(count=0),dict(count=100000000),dict(price=0),dict(file="abc"),dict(count=1.5)]:
            self.assertEqual((await self.post(dict(payload(),**extra))).status,400)
        self.assertEqual((await self.post(payload(),"https://example.com")).status,403)
        self.assertEqual((await self.post(dict(payload(),contact="a"*3000))).status,413)
        self.assertEqual((await self.client.post("/api/leads",data="not json",headers={"Origin":"https://uniumm.ru"})).status,415)
        for url in ("/server.py","/leads.sqlite3","/.env"):
            self.assertEqual((await self.client.get(url)).status,404)
    async def test_rate(self):
        for i in range(6):
            r=await self.post(payload())
            self.assertEqual(r.status,201 if i<5 else 429)
    async def test_storage_down(self):
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual((await self.post(payload())).status,503)
    async def test_restart(self):
        path=self.path.with_name("restart.sqlite3")
        setup(path)
        row=save(path,'test',payload())[1]
        def fail(r):raise TimeoutError
        tick(path,fail)
        with closing(db(path)) as c,c:
            r=c.execute("SELECT * FROM leads").fetchone()
            self.assertIsNone(r["sent"])
            self.assertEqual(r["tries"],1)
            self.assertEqual(r["error"],"TimeoutError")
            c.execute("UPDATE leads SET retry=0")
        setup(path)
        ids=[]
        tick(path,lambda r:ids.append(r["id"]))
        self.assertFalse(tick(path,fail))
        self.assertEqual(ids,[row["id"]])
