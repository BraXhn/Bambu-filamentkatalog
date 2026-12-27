"""Flödestest av inloggning, behörighet, CSRF och kontolåsning mot webbservern."""
import http.cookiejar
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class WebFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.port = free_port()
        env = dict(os.environ, KATALOG_DATA_DIR=self.tmp + '/data', 
                   KATALOG_SEED_DIR=R + '/dist', PORT=str(self.port), PRICE_UPDATE_TIME='')
        env.pop('ADMIN_USERNAME', None); env.pop('ADMIN_PASSWORD', None)
        self.proc = subprocess.Popen([sys.executable, '-m', 'katalog', 'serve'], cwd=R, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(('127.0.0.1', self.port), 0.2).close(); break
            except OSError:
                time.sleep(0.1)

    def tearDown(self):
        self.proc.terminate(); self.proc.wait(5); shutil.rmtree(self.tmp, ignore_errors=True)

    def test_flow(self):
        D = self.tmp + '/data'
        B = f'http://127.0.0.1:{self.port}'
        fails = []

        def client():
            cj = http.cookiejar.CookieJar()
            return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj), NoRedir()), cj

        def req(op, path, data=None, method=None, headers=None):
            h = {'Host': f'127.0.0.1:{self.port}', 'Origin': B}; h.update(headers or {})
            body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
            r = urllib.request.Request(B + path, data=body, method=method, headers=h)
            try:
                with op.open(r) as x:
                    return x.status, dict(x.headers), x.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read().decode()

        def csrf(html):
            return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

        def ok(c, m):
            if not c:
                fails.append(m)

        a,acj=client()
        s,h,b=req(a,'/data.json'); ok(s==303,'auth/check utan session = 401')
        s,h,b=req(a,'/login'); ok(s==303 and h['Location']=='/setup','login -> setup när inga användare')
        s,h,b=req(a,'/setup'); t=csrf(b); ok('Installationskod' in b,'setup kräver kod')
        s,h,b=req(a,'/setup',{'csrf':t,'code':'FEL-KOD-XXX','username':'agare','password':'Langt-losen-123','password2':'Langt-losen-123'}); ok(s==403,'fel setupkod nekas')
        import sqlite3; code=sqlite3.connect(D+'/katalog.db').execute("select value from settings where key='setup_code'").fetchone()[0]
        s,h,b=req(a,'/setup',{'csrf':t,'code':code.lower(),'username':'agare','password':'kort','password2':'kort'}); ok(s==400 and 'minst' in b,'för kort lösenord nekas')
        s,h,b=req(a,'/setup',{'csrf':'fel','code':code,'username':'agare','password':'Langt-losen-123','password2':'Langt-losen-123'}); ok(s==403,'setup utan rätt csrf nekas')
        s,h,b=req(a,'/setup',{'csrf':t,'code':code,'username':'agare','password':'Langt-losen-123','password2':'Langt-losen-123'}); ok(s==303 and h['Location']=='/admin','setup skapar admin och loggar in')
        s,h,b=req(a,'/data.json'); ok(s==200,'auth/check med session = 204')
        s,h,b=req(a,'/setup'); ok(s==303,'setup stängd efter första användaren')
        s,h,b=req(a,'/admin'); ok(s==200 and 'Prisuppdatering' in b,'adminsida visas'); t=csrf(b)
        s,h,b=req(a,'/admin/anvandare',{'csrf':t,'username':'lisa','password':'','role':'user'}); pw=re.search(r'class="secret">([^<]+)<',b).group(1); ok(s==200 and pw,'admin skapar användare med slumpat lösenord')
        s,h,b=req(a,'/admin/anvandare',{'csrf':'fel','username':'eve','password':'','role':'admin'}); ok(s==403,'admin-POST utan csrf nekas')
        s,h,b=req(a,'/admin/anvandare',{'csrf':t,'username':'eve2','password':'','role':'admin'},headers={'Origin':'https://evil.example'}); ok(s==403,'admin-POST från annan origin nekas')
        s,h,b=req(a,'/api/me'); me=json.loads(b); ok(me['username']=='agare' and me['isAdmin'],'api/me')
        s,h,b=req(a,'/api/owned',json.dumps({'items':['PLA Basic|10101']}).encode(),'PUT',{'Content-Type':'application/json','X-CSRF-Token':me['csrf']}); ok(s==200,'spara markeringar')
        s,h,b=req(a,'/api/owned',json.dumps({'items':['x']}).encode(),'PUT',{'Content-Type':'application/json'}); ok(s==403,'PUT utan csrf nekas')
        s,h,b=req(a,'/api/owned'); ok(json.loads(b)['items']==['PLA Basic|10101'],'läs markeringar')
        J={'Content-Type':'application/json','X-CSRF-Token':me['csrf']}
        req(a,'/api/cart',json.dumps({'key':'PLA Basic|10101','qty':1,'pack':'Refill'}).encode(),'PUT',J)
        s,h,b=req(a,'/api/cart',json.dumps({'key':'PLA Basic|10101','qty':2}).encode(),'PUT',J); ok(s==200 and json.loads(b)['items']==[{'key':'PLA Basic|10101','qty':2,'pack':'Refill'}],'vald förpackning behålls utan pack: %s'%b)
        s,h,b=req(a,'/api/cart',b'{"key":"PLA Basic|10101","qty":1e999}','PUT',J); ok(s==400,'qty=1e999 ger 400: %s'%s)
        sid='; '.join(f'{c.name}={c.value}' for c in acj)
        s,h,b=req(a,'/api/me',headers={'Cookie':'pref={"t":1}; '+sid}); ok(s==200,'främmande cookie med JSON stör inte sessionen: %s'%s)
        # önskelista, inställningar, flera i listan, prishistorik
        s,h,b=req(a,'/api/wish',json.dumps({'items':['PLA Basic|10101','PLA Basic|10101']}).encode(),'PUT',J); ok(s==200 and json.loads(b)['items']==['PLA Basic|10101'],'spara önskelista: %s'%b)
        s,h,b=req(a,'/api/wish',json.dumps({'items':['finns inte']}).encode(),'PUT',J); ok(s==400,'okänd färg på önskelistan nekas')
        s,h,b=req(a,'/api/wish'); ok(json.loads(b)['items']==['PLA Basic|10101'],'läs önskelista')
        s,h,b=req(a,'/api/prefs',json.dumps({'lowGrams':300}).encode(),'PUT',J); ok(s==200,'spara gräns för snart slut')
        s,h,b=req(a,'/api/me'); ok(json.loads(b)['prefs']['lowGrams']==300,'gränsen syns i api/me')
        s,h,b=req(a,'/api/cart/add',json.dumps({'keys':['PLA Basic|10101','PLA Basic|10100']}).encode(),'PUT',J); c=json.loads(b)
        ok(s==200 and c['added']==1 and {i['key']:i['qty'] for i in c['items']}=={'PLA Basic|10101':2,'PLA Basic|10100':1},'lägg flera i listan, befintliga orörda: %s'%b)
        s,h,b=req(a,'/api/history?key=PLA%20Basic%7C10101'); ok(s==200 and json.loads(b)['series']==[],'prishistorik utan data')
        s,h,b=req(a,'/api/history?key=x'); ok(s==400,'prishistorik för okänd färg nekas')
        # prisbevakning på önskelistan
        s,h,b=req(a,'/onskelista'); t8=csrf(b); ok(s==200 and 'Bevakning' in b and 'ntfy' in b,'önskelistesidan visas')
        s,h,b=req(a,'/onskelista/bevaka',{'csrf':t8,'key':'PLA Basic|10101','target':'100000','discount':''}); ok(s==303,'spara målpris')
        s,h,b=req(a,'/onskelista'); ok('Målpriset är nått' in b,'träff visas när målpriset nås')
        s,h,b=req(a,'/api/wish'); ok(json.loads(b)['hits']==['PLA Basic|10101'],'träffen finns i api/wish')
        s,h,b=req(a,'/onskelista/bevaka',{'csrf':t8,'key':'PLA Basic|10101','target':'abc'}); ok(s==400,'ogiltigt målpris nekas')
        s,h,b=req(a,'/onskelista/bevaka',{'csrf':t8,'key':'PLA Basic|10100','target':'200'}); ok(s==400,'bevakning kräver att färgen är på önskelistan')
        s,h,b=req(a,'/onskelista/avisering',{'csrf':t8,'target':'https://evil.example/x','do':'spara'}); ok(s==400,'avisering till otillåten värd nekas')
        s,h,b=req(a,'/onskelista/avisering',{'csrf':t8,'target':'filament-test-123','do':'spara'}); ok(s==200 and 'https://ntfy.sh/filament-test-123' in b,'ntfy-ämne sparas')
        # köpt här
        s,h,b=req(a,'/inkopslista'); t9=csrf(b); shop=re.search(r'name="shop" value="([^"]+)"',b)
        ok(shop is not None,'köpt-knapp per butik')
        if shop:
            import html as _h
            s,h,b=req(a,'/inkopslista/kopt',{'csrf':t9,'shop':_h.unescape(shop.group(1))}); ok(s==200 and 'Markerat som köpt' in b and 'Köphistorik' in b,'markera som köpt: %s'%s)
            s,h,b=req(a,'/inkopslista/kopt',{'csrf':t9,'shop':'Finns inte'}); ok(s==409,'okänd butik ger 409')
        req(a,'/api/cart',json.dumps({'key':'PLA Basic|10101','qty':1}).encode(),'PUT',J)
        # kvitto på köpet
        s,h,b=req(a,'/inkopslista'); pid=re.search(r'data-receipt="(\d+)"',b); ok(pid is not None,'kvitto kan läggas till på köpet')
        if pid:
            png=b'\x89PNG\r\n\x1a\n'+b'0'*100
            s,h,b=req(a,'/api/receipt/'+pid.group(1),png,'PUT',{'Content-Type':'image/png','X-CSRF-Token':me['csrf']}); ok(s==200,'ladda upp kvitto: %s'%b)
            s,h,b=req(a,'/api/receipt/'+pid.group(1),b'<html>','PUT',{'Content-Type':'image/png','X-CSRF-Token':me['csrf']}); ok(s==415,'fel filinnehåll nekas')
            s,h,b=req(a,'/api/receipt/'+pid.group(1),png,'PUT',{'Content-Type':'text/html','X-CSRF-Token':me['csrf']}); ok(s==415,'fel filtyp nekas')
            r=urllib.request.Request(B+'/kvitto/'+pid.group(1),headers={'Host':f'127.0.0.1:{self.port}'})
            with a.open(r) as x: ok(x.read()==png and x.headers['Content-Type']=='image/png','visa kvitto')
            s,h,b=req(client()[0],'/kvitto/'+pid.group(1)); ok(s in (303,404),'kvitto kräver inloggning')
        # kostnadsräknare (fast elpris: inga nätanrop)
        s,h,b=req(a,'/kostnad'); t10=csrf(b); ok(s==200 and 'Kostnadsräknare' in b and 'cost.js' in b,'kostnadsräknaren visas')
        f={'csrf':t10,'k1':'PLA Basic|10101','g1':'50','k2':'','g2':'10','h':'2','m':'30','w':'100','src':'fast','fixed':'2','extra':'0,6',
           'mode':'eget','kg':'200','wear':'','area':'SE3','vat':'1','do':'rakna'}
        s,h,b=req(a,'/kostnad/rakna',f); ok(s==200 and 'Kostnad för utskriften' in b and '12,65 kr' in b,'kostnad räknas ut (12 kr filament + 0,65 kr el)')
        s,h,b=req(a,'/kostnad/rakna',dict(f,do='spara',w='150')); ok(s==200 and 'sparade som standard' in b,'spara standardvärden')
        s,h,b=req(a,'/kostnad'); ok('value="150"' in b,'sparad effekt används som standard')
        s,h,b=req(a,'/kostnad/rakna',dict(f,g1='abc')); ok('måste vara ett tal' in b,'ogiltigt tal visas som fel')
        s,h,b=req(a,'/kostnad/rakna',{**f,'csrf':'fel'}); ok(s==403,'kostnadsberäkning kräver csrf')
        s,h,b=req(a,'/kostnad/tibber',{'csrf':t10,'token':'kort','do':'spara'}); ok(s==400,'ogiltigt Tibber-token nekas')
        os.makedirs(D+'/state',exist_ok=True); open(D+'/state/bambu_color_codes.json','w').write('[]')
        s,h,b=req(a,'/api/match',json.dumps({'items':[{'id':'GFA00','type':'PLA Basic','color':'#000000'}]}).encode(),'PUT',J); ok(s==200 and 'keys' in json.loads(b),'matcha slicerns filament: %s'%b)
        # utskriftslogg och offert från kostnadsräknaren
        s,h,b=req(a,'/kostnad/rakna',dict(f,do='logga',name='Testbit')); ok(s==303,'spara utskrift i loggen')
        s,h,b=req(a,'/utskrifter'); ok(s==200 and 'Testbit' in b and 'Förbrukning per färg' in b,'utskriftsloggen visar utskriften')
        s,h,b=req(a,'/kostnad/rakna',dict(f,do='offert',markup='50',fail='10',qvat='1',rnd='10',customer='Kalle')); ok(s==200 and 'Att betala' in b and 'Kalle' in b,'offert skapas')
        s,h,b=req(a,'/kostnad/rakna',dict(f,do='offert',markup='abc')); ok(s==400,'ogiltigt påslag nekas')
        # säkerhetskopior
        s,h,b=req(a,'/admin'); t11=csrf(b)
        s,h,b=req(a,'/admin/sakerhetskopior/ny',{'csrf':t11}); name=re.search(r'(katalog-\d{8}-\d{4}\.zip)',b); ok(s==200 and name,'säkerhetskopiera nu')
        if name:
            s,h,b=req(a,'/admin/sakerhetskopior/'+name.group(1)+'/aterstall',{'csrf':t11,'confirm':'nej'}); ok(s==400,'återställning kräver bekräftelse')
            r=urllib.request.Request(B+'/admin/sakerhetskopior/'+name.group(1),headers={'Host':f'127.0.0.1:{self.port}'})
            with a.open(r) as x: ok(x.read()[:2]==b'PK','ladda ner sparad säkerhetskopia')
        s,h,b=req(a,'/admin/sakerhetskopior/..%2Fkatalog.db'); ok(s==404,'ingen sökvägsflykt för säkerhetskopior')
        # nya färger
        s,h,b=req(a,'/api/new'); n=json.loads(b); ok(s==200 and set(n)>={'recent','upcoming','missing','days'},'api/new: %s'%b[:200])
        s,h,b=req(a,'/onskelista'); t12=csrf(b)
        s,h,b=req(a,'/onskelista/nyheter',{'csrf':t12,'on':'1'}); ok(s==200 and 'Sluta avisera om nya färger' in b,'slå på avisering om nya färger')
        s,h,b=req(a,'/onskelista/nyheter',{'csrf':t12,'on':'0'}); ok('Avisera om nya färger' in b,'slå av avisering om nya färger')
        # skrivare
        s,h,b=req(a,'/skrivare'); t13=csrf(b); ok(s==200 and 'Lägg till skrivare lokalt' in b,'skrivarsidan visas')
        s,h,b=req(a,'/skrivare/ny',{'csrf':t13,'name':'X','serial':'ABC123456','host':'8.8.8.8','code':'12345678'}); ok(s==400 and 'lokala nätet' in b,'skrivare utanför lokala nätet nekas')
        s,h,b=req(a,'/skrivare/ny',{'csrf':t13,'name':'Verkstan','serial':'ABC123456','host':'192.168.77.9','code':'12345678'}); ok(s==200 and 'Verkstan' in b and '12345678' not in b,'lägg till lokal skrivare (koden visas inte)')
        s,h,b=req(a,'/skrivare/kort'); ok(s==200 and 'Verkstan' in b,'statuskort för skrivare')
        s,h,b=req(a,'/api/printers'); ok(s==200 and json.loads(b)['printers'][0]['name']=='Verkstan','skrivare i api')
        pid=json.loads(b)['printers'][0]['id']
        s,h,b=req(a,f'/skrivare/{pid}/ta-bort',{'csrf':t13}); ok(s==200 and 'borttagen' in b,'ta bort skrivare')
        # projekt
        s,h,b=req(a,'/projekt'); t14=csrf(b)
        s,h,b=req(a,'/projekt/ny',{'csrf':t14,'name':'Hylla','customer':'Kalle'}); ok(s==303,'skapa projekt'); purl=h.get('Location','')
        s,h,b=req(a,purl+'/farg',{'csrf':t14,'key':'PLA Basic|10300'}); ok(s==303,'lägg färg i projekt')
        s,h,b=req(a,purl); ok(s==200 and 'Orange' in b and 'Saknas' in b,'projektets palett visas')
        s,h,b=req(a,purl+'/saknade',{'csrf':t14}); ok('saknade färger lagda' in b,'saknade färger till inköpslistan')
        s,h,b=req(a,purl+'.csv'); ok(s==200 and h.get('Content-Type','').startswith('text/csv'),'projekt som CSV')
        # API-nycklar och svar för genvägar
        s,h,b=req(a,'/konto'); t15=csrf(b); ok('Genvägar och röstassistenter' in b and 'Exportera som JSON' in b,'kontosidan har API-nycklar och export')
        s,h,b=req(a,'/konto/api-nyckel',{'csrf':t15,'name':'iPhone'}); key=re.search(r'value="(kat_[^"]+)"',b); ok(key,'skapa API-nyckel')
        if key:
            anon2,_=client()
            s,h,b=req(anon2,'/api/v1/sammanfattning',headers={'Authorization':'Bearer '+key.group(1)}); ok(s==200 and 'Inköpslistan har' in b,'svar med API-nyckel: %s'%b)
            s,h,b=req(anon2,'/api/v1/filament?q=svart&format=json',headers={'Authorization':'Bearer '+key.group(1)}); ok(s==200 and 'svar' in json.loads(b),'filamentfråga som json')
            s,h,b=req(anon2,'/api/v1/elpris',headers={'Authorization':'Bearer kat_'+'x'*43}); ok(s==401,'fel API-nyckel nekas')
            s,h,b=req(anon2,'/api/owned',headers={'Authorization':'Bearer '+key.group(1)}); ok(s==401,'API-nyckel ger inte åtkomst till andra API:er')
        # export och import
        s,h,b=req(a,'/konto/export.json'); exp=json.loads(b); ok(s==200 and exp['format']=='bambu-filamentkatalog','exportera JSON')
        s,h,b=req(a,'/api/import',json.dumps(exp).encode(),'PUT',J); ok(s==200 and 'imported' in json.loads(b),'importera JSON: %s'%b[:200])
        s,h,b=req(a,'/api/import',b'{"format":"x"}','PUT',J); ok(s==400,'fel format nekas')
        # samköp och integrationer
        s,h,b=req(a,'/samkop'); t16=csrf(b); ok(s==200 and 'Deltagare' in b,'samköpssidan visas')
        s,h,b=req(a,'/samkop/rakna',{'csrf':t16}); ok(s==200 and 'Fördelning' in b,'räkna ut samköp')
        s,h,b=req(a,'/admin'); t17=csrf(b); ok('Home Assistant' in b and 'Spoolman' in b,'integrationer på adminsidan')
        s,h,b=req(a,'/admin/spoolman',{'csrf':t17,'url':'http://8.8.8.8:7912','user_id':'1'}); ok(s==400,'Spoolman utanför lokala nätet nekas')
        s,h,b=req(a,'/admin/homeassistant',{'csrf':t17,'host':'bad host!','port':'1883'}); ok(s==400,'ogiltig MQTT-adress nekas')
        # spolar, materialguide, rabatter och låst butik
        s,h,b=req(a,'/spolar'); t20=csrf(b); ok(s==200 and 'Lägg till spole' in b,'spolsidan visas')
        s,h,b=req(a,'/spolar/ny',{'csrf':t20,'key':'PLA Basic|10101','count':'2','tare':'bambu','gross':'1050','opened':'2026-01-01'}); ok(s==200 and '2 spolar tillagda' in b and '800 g' in b,'lägg till och väg spolar')
        sid=re.search(r'id="s(\d+)"',b).group(1)
        s,h,b=req(a,f'/spolar/{sid}/vag',{'csrf':t20,'gross':'650'}); ok('400 g kvar' in b,'väg spole')
        s,h,b=req(a,'/spolar'); ok('Bör torkas' in b,'torkpåminnelse för gammal öppnad spole')
        s,h,b=req(a,f'/spolar/{sid}/torkad',{'csrf':t20}); ok(s==303,'markera torkad')
        s,h,b=req(a,'/spolar/ny',{'csrf':t20,'key':'finns|inte'}); ok(s==400,'okänd färg nekas')
        # snabbinmatning: skanning, inlärda streckkoder och NFC-taggar
        s,h,b=req(a,'/lagg-till'); ok(s==200 and 'id="qaCam"' in b and '/assets/ean.js' in b and 'apple-mobile-web-app-capable' in b,'snabbinmatningen visas')
        s,h,b=req(a,'/api/scan?q=10101'); c=json.loads(b); ok(c['found'] and c['item']['key']=='PLA Basic|10101' and c['via']=='färgnummer','skanna färgnummer: %s'%b)
        s,h,b=req(a,'/api/scan?q=A00-A0'); ok(json.loads(b)['item']['key']=='PLA Basic|10300','skanna artikelnummer')
        s,h,b=req(a,'/api/scan?q=5901234123457'); ok(not json.loads(b)['found'],'okänd streckkod')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10101','count':2,'code':'5901234123457'}).encode(),'PUT',J); c=json.loads(b)
        ok(s==200 and len(c['ids'])==2 and c['new'],'lägg till spolar och lär in streckkod: %s'%b)
        s,h,b=req(a,'/api/scan?q=5901234123457'); c=json.loads(b); ok(c['found'] and c['via']=='inlärd kod' and c['item']['key']=='PLA Basic|10101','inlärd streckkod känns igen')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10100','count':1,'code':'5901234123457'}).encode(),'PUT',J)
        s,h,b=req(a,'/api/scan?q=5901234123457'); ok(json.loads(b)['item']['key']=='PLA Basic|10100','felinlärd kod kan kopplas om')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10300','tag':'04:A2:3B:4C:5D:6E:70'}).encode(),'PUT',J); sid_tag=json.loads(b)['ids'][0]; ok(s==200,'spole med NFC-tagg')
        s,h,b=req(a,'/api/scan?tag=04a23b4c5d6e70'); c=json.loads(b); ok(c['spool'] and c['spool']['id']==sid_tag,'NFC-tagg hittar spolen')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10300','tag':'04A23B4C5D6E70'}).encode(),'PUT',J); c=json.loads(b); ok(c['ids']==[sid_tag] and not c['new'],'samma tagg ger ingen ny spole')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10300','tag':'04A23B4C5D6E71','count':2}).encode(),'PUT',J); ok(s==400,'tagg med flera spolar nekas')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'finns|inte'}).encode(),'PUT',J); ok(s==400,'okänd färg nekas i snabbinmatningen')
        s,h,b=req(a,'/api/spool',json.dumps({'key':'PLA Basic|10101'}).encode(),'PUT',{'Content-Type':'application/json'}); ok(s==403,'snabbinmatning kräver CSRF-token')
        s,h,b=req(a,'/spolar/ny',{'csrf':t20,'key':'PLA Basic|10101','tag':'0123456789ABCDEF0123456789ABCDEF','remain':'40'}); ok(s==200 and 'Spolen är tillagd' in b and '400 g' in b,'spole från AMS')
        s,h,b=req(a,'/spolar/ny',{'csrf':t20,'key':'PLA Basic|10101','tag':'0123456789ABCDEF0123456789ABCDEF','remain':'40'}); ok('Spolen finns redan' in b,'samma AMS-spole läggs inte till två gånger')
        s,h,b=req(a,'/spolar'); ok('Tagg kopplad' in b and 'nfc-write' in b and '/assets/nfc.js' in b,'spolsidan visar tagg och NFC-knapp')
        s,h,b=req(a,'/material'); ok(s==200 and 'PETG-CF' in b and 'härdat munstycke krävs' in b,'materialguiden visas')
        s,h,b=req(a,'/api/materials?type=PLA%20Basic'); ok(s==200 and json.loads(b)['base']=='PLA','material-API')
        s,h,b=req(a,'/inkopslista'); t21=csrf(b); ok('Rabattkoder och medlemspriser' in b and 'name="shop"' in b,'rabatter och butiksval i inköpslistan')
        s,h,b=req(a,'/inkopslista/rabatter',{'csrf':t21,'d_3DJake_Sverige':'10'}); ok(s==200 and 'Rabatterna är sparade' in b,'spara rabatt')
        s,h,b=req(a,'/inkopslista/rabatter',{'csrf':t21,'d_3DJake_Sverige':'150'}); ok(s==400,'orimlig rabatt nekas')
        # integritet
        s,h,b=req(a,'/onskelista'); t22=csrf(b)
        s,h,b=req(a,'/onskelista/avisering',{'csrf':t22,'target':'kort','do':'spara'}); ok(s==400 and 'svårgissat' in b,'kort publikt ntfy-ämne nekas')
        s,h,b=req(a,'/onskelista/avisering',{'csrf':t22,'do':'generera'}); topic=re.search(r'ntfy.sh/(filament-[0-9a-f]{12})',b); ok(s==200 and topic,'generera ntfy-ämne')
        s,h,b=req(a,'/konto/export.json'); ok('"notify"' not in b and topic and topic.group(1) not in b,'ntfy-ämnet exporteras inte')
        s,h,b=req(a,'/admin'); t23=csrf(b)
        uid_lisa=sqlite3.connect(D+'/katalog.db').execute("select id from users where username='lisa'").fetchone()
        if uid_lisa:
            s,h,b=req(a,'/admin/spoolman',{'csrf':t23,'url':'http://127.0.0.1:7912','user_id':str(uid_lisa[0])}); ok(s==400 and 'samtyckt' in b,'andras data kräver samtycke')
        s,h,b=req(a,'/admin/homeassistant',{'csrf':t23,'host':'8.8.8.8','port':'1883'}); ok(s==400 and 'lokala nätet' in b,'publik MQTT-broker nekas')
        s,h,b=req(a,'/skrivare'); t24=csrf(b)
        s,h,b=req(a,'/skrivare/ny',{'csrf':t24,'name':'Hemlig','serial':'XYZ123456','host':'192.168.77.10','code':'12345678'})
        s,h,b=req(a,'/api/printers'); ok('192.168.77.10' not in b and 'XYZ123456' not in b,'skrivarens IP och serienummer syns inte i API:t')
        pid2=json.loads(b)['printers'][0]['id']
        s,h,b=req(a,'/skrivare'); ok('Underhåll' in b and 'data-cam' in b,'underhåll och kamera på skrivarkortet')
        s,h,b=req(a,f'/skrivare/{pid2}/underhall/platta',{'csrf':t24}); ok(s==303,'markera underhåll gjort')
        s,h,b=req(a,f'/skrivare/{pid2}/bild.jpg'); ok(s==404,'ingen kamerabild när skrivaren inte svarar')
        s,h,b=req(a,f'/skrivare/{pid2}/ta-bort',{'csrf':t24})
        import socket as _s
        c=_s.create_connection(('127.0.0.1',self.port)); c.sendall(b'GET / HTTP/1.1\r\nHost: x\r\nContent-Length: abc\r\n\r\n'); raw=c.recv(4096).decode('latin-1'); c.close()
        ok('Python' not in raw and 'Error code explanation' not in raw and 'BaseHTTP' not in raw,'felsidor avslöjar inte programvaran: %s'%raw[:200])
        # app och offline
        s,h,b=req(a,'/manifest.webmanifest'); ok(s==200 and json.loads(b)['lang']=='sv','manifest serveras')
        s,h,b=req(a,'/sw.js'); ok(s==200 and 'caches' in b,'service worker serveras')
        # budget och delning
        s,h,b=req(a,'/inkopslista'); t6=csrf(b); ok(s==200 and 'Dela listan' in b and 'data-print' in b,'inköpslistan har delning och utskrift')
        s,h,b=req(a,'/inkopslista/budget',{'csrf':t6,'budget':'1','do':'spara'}); ok(s==303,'spara budget')
        s,h,b=req(a,'/inkopslista'); ok('Kan vänta' in b or 'Inget köpbart' in b,'budget visar det som får vänta')
        s,h,b=req(a,'/inkopslista/budget',{'csrf':t6,'budget':'abc','do':'spara'}); ok(s==400,'ogiltig budget nekas')
        s,h,b=req(a,'/inkopslista/dela',{'csrf':t6}); link=re.search(r'value="(https?://[^"]+/delad/[^"]+)"',b); ok(s==200 and link,'skapa delningslänk')
        anon,_=client(); path=urllib.parse.urlsplit(link.group(1)).path
        s,h,b=req(anon,path); ok(s==200 and 'Delad inköpslista' in b and 'csrf' not in b and 'agare' not in b,'delad lista visas utan inloggning och utan namn')
        s,h,b=req(a,'/inkopslista/dela',{'csrf':t6}); s,h,b=req(anon,path); ok(s==404,'gammal länk slutar gälla när en ny skapas')
        s,h,b=req(anon,'/delad/'+'x'*43); ok(s==404,'påhittad länk ger 404')
        # säkerhetskopia
        s,h,b=req(a,'/admin'); t7=csrf(b)
        r=urllib.request.Request(B+'/admin/sakerhetskopia',data=urllib.parse.urlencode({'csrf':t7}).encode(),headers={'Host':f'127.0.0.1:{self.port}','Origin':B})
        with a.open(r) as x: z=x.read(); ct=x.headers['Content-Type']
        import io, zipfile; names=zipfile.ZipFile(io.BytesIO(z)).namelist(); ok(ct=='application/zip' and 'katalog.db' in names,'säkerhetskopia: %s'%names)
        s,h,b=req(a,'/admin/sakerhetskopia',{'csrf':'fel'}); ok(s==403,'säkerhetskopia kräver csrf')
        s,h,b=req(a,'/login?next=/%E2%98%83'); ok(s==303 and h.get('Location')=='/%E2%98%83','next utanför latin-1 procentkodas: %s %s'%(s,h.get('Location')))
        # lisa
        l,_=client(); s,h,b=req(l,'/login?next=/'); t2=csrf(b)
        s,h,b=req(l,'/login',{'csrf':t2,'username':'lisa','password':pw,'next':'//evil.com'}); ok(s==303 and h['Location']=='/konto','lisa loggar in, skickas till byt lösenord (och öppen redirect blockeras)')
        s,h,b=req(l,'/data.json'); ok(s==303,'katalogen spärrad tills lösenord bytts')
        s,h,b=req(l,'/admin'); ok(s==303 and h['Location']=='/konto','admin -> konto när byte krävs')
        s,h,b=req(l,'/konto'); t3=csrf(b)
        s,h,b=req(l,'/konto/losenord',{'csrf':t3,'current':pw,'new':'Gron-katt-hoppar-77','new2':'Gron-katt-hoppar-77'}); ok(s==200 and 'bytt' in b,'lisa byter lösenord')
        s,h,b=req(l,'/data.json'); ok(s==200,'lisa har tillgång nu')
        s,h,b=req(l,'/admin'); ok(s==403,'vanlig användare nekas admin')
        s,h,b=req(l,'/api/owned'); ok(json.loads(b)['items']==[],'markeringar är per användare')
        # brute force
        x,_=client(); s,h,b=req(x,'/login'); t4=csrf(b)
        X={'X-Forwarded-For':'10.9.9.9'}  # egen klient-IP (loopback räknas som betrodd proxy)
        codes=[req(x,'/login',{'csrf':t4,'username':'lisa','password':'fel-%d'%i},headers=X)[0] for i in range(8)]
        ok(codes==[401]*8,'samma svar oavsett låsning: %s'%codes)
        s,h,b=req(x,'/login',{'csrf':t4,'username':'lisa','password':'Gron-katt-hoppar-77'},headers=X); ok(s==401,'rätt lösenord nekas medan låst')
        y,_=client(); s,h,b=req(y,'/login'); t5=csrf(b)
        s,h,b=req(y,'/login',{'csrf':t5,'username':'lisa','password':'Gron-katt-hoppar-77'},headers={'X-Forwarded-For':'10.9.9.11'}); ok(s==303,'ägaren kan logga in från annan adress trots angrepp')
        s,h,b=req(x,'/login',{'csrf':t4,'username':'finnsinte','password':'x'},headers=X); ok(s==401 and 'Fel användarnamn eller lösenord' in b,'okänt konto ger samma fel')
        s,h,b=req(x,'/login',{'csrf':t4,'username':'finnsinte','password':'x'},headers=X); ok(s==429,'högst 10 inloggningsförsök per minut och IP')
        s,h,b=req(x,'/login',{'csrf':t4,'username':'finnsinte','password':'x'},headers={'X-Forwarded-For':'10.9.9.10'}); ok(s==401,'andra IP-adresser påverkas inte')
        # logout
        s,h,b=req(a,'/admin'); t=csrf(b)
        uid=sqlite3.connect(D+'/katalog.db').execute("select id from users where username='lisa'").fetchone()[0]
        s,h,b=req(a,f'/admin/anvandare/{uid}/las-upp',{'csrf':t}); ok('upplåst' in b,'admin låser upp')
        s,h,b=req(a,f'/admin/anvandare/{uid}/roll',{'csrf':t}); ok('administratör' in b,'admin gör lisa till admin')
        s,h,b=req(a,'/logout',{'csrf':'fel'},headers={'Origin':'https://evil.example'}); ok(s==303 and 'Set-Cookie' not in h,'utloggning från annan sajt ignoreras')
        s,h,b=req(a,'/data.json'); ok(s==200,'fortfarande inloggad efter falsk utloggning')
        s,h,b=req(a,'/logout',{'csrf':t}); ok(s==303 and 'storage' in h.get('Clear-Site-Data',''),'logga ut och töm webbläsarens lagring')
        s,h,b=req(a,'/data.json'); ok(s==303,'session ogiltig efter utloggning')
        db=sqlite3.connect(D+'/katalog.db'); ok(all(len(r[0])==64 for r in db.execute('select id from sessions')),'endast token-hash lagras')
        ok(db.execute("select pw_hash from users").fetchone()[0].startswith('scrypt$32768'),'scrypt-hash')
        self.assertEqual(fails, [])


if __name__ == '__main__':
    unittest.main()
