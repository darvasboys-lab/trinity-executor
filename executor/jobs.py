"""Maintenance, private observations and pre-live locked scheduled commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .account_store import AccountStore
from .dhan import refresh_token,DhanError
from .instruments import refresh_master


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job',choices=('refresh-tokens','refresh-master','prepare','execute','cutoff','reconcile','maintenance'))
    parser.add_argument('--root',type=Path,default=Path.home()/'Trinity'/'executor')
    parser.add_argument('--active-app',type=Path,default=Path.home()/'Trinity/v2/current/app')
    parser.add_argument('--accounts',type=Path,default=Path.home()/'Trinity/v2/accounts')
    parser.add_argument('--auth-dir',type=Path,default=Path.home()/'Trinity/v2/auth')
    parser.add_argument('--calendar',type=Path,action='append',default=[])
    parser.add_argument('--calendar-sha256',action='append',default=[])
    parser.add_argument('--master-sha256')
    parser.add_argument('--managed-master',action='store_true',help='Use the private checksum published by validated master refresh')
    parser.add_argument('--scheduled-test-noop',action='store_true',help='Installed scheduler: TEST accounts with no open orders are successful no-ops')
    parser.add_argument('--evidence-dir',type=Path,help='Private operator-reviewed current normalized account evidence')
    parser.add_argument('--trade-timezone',choices=('Asia/Kolkata','UTC'))
    parser.add_argument('--send-private',action='store_true',help='Explicitly use existing paired private Telegram destination')
    args=parser.parse_args()
    if (args.root/'DRY_RUN').exists() or args.root.parent.name=='rehearsal':
        parser.error('Production jobs disabled in verification runtime')
    if args.job in ('prepare','execute','cutoff','reconcile','maintenance'):
        return production_cli(args)
    if args.job=='refresh-master':
        from .paths import private_directory
        private_directory(args.root)
        private_directory(args.root/'data')
        path=args.root/'data'/'scrip_master.csv'
        count=refresh_master(path)
        if args.managed_master:
            from .instruments import publish_master_digest
            publish_master_digest(path)
        print(f'Instrument master updated: {count} symbols')
        return
    def refresh(user):
        try:
            store=AccountStore(args.root,user)
            if not store.has_credentials():
                print(f'{user}: not configured')
                return True
            refresh_token(store)
            print(f'{user}: token refreshed and connection verified')
            return True
        except DhanError as exc:
            print(f'{user}: {exc.code}' + (f' ({exc.broker_code})' if exc.broker_code else ''))
        except Exception:
            print(f'{user}: private settings or token maintenance failed')
        return False
    # Same maintenance job, two bounded independent account tasks.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(refresh,('udit','aman')))
    if not all(results):
        raise SystemExit(1)

# Phase 08: local operational observations and private delivery records in the
# existing per-account journal. The scheduler will call these in Phase 09.
import json
import re
import sqlite3
from html import escape
from contextlib import closing
from datetime import datetime
from hashlib import sha256

from .account_store import _check_file
from .paths import private_directory
from .tickets import IST, aware


CHAT_ID = re.compile(r'-?[1-9][0-9]{0,19}')


def pairing(auth_dir, user):
    """Registered account pairing or explicit per-account group override.

    A shared override is unsupported. Invalid configured overrides fail closed
    instead of falling back to a DM. Only a registered account can use an
    override; never read a browser chat ID.
    """
    import os
    if user not in ('udit', 'aman'):
        raise ValueError('Unknown account')
    path = Path(auth_dir).absolute() / 'users.sqlite3'
    private_directory(path.parent)
    _check_file(path)
    for suffix in ('-journal', '-wal', '-shm'):
        try:
            _check_file(Path(str(path)+suffix))
        except FileNotFoundError:
            pass
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        row = db.execute('SELECT chat FROM users WHERE id=? AND pw IS NOT NULL', (user,)).fetchone()
    if row is None:return None
    key='TRINITY_EXECUTOR_CHAT_ID_'+user.upper()
    if key in os.environ:
        chat=os.environ[key]
        if not CHAT_ID.fullmatch(chat) or not chat.startswith('-'):
            raise ValueError('Invalid explicit Telegram group destination')
        return chat
    if 'TRINITY_EXECUTOR_CHAT_ID' in os.environ:
        raise ValueError('Shared Telegram override unsupported; configure per account')
    chat=row[0]
    return chat if isinstance(chat,str) and CHAT_ID.fullmatch(chat) else None


def stamp(now):
    if not aware(now):
        raise ValueError('Explicit timezone required')
    return now.astimezone(IST).isoformat(timespec='microseconds')


class DeliveryRejected(Exception):
    """A definite non-delivery: retry only the notification."""


class DeliveryUnknown(Exception):
    """The message may have been delivered; do not blindly replay."""


class TelegramSender:
    """Outgoing-only fixed Telegram API; no commands or destination fallback."""
    def __init__(self, token, transport=None):
        if not isinstance(token,str) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token):
            raise ValueError('Invalid private bot configuration')
        self._token = token
        self._transport = transport

    def __call__(self, chat, text):
        import httpx
        if not isinstance(chat,str) or not CHAT_ID.fullmatch(chat):
            raise DeliveryRejected('Registered Telegram destination required')
        try:
            with httpx.Client(timeout=3,trust_env=False,follow_redirects=False,transport=self._transport) as client:
                response=client.post('https://api.telegram.org/bot'+self._token+'/sendMessage',json={'chat_id':chat,'text':text,'parse_mode':'HTML','link_preview_options':{'is_disabled':True}})
            data=response.json()
            if response.status_code in (400,401,403,429) and data.get('ok') is False:
                raise DeliveryRejected('Telegram rejected delivery')
            expected_types=('group','supergroup') if chat.startswith('-') else ('private',)
            if response.status_code!=200 or data.get('ok') is not True or str(data['result']['chat']['id'])!=chat or data['result']['chat']['type'] not in expected_types:
                raise DeliveryUnknown('Telegram delivery unconfirmed')
        except DeliveryRejected:
            raise
        except Exception:
            raise DeliveryUnknown('Telegram delivery unconfirmed') from None



    def send_photo(self, chat, png_bytes, caption):
        import httpx
        if (not isinstance(chat,str) or not CHAT_ID.fullmatch(chat)
                or not isinstance(png_bytes,bytes) or not png_bytes.startswith(b'\x89PNG\r\n\x1a\n')
                or not isinstance(caption,str) or not 0<len(caption)<=1024):
            raise DeliveryRejected('Invalid Telegram photo request')
        try:
            with httpx.Client(timeout=5,trust_env=False,follow_redirects=False,transport=self._transport) as client:
                response=client.post('https://api.telegram.org/bot'+self._token+'/sendPhoto',
                                     data={'chat_id':chat,'caption':caption},
                                     files={'photo':('royal-gold.png',png_bytes,'image/png')})
            data=response.json()
            if response.status_code in (400,401,403,429) and data.get('ok') is False:
                raise DeliveryRejected('Telegram rejected photo delivery')
            expected_types=('group','supergroup') if chat.startswith('-') else ('private',)
            if response.status_code!=200 or data.get('ok') is not True or str(data['result']['chat']['id'])!=chat or data['result']['chat']['type'] not in expected_types:
                raise DeliveryUnknown('Telegram photo delivery unconfirmed')
        except DeliveryRejected:
            raise
        except Exception:
            raise DeliveryUnknown('Telegram photo delivery unconfirmed') from None


# In-memory deterministic Royal Gold cards; no network or persistent images.
def _card_mode(card):
    from .execution import LIVE_CNC_RELEASE
    return 'LIVE MODE' if (LIVE_CNC_RELEASE and card.get('live_authorized') is True and
                           card['dry_run'] is False) else 'TEST MODE'


def render_royal_gold(card):
    """Deterministic mobile UI snapshot; overflow fails to existing text fallback."""
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont
    W=1080; X=40; CW=1000; P=26; GAP=18; SECTION=28
    ink='#171C20'; muted='#65686A'; gold='#9B6819'; line='#E9E5DD'
    palette={'green':('#E8F5E9','#C1DEC4','#166534'),
             'red':('#FDECEC','#F5C2C0','#A62D24'),
             'amber':('#FBF2DF','#E8D4AB','#785016'),
             'gold':('#FBF2DF','#E8D4AB','#785016'),
             'neutral':('#F3F4F3','#E9E5DD','#65686A')}
    # Bounded drawing surface; final image is cropped to measured content.
    max_h=6000
    layer=Image.new('RGBA',(W,max_h));d=ImageDraw.Draw(layer)
    fonts={}
    def font(size,bold=False):
        key=(size,bold)
        if key not in fonts:
            for name in ('DejaVuSans'+('-Bold' if bold else '')+'.ttf',
                         'LiberationSans-'+('Bold' if bold else 'Regular')+'.ttf'):
                try:fonts[key]=ImageFont.truetype(name,size);break
                except OSError:pass
            if key not in fonts:fonts[key]=ImageFont.load_default(size=size)
        return fonts[key]
    def measure(value,size=28,bold=False):
        return d.textlength(str(value),font=font(size,bold))
    def wrap(value,width,size=28,bold=False):
        value=str(value);out=[];current=''
        for word in value.split():
            candidate=(current+' '+word).strip()
            if measure(candidate,size,bold)>width and current:
                out.append(current);current=word
            else:current=candidate
            if measure(current,size,bold)>width:
                chunk=''
                for char in current:
                    if chunk and measure(chunk+char,size,bold)>width:
                        out.append(chunk);chunk=char
                    else:chunk+=char
                current=chunk
        if current:out.append(current)
        return out or ['']
    def txt(x,y,value,width,size=28,bold=False,color=ink,right=False):
        lines=wrap(value,width,size,bold)
        step=size+8
        for i,value in enumerate(lines):
            d.text((x+width if right else x,y+i*step),value,font=font(size,bold),
                   fill=color,anchor='rt' if right else 'lt')
        return len(lines)*step
    def rect(x,y,w,h,fill='#FFFFFF',border=line,radius=18):
        if y+h>max_h-44:raise ValueError('Telegram card too tall')
        d.rounded_rectangle((x,y,x+w-1,y+h-1),radius=radius,fill=fill,outline=border,width=2)
    def chip(x,y,value,tone='neutral',right=False,maxw=948):
        fill,border,color=palette[tone]
        w=min(maxw,int(measure(value,28,True))+36)
        h=12+len(wrap(value,w-32,28,True))*36
        if right:x-=w
        rect(x,y,w,h,fill,border,24)
        txt(x+16,y+6,value,w-32,28,True,color)
        return h
    def label(y,value):
        return txt(X,y,value,CW,28,True)+12
    def fact(x,y,w,title,value,tone=None,note=None,height=None):
        title_lines=wrap(title,w-2*P,28,True)
        value_lines=wrap(value,w-2*P,42,True)
        note_lines=wrap(note,w-2*P,28) if note else []
        h=max(height or 0,2*P+len(title_lines)*36+10+len(value_lines)*50+
              (10+len(note_lines)*36 if note else 0))
        fill,border,color=palette[tone] if tone else ('#FFFFFF',line,ink)
        rect(x,y,w,h,fill,border)
        yy=y+P
        yy+=txt(x+P,yy,title,w-2*P,28,True,color if tone else muted)
        yy+=10
        yy+=txt(x+P,yy,value,w-2*P,42,True,color)
        if note:txt(x+P,yy+10,note,w-2*P,28,False,muted)
        return h
    # WebUI trend-mark, rendered at the approved 96px scale.
    mark=Image.new('RGB',(96,96));md=ImageDraw.Draw(mark)
    for i in range(96):
        k=i/95
        md.line((0,i,95,i),fill=tuple(round(a+(b-a)*k) for a,b in zip((255,249,233),(241,223,185))))
    mask=Image.new('L',(96,96));ImageDraw.Draw(mask).rounded_rectangle((0,0,95,95),radius=16,fill=255)
    layer.paste(mark,(X,40),mask)
    d.rounded_rectangle((X,40,X+95,135),radius=16,outline='#E8D4AB',width=2)
    def points(coords):return [(X+17+int(a*2.6),57+int(b*2.6)) for a,b in coords]
    d.line(points([(3,17),(9,11),(13,15),(21,5)]),fill=gold,width=5,joint='curve')
    d.line(points([(15,5),(21,5),(21,11)]),fill=gold,width=5,joint='curve')
    txt(156,40,'Trinity Momentum',570,34,True)
    txt(156,82,'Executor',570,64,True)
    mode=_card_mode(card)
    chip(1040,58,mode,'green' if mode=='LIVE MODE' else 'amber',right=True)
    y=184
    # Account information is never fabricated; the right timestamp may wrap
    # onto a second line rather than shrinking the approved mobile type scale.
    user=card['user'].capitalize()
    account=card.get('account') or 'Not observed'
    badge='Dhan '+account
    user_w=int(measure(user,34,True))
    badge_w=int(measure(badge,28,True))+36
    meta_w=int(measure(card['meta'],28))
    single=user_w+18+badge_w+24+meta_w<=CW-2*P
    ah=92 if single else 130
    rect(X,y,CW,ah)
    txt(X+P,y+20,user,user_w+2,34,True)
    chip(X+P+user_w+18,y+14,badge,'gold',maxw=650)
    if single:txt(X+P,y+28,card['meta'],CW-2*P,28,False,muted,True)
    else:txt(X+P,y+78,card['meta'],CW-2*P,28,False,muted,True)
    y+=ah+SECTION
    y+=txt(X,y,card['title'],CW,42,True)
    d.rectangle((X,y+4,X+89,y+8),fill=gold);y+=SECTION+12
    if card.get('banner'):
        value,tone=card['banner'];fill,border,color=palette[tone]
        h=max(84,2*P+len(wrap(value,CW-2*P,34,True))*42)
        rect(X,y,CW,h,fill,border)
        txt(X+P,y+P,value,CW-2*P,34,True,color);y+=h+SECTION
    for section in card['sections']:
        kind=section[0]
        if kind=='table':
            _,heading,headers,widths,rows,empty=section
            if heading=='Three Gems / BUY Recommendations':
                txt(X,y,'THREE GEMS ·',300,28,True)
                chip(332,y-6,'● BUY RECOMMENDATIONS','green')
                y+=58
                for cells,note in rows:
                    symbol,sector,cmp,budget,qty=cells
                    leftw=420;rightw=498
                    sub='Qty '+qty+' · Budget '+budget
                    left_h=len(wrap(symbol,leftw,34,True))*42+8+len(wrap(sector,leftw,28))*36
                    right_h=len(wrap(cmp,rightw,42,True))*50+8+12+len(wrap(sub,rightw-32,28,True))*36
                    note_h=(12+len(wrap(note,CW-2*P,28))*36) if note else 0
                    h=2*P+max(left_h,right_h)+note_h
                    rect(X,y,CW,h)
                    sy=y+P
                    sy+=txt(X+P,sy,symbol,leftw,34,True)
                    txt(X+P,sy+8,sector,leftw,28,False,muted)
                    ry=y+P+txt(1040-P-rightw,y+P,cmp,rightw,42,True,ink,True)
                    chip(1040-P,ry+8,sub,'neutral',True,rightw)
                    if note:txt(X+P,y+h-P-note_h+12,note,CW-2*P,28,False,muted)
                    y+=h+GAP
            else:
                y+=label(y,heading.upper())
                for cells,note in rows:
                    side=cells[0][0]
                    name=cells[1]
                    detail=(str(cells[2])+' · Est. '+str(cells[4])) if heading=='Tickets' else ('Filled '+str(cells[2])+' · Cancel '+str(cells[4]).replace('_',' '))
                    state,tone=cells[3] if isinstance(cells[3],tuple) else (cells[3],'neutral')
                    title=side+' · '+name
                    h=2*P+len(wrap(title,600,34,True))*42+16+len(wrap(detail,CW-2*P,28))*36
                    if note:h+=len(wrap(note,CW-2*P,28))*36+8
                    rect(X,y,CW,h)
                    txt(X+P,y+P,title,600,34,True,palette['green' if side=='BUY' else 'red'][2])
                    chip(1040-P,y+P,state,tone,True,320)
                    yy=y+P+len(wrap(title,600,34,True))*42+16
                    yy+=txt(X+P,yy,detail,CW-2*P,28,False,muted)
                    if note:txt(X+P,yy+8,note,CW-2*P,28,False,muted)
                    y+=h+GAP
            if not rows:
                note='BUY: tick-aligned CMP +2% LIMIT · SELL: MARKET' if heading=='Tickets' else None
                h=2*P+len(wrap(empty,CW-2*P,34,True))*42+(8+len(wrap(note,CW-2*P,28))*36 if note else 0)
                rect(X,y,CW,h)
                yy=y+P+txt(X+P,y+P,empty,CW-2*P,34,True)
                if note:txt(X+P,yy+8,note,CW-2*P,28,False,muted)
                y+=h+GAP
            y+=SECTION-GAP
        elif kind=='tiles':
            _,heading,columns,tiles=section
            if heading:y+=label(y,heading.upper())
            columns=min(columns,2)
            for start in range(0,len(tiles),columns):
                row=tiles[start:start+columns];w=(CW-GAP*(len(row)-1))//len(row)
                heights=[]
                for title,value,tone in row:
                    heights.append(2*P+len(wrap(title,w-2*P,28,True))*36+10+len(wrap(value,w-2*P,42,True))*50)
                h=max(158,*heights)
                for i,(title,value,tone) in enumerate(row):
                    # Status values stay on crisp white tiles; only text is colored.
                    x=X+i*(w+GAP)
                    rect(x,y,w,h)
                    yy=y+P+txt(x+P,y+P,title,w-2*P,28,True,muted)+10
                    txt(x+P,yy,value,w-2*P,42,True,palette[tone][2] if tone else ink)
                y+=h+GAP
            y+=SECTION-GAP
        elif kind=='capital':
            _,heading,tiles=section
            y+=label(y,heading.upper())
            for title,value,tone,note in tiles:
                y+=fact(X,y,CW,title,value,tone,note)+GAP
            y+=SECTION-GAP
        elif kind in ('advisory','note'):
            _,title,value=section
            tone='amber' if kind=='advisory' else None
            fill,border,color=palette[tone] if tone else ('#FFFFFF',line,ink)
            h=2*P+len(wrap(title,CW-2*P,28,True))*36+8+len(wrap(value,CW-2*P,28))*36
            rect(X,y,CW,h,fill,border)
            yy=y+P+txt(X+P,y+P,title,CW-2*P,28,True,color)+8
            txt(X+P,yy,value,CW-2*P,28,False,muted)
            y+=h+SECTION
        elif kind=='holdings':
            _,heading,values=section
            y+=label(y,heading.upper())
            x=X;row_h=0
            for value in values:
                w=min(CW,int(measure(value,28,True))+36)
                if x+w>1040:x=X;y+=row_h+GAP;row_h=0
                row_h=max(row_h,chip(x,y,value,'neutral',maxw=CW));x+=w+GAP
            y+=row_h+SECTION
        else:raise ValueError('Unknown card section')
    d.line((X,y,1040,y),fill=line,width=2)
    y+=18+txt(X,y+18,card['footer'],CW,28,False,muted)
    height=y+44
    if height>max_h:raise ValueError('Telegram card too tall')
    # Compute a small exact-token gradient, then upscale smoothly (no network).
    bg=Image.new('RGB',(108, max(2,height//10)));pixels=bg.load()
    import math
    for by in range(bg.height):
        for bx in range(bg.width):
            u=bx/(bg.width-1);v=by/(bg.height-1)
            k=(u+v)/2
            glow=max(0.0,1-math.hypot(u-.9,v)/.30)
            base=[a+(b-a)*k for a,b in zip((250,249,247),(243,244,243))]
            pixels[bx,by]=tuple(round(a+(b-a)*glow) for a,b in zip(base,(246,235,214)))
    image=bg.resize((W,height),Image.Resampling.BILINEAR).convert('RGBA')
    image.alpha_composite(layer.crop((0,0,W,height)))
    out=BytesIO();image.convert('RGB').save(out,format='PNG',compress_level=1)
    return out.getvalue()


def _display_order_state(value):
    """Presentation only; retain unrecognized codes for diagnosis."""
    return {'PREVIEW':'Preview','APPROVED':'Approved','CLAIMED':'Submitting',
            'ACK':'Broker Accepted','UNKNOWN':'Unconfirmed','PARTIAL':'Partial Fill',
            'FILLED':'Filled','REJECTED':'Rejected','CANCEL_PENDING':'Cancel Pending',
            'CANCELLED':'Cancelled','EXPIRED':'Expired','NOT_SENT':'Not Submitted'}.get(value,value)


def _display_cancel_state(value):
    return {'NONE':'Not Requested','NOT_REQUESTED':'Not Requested','PENDING':'Pending',
            'UNKNOWN':'Unconfirmed','CANCELLED':'Cancelled','FAILED':'Failed'}.get(value,value)


def _display_reason(value):
    return {'Awaiting actual portfolio funding':'Awaiting strategy funding',
            'Awaiting verified Dhan cash allocation':'Awaiting verified cash allocation',
            'Verified eligible cash unavailable':'Eligible cash unverified',
            'Insufficient eligible cash after fees/reservations':'Insufficient cash after charges and reservations',
            'Insufficient eligible cash or configured allocation after reservations':'Insufficient eligible capital after reservations',
            'Verified executable quote/instrument unavailable':'Verified price or instrument data unavailable',
            'Verified executable quote unavailable':'Verified trading price unavailable',
            'Verified sellable ownership or quote unavailable':'Sellable quantity or price unverified',
            'Outstanding SELL still committed':'Outstanding sell order',
            'Slot, symbol or sector already committed':'Position or sector allocation limit reached',
            'Verified sizing risk unavailable':'Position sizing not verified',
            'Verified equity unavailable':'Strategy equity unverified',
            'Invalid upper circuit or limit evidence':'Exchange price limits unverified'}.get(value,value)


def _card_base(title,user,now,dry_run,*,product='CNC',footer='Trinity Momentum V2.0 · Verify current broker status.'):
    return dict(title=title,user=user,dry_run=dry_run,
                meta=now.astimezone(IST).strftime('%d %b %Y · %H:%M IST')+' · '+str(product),
                sections=[],footer=footer,account='Not observed',live_authorized=False)


def _caption(user,dry_run,label,details):
    return ('[TEST MODE] ' if dry_run else '')+label+' ('+user.capitalize()+') · '+details


def _with_card_account(result,store):
    """Presentation only: obtain the same account's masked ID and current authorization."""
    from html import unescape
    from .dhan import credentials
    from .execution import cnc_authorization
    card,caption=result
    try:
        if card.get('account') in (None,'Not observed'):
            card['account']=unescape(Operations._mask(credentials(store).get('client_id')))
        card['live_authorized']=cnc_authorization(store)['enabled'] is True
    except Exception:
        card['live_authorized']=False
    if _card_mode(card)=='TEST MODE' and not caption.startswith('[TEST MODE]'):
        caption='[TEST MODE] '+caption
    return card,caption


def _cash_note(balance,cap):
    try:
        if balance is None or type(cap) is not int:return None
        rupees=Decimal(str(balance))
        if not rupees.is_finite() or rupees<0 or rupees*100<=cap:return None
        return (f'₹{rupees:,.2f} broker balance not eligible' if cap==0 else
                f'₹{rupees:,.2f} broker balance · only verified CNC cash eligible')
    except (ArithmeticError,ValueError,TypeError):return None


def _ticket_card(plan,now,dry_run):
    from html import unescape
    from .tickets import paise
    m=Operations._money
    c=_card_base('15:10 TICKET PREVIEW',plan['user'],now,dry_run,product=plan.get('product','CNC'),
                 footer=str(plan['mode'])+' · Execution preview only; no order submitted.')
    adjusted=plan.get('adjustedSymbols',[])
    if adjusted:c['sections'].append(('advisory','Adjusted-price advisory',', '.join(adjusted)+' · Verified price data accepted'))
    rows=[]
    for r in plan.get('recommendations',[]):
        cmp='₹'+str(r['reference_cmp']) if r.get('reference_cmp') is not None else 'Not observed'
        budget=m(r.get('effective_allocation_paise',r.get('intended_allocation_paise')))
        rows.append(([r['symbol'],r['sector'],cmp,budget,str(r['quantity'])],_display_reason(r.get('reason')) if not r['quantity'] else None))
    c['sections'].append(('table','Three Gems / BUY Recommendations',
                          ['Symbol','Sector','Live CMP','Budget','Qty'],[238,270,204,238,142],rows,'No recommendations observed'))
    rows=[]
    for t in plan['tickets']:
        est=m(t['quantity']*paise(t['limit_price'])+t.get('fee_reserve_paise',0)) if t['side']=='BUY' and t.get('limit_price') else '—'
        rows.append(([(t['side'],'green' if t['side']=='BUY' else 'red'),str(t['symbol'])+' × '+str(t['quantity']),
                      unescape(Operations._order_type(t)),(_display_order_state(t['state']),'green' if t['state']=='APPROVED' else 'amber'),est],None))
    c['sections'].append(('table','Tickets',['Side','Symbol × Qty','Order terms','State','Est. cost'],
                          [104,235,310,206,237],rows,'No eligible BUY or SELL tickets today'))
    c['sections'].append(('capital','Capital & allocation',[
        ('Eligible Budget',m(plan.get('eligible_buy_cash_paise')),'gold',
         'Target Capital '+m(plan.get('allocated_capital_paise'))+' · Reserved Cash '+m(plan.get('reserved_buy_paise'))),
        ('Verified CNC Cash',m(plan.get('broker_cash_cap_paise')),None,_cash_note(plan.get('available_trading_balance'),plan.get('broker_cash_cap_paise')))]))
    caption=_caption(plan['user'],dry_run,'15:10 Ticket Preview',f"{len(plan['tickets'])} tickets · Eligible Budget {m(plan.get('eligible_buy_cash_paise'))} · {plan['mode']}")
    return c,caption


def _health_card(user,now,dry_run,evidence,summary,matched,route_ok,ready,recovered,portal_note,mode,product):
    from html import unescape
    expiry=summary['expiry_time'];expiry_label='Unknown'
    if expiry:expiry_label=datetime.fromisoformat(expiry).astimezone(IST).strftime('%d %b %Y %H:%M IST')
    result='AUTO-RECOVERED' if recovered else 'VERIFIED CHECKS' if ready else (
        'RENEWAL PENDING · NEXT DAY CLOSED' if 'RENEWAL PENDING' in summary['readiness'] else 'REVIEW REQUIRED')
    c=_card_base('DHAN TOKEN RECOVERY VERIFIED' if recovered else '05:00 PM DHAN HEALTH CHECK',user,now,dry_run,product=product)
    c['banner']=(result,'green' if ready else 'amber' if 'PENDING' in result else 'red')
    if matched:c['account']=unescape(Operations._mask(evidence.get('client_id')))
    def status(ok,yes='Verified',no='Not verified'):return (yes,'green') if ok else (no,'amber')
    auth=status(summary['authentication'],no='Review required')
    renewal=status(summary['token_renewed'] or recovered,'AUTO-RECOVERED' if recovered else 'Verified')
    identity=(unescape(Operations._mask(evidence.get('client_id')))+' · '+('Verified' if matched else 'Not verified'),'green' if matched else 'red')
    route=(str(summary['observed_egress'] or 'Not observed')+' · '+('Matched' if route_ok else 'Not verified'),'green' if route_ok else 'red')
    funds='₹'+str((evidence.get('funds') or {}).get('available_trading_balance','not observed')) if matched else 'Unknown'
    master=status(summary['master_ok'],'Updated')
    through=summary['expiry_through_next_session']
    c['sections'].append(('tiles','Connection & readiness',2,[
        ('Authentication',*auth),('Token Renewal',*renewal),('Account Identity',*identity),('Observed Public IP',*route),
        ('Token Validity · '+('Valid past 15:35 IST' if through else 'Not verified'),expiry_label,'green' if through else 'amber'),
        ('Instrument Master',*master),('Broker Balance · not verified CNC cash',funds,None),('Trading Mode',mode+' · '+product,None)]))
    c['sections'].append(('advisory' if portal_note!='Verified' else 'note','Dhan IP Registration',portal_note))
    return c,_caption(user,dry_run,'17:00 Broker Health',result+' · Token Valid Until '+expiry_label)


def _closing_cash_note(obs):
    """Never present a preparation or earlier closing balance as current."""
    status=obs.get('cash_status')
    at=obs.get('cash_observed_at')
    try:when=datetime.fromisoformat(at).astimezone(IST).strftime('%d %b %Y · %H:%M:%S IST') if at else None
    except (ValueError,TypeError):when=None
    if status=='fresh' and when:return 'Verified at '+when+' · conservative CNC cash cap'
    if status=='last_verified' and when:return 'Last verified '+when+' · current closing cash unavailable'
    reason={'cash_cap_unverified':'Required broker cash fields unavailable','broker_read_failed':'Broker read failed','account_identity_mismatch':'Account identity not verified','not_checked':'Fresh broker check unavailable','observation_failed':'Closing observation failed'}.get(obs.get('reason'),'Closing cash verification unavailable')
    return reason+'; not assumed to be zero'


def _closing_card(plan,now,dry_run,obs):
    m=Operations._money
    c=_card_base('15:30 CLOSING REPORT',plan['user'],now,dry_run,product=plan.get('product','CNC'),footer='Trinity Momentum V2.0 · Strategy holdings from actual local ledger; verify broker status.')
    rows=[]
    for r in plan.get('orders',[]):
        rows.append(([(r['side'],'green' if r['side']=='BUY' else 'red'),r['symbol'],f"{r['filled']}/{r['quantity']}",(_display_order_state(r['state']),'green' if r['state']=='FILLED' else 'red' if r['state']=='REJECTED' else 'amber'),_display_cancel_state(r['cancel_state'])],None))
    c['sections'].append(('table','Orders',['Side','Symbol','Filled / Qty','State','Cancel State'],[130,245,200,245,272],rows,'No recorded orders'))
    a=plan.get('accounting');cash=m((obs.get('funds') or {}).get('eligible_strategy_cash_paise'))
    c['sections'].append(('tiles','Accounting & Reconciliation',3,[
        ('Pending Reconciliation',f"Pending: {a['pending_count']}" if a else 'Not observed','amber' if a and a['pending_count'] else None),
        ('Estimated Charges',(', '.join(a.get('provisional_fee_symbols',[])) or 'None') if a else 'Not observed',None),
        ('Eligible Strategy Cash',cash,None)]))
    holdings=obs.get('holdings')
    c['sections'].append(('holdings','Strategy Holdings',([f"{h['symbol']} × {h['quantity']}" for h in holdings] or ['None']) if holdings is not None else ['Not observed']))
    c['sections'].append(('capital','Capital & allocation',[
        ('Prepared Eligible Budget',m(plan.get('eligible_buy_cash_paise')),'gold','Preparation snapshot · not closing cash'),
        ('Last Verified CNC Cash' if obs.get('cash_status')=='last_verified' else 'Verified CNC Cash',m((obs.get('funds') or {}).get('eligible_broker_cash_paise')),None,_closing_cash_note(obs))]))
    broker=m((obs.get('funds') or {}).get('eligible_broker_cash_paise'))
    cash_label='Last verified CNC cash' if obs.get('cash_status')=='last_verified' else 'CNC cash'
    return c,_caption(plan['user'],dry_run,'15:30 Closing Report',f"{len(rows)} orders · {cash_label} {broker}")


def _order_card(r,execution,now,dry_run):
    from html import unescape
    m=Operations._money;value=execution['trade_value_paise']
    price=Decimal(value)/Decimal(r['quantity'])/100
    closed=(r['side']=='SELL' and execution.get('position_closed') is True and execution.get('open_quantity')==0
            and type(execution.get('gross_realized_paise')) is int and execution.get('entry_price') is not None)
    c=_card_base('POSITION CLOSED' if closed else 'ORDER EXECUTED',r['user'],now,dry_run,product=r.get('product','CNC'))
    c['account']=unescape(Operations._mask(r.get('client_id')))
    c['banner']=(str(r['symbol'])+(' · '+str(r.get('exit_reason') or 'Verified exit') if closed else ''),'gold' if closed else 'green')
    tiles=[('Side',r['side'],'green' if r['side']=='BUY' else 'red'),('Product',r.get('product','CNC'),None),
           ('Filled Quantity',f"{r['filled']}/{r['quantity']}",'green'),('Execution Price',f'₹{price:,.2f}',None),
           ('Trade Value',m(value),None),('Account',unescape(Operations._mask(r.get('client_id'))),None)]
    if closed:
        pnl=execution['gross_realized_paise']
        tiles.extend([('Entry Price','₹'+str(execution['entry_price']),None),
                      ('Gross Realized P&L',Operations._signed_money(pnl),'green' if pnl>=0 else 'red')])
    elif r['side']=='BUY':tiles.append(('Limit Price','₹'+str(r['limit_price']),None))
    else:c['footer']='Position closure pending trade reconciliation.'
    c['sections'].append(('tiles','Execution Receipt',2,tiles))
    return c,_caption(r['user'],dry_run,'Position Closed' if closed else 'Order Executed',f"{r['side']} {r['symbol']} × {r['filled']} · {m(value)}")


class Operations:
    """Small per-account job/delivery records, no runner or broker mutation."""
    def __init__(self, store):
        self.store=store; self.user=store.db.parent.name
        if self.user not in ('udit','aman'):
            raise ValueError('Unknown account')
        with store._connection() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS job_runs (
                user TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL,
                body TEXT NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL,
                target TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(user,key))''')

    def heartbeat(self, now, next_due, *, job, outcome):
        """Only the actual runner calls this; HTTP reads never refresh it."""
        if job not in ('prepare','execute','cutoff','reconcile','maintenance','verification') or outcome not in ('RUNNING','OK','FAILED'):
            raise ValueError('Invalid runner observation')
        if not aware(next_due) or next_due<=now:
            raise ValueError('Expected next check required')
        self._record('heartbeat','heartbeat',dict(job=job,outcome=outcome,next_due=stamp(next_due)),outcome,now)

    def _record(self,key,kind,body,state,now):
        encoded=json.dumps(body,sort_keys=True,allow_nan=False)
        at=stamp(now)
        with self.store._connection() as db:
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET body=excluded.body,state=excluded.state,updated=excluded.updated
                WHERE excluded.updated>=job_runs.updated''',(self.user,key,kind,encoded,state,at))

    def observe(self, now, *, signal_date, broker_checked_at, connected, funds, holdings, history, reason=None, personal_holdings=None, adjustedSymbols=None):
        """Trusted job input; explicitly select display fields, never raw secrets.

        Holdings and history come from the actual ledger, personal quantities
        from separately verified ownership; unknown values stay null.
        """
        if type(connected) not in (bool,type(None)):
            raise ValueError('Invalid observation')
        def selected(row,keys):
            return {k:row.get(k) for k in keys}
        from .strategy import adjusted_symbols
        data=dict(signal_date=signal_date,adjustedSymbols=adjusted_symbols({'adjustedSymbols':adjustedSymbols} if adjustedSymbols is not None else {}),
                  broker_checked_at=stamp(broker_checked_at) if broker_checked_at else None,
                  connected=connected,funds=selected(funds or {},('eligible_strategy_cash_paise','eligible_broker_cash_paise','equity_paise')),
                  holdings=[selected(r,('symbol','sector','quantity','personal_quantity','basis','bought','active_ema','action')) for r in holdings] if holdings is not None else None,
                  history=[selected(r,('date','type','symbol','quantity','price','fees','realized')) for r in history] if history is not None else None,
                  personal_holdings=[selected(r,('symbol','quantity')) for r in personal_holdings] if personal_holdings is not None else None,
                  reason=reason)
        self._record('observation','observation',data,'RECORDED',now)

    def observe_account(self, portfolio, now, *, signal_plan, broker_checked_at,
                        connected, funds, personal_quantities, reason=None):
        """Capture the existing actual ledger, not a model or a browser payload."""
        if portfolio.user!=self.user:
            raise ValueError('Foreign portfolio')
        snapshot=portfolio.ledger.snapshot()
        personal=dict(personal_quantities) if personal_quantities is not None else {}
        decisions={h['symbol']:h for h in (signal_plan or {}).get('holdings',[])}
        positions=[]
        for h in snapshot['positions']:
            symbol=h['symbol'];d=decisions.get(symbol,{})
            positions.append({**h,'personal_quantity':personal.get(symbol),'active_ema':d.get('active_ema'),'action':d.get('action')})
        self.observe(now,signal_date=(signal_plan or {}).get('signal_date'),
                     adjustedSymbols=(signal_plan or {}).get('adjustedSymbols'),broker_checked_at=broker_checked_at,
                     connected=connected,funds=funds,holdings=positions,history=snapshot['transactions'],reason=reason,
                     personal_holdings=[{'symbol':s,'quantity':q} for s,q in sorted(personal.items()) if q>0] if personal_quantities is not None else None)

    def closing_observation(self, now):
        """Account- and settings-bound reporting evidence, never execution input."""
        with self.store._connection() as db:
            generation=db.execute('SELECT settings_generation FROM preferences WHERE id=1').fetchone()[0]
            row=db.execute("SELECT body FROM job_runs WHERE user=? AND key='closing-observation'",(self.user,)).fetchone()
        if row is None:return {}
        obs=json.loads(row[0])
        if obs.get('settings_generation')!=generation or obs.get('checked_at','')>stamp(now):return {}
        # The stored record may be inspected later, but only a recent capture
        # in the same session can describe the closing balance as fresh.
        if obs.get('cash_status')=='fresh':
            try:
                age=(now-datetime.fromisoformat(obs['cash_observed_at'])).total_seconds()
                if not 0<=age<=120:obs['cash_status']='last_verified'
            except (TypeError,ValueError,KeyError):return {}
        try:
            ledger_age=(now-datetime.fromisoformat(obs['checked_at'])).total_seconds()
        except (KeyError,ValueError,TypeError):ledger_age=-1
        if not 0<=ledger_age<=120 or obs.get('checked_at','')[:10]!=stamp(now)[:10]:
            obs['holdings']=None
            obs['funds']['eligible_strategy_cash_paise']=None
        return obs

    def connection(self,now,*,connected,evidence,generation):
        # Store only approved scalar diagnostics, not raw broker replies or secrets.
        fields=('reason','broker_code','observed_egress','intended_egress','egress_checked_at','egress_warning','funds_identity_verified','broker_ip_registration_verified','route_mode','expiry_time')
        self._record('connection','connection',dict(connected=connected,settings_generation=generation,
            **{k:evidence[k] for k in fields if k in evidence}), 'RECORDED',now)

    def view(self,now,paired=None):
        at=stamp(now)
        with self.store._connection() as db:
            rows=db.execute('SELECT key,kind,body,state,updated,attempts FROM job_runs WHERE user=?',(self.user,)).fetchall()
            generation=db.execute('SELECT settings_generation FROM preferences WHERE id=1').fetchone()[0]
        data={'runner':{'state':'NOT_OBSERVED'},'observation':None,'telegram':{'paired':paired,'deliveries':[]}}
        for key,kind,body,state,updated,attempts in rows:
            if kind=='heartbeat':
                x=json.loads(body);data['runner']={**x,'observed_at':updated,'state':'STALE' if at>x['next_due'] else state}
            elif kind=='observation':data['observation']={**json.loads(body),'observed_at':updated}
            elif kind=='health':data['health']={**json.loads(body),'observed_at':updated}
            elif kind=='connection':data['connection']={**json.loads(body),'observed_at':updated}
            elif kind=='delivery':data['telegram']['deliveries'].append(dict(key=key,state='UNKNOWN' if state=='SENDING' else state,updated=updated,attempts=attempts))
        check=data.get('connection')
        obs=data['observation'] or {}
        if check and (not obs.get('broker_checked_at') or check['observed_at']>=obs['broker_checked_at']):
            valid=check['settings_generation']==generation
            data['observation']={**obs,'connected':check['connected'] if valid else None,'broker_checked_at':check['observed_at'],'reason':check.get('reason') if valid else 'Settings changed after broker check'}
        data['telegram']['deliveries'].sort(key=lambda r:r['updated'],reverse=True)
        data['telegram']['deliveries']=data['telegram']['deliveries'][:20]
        return data

    def deliver(self,key,text,now,*,resolve,send,refresh_failed=False,html=False,card=None):
        """Stable notification key, private pairing and no database lock during HTTP.

        Definite rejection may retry; ambiguous send or crash remains UNKNOWN.
        A pending delivery cannot follow a changed pairing to another recipient.
        """
        if not re.fullmatch(r'[A-Za-z0-9:_.-]{1,160}',key) or not isinstance(text,str) or not 0<len(text)<=4000:
            raise ValueError('Invalid notification')
        at=stamp(now);text=text if html else escape(text);body=json.dumps({'text':text,'html':True},sort_keys=True)
        original_text=text
        pairing_error=False
        try:chat=resolve(self.user)
        except (OSError,ValueError,sqlite3.Error):chat=None;pairing_error=True
        if chat is not None and (not isinstance(chat,str) or not CHAT_ID.fullmatch(chat)):
            raise ValueError('Invalid registered Telegram destination')
        target=sha256(chat.encode()).hexdigest() if chat else None
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT body,state,target,updated FROM job_runs WHERE user=? AND key=?',(self.user,key)).fetchone()
            if row:
                if row[1]=='SENT':return True
                if row[1]=='SENDING':
                    if (datetime.fromisoformat(at)-datetime.fromisoformat(row[3])).total_seconds()>30:
                        db.execute("UPDATE job_runs SET state='UNKNOWN',updated=? WHERE user=? AND key=? AND state='SENDING'",(at,self.user,key))
                    return False
                if row[1]=='UNKNOWN':return False
                if not pairing_error and row[2] is not None and row[2]!=target:
                    db.execute("UPDATE job_runs SET state='PAIRING_CHANGED',updated=? WHERE user=? AND key=?",(at,self.user,key));return False
                # A retry retains the original message rather than changing its meaning.
                if not (refresh_failed and row[1]=='FAILED'):
                    body=row[0];saved=json.loads(body);text=saved['text'] if saved.get('html') is True else escape(saved['text'])
            if not chat:
                state='PAIRING_UNAVAILABLE' if pairing_error else 'UNPAIRED'
            else:
                state='SENDING'
            db.execute('''INSERT INTO job_runs(user,key,kind,body,state,updated,target,attempts) VALUES(?,?,'delivery',?,?,?,?,?)
                ON CONFLICT(user,key) DO UPDATE SET body=excluded.body,state=excluded.state,updated=excluded.updated,target=COALESCE(job_runs.target,excluded.target),attempts=job_runs.attempts+excluded.attempts''',
                (self.user,key,body,state,at,target,int(bool(chat))))
        if not chat:return False
        try:
            # Recheck pairing just before the network call.
            if resolve(self.user)!=chat:state='PAIRING_CHANGED'
            elif card is None or not callable(getattr(send,'send_photo',None)):
                send(chat,text);state='SENT'
            else:
                photo=getattr(send,'send_photo',None)
                sent_photo=False
                if card is not None and callable(photo) and text==original_text:
                    try:
                        spec,caption=card();png=render_royal_gold(spec)
                    except Exception:
                        png=None  # local render failure: safe text fallback
                    if png is not None:
                        if resolve(self.user)!=chat:raise DeliveryUnknown('Pairing changed before photo')
                        try:
                            photo(chat,png,caption);sent_photo=True
                        except DeliveryRejected:
                            pass  # definite non-delivery only; ambiguous outcomes never retry
                if not sent_photo:
                    if resolve(self.user)!=chat:state='PAIRING_CHANGED'
                    else:send(chat,text);state='SENT'
                else:state='SENT'
        except DeliveryRejected:state='FAILED'
        except Exception:state='UNKNOWN'
        with self.store._connection() as db:
            db.execute('UPDATE job_runs SET state=?,updated=? WHERE user=? AND key=? AND state=\'SENDING\'',(state,at,self.user,key))
        return state=='SENT'

    def resolve_delivery(self,key,now,*,delivered):
        """Operator-reviewed evidence only. Do not replay ambiguous Telegram sends."""
        if type(delivered) is not bool:raise ValueError('Explicit delivery outcome required')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT state,updated FROM job_runs WHERE user=? AND key=? AND kind='delivery'",(self.user,key)).fetchone()
            if row and row[0]=='SENDING' and (datetime.fromisoformat(stamp(now))-datetime.fromisoformat(row[1])).total_seconds()>30:
                db.execute("UPDATE job_runs SET state='UNKNOWN' WHERE user=? AND key=?",(self.user,key))
            changed=db.execute("UPDATE job_runs SET state=?,updated=? WHERE user=? AND key=? AND kind='delivery' AND state='UNKNOWN'",
                ('SENT' if delivered else 'FAILED',stamp(now),self.user,key)).rowcount
        if not changed:raise ValueError('No uncertain delivery to resolve')

    @staticmethod
    def _header(title,dry_run):
        return ('[TEST MODE] ' if dry_run else '')+title

    @staticmethod
    def _money(paise):
        return f'₹{Decimal(paise)/100:,.2f}' if type(paise) is int else 'Not observed'

    @staticmethod
    def _signed_money(paise):
        if type(paise) is not int:return 'Not observed'
        return ('+' if paise>0 else '-' if paise<0 else '')+Operations._money(abs(paise))

    @staticmethod
    def _order_type(t):
        if t['side']=='SELL' and t.get('order_type','MARKET')=='MARKET':
            return 'MARKET (Reference ₹'+escape(str(t.get('reference_cmp') or 'not observed'))+')'
        return 'Limit ₹'+escape(str(t.get('limit_price') or 'not observed'))+' (+2%)'

    @staticmethod
    def _mask(client_id):
        return '***'+escape(str(client_id)[-4:]) if client_id and len(str(client_id))>4 else '***' if client_id else 'Not observed'

    def ticket_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:
            raise ValueError('Foreign or stale ticket plan')
        user=escape(self.user.capitalize());mode=escape(plan['mode']);at=now.astimezone(IST)
        lines=[self._header(f'📋 <b>TRINITY EXECUTOR — 15:10 Ticket Preview ({user})</b>',dry_run),
               '📊 <b>Execution Details</b>',f"Session {at.strftime('%d %b %Y')} | {escape(plan.get('product','CNC'))}"]
        adjusted=plan.get('adjustedSymbols',[])
        if adjusted:
            shown=', '.join(escape(s) for s in adjusted[:20])
            if len(adjusted)>20:shown+=f' (+{len(adjusted)-20} more)'
            lines.append('ℹ️ Adjusted-price advisory: '+shown+' · Verified price data accepted')
        recommendations=plan.get('recommendations',[])
        if recommendations:
            lines.append('💎 <b>Three Gems — BUY recommendations</b> · signal '+escape(str(plan.get('signal_date') or 'Not observed')))
            for r in recommendations:
                cmp='₹'+escape(str(r['reference_cmp'])) if r.get('reference_cmp') is not None else 'Not observed'
                budget=r.get('effective_allocation_paise',r.get('intended_allocation_paise'))
                lines.append(f"<b>{escape(r['symbol'])}</b> · {escape(r['sector'])} · Reference Price {cmp} · Budget {self._money(budget)} · Qty {r['quantity']}")
                if r.get('reason'):lines.append('↳ '+escape(_display_reason(r['reason'])))
        if 'allocated_capital_paise' in plan:
            lines.append('Target Capital: '+self._money(plan['allocated_capital_paise']))
        if 'broker_cash_cap_paise' in plan:
            lines.append('Verified CNC Cash: '+self._money(plan['broker_cash_cap_paise']))
        if 'strategy_ledger_cash_paise' in plan:
            lines.append('Recorded Strategy Cash: '+self._money(plan['strategy_ledger_cash_paise']))
        if plan.get('proposed_allocation_paise'):
            lines.append('Proposed Strategy Allocation: '+self._money(plan['proposed_allocation_paise'])+' (preview; not yet recorded)')
        for t in plan['tickets']:
            line=f"{escape(t['side'])} {escape(t['symbol'])} × {escape(str(t['quantity']))} · <b>{escape(t.get('product','CNC'))}</b> · {self._order_type(t)} · {escape(_display_order_state(t['state']))}"
            if t['side']=='BUY' and t.get('limit_price'):
                from .tickets import paise
                line+=' · Est. '+self._money(t['quantity']*paise(t['limit_price'])+t.get('fee_reserve_paise',0))
            lines.append(line)
        lines.append('Eligible Budget: '+self._money(plan.get('eligible_buy_cash_paise'))+' · Reserved Cash: '+self._money(plan.get('reserved_buy_paise')))
        if not plan['tickets']:lines.append('No eligible BUY or SELL tickets today.')
        elif plan['mode']=='Automatic':lines.append('🟡 <b>Status: TEST Mode · automatic preparation only</b>' if dry_run else '🟢 <b>Status: Scheduled for Automatic Execution</b>')
        elif plan['mode']=='Manual Approval':lines.append('🟡 <b>Status: Awaiting Manual Approval</b>' if any(t['state']!='APPROVED' for t in plan['tickets']) else '🟢 <b>Status: Manual Approval Recorded</b>')
        else:lines.append('⏸ <b>Status: Paused</b>')
        lines.append(f"⚙️ Mode: {mode} · 🕒 Preview Generated: {at.strftime('%H:%M:%S')} IST")
        lines.append('TEST Mode — no approval or order sent to Dhan.' if dry_run else 'Review the current ticket in Executor. This notification does not submit an order.')
        batch=sha256(json.dumps({'mode':plan['mode'],'adjustedSymbols':adjusted,'recommendations':recommendations,'allocation':plan.get('allocated_capital_paise'),'eligible_cash':plan.get('eligible_buy_cash_paise'),'broker_cash':plan.get('broker_cash_cap_paise'),'ledger_cash':plan.get('strategy_ledger_cash_paise'),'proposed_allocation':plan.get('proposed_allocation_paise'),'tickets':[{k:t.get(k) for k in ('version','side','symbol','quantity','limit_price','reference_cmp','order_type','state')} for t in plan['tickets']]},sort_keys=True).encode()).hexdigest()[:24]
        return self.deliver(('dry:' if dry_run else '')+'ticket:'+plan['trade_date']+':'+batch,'\n'.join(lines),now,resolve=resolve,send=send,html=True,card=lambda:_with_card_account(_ticket_card(plan,now,dry_run),self.store))

    def reapproval_message(self,old,new,now,*,resolve,send,dry_run=False):
        if old['user']!=self.user or new['user']!=self.user or old['side']!='BUY' or new['side']!='BUY' or old['symbol']!=new['symbol']:
            raise ValueError('Invalid reapproval evidence')
        drift=abs(Decimal(new['limit_price'])/Decimal(old['limit_price'])-1)*100
        if drift<=2:raise ValueError('Price drift within approval envelope')
        text=self._header(f"⚠️ <b>TRINITY EXECUTOR — Re-Approval Required: {escape(new['symbol'])}</b>",dry_run)
        text+=f"\nApproved: {escape(str(old['quantity']))} @ ₹{escape(str(old['limit_price']))}\nUpdated: {escape(str(new['quantity']))} @ ₹{escape(str(new['limit_price']))} · {drift:.2f}%\n⚠️ <b>Status: Approval Expired (&gt;2% Price Move)</b>\n⚙️ Mode: Manual Approval · 🕒 Updated At: {now.astimezone(IST).strftime('%H:%M:%S')} IST"
        return self.deliver(('dry:' if dry_run else '')+'reapprove:'+new['version'],text,now,resolve=resolve,send=send,html=True)

    def order_message(self,r,now,*,resolve,send,dry_run=False,execution=None):
        # A status is not a fill. Position Closed requires independent ledger evidence.
        if r['user']!=self.user or r['state'] not in ('ACK','UNKNOWN','REJECTED','FILLED'):
            return False
        status=r['state'];symbol=escape(r['symbol']);mode=escape(r['mode']);user=escape(self.user.capitalize())
        lines=[self._header(f'✅ <b>Order Status: {symbol}</b>',dry_run),'📊 <b>Execution Details</b>',
               f"Action {escape(r['side'])} | <b>{escape(r.get('product','CNC'))}</b> · Quantity {escape(str(r['quantity']))}",
               'Order Type: '+('MARKET' if r.get('order_type')=='MARKET' else 'LIMIT @ ₹'+escape(str(r['limit_price']))),
               'Account: '+self._mask(r.get('client_id'))]
        if status=='ACK':lines.extend(['⏳ <b>Status: Order Submitted</b>','Accepted for processing; fill confirmation pending.'])
        elif status=='REJECTED':lines.extend(['❌ <b>Status: Order Rejected</b>','Dhan did not acknowledge; no automatic retry today.'])
        elif status=='UNKNOWN':lines.extend(['⚠️ <b>Status: Submission Unconfirmed</b>','Submission status unconfirmed; broker reconciliation in progress.'])
        else:
            if r['filled']!=r['quantity'] or not execution or execution.get('filled')!=r['quantity'] or type(execution.get('trade_value_paise')) is not int:
                return False
            value=execution['trade_value_paise'];price=Decimal(value)/Decimal(r['quantity'])/100
            if r['side']=='SELL' and execution.get('position_closed') is True and execution.get('open_quantity')==0 and type(execution.get('gross_realized_paise')) is int and execution.get('entry_price') is not None:
                lines.extend(['Entry Price: ₹'+escape(str(execution['entry_price'])),f"🏁 <b>Status: Position Closed ({escape(str(r.get('exit_reason') or 'Verified exit'))})</b>",f"Exit Filled {r['filled']}/{r['quantity']} (Open Quantity: 0)",f'Exit Price ₹{price:,.2f}', 'Exit Trade Value '+self._money(value),'Gross Realized P&amp;L '+self._signed_money(execution['gross_realized_paise'])])
            else:
                lines.extend(['✅ <b>Status: Order Executed</b>',f"Filled: {r['filled']}/{r['quantity']}",f'Execution Price ₹{price:,.2f}','Trade Value '+self._money(value)])
                if r['side']=='SELL':lines.append('Position closure pending trade reconciliation.')
                else:lines.append('Limit Price: ₹'+escape(str(r['limit_price'])))
        submitted=r.get('submitted_at')
        label='Observed';at=now.astimezone(IST)
        if submitted and status=='ACK':
            try:at=datetime.fromisoformat(submitted).astimezone(IST);label='Submitted'
            except (ValueError,TypeError):pass
        lines.append(f"📩 Source: Trinity Momentum V2.0 | 🟢 Mode: {mode} ({user}) | 🕒 {label} At: {at.strftime('%H:%M:%S')} IST")
        key=('dry:' if dry_run else '')+'order:'+r['version']+':'+status+(':closed' if status=='FILLED' and execution.get('position_closed') is True and execution.get('open_quantity')==0 else '')
        return self.deliver(key,'\n'.join(lines),now,resolve=resolve,send=send,html=True,card=(lambda:_with_card_account(_order_card(r,execution,now,dry_run),self.store)) if status=='FILLED' else None)

    def order_notices(self,journal,now,*,resolve,send,dry_run=False,portfolio=None):
        for r in journal.orders():
            if r['trade_date']!=now.astimezone(IST).date().isoformat():continue
            execution=None
            if r['state']=='FILLED':
                with self.store._connection() as db:
                    q,v=db.execute('SELECT COALESCE(SUM(quantity),0),COALESCE(SUM(quantity*price_paise),0) FROM fills WHERE user=? AND version=?',(self.user,r['version'])).fetchone()
                execution={'filled':q,'trade_value_paise':v}
                if r['side']=='SELL':
                    if portfolio is not None:execution=portfolio.closing_execution(r) or execution
                    elif not dry_run:continue
            self.order_message(r,now,resolve=resolve,send=send,dry_run=dry_run,execution=execution)

    def incomplete_sell(self,event,now,*,resolve,send,dry_run=False):
        if event['user']!=self.user or event['remaining']<=0:
            raise ValueError('Invalid incomplete SELL event')
        symbol=escape(event['symbol']);user=escape(self.user.capitalize())
        text=self._header(f'🚨 <b>TRINITY EXECUTOR — SELL Incomplete at 15:25 Cutoff: {symbol}</b>',dry_run)
        text+=(f"\n{user} · SELL incomplete · {escape(event['timestamp'])}\n📊 <b>Trade Details</b>\nAction SELL | CNC · Quantity {event['filled']+event['remaining']}\nFilled {event['filled']}/{event['filled']+event['remaining']} · Remaining {event['remaining']}\nOrder Ref: {escape(str(event['order_ref']))}\nOrder Status {escape(_display_order_state(event['status']))} · Cancellation {escape(_display_cancel_state(event['cancel_state']))}\n⚠️ <b>Status: Cutoff Snapshot — Manual Verification Required</b>\nCutoff snapshot: later fills may change this status. Check current broker status before any manual action. Do not overlap while cancellation is unconfirmed.")
        if 'latest_status' in event:
            text+=f"\nLatest confirmed: filled {event['latest_filled']} · {escape(_display_order_state(event['latest_status']))} · cancellation {escape(_display_cancel_state(event['latest_cancel_state']))}"
        key=('dry:' if dry_run else '')+'sell:'+sha256(str(event['order_ref']).encode()).hexdigest()
        if not self.deliver(key,text,now,resolve=resolve,send=send,refresh_failed=True,html=True):raise DeliveryUnknown('Private alert not confirmed')
        return True  # confirmed delivery; caller records alert_sent

    def closing_message(self,plan,now,*,resolve,send,dry_run=False):
        if plan['user']!=self.user or plan['trade_date']!=stamp(now)[:10]:raise ValueError('Foreign or stale report')
        lines=[self._header(f"📊 <b>TRINITY EXECUTOR — 15:30 Closing Report ({escape(self.user.capitalize())})</b>",dry_run),escape(stamp(now))]
        for r in plan.get('orders',[]):
            lines.append(f"{escape(r['side'])} {escape(r['symbol'])} · filled {r['filled']}/{r['quantity']} · {escape(_display_order_state(r['state']))} · Cancellation: {escape(_display_cancel_state(r['cancel_state']))}")
        if not plan.get('orders'):lines.append('No recorded orders')
        a=plan.get('accounting');lines.append(f"🧾 Pending Reconciliation: {a['pending_count']}" if a else '🧾 Pending Reconciliation: Not observed')
        lines.append('💰 Estimated Charges: '+(escape(', '.join(a.get('provisional_fee_symbols',[]))) if a else 'Not observed'))
        obs=self.closing_observation(now)
        lines.append('💵 Eligible Strategy Cash: '+self._money((obs.get('funds') or {}).get('eligible_strategy_cash_paise')))
        lines.append('Strategy Holdings (actual ledger): '+(escape(', '.join(f"{h['symbol']} × {h['quantity']}" for h in obs['holdings']) or 'None') if obs.get('holdings') is not None else 'Not observed'))
        lines.append('Prepared Eligible Budget: '+self._money(plan.get('eligible_buy_cash_paise'))+' (preparation snapshot)')
        lines.append(('Last Verified CNC Cash: ' if obs.get('cash_status')=='last_verified' else 'Verified CNC Cash: ')+self._money((obs.get('funds') or {}).get('eligible_broker_cash_paise')))
        lines.append(escape(_closing_cash_note(obs)))
        return self.deliver(('dry:' if dry_run else '')+'close:'+plan['trade_date'],'\n'.join(lines),now,resolve=resolve,send=send,html=True,card=lambda:_with_card_account(_closing_card(plan,now,dry_run,obs),self.store))

    def health_message(self,now,*,evidence,sessions,master_ok,resolve=None,send=None,dry_run=False):
        at=now.astimezone(IST);day=at.date().isoformat();next_day=min((d for d in sessions if d>day),default=None)
        expiry=None;through=False
        try:
            exp=datetime.fromisoformat(evidence.get('expiry_time'))
            if aware(exp):
                expiry=exp.astimezone(IST).isoformat();through=bool(next_day and exp>=datetime.combine(date.fromisoformat(next_day),time(15,35),IST))
        except (TypeError,ValueError):pass
        matched=evidence.get('funds_identity_verified') is True
        route_ok=bool(evidence.get('observed_egress') and evidence.get('observed_egress')==evidence.get('intended_egress') and not evidence.get('egress_warning'))
        portal=evidence.get('broker_ip_registration_verified')
        portal_note='Verified' if portal is True else 'Mismatch' if portal is False else 'Manual check in Dhan portal'
        verified_checks=bool(evidence.get('connected') is True and matched and route_ok and master_ok and portal is not False)
        ready=verified_checks and through
        closed=bool(next_day and next_day>(at.date()+timedelta(days=1)).isoformat())
        readiness='✅ VERIFIED CHECKS' if ready else ('⏳ RENEWAL PENDING (NEXT DAY MARKET CLOSED)' if closed and not through and verified_checks else '⚠️ REVIEW REQUIRED')
        prior=self.view(now).get('health') or {};authentication=True if evidence.get('connected') is True or evidence.get('token_issued') is True else False
        recovery_id=prior.get('recovery_id') or (sha256(stamp(now).encode()).hexdigest()[:24] if not authentication else None)
        recovered=bool(recovery_id and ready)
        summary=dict(authentication=authentication,token_renewed=evidence.get('token_issued') is True,identity=matched,observed_egress=evidence.get('observed_egress'),route_mode=evidence.get('route_mode'),expiry_time=expiry,expiry_through_next_session=through,master_ok=bool(master_ok),broker_ip_registration_verified=portal,readiness=readiness,recovery_id=recovery_id,recovery_pending=bool(recovery_id))
        self._record('health','health',summary,'RECORDED',now)
        title='🟢 <b>TRINITY EXECUTOR — DHAN TOKEN RECOVERY VERIFIED</b>' if recovered else '🕔 <b>TRINITY EXECUTOR — 05:00 PM DHAN HEALTH CHECK</b>'
        lines=[self._header(title,dry_run),f"🤖 Account: <b>{escape(self.user.capitalize())}</b> | 🕒 {at.strftime('%d %b %Y, %H:%M:%S')} IST",'🔑 Dhan authentication: '+('Verified' if authentication else 'Review required'), '🔄 Token renewal: '+('AUTO-RECOVERED' if recovered else 'Verified' if summary['token_renewed'] else 'Not verified'), '💳 Dhan account identity: '+self._mask(evidence.get('client_id'))+' · '+('Verified' if matched else 'Not verified'), '🌐 Observed Public IP: '+escape(str(summary['observed_egress'] or 'Not observed')), '⏳ Token Valid Until: '+escape(str(expiry or 'Unknown'))+' · Through next session 15:35 IST: '+('Verified' if through else 'Not verified'), '💰 Broker funds: '+(('Available trading balance ₹'+escape(str((evidence.get('funds') or {}).get('available_trading_balance','not observed')))+' (not a verified CNC cash figure)') if matched else 'Unknown'), '📚 Instrument Master: '+('Updated' if master_ok else 'Not verified'), '⚙️ Trading mode: '+escape(self.store.settings()['mode'])+' · '+escape(self.store.product_mode()), 'Dhan IP Registration: '+portal_note, '🚦 Next trading session readiness: '+('READY' if recovered else readiness), '📊 <b>Overall result: '+('RECOVERED — NO ACTION REQUIRED' if recovered else 'VERIFIED CHECKS' if ready else 'REVIEW REQUIRED')+'</b>']
        if send is not None:
            key=('dry:' if dry_run else '')+('health:recovery:'+recovery_id if recovered else 'health:'+day)
            delivered=self.deliver(key,'\n'.join(lines),now,resolve=resolve,send=send,html=True,
                card=lambda:_with_card_account(_health_card(self.user,now,dry_run,evidence,summary,matched,route_ok,ready,recovered,portal_note,self.store.settings()['mode'],self.store.product_mode()),self.store))
            if recovered and delivered:
                summary.update(recovery_id=None,recovery_pending=False);self._record('health','health',summary,'RECORDED',now)
        return summary

    def settings_notice(self,before,after,now):
        changed=[f'{k}: {escape(str(before.get(k)))} → {escape(str(v))}' for k,v in after.items() if k in ('mode','capital_paise') and v!=before.get(k)]
        if not changed:return
        text=f'✅ <b>Settings Updated ({escape(self.user.capitalize())})</b>\nConfiguration: Verified\nChanged Settings: '+', '.join(changed)+'\n'+escape(stamp(now))
        self._record('notice:'+sha256(text.encode()).hexdigest(),'notice',{'text':text},'RECORDED',now)

    def ownership_notice(self,owned,actual,now):
        mismatch=[s for s in sorted(set(owned)|set(actual)) if owned.get(s,0)!=actual.get(s,0)]
        if not mismatch:return
        text=f'⚠️ <b>Status: Reconciliation Required ({escape(self.user.capitalize())})</b>\n'+'\n'.join(f'{escape(s)} · Strategy Quantity {owned.get(s,0)} vs Recorded Portfolio {actual.get(s,0)}' for s in mismatch)+'\nNew buys paused; independently verified sells remain eligible · '+escape(stamp(now))
        self._record('notice:'+sha256(json.dumps([owned,actual],sort_keys=True).encode()).hexdigest(),'notice',{'text':text},'RECORDED',now)

    def flush_notices(self,now,*,resolve,send,dry_run=False):
        with self.store._connection() as db:rows=db.execute("SELECT key,body FROM job_runs WHERE user=? AND kind='notice' AND state='RECORDED'",(self.user,)).fetchall()
        for key,body in rows:
            if self.deliver(('dry:' if dry_run else '')+'delivery:'+key,self._header(json.loads(body)['text'],dry_run),now,resolve=resolve,send=send,html=True):
                with self.store._connection() as db:db.execute("UPDATE job_runs SET state='SENT' WHERE user=? AND key=?",(self.user,key))


# Phase 09: isolated verification path, deliberately no live broker or ledger.
from datetime import date, time, timedelta, timezone
from decimal import Decimal
from copy import deepcopy


def reviewed_sessions(path, year, expected_hash):
    """Read a reviewed regular-session list; never infer weekdays as trading days."""
    path=Path(path)
    raw=path.read_bytes()
    if not re.fullmatch(r'[a-f0-9]{64}',expected_hash) or sha256(raw).hexdigest()!=expected_hash:
        raise ValueError('Calendar hash mismatch')
    days=json.loads(raw)
    if not isinstance(days,list) or not days or days!=sorted(set(days)):
        raise ValueError('Invalid reviewed calendar')
    for d in days:
        parsed=date.fromisoformat(d)
        if parsed.isoformat()!=d or parsed.year!=year or parsed.weekday()>=5:
            raise ValueError('Invalid regular session')
    return frozenset(days)


def rehearsal_root(root, *, create=False):
    """Explicit isolated location; a marker can only be created in an empty root."""
    from .paths import initialize
    root=Path(root).expanduser().absolute()
    if root.name!='executor' or root.parent.name!='rehearsal' or root.parent.is_symlink() or root.is_symlink():
        raise ValueError('Use a separate rehearsal/executor directory')
    private_directory(root.parent)
    marker=root/'DRY_RUN'
    if create:
        if root.exists() and any(root.iterdir()):raise ValueError('Rehearsal root must be empty')
        initialize(root,('udit','aman'))
        fd=__import__('os').open(marker,__import__('os').O_CREAT|__import__('os').O_EXCL|__import__('os').O_WRONLY,0o600)
        with __import__('os').fdopen(fd,'w') as f:f.write('trinity-isolated-verification-v1\n')
    private_directory(root);_check_file(marker)
    if marker.read_text()!='trinity-isolated-verification-v1\n':raise ValueError('Invalid rehearsal marker')
    return root


class RehearsalBroker:
    """Fake broker with restart-persistent receipts in the existing job_runs table.

    No transport, credentials, broker URL or actual portfolio interface exists here.
    """
    def __init__(self, operations, clock):
        self.ops=operations;self.user=operations.user;self.client_id='101' if self.user=='udit' else '202';self.clock=clock
        rehearsal_root(operations.store.db.parent.parent.parent)

    def _row(self,db,correlation):
        row=db.execute("SELECT body FROM job_runs WHERE user=? AND key=? AND kind='fixture'",(self.user,'dry:broker:'+correlation)).fetchone()
        return json.loads(row[0]) if row else None

    def place(self, request):
        if request['dhanClientId']!=self.client_id:raise ValueError('Foreign fake broker')
        c=request['correlationId']; oid='FIXTURE-'+c
        report=dict(client_id=self.client_id,correlation=c,order_id=oid,security_id=int(request['securityId']),side=request['transactionType'],quantity=request['quantity'],filled=0,status='OPEN',trades=[],limit=request['price'],cancel_calls=0,place_calls=1)
        with self.ops.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._row(db,c):raise ValueError('Duplicate fixture placement')
            db.execute("INSERT INTO job_runs(user,key,kind,body,state,updated) VALUES(?,?,'fixture',?,'RECORDED',?)",(self.user,'dry:broker:'+c,json.dumps(report,sort_keys=True),stamp(self.clock())))
        return oid

    def lookup(self, correlation):
        with self.ops.store._connection() as db:r=self._row(db,correlation)
        if r is None:return None
        # Fixture scenario: 60% SELL execution before cutoff, then another 10%
        # after cutoff, with remainder confirmed cancelled at 15:30. BUY unfilled.
        now=self.clock().astimezone(IST);current=now.time()
        original=self.ops.store
        with original._connection() as db:
            row=db.execute('SELECT i.session_date,i.body FROM order_intents i JOIN broker_orders b ON i.version=b.version WHERE b.user=? AND b.correlation=?',(self.user,correlation)).fetchone()
        if not row:raise ValueError('Missing fixture intent')
        old=row[0]<now.date().isoformat()
        price=int(Decimal(json.loads(row[1])['reference_cmp'] if r['side']=='SELL' else r['limit'])*100)
        if r['side']=='SELL' and (old or current>=time(15,24)):
            q=r['quantity']*60//100
            late=r['quantity']*10//100 if old or current>=time(15,30) else 0
            for qty,suffix in [(q,'1'),(late,'2')]:
                if qty:r['trades'].append(dict(ref=correlation+'-'+suffix,quantity=qty,price_paise=price))
            r['filled']=q+late
        if r['filled']==r['quantity']:r['status']='FILLED'
        elif r['cancel_calls'] and (old or current>=time(15,30)):r['status']='CANCELLED'
        return {k:v for k,v in r.items() if k not in ('limit','cancel_calls','place_calls')}

    def cancel(self, order_id):
        c=order_id.removeprefix('FIXTURE-')
        with self.ops.store._connection() as db:
            db.execute('BEGIN IMMEDIATE');r=self._row(db,c)
            if not r or r['order_id']!=order_id:raise ValueError('Unknown fixture order')
            r['cancel_calls']+=1
            db.execute('UPDATE job_runs SET body=? WHERE user=? AND key=?',(json.dumps(r,sort_keys=True),self.user,'dry:broker:'+c))
        return True


def fixture_inputs(user, session, prior, now, scenario):
    """Synthetic sanitized fixture, NOT actual or recorded Dhan data."""
    from .strategy import STRATEGY
    from .tickets import Quote
    from .instruments import Instrument
    if scenario not in ('partial-sell','buy','no-signal'):raise ValueError('Unknown fixture')
    held=[dict(symbol='FIXTUREA',sector='Fixture sector A',quantity=100,action='SELL')] if scenario=='partial-sell' else []
    candidates=[dict(symbol='FIXTUREB',sector='Fixture sector B')] if scenario=='buy' else []
    plan=dict(strategy=STRATEGY,signal_date=prior,trade_date=session,ledger_revision=1,cash_paise=70000000,funded=True,risk=dict(known=True,denominator=3),vacancies=3-len(held),holdings=held,buy_candidates=candidates)
    instruments={s:Instrument(s,i,Decimal('0.10')) for i,s in enumerate(('FIXTUREA','FIXTUREB'),1)}
    quotes={s:Quote(i,'NSE_EQ','Dhan','1000',now-timedelta(seconds=2),now-timedelta(seconds=1)) for i,s in enumerate(instruments,1)}
    inputs=dict(instruments=instruments,quotes=quotes,max_quote_age_seconds=5,eligible_strategy_cash_paise=70000000,eligible_broker_cash_paise=60000000,reserved_buy_paise=0,open_buys={},open_sells=set(),verified_sellable={'FIXTUREA':100},fee_reserve=lambda side,sid,q,p:1000+q*10,observed_at=now)
    return plan,inputs



def recorded_provider(root, path, expected_hash, sessions):
    """Read a private reviewed, sanitized capture; never contact Dhan or a live ledger.

    Version 1 captures normalized per-account ledger snapshots, verified sealed
    EOD inputs and timestamped quote/cash/ownership samples. The SHA-256 pins
    the exact reviewed file; it is not a claim about broker provenance. No clock
    rebasing: replay at the recorded timestamp or supply a current-day capture.
    """
    from .strategy import build_plan
    from .tickets import normalize_dhan_quotes, amount
    from .instruments import parse_master, resolve
    root=rehearsal_root(root);path=Path(path).absolute()
    if not path.resolve().is_relative_to(root.parent.resolve()):
        raise ValueError('Capture must be inside the isolated rehearsal directory')
    _check_file(path)
    raw=path.read_bytes()
    if not isinstance(expected_hash,str) or sha256(raw).hexdigest()!=expected_hash:
        raise ValueError('Recorded capture hash mismatch')
    data=json.loads(raw)
    if set(data)!= {'version','master_csv','sessions'} or data['version']!=1:
        raise ValueError('Invalid recorded capture format')
    master=parse_master(data['master_csv'])
    fields={'observed_at','quote_snapshot','trade_timezone','eligible_strategy_cash_paise',
            'eligible_broker_cash_paise','reserved_buy_paise','open_buys','open_sells',
            'verified_sellable','fee_fixed_paise','fee_per_share_paise'}
    def provider(user,day,prior,now,scenario):
        record=data['sessions'][day][user]
        if set(record)!= {'snapshot','panel','status','archive','samples'}:
            raise ValueError('Invalid reviewed account capture')
        plan=build_plan(record['snapshot'],record['panel'],record['status'],record['archive'],day,lambda d:d.isoformat() in sessions)
        if plan['signal_date']!=prior:
            raise ValueError('Recorded session mismatch')
        candidates=[]
        for sample in record['samples']:
            if set(sample)!=fields:raise ValueError('Invalid captured evidence')
            at=datetime.fromisoformat(sample['observed_at'])
            if not aware(at):raise ValueError('Capture offset required')
            if 0<=(now-at).total_seconds()<=5:candidates.append((at,sample))
        if not candidates:raise ValueError('No fresh recorded sample')
        observed,sample=max(candidates,key=lambda x:x[0])
        instruments={}
        for item in [*plan['holdings'],*plan['buy_candidates']]:
            try:instruments[item['symbol']]=resolve(master,item['symbol'])
            except ValueError:continue
        quotes=normalize_dhan_quotes(sample['quote_snapshot'],instruments,trade_timezone=sample['trade_timezone'])
        fixed=amount(sample['fee_fixed_paise']);per_share=amount(sample['fee_per_share_paise'])
        inputs={k:sample[k] for k in ('eligible_strategy_cash_paise','eligible_broker_cash_paise','reserved_buy_paise','open_buys','verified_sellable')}
        return plan,dict(**inputs,open_sells=set(sample['open_sells']),instruments=instruments,quotes=quotes,
                         max_quote_age_seconds=5,fee_reserve=lambda side,sid,q,p:fixed+per_share*q,observed_at=observed)
    return provider


def execution_candidates(journal,now):
    view=journal.view(now)
    if not time(15,20)<=now.astimezone(IST).time()<time(15,25):return []
    mode=view['mode']
    return [t for t in view['tickets'] if (mode=='Automatic' and t['state'] in ('PREVIEW','APPROVED')) or (mode=='Manual Approval' and t['state']=='APPROVED')]


def rehearsal_tick(root, sessions, *, clock, scenarios, resolve=None, send=None, provider=None):
    """Single bounded scheduler tick. No Dhan calls or actual UserLedger writes.

    Default sender is an isolated synthetic recipient; an operator may inject an
    explicitly authorized private Telegram sender in staging, never via HTTP.
    """
    from .execution import ExecutionJournal, OfflineExecutor, OPEN
    from .tickets import TicketConflict
    root=rehearsal_root(root);now=clock().astimezone(IST)
    day=now.date().isoformat();current=now.time()
    if set(scenarios)!= {'udit','aman'}:raise ValueError('Both fixtures required')
    provider=provider or fixture_inputs
    if (resolve is None)!=(send is None):raise ValueError('Supply paired notification callbacks')
    if send is None:
        resolve=lambda u:'101' if u=='udit' else '202'
        send=lambda chat,text:None  # fake delivery only, saved evidence in job_runs
    valid=day in sessions;previous=max((d for d in sessions if d<day),default=None)
    def run(user):
        store=AccountStore(root,user);ops=Operations(store);j=ExecutionJournal(store)
        b=RehearsalBroker(ops,clock)
        e=OfflineExecutor(j,b,lambda u,event:ops.incomplete_sell(event,clock(),resolve=resolve,send=send,dry_run=True),clock,on_reapproval=lambda old,new,at:ops.reapproval_message(old,new,at,resolve=resolve,send=send,dry_run=True))
        def result(outcome,reason):
            at=clock();ops.heartbeat(at,at+timedelta(minutes=2),job='verification',outcome=outcome)
            with store._connection() as db:
                delivery_counts=dict(db.execute("SELECT state,COUNT(*) FROM job_runs WHERE user=? AND kind='delivery' AND key LIKE 'dry:%' GROUP BY state",(user,)))
            return {'user':user,'reason':reason,'dry_run':True,'real_broker_calls':0,'orders':j.orders(),'delivery_counts':delivery_counts}
        try:
            # Always reconcile overdue orders even if today's calendar is unavailable.
            if current<time(15,25):e.poll()
            e.cutoff()
            if not valid or not previous:return result('FAILED','Session or prior reviewed date unavailable')
            if time(15,10)<=current<time(15,20):
                p,x=provider(user,day,previous,now,scenarios[user]);view=j.prepare(p,now=now,settings_generation=j.context()['settings_generation'],**x)
                ops.ticket_message(view,now,resolve=resolve,send=send,dry_run=True)
            elif time(15,20)<=current<time(15,25):
                # Never fabricate a missed 15:10 ticket, never approve via UI.
                for t in execution_candidates(j,now):
                    if j.context()['mode']!='Automatic':continue
                    def load(u,d):return provider(u,d,previous,clock(),scenarios[u])[0]
                    def collect(u,p):return provider(u,day,previous,clock(),scenarios[u])[1]
                    try:e.submit_current(t['version'],load_current=load,collect_inputs=collect)
                    except TicketConflict:
                        refreshed=j.view(clock())
                        if refreshed['tickets']:
                            newer=next((x for x in refreshed['tickets'] if x['symbol']==t['symbol'] and x['side']=='BUY'),None)
                            if newer and t['side']=='BUY' and t['mode']=='Manual Approval' and abs(Decimal(newer['limit_price'])/Decimal(t['limit_price'])-1)>Decimal('0.02'):
                                ops.reapproval_message(t,newer,clock(),resolve=resolve,send=send,dry_run=True)
                            else:ops.ticket_message(refreshed,clock(),resolve=resolve,send=send,dry_run=True)
                        continue
            elif current>=time(15,30):
                e.cutoff();ops.closing_message(j.view(now),now,resolve=resolve,send=send,dry_run=True)
            ops.order_notices(j,clock(),resolve=resolve,send=send,dry_run=True)
            return result('OK','Verification only')
        except Exception:
            return result('FAILED','Rehearsal step unavailable')
    with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(run,('udit','aman')))

def cap_reviewed_cash(eligible, reader):
    """Intersect reviewed cash with a fresh broker cap; never infer ownership."""
    out=dict(eligible)
    try:
        cap=reader.funds()['cnc_cash_cap_paise']
    except (DhanError,KeyError,TypeError) as exc:
        if isinstance(exc,DhanError) and exc.code=='account_identity_mismatch':raise
        cap=None
    reviewed=out.get('eligible_broker_cash_paise')
    out['eligible_broker_cash_paise']=min(reviewed,cap) if type(reviewed) is int and type(cap) is int and min(reviewed,cap)>=0 else None
    return out



def live_eligibility(portfolio, plan, reader, master, *, clock, display_funds=None):
    """Read-only broker evidence for actual strategy cash and owned delivery.

    The verified import is the ownership anchor. Exact aggregate comparison
    with the broker and current ledger is required for a SELL; an unmatched
    personal or manual trade is not adopted. All external commitments are
    accounted once, separately from the durable executor reservations.
    """
    from .dhan import normalize_delivery,external_commitments
    from .instruments import resolve
    from .portfolio import cnc_fee_estimate
    start=clock();reader.verify_identity()
    snap=portfolio.ledger.snapshot();own=portfolio.ownership(snap)
    if snap['revision']!=plan['ledger_revision']:raise ValueError('Ledger changed')
    items={r['symbol']:r['sector'] for r in [*plan['holdings'],*plan['buy_candidates']]}
    instruments={}
    for symbol in items:
        try:instruments[symbol]=resolve(master,symbol)
        except ValueError:continue
    # A failed order or trade book must not be interpreted as empty. Neither
    # endpoint permits mutations. Independently handle unavailable cash.
    orders=reader.orders();trades=reader.trades();known=portfolio.orders()
    buys,sells,reserved,cash_known=external_commitments(orders,known,instruments,items,cnc_fee_estimate)
    with portfolio.store._connection() as db:
        imported=bool(db.execute("SELECT 1 FROM owned_lots WHERE user=? AND kind='IMPORT_MANIFEST'",(portfolio.user,)).fetchone())
        linked_refs={r[0] for r in db.execute('SELECT trade_ref FROM owned_lots WHERE user=? AND synced=1',(portfolio.user,))}
    # A known order can still have a newly confirmed fill not yet accounted.
    # Withhold its symbol until reconcile has persisted the actual execution.
    unmatched=set()
    for row in trades:
        symbol=row.get('tradingSymbol')
        if symbol not in items:continue
        ref=':'.join(str(row.get(k,'')) for k in ('orderId','exchangeOrderId','exchangeTradeId'))
        if ref not in linked_refs:unmatched.add(symbol)
    books_ok=True;observed_symbols=set()
    try:
        holdings,positions=reader.holdings(),reader.positions()
        observed_symbols={r.get('tradingSymbol') for r in [*holdings,*positions]}
        delivery,totals=normalize_delivery(holdings,positions,instruments)
    except DhanError as exc:
        if exc.code=='account_identity_mismatch':raise
        delivery,totals={},{};books_ok=False
    personal={}
    for symbol in instruments:
        owned=own['owned'].get(symbol,0);retained=own['personal_imported'].get(symbol,0)
        if (books_ok and imported and symbol not in unmatched and
                (symbol not in observed_symbols or symbol in totals) and totals.get(symbol,0)==owned+retained):
            personal[symbol]=retained
        else:
            delivery.pop(symbol,None)
            # Unknown ownership in a candidate cannot be silently adopted.
            if owned or retained or symbol in observed_symbols or symbol in unmatched:
                if symbol in items:buys[symbol]=items[symbol]
    sells.update(unmatched)
    try:
        observed_funds=reader.funds() if cash_known else {}
        cap=observed_funds['cnc_cash_cap_paise'] if cash_known else None
        if display_funds is not None:
            display_funds['available_trading_balance']=observed_funds.get('available_trading_balance')
    except (DhanError,KeyError,TypeError) as exc:
        if isinstance(exc,DhanError) and exc.code=='account_identity_mismatch':raise
        cap=None
    # Use the conservative withdrawable cash ceiling and the reconciled actual
    # ledger cash, never nominal buying power. Unknown books/identity fail.
    eligible=portfolio.eligibility(broker_cash=cap if books_ok else None,strategy_cash=snap['cash'],broker_delivery=delivery,
        personal_quantity=personal,external_reserved=reserved,open_buys=buys,open_sells=sells)
    eligible['external_reserved_paise']=reserved
    eligible['proposed_allocation_paise']=portfolio.proposed_cash_allocation(snap,eligible,known)
    if portfolio.ledger.snapshot()['revision']!=snap['revision']:raise ValueError('Ledger changed')
    # The read-only inputs precede the fresh quote fetch; bound observation
    # age without inventing an exchange timestamp. Quiet-stock quote receipt
    # is independently checked by the unchanged execution freshness policy.
    if not 0<=(clock()-start).total_seconds()<=30:raise ValueError('Broker books stale')
    return eligible


def capture_closing_observation(portfolio, *, clock, reader_factory):
    """Reporting only. Fresh account-bound cash cap and actual ledger after reconciliation.

    No order adapter, ledger mutation, ticket regeneration or personal ownership
    inference. A failed fresh read may use only same-generation verified cash
    with its original timestamp, never an eligible budget or nominal balance.
    """
    store=portfolio.store;ops=Operations(store);start=clock()
    with store._connection() as db:
        generation=db.execute('SELECT settings_generation FROM preferences WHERE id=1').fetchone()[0]
        saved=db.execute('SELECT observed_at,body FROM daily_plans WHERE user=? AND session_date=? AND settings_generation=?',
                         (ops.user,stamp(start)[:10],generation)).fetchone()
    previous=ops.closing_observation(start)
    cap=None;cash_at=None;status='unavailable';reason='not_checked'
    if reader_factory is not None:
        try:
            funds=reader_factory(store).funds()
            value=funds.get('cnc_cash_cap_paise')
            if type(value) is int and value>=0:
                cap=value;cash_at=stamp(clock());status='fresh';reason=None
            else:reason='cash_cap_unverified'
        except DhanError as exc:
            reason='account_identity_mismatch' if exc.code in ('account_identity_mismatch','account_route_identity_mismatch','account_routes_not_distinct') else 'broker_read_failed'
        except (OSError,ValueError,TypeError,KeyError):
            reason='broker_read_failed'
    # A cross-account response is not a transient failure: suppress all fallback.
    if cap is None and reason!='account_identity_mismatch' and previous.get('reason')!='account_identity_mismatch':
        candidates=[]
        old=(previous.get('funds') or {}).get('eligible_broker_cash_paise')
        old_at=previous.get('cash_observed_at')
        if type(old) is int and old>=0 and old_at:candidates.append((old_at,old))
        if saved:
            at,raw=saved;prepared=json.loads(raw).get('broker_cash_cap_paise')
            if type(prepared) is int and prepared>=0:candidates.append((at,prepared))
        for at,value in sorted(candidates,reverse=True):
            try:
                dt=datetime.fromisoformat(at)
                if aware(dt) and dt<=start:
                    cap=value;cash_at=stamp(dt);status='last_verified';break
            except (TypeError,ValueError):continue
    # Ledger observation and broker cash evidence are independent: failure
    # to read one must not erase the other or invent a zero balance.
    holdings=None;eligible={};ledger_reason=None
    try:
        snap=portfolio.ledger.snapshot()
        holdings=[{'symbol':r['symbol'],'quantity':r['quantity']} for r in snap['positions']]
        eligible=portfolio.eligibility(broker_cash=None,strategy_cash=snap['cash'],
            broker_delivery={},personal_quantity={})
        if portfolio.ledger.snapshot()['revision']!=snap['revision']:
            holdings=None;eligible={};ledger_reason='ledger_changed'
    except Exception:
        holdings=None;eligible={};ledger_reason='ledger_observation_unavailable'
    end=clock()
    record=dict(settings_generation=generation,checked_at=stamp(end),
        cash_observed_at=cash_at,cash_status=status,reason=reason,ledger_reason=ledger_reason,
        funds={'eligible_broker_cash_paise':cap,'eligible_strategy_cash_paise':eligible.get('eligible_strategy_cash_paise')},
        holdings=holdings)
    ops._record('closing-observation','closing-observation',record,'RECORDED',end)
    # The reader may have raced with an account settings change. Never publish
    # its evidence under the new generation.
    return ops.closing_observation(end)


def reconcile_daybook(portfolio,reader,*,trade_timezone):
    """Only match complete account-bound daybook executions to existing intents.

    No automatic import of external trades; absence or inconsistent evidence
    keeps an unresolved intent visible. Confirmed fills are locally accounted.
    """
    from .execution import OPEN,normalize_order_report
    from .portfolio import trade_stamp
    orders=reader.orders();trades=reader.trades()
    by_id={};by_corr={};by_trade={}
    for row in orders:
        oid=row.get('orderId');corr=row.get('correlationId')
        if not isinstance(oid,str) or not oid or oid in by_id:raise ValueError('Ambiguous order book')
        by_id[oid]=row
        if corr:by_corr.setdefault(corr,[]).append(row)
    for row in trades:
        oid=row.get('orderId')
        if not isinstance(oid,str) or not oid:raise ValueError('Invalid trade book')
        by_trade.setdefault(oid,[]).append(row)
    unresolved=0
    for intent in portfolio.orders():
        if intent['state'] not in OPEN:continue
        try:
            if intent['client_id']!=reader.client_id:raise ValueError('Foreign intent')
            matches=by_corr.get(intent['correlation'],[])
            if len(matches)!=1:raise ValueError('Unavailable or ambiguous intent')
            row=matches[0];oid=row['orderId']
            if intent.get('order_id') not in (None,oid):raise ValueError('Order reference mismatch')
            report=normalize_order_report(row,by_trade.get(oid,[]),reader.client_id,intent['correlation'])
            if any(trade_stamp(t['exchange_time'],trade_timezone)[:10]!=intent['trade_date'] for t in report['trades']):raise ValueError('Execution session mismatch')
            portfolio.reconcile(intent['version'],report)
            if report['status'] in ('OPEN','UNKNOWN'):unresolved+=1
        except (KeyError,TypeError,ValueError):
            portfolio.note(intent['version'],'Daybook observation unavailable or inconsistent');unresolved+=1
    result=portfolio.sync_confirmed({},trade_timezone=trade_timezone)
    return {**result,'unresolved_orders':unresolved}

def authorized_cnc_job(journal, broker, job, *, clock, sessions, load_current=None, collect_inputs=None, resolve=None, send=None):
    """Same journal and bounded lifecycle for explicitly authorized adapter.

    Fixture transport is independently gated inside the adapter; the production
    caller is unreachable while the reviewed source release is unset.
    """
    from .execution import DhanLiveOrderAdapter, OfflineExecutor
    from .tickets import TicketConflict
    if not isinstance(broker,DhanLiveOrderAdapter) or not (broker._mutation_allowed() or
            (job=='cutoff' and broker._cleanup_allowed())):
        raise PermissionError('PHASE_09_HARD_LOCK')
    broker.verify_egress()
    ops=Operations(journal.store);dry=broker.fixture_release is not None
    def notify(user,event):
        if user!=journal.user or send is None:raise ValueError('Private delivery unavailable')
        if not ops.incomplete_sell(event,clock(),resolve=resolve,send=send,dry_run=dry):raise DeliveryRejected()
    def reapproval(old,new,at):
        if send is not None:ops.reapproval_message(old,new,at,resolve=resolve,send=send,dry_run=dry)
    engine=OfflineExecutor(journal,broker,notify,clock,on_reapproval=reapproval)
    if job=='execute':
        now=clock().astimezone(IST)
        if now.date().isoformat() not in sessions or not time(15,20)<=now.time()<time(15,25) or load_current is None or collect_inputs is None:
            raise ValueError('No verified execution window or evidence')
        # Resolve earlier ambiguous sends without placing a replacement.
        engine.poll()
        attempted=0;blocked=0
        for t in execution_candidates(journal,clock()):
            if not broker._mutation_allowed():break
            try:
                engine.submit_current(t['version'],load_current=load_current,collect_inputs=collect_inputs);attempted+=1
            except (TicketConflict,ValueError,DhanError):blocked+=1
        result={'processed_candidates':attempted,'blocked_candidates':blocked}
    elif job=='cutoff':
        engine.cutoff();result={'tracked_orders':len(journal.orders())}
    else:raise ValueError('Unknown execution job')
    if send is not None:
        try:ops.order_notices(journal,clock(),resolve=resolve,send=send,dry_run=dry)
        except Exception:pass
    return result


def production_job(store, job, *, clock, sessions, prepare=None, reconcile=None, maintain=None, resolve=None, send=None, live_runner=None, scheduled_test_noop=False):
    """Pre-live scheduled command path. No place/modify/cancel adapter exists.

    Actual read-only preparation and confirmed-evidence accounting are wired by
    the operator CLI. Execute/cutoff deliberately return LOCKED; report exact
    eligible/manual-approved counts without claiming or sending any order.
    Existing pending order evidence remains visible, never falsely cancelled.
    """
    from .execution import ExecutionJournal, OPEN, phase10_authorization, cleanup_authorized
    root=store.db.parent.parent.parent
    if (root/'DRY_RUN').exists() or root.parent.name=='rehearsal':raise ValueError('Production job cannot use rehearsal runtime')
    now=clock().astimezone(IST);day=now.date().isoformat();t=now.time()
    ops=Operations(store);journal=ExecutionJournal(store)
    outcome='FAILED';reason='Unavailable';result={'live_authorization':phase10_authorization(store)}
    enabled=result['live_authorization']['enabled'];entered=False
    try:
        if job=='prepare':
            if day not in sessions or not time(15,10)<=t<time(15,20) or prepare is None:raise ValueError('No verified preparation window/evidence')
            view=prepare(store);result['tickets']=len(view['tickets'])
            result['adjustedSymbols']=list(view.get('adjustedSymbols',[]))
            if send is not None:ops.ticket_message(view,clock(),resolve=resolve,send=send,dry_run=not enabled)
            outcome,reason='OK','Prepared private preview' if enabled else 'Prepared private preview; live locked'
        elif job=='execute':
            if day not in sessions or not time(15,20)<=t<time(15,25):raise ValueError('No verified execution window')
            result['eligible_tickets']=len(execution_candidates(journal,now))
            if enabled and live_runner is not None:
                entered=True;result.update(live_runner(store,job));outcome,reason='OK','Authorized execution lifecycle checked'
            elif scheduled_test_noop and store.selected_live_release() is None:
                outcome,reason='OK','TEST: no real submissions'
            else:reason='LOCKED: Phase 10 not authorized; zero submissions'
        elif job=='cutoff':
            orders=[r for r in journal.orders() if r['trade_date']<day or (r['trade_date']==day and t>=time(15,25))]
            result['open_orders']=sum(r['state'] in OPEN for r in orders)
            result['incomplete_sells']=sum(r['side']=='SELL' and r['filled']<r['quantity'] and r['state']!='NOT_SENT' for r in orders)
            if (enabled or cleanup_authorized(store)) and live_runner is not None:
                entered=True;result.update(live_runner(store,job));outcome,reason='OK','Authorized cutoff lifecycle checked'
            elif scheduled_test_noop and store.selected_live_release() is None and not result['open_orders']:
                outcome,reason='OK','TEST: no tracked open orders'
            else:reason='LOCKED: verify pending broker orders independently'
        elif job=='reconcile':
            if reconcile is None or (t<time(15,30) and not any(r['trade_date']<day for r in journal.orders())):raise ValueError('No reconciliation window/evidence')
            result.update(reconcile(store));outcome='FAILED' if result.get('pending') or result.get('pending_evidence') or result.get('unresolved_orders') or result.get('book_unavailable') else 'OK'
            reason='Confirmed local accounting only; no broker replay'
            if send is not None:ops.closing_message(journal.view(clock()),clock(),resolve=resolve,send=send,dry_run=not enabled)
        elif job=='maintenance':
            if not time(17)<=t<time(18) or maintain is None:raise ValueError('No maintenance window/evidence')
            result.update(maintain(store));outcome='FAILED' if result.get('pending') or result.get('pending_evidence') or result.get('token_error') or result.get('unresolved_orders') or result.get('book_unavailable') else 'OK';reason='Read-only/token maintenance; no orders'
        else:raise ValueError('Unknown job')
    except Exception:
        # Do not emit exception details, broker secrets, paths or private evidence.
        outcome='FAILED';reason='Verified job inputs or private operation unavailable'
    at=clock()
    if send is not None:
        try:ops.flush_notices(at,resolve=resolve,send=send,dry_run=not enabled);ops.order_notices(journal,at,resolve=resolve,send=send,dry_run=not enabled)
        except Exception:pass  # notification failure is independent of job status
    ops.heartbeat(at,at+timedelta(minutes=2),job=job,outcome=outcome)
    # Never claim zero mutations for an entered live transport path whose
    # actual broker outcome may be uncertain. Current release cannot enter it.
    return {'user':journal.user,'job':job,'outcome':outcome,'reason':reason,'live_enabled':enabled,'real_order_mutations':None if entered else 0,**result}


def production_cli(args):
    """Operator-only pre-live dispatch. Reviewed input semantics required.

    The supplied account evidence is independently normalized by the operator;
    do not infer eligible cash, delivery, personal allocation or fee evidence
    from generic Dhan totals. Real unattended collection remains a staging task.
    """
    import os
    from .dhan import credentials, reader_for_account, account_route
    from .instruments import parse_master
    from .portfolio import PortfolioJournal, cnc_fee_estimate
    from .tickets import prepare_trinity_current, collect_trinity_inputs, TicketJournal
    from .trinity_source import module_at, private
    import sys
    clock=lambda:datetime.now(timezone.utc)
    sessions=set()
    try:
        if len(args.calendar)!=len(args.calendar_sha256):raise ValueError('Calendar hashes required')
        for path,digest in zip(args.calendar,args.calendar_sha256):sessions.update(reviewed_sessions(path,int(path.stem),digest))
    except (OSError,ValueError,TypeError):
        # Missing calendar blocks prepare/execute, never hides overdue cutoff.
        sessions=set()
    if args.job in ('prepare','execute') and not sessions:raise SystemExit('Reviewed exchange calendar required')
    if args.job=='prepare':
        # Existing calendar adapter reads the same reviewed year JSONs.
        parents={p.resolve().parent for p in args.calendar}
        if len(parents)!=1:raise SystemExit('One reviewed calendar directory required')
        os.environ['TRINITY_CALENDAR_DIR']=str(parents.pop())
    def portfolio(store):
        app=Path(args.active_app).resolve(strict=True);base=Path(args.accounts).absolute()
        # Existing UserLedger is the sole actual accounting destination.
        sys.modules['trinity_auth']=module_at(app/'trinity_auth.py','trinity_auth')
        ledger_module=module_at(app/'trinity_ledger.py','executor_job_ledger')
        user=store.db.parent.name
        private(base,True);private(base/user,True);private(base/user/'portfolio.sqlite3')
        return PortfolioJournal(store,ledger_module.UserLedger(user,base=base))
    def evidence(store,*,required=True):
        if args.evidence_dir is None:
            if required:raise ValueError('Reviewed normalized account evidence required')
            return {}
        directory=Path(args.evidence_dir).absolute();private(directory,True)
        path=directory/(store.db.parent.name+'.local.json');_check_file(path)
        data=json.loads(path.read_text())
        cfg=credentials(store);account_route(store).check_identity(cfg)
        if data.get('verified') is not True or data.get('user')!=store.db.parent.name or data.get('client_id')!=cfg['client_id']:
            raise ValueError('Account evidence mismatch')
        return data
    def reviewed_master():
        path=args.root/'data'/'scrip_master.csv'
        if getattr(args,'managed_master',False):
            from .instruments import managed_master
            return managed_master(path)
        _check_file(path);raw=path.read_bytes()
        if sha256(raw).hexdigest()!=args.master_sha256:raise ValueError('Reviewed master hash required')
        return parse_master(raw.decode('utf-8-sig'))
    def eligibility_for(p,master,plan,reader,data,*,display_funds=None):
        snap=p.ledger.snapshot();own=p.ownership(snap)
        Operations(p.store).ownership_notice(own['owned'],{r['symbol']:r['quantity'] for r in snap['positions']},clock())
        if args.evidence_dir is None:return live_eligibility(p,plan,reader,master,clock=clock,display_funds=display_funds)
        at=datetime.fromisoformat(data['observed_at']);now=clock()
        if not aware(at) or not 0<=(now-at).total_seconds()<=5 or at.astimezone(IST).date().isoformat()!=plan['trade_date']:
            raise ValueError('Current normalized cash/ownership evidence required')
        reader.verify_identity();eligible=cap_reviewed_cash(p.eligibility(**data['eligibility']),reader)
        if not 0<=(clock()-at).total_seconds()<=5:raise ValueError('Reviewed evidence expired during broker read')
        return eligible
    def prepare(store):
        p=portfolio(store);data=evidence(store,required=False);master=reviewed_master()
        from .execution import cnc_authorization
        def prepare_once(recorded_only=False):
            display_funds={}
            def eligible(user,plan,reader):
                inputs=eligibility_for(p,master,plan,reader,data,display_funds=display_funds)
                if recorded_only:inputs.pop('proposed_allocation_paise',None)
                return inputs
            view=prepare_trinity_current(p,args.active_app,args.accounts,master=master,
                eligibility=eligible,fee_reserve=cnc_fee_estimate,clock=clock)
            return {**view,**display_funds}
        view=prepare_once()
        # Locked production remains read-only. A future reviewed Manual CNC
        # release may record actual verified allocated funds before order
        # approval, then regenerate all ticket terms at the new ledger revision.
        if args.evidence_dir is None and view.get('proposed_allocation_paise') and cnc_authorization(store)['enabled']:
            p.record_prepared_cash_allocation(clock())
            return prepare_once(recorded_only=True)
        return view
    def live_runner(store,job):
        from .execution import DhanLiveOrderAdapter,ExecutionJournal,cnc_authorization,cleanup_authorized
        from .trinity_source import load_plan
        if not (cnc_authorization(store)['enabled'] or (job=='cutoff' and cleanup_authorized(store))):
            raise PermissionError('PHASE_09_HARD_LOCK')
        adapter=DhanLiveOrderAdapter(store)
        if job=='cutoff':
            return authorized_cnc_job(ExecutionJournal(store),adapter,job,clock=clock,sessions=sessions,resolve=resolve,send=send)
        parents={p.resolve().parent for p in args.calendar}
        if len(parents)!=1:raise ValueError('One reviewed calendar directory required')
        os.environ['TRINITY_CALENDAR_DIR']=str(parents.pop())
        p=portfolio(store);master=reviewed_master()
        def collect(user,plan):
            reader=reader_for_account(store);data=evidence(store,required=False)
            eligible=eligibility_for(p,master,plan,reader,data)
            return collect_trinity_inputs(plan,master=master,eligible=eligible,fee_reserve=cnc_fee_estimate,clock=clock)
        return authorized_cnc_job(p,adapter,job,clock=clock,sessions=sessions,load_current=lambda u,d:load_plan(args.active_app,args.accounts,u,d),collect_inputs=collect,resolve=resolve,send=send)
    def reconcile(store):
        from .execution import phase10_authorization
        enabled=phase10_authorization(store)['enabled']
        p=portfolio(store);data=evidence(store,required=False)
        if data.get('reports'):
            for item in data['reports']:p.reconcile(item['version'],item['report'])
        if args.trade_timezone is None:raise ValueError('Verified trade timezone required')
        if args.evidence_dir is None:
            try:result=reconcile_daybook(p,reader_for_account(store),trade_timezone=args.trade_timezone)
            except (DhanError,ValueError,KeyError,TypeError):
                # Existing confirmed evidence can still be accounted locally.
                result=p.sync_confirmed({},trade_timezone=args.trade_timezone);result['unresolved_orders']=sum(r['state'] in ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING') for r in p.orders());result['book_unavailable']=True
        else:result=p.sync_confirmed(data.get('fee_evidence',{}),trade_timezone=args.trade_timezone)
        if args.job=='reconcile':
            try:
                observation=capture_closing_observation(p,clock=clock,reader_factory=reader_for_account if args.evidence_dir is None else None)
                result['closing_cash_status']=observation.get('cash_status','unavailable')
                result['closing_cash_reason']=observation.get('reason')
            except Exception:
                # Reporting evidence failure must not suppress the accounting report.
                result['closing_cash_status']='unavailable';result['closing_cash_reason']='observation_failed'
                # Invalidate any earlier snapshot as a fresh closing observation.
                generation=TicketJournal(store).context()['settings_generation'];at=clock()
                Operations(store)._record('closing-observation','closing-observation',dict(settings_generation=generation,checked_at=stamp(at),cash_status='unavailable',reason='observation_failed',funds={},holdings=None),'RECORDED',at)
        if send is not None:
            try:Operations(store).order_notices(p,clock(),resolve=resolve,send=send,portfolio=p,dry_run=not enabled)
            except Exception:pass
        return result
    def maintain(store):
        # Same account route; no broker mutation. Local confirmed accounting is
        # independent of renewal outcome and can be retried after release.
        result={'token_refreshed':False};ops=Operations(store);health={'connected':False}
        try:
            health.update(client_id=credentials(store)['client_id'],route_mode=account_route(store).mode)
        except Exception:pass
        generation=TicketJournal(store).context()['settings_generation']
        try:
            if store.has_credentials():
                info=refresh_token(store);result['token_refreshed']=True;health.update(info,connected=True)
                ops.connection(clock(),connected=True,evidence=info,generation=generation)
        except DhanError as exc:
            result['token_error']=exc.code;health.update(exc.details(),connected=False)
            ops.connection(clock(),connected=False,evidence=exc.details(),generation=generation)
        if args.trade_timezone:result.update(reconcile(store))
        result['_health']=health
        return result
    resolve=send=None
    if args.send_private:
        send=TelegramSender(os.environ.get('TRINITY_TELEGRAM_TOKEN',''));resolve=lambda user:pairing(args.auth_dir,user)
    def run(user):
        try:
            store=AccountStore(args.root,user)
            if not store.has_credentials():
                from .execution import ExecutionJournal,OPEN
                if not any(r['state'] in OPEN for r in ExecutionJournal(store).orders()):
                    return {'user':user,'job':args.job,'outcome':'NOT_CONFIGURED','reason':'Account not onboarded','live_enabled':False,'real_order_mutations':0}
            return production_job(store,args.job,clock=clock,sessions=sessions,prepare=prepare,reconcile=reconcile,maintain=maintain,resolve=resolve,send=send,live_runner=live_runner,scheduled_test_noop=getattr(args,'scheduled_test_noop',False))
        except Exception:return {'user':user,'job':args.job,'outcome':'FAILED','reason':'Private account unavailable','live_enabled':False,'real_order_mutations':0}
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,('udit','aman')))
    if args.job=='maintenance' and time(17)<=clock().astimezone(IST).time()<time(18):
        master_ok=False
        try:
            path=args.root/'data'/'scrip_master.csv'
            refresh_master(path)
            if getattr(args,'managed_master',False):
                from .instruments import publish_master_digest
                publish_master_digest(path)
            master_ok=True
        except Exception:results.append({'job':'master','outcome':'FAILED','reason':'Instrument refresh unavailable'})
        for result in results:
            health=result.pop('_health',None)
            if health is not None:
                try:Operations(AccountStore(args.root,result['user'])).health_message(clock(),evidence=health,sessions=sessions,master_ok=master_ok,resolve=resolve,send=send,dry_run=not result['live_enabled'])
                except Exception:pass
    # Omit execution references and private details from scheduler logs.
    print(json.dumps([{k:v for k,v in r.items() if k not in ('pending','pending_evidence','_health')} for r in results],sort_keys=True))
    if any(r['outcome'] not in ('OK','NOT_CONFIGURED') for r in results):raise SystemExit(1)


if __name__=='__main__':
    main()
