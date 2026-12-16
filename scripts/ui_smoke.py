"""Offline browser smoke: run with Playwright and installed Chromium. No external network."""
from pathlib import Path
import os
from playwright.sync_api import sync_playwright

WEB=Path(__file__).resolve().parents[1]/'web'
BASE='http://127.0.0.1:18775'


def main():
    calls=[];context={'user':'udit','mode':'Manual Approval','dry':False,'foreign':False,'live':False,'product':'CNC'}
    def route(r):
        req=r.request;path=req.url.removeprefix(BASE).split('?',1)[0];user=context['user'];calls.append((req.method,path,req.post_data_json if req.method=='POST' else None))
        if path=='/executor/':return r.fulfill(path=str(WEB/'index.html'),content_type='text/html')
        if path in ('/executor/executor.js','/executor/executor.css'):
            return r.fulfill(path=str(WEB/path.rsplit('/',1)[-1]),content_type='application/javascript' if path.endswith('.js') else 'text/css')
        if path=='/api/trinity-v2/auth/session':return r.fulfill(json={'authenticated':True,'user':user,'csrf':'fake-csrf'})
        if path=='/api/trinity-executor/status':
            return r.fulfill(json={'user':'aman' if context['foreign'] else user,'mode':context['mode'],'product':context['product'],'live_enabled':context['live'],'dry_run':context['dry'],'operations':{'runner':{'state':'STALE'},'observation':{'signal_date':'2026-12-14','funds':{'equity_paise':300000000},'holdings':[{'symbol':'ABC','quantity':28,'personal_quantity':2,'sector':'<img src=x onerror=alert(1)>','basis':100000}],'history':[]},'telegram':{'paired':True,'deliveries':[]}}})
        if path=='/api/trinity-executor/plan':return r.fulfill(json={'user':user,'actionable':True,'dry_run':context['dry'],'tickets':[{'side':'BUY','symbol':'ABC','quantity':5,'limit_price':'100.05','state':'PREVIEW','version':'a'*64,'fee_reserve_paise':50}],'orders':[]})
        if path in ('/api/trinity-executor/approve','/api/trinity-executor/pause','/api/trinity-executor/setup'):
            assert req.headers['x-trinity-csrf']=='fake-csrf' and req.headers['x-trinity-action']=='executor-v1'
            if path.endswith('/pause'):context['mode']='Paused' if req.post_data_json['paused'] else 'Manual Approval'
            return r.fulfill(json={'user':user})
        if path=='/api/trinity-executor/test-dhan':return r.fulfill(status=503,json={'user':user,'connected':False,'reason':'egress_mismatch','observed_egress':'192.0.2.1','intended_egress':'192.0.2.2'})
        return r.abort()
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH','/usr/bin/chromium'),headless=True,args=['--no-sandbox'])
        page=browser.new_page(viewport={'width':390,'height':844});page.route('**/*',route)
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(BASE+'/executor/');page.locator('#profileInitial').get_by_text('U',exact=True).wait_for();page.get_by_text('System Health',exact=True).wait_for();assert page.locator('#ops').get_by_text('Daily Health Report',exact=True).count()==1;assert 'Report Freshness Deadline' not in page.locator('#ops').inner_text()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert page.locator('.tm-global a[aria-current="page"]').inner_text().strip()=='Executor'
        assert page.locator('.tm-global').evaluate("(e)=>getComputedStyle(e).position")=='relative'
        assert page.locator('#overview').get_by_text('Account Status',exact=True).is_visible()
        assert 'Three Gems' not in page.locator('#overview').inner_text()
        # Geometry checks: both navigation boundaries occupy their own viewport rows.
        for width,height in ((320,568),(390,844),(430,700),(390,500),(844,390),(1366,768)):
            page.set_viewport_size({'width':width,'height':height})
            for tab in ('Overview','Tickets','Holdings','History','Setup'):
                page.locator('main').evaluate('(el)=>el.scrollTop=0')
                page.get_by_role('button',name=tab,exact=True).click()
                assert page.locator('main').evaluate('(el)=>el.scrollTop')==0
                assert page.locator('.account-strip').count()==0
                assert page.locator('#profileTrigger').is_visible()
                assert not page.locator('#refresh').is_visible()
                profile_y=page.locator('#profileTrigger').bounding_box()['y']
                top_y=page.locator('.executor-top-stack').bounding_box()['y']
                tabs_y=page.locator('.section-tabs').bounding_box()['y']
                assert page.evaluate("""() => {const m=document.querySelector('main').getBoundingClientRect(),a=document.querySelector('main section:not([hidden]) article').getBoundingClientRect();return a.top>=m.top-1;}""")
                page.locator('main').evaluate('(el)=>el.scrollTop=el.scrollHeight')
                assert page.evaluate("""() => {
                    const main=document.querySelector('main').getBoundingClientRect();
                    const top=document.querySelector('.executor-top-stack').getBoundingClientRect();
                    const tabs=document.querySelector('.section-tabs').getBoundingClientRect();
                    const nav=document.querySelector('.tm-global').getBoundingClientRect();
                    const foot=document.querySelector('footer').getBoundingClientRect();
                    return top.top>=-1 && tabs.bottom<=top.bottom+1 && top.bottom<=main.top+1 && main.height>80 && main.bottom<=nav.top+1 && foot.bottom<=main.bottom+1 &&
                           foot.top>=main.top-1 && nav.bottom<=innerHeight+1 &&
                           nav.left>=0 && nav.right<=innerWidth+1;
                }"""), (width,height,tab)
                if width<=900:
                    assert page.evaluate("""() => {const n=document.querySelector('.tm-global'),r=n.getBoundingClientRect(),s=getComputedStyle(n);return Math.abs(r.left)<1 && Math.abs(r.right-innerWidth)<1 && Math.abs(r.bottom-innerHeight)<1 && s.borderTopLeftRadius==='0px';}"""), (width,height,tab)
                assert abs(page.locator('#profileTrigger').bounding_box()['y']-profile_y)<0.5
                assert page.evaluate("""() => {const r=document.querySelector('#profileTrigger').getBoundingClientRect(),b=document.querySelector('.tm-brand').getBoundingClientRect();return r.top>=0 && r.right<=innerWidth && b.right<=r.left+1;}""")
                assert abs(page.locator('.executor-top-stack').bounding_box()['y']-top_y)<0.5
                assert abs(page.locator('.section-tabs').bounding_box()['y']-tabs_y)<0.5
                nav_y=page.locator('.tm-global').bounding_box()['y']
                page.locator('main').evaluate('(el)=>el.scrollTop=0')
                assert abs(page.locator('.tm-global').bounding_box()['y']-nav_y)<0.5
                assert abs(page.locator('.section-tabs').bounding_box()['y']-tabs_y)<0.5
        page.set_viewport_size({'width':390,'height':844})
        assert page.locator('#profileTrigger').get_attribute('data-state')=='test'
        assert page.locator('#profileProduct').inner_text()=='CNC'
        before=len([c for c in calls if c[0]=='POST'])
        page.locator('#profileTrigger').click();page.locator('#release').get_by_text('TEST MODE',exact=True).wait_for()
        assert page.locator('#identity').inner_text()=='UDIT'
        page.keyboard.press('Escape');assert not page.locator('#refresh').is_visible()
        assert len([c for c in calls if c[0]=='POST'])==before
        context['mode']='Automatic';context['product']='CNC';context['live']=True
        page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click();page.locator('#profileTrigger[data-state=live]').wait_for()
        assert page.locator('#profileMode').inner_text()=='AUTO' and page.locator('#profileProduct').inner_text()=='CNC'
        context.update(product='MTF',live=False)
        page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click();page.locator('#profileTrigger[data-state=test]').wait_for()
        assert page.locator('#profileProduct').inner_text()=='MTF'
        context.update(mode='Manual Approval',product='CNC',live=False)
        page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click();page.locator('#profileTrigger[data-state=test]').wait_for();page.locator('#profileProduct').get_by_text('CNC',exact=True).wait_for()
        for width,height in ((320,568),(390,844),(430,700),(390,500),(844,390),(1366,768)):
            page.set_viewport_size({'width':width,'height':height})
            page.locator('#profileTrigger').click()
            assert page.locator('#profileMenuInitial').inner_text()=='U'
            assert page.evaluate('''() => {const q=s=>document.querySelector(s),r=s=>q(s).getBoundingClientRect(),p=r('.profile-panel'),a=r('#profileTrigger'),i=r('.profile-identity'),f=r('.profile-facts'),n=r('.tm-global');return p.left>=0&&p.right<=innerWidth&&Math.abs(p.right-a.right)<1&&p.top>=a.bottom&&p.bottom<=n.top+1&&i.left>=p.left+10&&f.left>=p.left+10&&f.right<=p.right-10&&getComputedStyle(q('#profileMode')).color===getComputedStyle(q('#profileProduct')).color}'''), (width,height)
            assert page.evaluate('''() => {const p=document.querySelector('.profile-panel');return p.getBoundingClientRect().height<=260&&p.scrollWidth<=p.clientWidth+1}'''), (width,height)
            if height>=500:
                assert page.evaluate('''() => {const p=document.querySelector('.profile-panel');return p.scrollHeight<=p.clientHeight+1}'''), (width,height)
            page.get_by_role('button',name='Close account details').click();assert not page.locator('#refresh').is_visible()
        page.set_viewport_size({'width':390,'height':844})
        page.locator('#profileTrigger').click();page.get_by_role('button',name='Trading Preferences',exact=True).click();assert page.locator('#setup').is_visible() and not page.locator('#refresh').is_visible()
        page.get_by_role('button',name='Holdings',exact=True).click();page.get_by_text('Strategy 28 · Personal 2',exact=False).wait_for();assert page.locator('img').count()==0
        page.get_by_role('button',name='Tickets',exact=True).click();page.get_by_role('button',name='Approve',exact=True).click();page.get_by_text('Saved. No order submitted.').wait_for();page.wait_for_timeout(150)
        assert ('POST','/api/trinity-executor/approve',{'version':'a'*64}) in calls
        context['dry']=True;page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click();page.wait_for_timeout(150);assert page.get_by_role('button',name='Approve',exact=True).count()==0
        context['dry']=False
        page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click()
        page.get_by_role('button',name='Setup',exact=True).click()
        page.locator('#test:enabled').wait_for()
        for width in (320,390,430,1366):
            page.set_viewport_size({'width':width,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for selector in ('.action-row','.environment-options'):
                for row in page.locator(selector).all():
                    a,b=row.locator('button').all()
                    x,y=a.bounding_box(),b.bounding_box()
                    assert abs(x['y']-y['y'])<0.5 and abs(x['height']-y['height'])<0.5, (width,selector,x,y)
                    assert abs(x['width']-y['width'])<1, (width,selector,x,y)
        page.set_viewport_size({'width':1366,'height':768});assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('button',name='Setup',exact=True).click();page.get_by_role('button',name='Pause',exact=True).click();page.locator('#profileMode').get_by_text('PAUSED',exact=True).wait_for()
        assert not any(path.endswith('/test-dhan') for _,path,_ in calls)
        page.get_by_role('button',name='Test Dhan connection').click();page.get_by_text('Public IP does not match the configured route',exact=False).wait_for()
        context['foreign']=True;page.locator('#profileTrigger').click();page.get_by_role('button',name='Refresh Dashboard',exact=True).click();page.locator('#profileTrigger[data-state=unknown]').wait_for();page.locator('#profileTrigger').click();page.get_by_text('Private session unavailable').wait_for();assert page.locator('#holdingRows').inner_text()==''
        assert not errors,errors
        assert not any('/orders' in path for _,path,_ in calls)
        browser.close()
    print('Chromium UI smoke PASS: mobile/laptop, private views, escaped text, approvals, pause, TEST MODE, no auto broker reads, foreign response denial')

if __name__=='__main__':main()
