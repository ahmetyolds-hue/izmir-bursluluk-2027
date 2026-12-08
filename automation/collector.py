#!/usr/bin/env python3
"""Read-only public-source collector and scoped update feed for the İzmir 2027 panel."""
import argparse, concurrent.futures as cf, datetime as dt, hashlib, html, json, os, re, sqlite3, sys, urllib.error, urllib.parse, urllib.request, urllib.robotparser
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

HOME=Path(__file__).resolve().parent
TZ=ZoneInfo('Europe/Istanbul')
UA='BursRotamPublicNoticeSync/1.0'
MAX=2_000_000
MONTHS='ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik'.split()
def fold(s):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD',s.lower().replace('ı','i')) if not unicodedata.combining(c))
def tidy(s):return ' '.join(s.split())
class Extract(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True); self.bits=[];self.rows=[];self.skip=0;self.inrow=False;self.cells=[];self.cell=None;self.links=[];self.anchor=None
    def handle_starttag(self,t,a):
        if t in ('script','style','template'): self.skip+=1
        if self.skip:return
        if t=='a':self.anchor=[dict(a).get('href',''),[]]
        if t=='tr':self.inrow=True;self.cells=[];self.cell=None
        if t in ('td','th') and self.inrow:self.cell=[]
    def handle_endtag(self,t):
        if t in ('script','style','template') and self.skip:self.skip-=1;return
        if self.skip:return
        if t=='a' and self.anchor is not None:
            u,t=self.anchor;self.links.append((u,tidy(' '.join(t))));self.anchor=None
        if t in ('td','th') and self.cell is not None:self.cells.append(tidy(' '.join(self.cell)));self.cell=None
        if t=='tr' and self.inrow:
            if self.cells:self.rows.append(self.cells[:12])
            self.inrow=False
    def handle_data(self,s):
        if not self.skip:
            if s.strip():self.bits.append(s)
            if self.anchor and s.strip():self.anchor[1].append(s)
            if self.inrow and self.cell is not None:self.cell.append(s)
def parse_page(raw):
    p=Extract();p.feed(raw);return tidy(' '.join(p.bits)),p.rows,p.links
class GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        old=urllib.parse.urlsplit(req.full_url)
        nxt=urllib.parse.urlsplit(newurl)
        if nxt.scheme!='https' or (nxt.hostname or '').lower().removeprefix('www.')!=(old.hostname or '').lower().removeprefix('www.') or nxt.username or nxt.password:
            raise ValueError('unapproved redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)
def retrieve(url,max_bytes=MAX):
    req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept':'text/html,text/plain,application/xhtml+xml'})
    with urllib.request.build_opener(GuardedRedirect()).open(req,timeout=14) as r:
        data=r.read(max_bytes+1)
        if len(data)>max_bytes:raise ValueError('response too large')
        final=r.geturl()
        if urllib.parse.urlsplit(final).scheme!='https':raise ValueError('non-HTTPS redirect')
        a=urllib.parse.urlsplit(url).hostname.lower().removeprefix('www.')
        b=urllib.parse.urlsplit(final).hostname.lower().removeprefix('www.')
        if a!=b:raise ValueError('different redirect domain')
        enc=r.headers.get_content_charset() or 'utf-8'
        return data.decode(enc,errors='replace')
def robots(origin):
    try: raw=retrieve(origin+'/robots.txt',200000)
    except urllib.error.HTTPError as e:
        if e.code in (404,410):return None
        raise
    rp=urllib.robotparser.RobotFileParser()
    rp.parse(raw.splitlines());return rp
D=r'(?P<d1>[0-3]?\d)(?:\s*(?:-|–|—|ve)\s*(?P<d2>[0-3]?\d))?\s+(?P<mon>'+ '|'.join(MONTHS)+r')\s+(?P<yr>20\d\d)\b'
date_re=re.compile(r'(?<!\d)'+D)
def dates(m,year=2027):
    y=int(m['yr']); a=int(m['d1']); b=int(m['d2'] or a)
    if y!=year or b<a or b-a>3:return []
    try: return [dt.date(y,MONTHS.index(m['mon'])+1,i).isoformat() for i in range(a,b+1)]
    except ValueError:return []
def parse_official(src,text):
    w=fold(text)
    if not src.get('rules'):return {},'monitor'
    if not all(re.search(r,w) for r in src['gates']):return {},'missing-campus-grade-or-season'
    results={}
    if src.get('scopes'):
        possibilities=[]
        for scope in src['scopes']:
            chunks=list(re.finditer(scope,w))
            if len(chunks)!=1 or not re.search(r'\b4\s*,',chunks[0][1]):return {},'campus-scope-ambiguous'
            opts={d for m in re.finditer(src['rules']['examDates'].replace('{D}',D),chunks[0][1]) for d in dates(m)}
            opts=sorted(opts)
            if len(opts)!=2 or (dt.date.fromisoformat(opts[1])-dt.date.fromisoformat(opts[0])).days!=1:return {},'campus-dates-ambiguous'
            possibilities.append(tuple(opts))
        if len(set(possibilities))!=1:return {},'campus-dates-differ'
        results['examDates']=list(possibilities[0])
    for field,rule in src['rules'].items():
        if field in results:continue
        vals=set()
        for match in re.finditer(rule.replace('{D}',D),w):
            ds=dates(match)
            if ds and (field!='deadline' or len(ds)==1):vals.add(tuple(ds))
        if len(vals)>1:return {},'multiple-'+field
        if len(vals)==1:
            v=next(iter(vals));results[field]=list(v) if field=='examDates' else v[0]
    if not results.get('examDates'):return {},'missing-explicit-exam-day'
    if src.get('secondDayRule'):
        opts={tuple(dates(m)) for m in re.finditer(src['secondDayRule'].replace('{D}',D),w) if dates(m)}
        if len(opts)!=1:return {},'missing-or-ambiguous-second-day'
        results['examDates']=sorted(set(results['examDates'])|set(next(iter(opts))))
        if len(results['examDates'])!=2 or (dt.date.fromisoformat(results['examDates'][1])-dt.date.fromisoformat(results['examDates'][0])).days!=1:return {},'ambiguous-exam-weekend'
    if results.get('deadline') and results['deadline']>max(results['examDates']):return {},'deadline-after-exam'
    return results,'eligible'
def table_leads(rows):
    for cells in rows:
        if len(cells)<2 or len(cells[0])>260:continue
        days=sorted({d for c in cells[1:4] for m in date_re.finditer(fold(c)) for d in dates(m)})
        if days and len(cells[0])>=6:yield {'school':cells[0],'dates':days,'detail':tidy(' · '.join(cells[2:4]))[:210]}
def collect(src,rp):
    if rp is not None and not rp.can_fetch(UA,src['url']):return 'robots-blocked', '',[],{},'robots-blocked'
    try: raw=retrieve(src['url']);body,rows,links=parse_page(raw)
    except Exception as e:return 'error','','',{},type(e).__name__
    if len(body)<100:return 'thin','','',{},'script-only-or-unavailable'
    if src['kind']=='discovery':
        leads=list(table_leads(rows))[:100]
        home=urllib.parse.urlsplit(src['url']).hostname
        if not leads:
            for href,label in links:
                f=fold(label)
                if not re.search(r'\bizmir\b|\bbilimsev\b|\bizbilim\b|\bizfen\b|\buygulamali egitim vakfi\b',f) or 'burs' not in f or len(label)>200:continue
                url=urllib.parse.urljoin(src['url'],href); p=urllib.parse.urlsplit(url)
                if p.scheme=='https' and p.hostname==home:
                    leads.append({'school':label,'dates':[],'detail':'İzmir adayı; okuldan teyit gerekli.','link':url})
                if len(leads)>=80:break
        # Broad national sources are not given city or grade attribution.
        grade='discovery-table' if leads else 'discovery-page'
        return 'ok',hashlib.sha256(fold(body).encode()).hexdigest(),leads,{},grade
    fields,grade=parse_official(src,body)
    fingerprint=hashlib.sha256(fold(body).encode()).hexdigest()
    return 'ok',fingerprint,[],fields,grade
SCHEMA="""
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, checked TEXT NOT NULL, ok INTEGER, total INTEGER);
CREATE TABLE IF NOT EXISTS fetches (run INTEGER REFERENCES runs(id), source TEXT, url TEXT, kind TEXT, state TEXT, hash TEXT, grade TEXT, PRIMARY KEY(run,source));
CREATE TABLE IF NOT EXISTS leads (source TEXT, key TEXT, url TEXT, payload TEXT, first_seen TEXT, last_seen TEXT, PRIMARY KEY(source,key));
CREATE TABLE IF NOT EXISTS verified (campus TEXT PRIMARY KEY, source TEXT, fields TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, run INTEGER REFERENCES runs(id), campus TEXT, previous TEXT, next TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS panel_seed (campus TEXT PRIMARY KEY, fields TEXT);
"""
def stable(obj):return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def finish(source_results,when,db,feed):
    c=sqlite3.connect(db,timeout=15)
    with c:
        c.executescript(SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        ok=sum(v[0]=='ok' for _,v in source_results)
        r=c.execute('INSERT INTO runs(checked,ok,total) VALUES(?,?,?)',(when,ok,len(source_results))).lastrowid
        candidates=0; changes=0
        valid={}
        for src,(state,fingerprint,leads,fields,grade) in source_results:
            c.execute('INSERT INTO fetches VALUES (?,?,?,?,?,?,?)',(r,src['id'],src['url'],src['kind'],state,fingerprint,grade))
            for lead in leads:
                key=hashlib.sha256(fold(lead['school']).encode()).hexdigest()[:24]
                c.execute('INSERT INTO leads VALUES (?,?,?,?,?,?) ON CONFLICT(source,key) DO UPDATE SET payload=excluded.payload,last_seen=excluded.last_seen,url=excluded.url',(src['id'],key,src['url'],stable(lead),when,when));candidates+=1
            if not fields or grade!='eligible':continue
            for campus in src.get('campus',[]):valid.setdefault(campus,[]).append((src,fields))
        for campus,items in sorted(valid.items()):
            if len({stable(v) for _,v in items})!=1:continue
            src,fields=items[0]
            prev=c.execute('SELECT fields FROM verified WHERE campus=?',(campus,)).fetchone()
            # Losing an optional field is not a cancellation. Never clear or infer it.
            merged={**(json.loads(prev[0]) if prev else {}),**fields}
            nxt=stable(merged)
            if prev is None or prev[0]!=nxt:
                c.execute('INSERT INTO changes(run,campus,previous,next,source) VALUES (?,?,?,?,?)',(r,campus,prev[0] if prev else None,nxt,src['url']));changes+=1
            c.execute('INSERT INTO verified VALUES(?,?,?,?) ON CONFLICT(campus) DO UPDATE SET source=excluded.source,fields=excluded.fields,verified_at=excluded.verified_at',(campus,src['url'],nxt,when))
        rows=[{'id':i,'source':u,'verified_at':at,**json.loads(v)} for i,u,v,at in c.execute('SELECT * FROM verified ORDER BY campus')]
        out={'schema':1,'checked_at':when,'run':r,'sources_ok':ok,'sources_total':len(source_results),'candidates_seen':candidates,'changes':changes,'records':rows}
    c.close()
    tmp=feed.with_name(feed.name+'.tmp-'+str(os.getpid()))
    tmp.write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    os.replace(tmp,feed)
    return out
def run(config,db,feed):
    sources=json.loads(config.read_text(encoding='utf-8'))
    assert len({s['id'] for s in sources})==len(sources)
    groups={}
    for s in sources:
        u=urllib.parse.urlsplit(s['url'])
        assert u.scheme=='https' and u.hostname and not u.username and not u.password
        groups.setdefault(u.scheme+'://'+u.netloc,[]).append(s)
    def group(k,v):
        try: rp=robots(k)
        except Exception as e:return [(s,('robots-unavailable','','',{},type(e).__name__)) for s in v]
        return [(s,collect(s,rp)) for s in v]
    when=dt.datetime.now(TZ).isoformat(timespec='seconds')
    with cf.ThreadPoolExecutor(max_workers=5) as ex:
        jobs=[ex.submit(group,k,v) for k,v in groups.items()]
        result=[x for job in jobs for x in job.result()]
    output=finish(result,when,db,feed)
    print(json.dumps({'summary':{k:v for k,v in output.items() if k!='records'},'verified':output['records'],
    'source_status':[{'id':s['id'],'state':v[0],'eligibility':v[4]} for s,v in result]},ensure_ascii=False))
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--config',type=Path,default=HOME/'sources.json');a.add_argument('--db',type=Path,default=HOME/'bursluluk.sqlite3');a.add_argument('--feed',type=Path,default=HOME/'portal.json');p=a.parse_args();run(p.config,p.db,p.feed)

