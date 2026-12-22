import asyncio, tempfile, os
from aiohttp import web
from playwright.async_api import async_playwright
from server import build, db, message
from pathlib import Path
from contextlib import closing

async def run():
 with tempfile.TemporaryDirectory() as d:
    inbox=[]
    path=Path(d)/'db'
    url='http://127.0.0.1:18764'
    app=build(path,url,b'synthetic',send=lambda r:inbox.append(message(r)))
    runner=web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner,'127.0.0.1',18764).start()
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'),args=['--disable-gpu'])
        print(browser.version)
        for width,height in [(1440,900),(390,844),(320,620)]:
            page=await browser.new_page(viewport=dict(width=width,height=height),is_mobile=width<500,has_touch=width<500)
            page.set_default_timeout(4000)
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            await page.goto(url)
            click=page.tap if width<500 else page.click
            for btn in ['header [data-open]','.actions [data-open]','#estimate']:
                await click(btn)
                assert await page.is_visible('#leadForm')
                assert await page.eval_on_selector('dialog','e=>e.scrollWidth<=e.clientWidth+1')
                if btn!='#estimate':await click('.close')
            await page.fill('#contactField','bad')
            await click('#consent')
            await click('#submitLead')
            assert 'Укажите' in await page.inner_text('#result')
            await page.fill('#contactField','+7 000 000 00 00' if width<500 else 'qa@example.com')
            await page.screenshot(path=f'/tmp/ui{width}.png')
            async def fail(route):await route.fulfill(status=503,body='error')
            await page.route('**/api/leads',fail,times=1)
            await click('#submitLead')
            await page.get_by_text('Не удалось подтвердить',exact=False).wait_for()
            await click('#submitLead')
            await page.wait_for_selector('#done')
            print(width,await page.inner_text('#result'))
            await click('#done')
            assert not errors,errors
            await page.close()
        await browser.close()
    await asyncio.sleep(2.2)
    with closing(db(path)) as c:
        rows=c.execute("SELECT * FROM leads").fetchall()
        assert len(rows)==len(inbox)==3 and all(r['price']==4980 and r['sent'] for r in rows)
    print('3 local messages only')
    await runner.cleanup()
asyncio.run(run())
