"""Local BOSS collector and read-only dashboard. Start with the task venv."""
import csv, io, json, re, sqlite3, subprocess, sys, tempfile, threading, time, traceback
from datetime import datetime, timezone, timedelta
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import quote, urlsplit

APP=Path(__file__).resolve().parent
ROOT=APP.parent
STATE=ROOT/'data'
STATE.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(ROOT/'crawler'/'scripts'))
TZ=timezone(timedelta(hours=8))
LOCK=threading.Lock()
def now():return datetime.now(TZ).isoformat(timespec='seconds')
TYPE_CODE={'全职':'1901','实习':'1902','兼职':'1903'}
TYPE_FROM_ITEM={0:'全职',4:'实习',6:'兼职'}
def click_latest(page):
    for label in ('最新发布','最新优先','最新'):
        try:ele=page.ele(f'xpath://*[self::a or self::button or self::span or self::li][normalize-space()="{label}"]',timeout=0.2)
        except Exception:ele=None
        if not ele:continue
        try:
            ele.click();return True
        except Exception:return False
    return False
def employment_of(job,requested,unknown):
    code=job.get('jobType')
    if code in TYPE_FROM_ITEM:return TYPE_FROM_ITEM[code],False
    fresh=code not in unknown
    unknown.add(code)
    return requested,fresh
def read(name,default):
    p=STATE/name
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else default
def save(name,data):
    p=STATE/name; tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(p)
def bootstrap():
    if (STATE/'jobs.json').exists():return
    rows=[]
    for f in (ROOT/'crawler'/'assets'/'post_data'/'custom').glob('*_成都.csv'):
        ts=datetime.fromtimestamp(f.stat().st_mtime,TZ).isoformat(timespec='seconds')
        with f.open(encoding='utf-8-sig',newline='') as h:
            for r in csv.DictReader(h):
                rows.append(dict(title=r['职位'],company=r['公司'],salary=r['薪资'],city=r['城市'],district=r['区域'],experience=r['经验'],education=r['学历'],url=r['link'],category=f.stem.split('_')[0],firstSeen=ts,lastSeen=ts))
    save('jobs.json',rows)
    save('status.json',dict(state='imported',message='已载入先前真实试采数据，等待本工作流执行',count=len(rows),lastSuccess=max((r['lastSeen'] for r in rows),default=None)))
def collect(only_keyword=None):
    if not LOCK.acquire(False):return 409,{'error':'已有采集任务正在运行'}
    started=now(); previous=read('status.json',{}); p=None; found={}; completed=[]; warnings=[]; unknown=set(); latest_known=False; latest_available=False
    original={r['url']:r for r in read('jobs.json',[])}
    def commit():
        merged=dict(original)
        for link,row in found.items():
            row['firstSeen']=original.get(link,{}).get('firstSeen',row['lastSeen'])
            merged[link]=row
        save('jobs.json',list(merged.values()))
        return len(merged),sum(link not in original for link in found)
    save('status.json',dict(state='running',message='正在采集成都岗位',startedAt=started,lastSuccess=previous.get('lastSuccess')))
    try:
        from DrissionPage import WebPage
        from boss_crawler.config import co
        config=json.loads((APP/'config.json').read_text(encoding='utf-8'))
        p=WebPage(chromium_options=co)
        employment_types=config.get('employmentTypes') or ['全职','实习','兼职']
        warnings.append('列表只带回招聘者是否当前在线，没有近3日活跃，因此未按近3日剔除岗位')
        keywords=[only_keyword] if only_keyword else config['keywords']
        for index,keyword in enumerate(keywords):
            for type_label in employment_types:
                type_code=TYPE_CODE.get(type_label)
                if not type_code:
                    warnings.append(type_label+'：未知求职类型，已跳过');continue
                save('status.json',dict(state='running',message=f"正在采集 {keyword}·{type_label}（{index+1}/{len(keywords)}），已获取 {len(found)} 条",startedAt=started,lastSuccess=previous.get('lastSuccess'),fetched=len(found),completed=completed,warnings=warnings))
                p.listen.start('zpgeek/search/joblist.json')
                p.get('https://www.zhipin.com/web/geek/jobs?city=101270100&query='+quote(keyword)+'&jobType='+type_code)
                seen=set();pages=0
                for page in range(config.get('maxPagesPerKeyword',3)):
                    packet=p.listen.wait(timeout=15)
                    if page==0 and (not latest_known or latest_available):
                        clicked=click_latest(p)
                        if not latest_known:
                            latest_known=True;latest_available=clicked
                            if not clicked:warnings.append('搜索页没有「最新」排序，本轮按平台默认顺序采集')
                        if clicked:
                            refreshed=p.listen.wait(timeout=8)
                            if refreshed:packet=refreshed
                    if not packet:
                        visible=p.ele('tag:body').text
                        if 'security-check' in p.url or any(t in visible for t in ['请完成验证','请先登录','安全验证']):
                            raise RuntimeError('遇到登录或安全验证，已停止采集，请本人处理后重跑')
                        warnings.append(keyword+'·'+type_label+('：未收到首屏列表' if page==0 else '：未获取更多分页，保留已采集结果'))
                        break
                    body=packet.response.body
                    if not isinstance(body,dict) or body.get('code')!=0:raise RuntimeError('BOSS 未返回成功数据，已停止采集，请检查登录或验证')
                    jobs=body.get('zpData',{}).get('jobList',[])
                    if not jobs:break
                    pages+=1;before=len(seen)
                    for j in jobs:
                        if j.get('cityName')!='成都' or not j.get('encryptJobId'):continue
                        link='https://www.zhipin.com/job_detail/'+j['encryptJobId']+'.html'
                        if link in seen:continue
                        seen.add(link)
                        categories=list(dict.fromkeys(found.get(link,{}).get('categories',[])+[keyword]))
                        emp,fresh=employment_of(j,type_label,unknown)
                        if fresh:warnings.append(f'出现未映射的 jobType={j.get("jobType")}，已按本次筛选「{type_label}」标注')
                        found[link]=dict(title=j.get('jobName',''),company=j.get('brandName',''),salary=j.get('salaryDesc','未提供'),city='成都',district=j.get('areaDistrict',''),experience=j.get('jobExperience',''),education=j.get('jobDegree') or '未提供',employmentType=emp,companyScale=j.get('brandScaleName') or '未提供',bossActive='当前在线' if j.get('bossOnline') else '列表未显示',url=link,category=categories[0],categories=categories,lastSeen=now())
                        if len(seen)>=config['perKeywordLimit']:break
                    commit()
                    if len(seen)>=config['perKeywordLimit'] or len(seen)==before or body.get('zpData',{}).get('hasMore') is False:break
                    time.sleep(config.get('pageIntervalSeconds',5))
                    p.scroll.to_bottom()
                completed.append(dict(keyword=keyword,employmentType=type_label,count=len(seen),pages=pages))
                if not seen:warnings.append(keyword+'·'+type_label+'：本轮没有有效成都岗位')
                p.listen.stop();time.sleep(config.get('keywordIntervalSeconds',5))
        if not found:raise RuntimeError('本轮没有获取有效岗位，保留历史数据')
        count,added=commit()
        short=[w for w in warnings if '未收到' in w or '没有有效' in w or '未映射' in w]
        status=dict(state='success',message='采集完成'+('，部分筛选没有拿全' if short else ''),startedAt=started,finishedAt=now(),lastSuccess=now(),fetched=len(found),added=added,count=count,completed=completed,warnings=warnings)
        save('status.json',status)
        history=read('history.json',[]);save('history.json',([status]+history)[:30])
        return 200,status
    except Exception as e:
        count,added=commit()
        status=dict(state='partial' if found else 'failed',message=str(e),startedAt=started,finishedAt=now(),lastSuccess=previous.get('lastSuccess'),fetched=len(found),added=added,count=count,completed=completed,warnings=warnings)
        save('status.json',status);save('history.json',([status]+read('history.json',[]))[:30])
        return 502,status
    finally:
        if p:
            try:p.quit()
            except Exception:pass
        LOCK.release()

WEEKDAYS={1:'周一',2:'周二',3:'周三',4:'周四',5:'周五',6:'周六',7:'周日'}
N8N_WORKFLOW='di4SCSFWr3M3E1SL'
_n8n_lock=threading.Lock()
_n8n_timer=None
_n8n_pending=None
def schedule_node_name(mode,hour,weekday,monthday):
    clock=f'{hour:02d}'
    if mode=='每周':return f'每周{WEEKDAYS[weekday]}北京时间{clock}点'
    if mode=='每月':return f'每月{monthday}日北京时间{clock}点'
    return f'每天北京时间{clock}点'
def patch_workflow(nodes,connections,name,cron,line):
    nodes=json.loads(nodes); connections=json.loads(connections); old=None
    for node in nodes:
        if node.get('type')=='n8n-nodes-base.scheduleTrigger':
            old=node.get('name'); node['name']=name
            interval=node.setdefault('parameters',{}).setdefault('rule',{}).setdefault('interval',[{}])
            interval[0]['field']='cronExpression'; interval[0]['expression']=cron
        if node.get('type')=='n8n-nodes-base.stickyNote':
            content=(node.get('parameters') or {}).get('content') or ''
            rows=content.split('\n'); done=False
            for i,row in enumerate(rows):
                if '执行，也可手动测试' in row:
                    rows[i]=line; done=True; break
            if not done: rows.insert(1,line)
            node.setdefault('parameters',{})['content']='\n'.join(rows)
    if old and old in connections and old!=name: connections[name]=connections.pop(old)
    for spec in connections.values():
        for outputs in spec.get('main') or []:
            for link in outputs or []:
                if link.get('node')==old: link['node']=name
    return json.dumps(nodes,ensure_ascii=False), json.dumps(connections,ensure_ascii=False)
def apply_n8n_schedule(text,cron,mode,hour,weekday,monthday):
    name=schedule_node_name(mode,hour,weekday,monthday)
    line=f'{text}执行，也可手动测试。'
    subprocess.run(['docker','stop','n8n'],check=True,timeout=90)
    tmp=Path(tempfile.mkdtemp(prefix='n8n-schedule-'))
    try:
        db=tmp/'database.sqlite'
        subprocess.run(['docker','cp','n8n:/home/node/.n8n/database.sqlite',str(db)],check=True,timeout=60)
        subprocess.run(['docker','run','--rm','-v','n8n_data:/data','--entrypoint','rm','docker.n8n.io/n8nio/n8n','-f','/data/database.sqlite-wal','/data/database.sqlite-shm'],check=True,timeout=60)
        stamp=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        con=sqlite3.connect(db)
        row=con.execute('SELECT nodes,connections,versionId,activeVersionId FROM workflow_entity WHERE id=?',(N8N_WORKFLOW,)).fetchone()
        if not row: raise RuntimeError('workflow missing')
        nodes,conns=patch_workflow(row[0],row[1],name,cron,line)
        con.execute('UPDATE workflow_entity SET nodes=?,connections=?,updatedAt=?,versionCounter=versionCounter+1 WHERE id=?',(nodes,conns,stamp,N8N_WORKFLOW))
        for vid in {row[2],row[3]}:
            if not vid: continue
            hist=con.execute('SELECT nodes,connections FROM workflow_history WHERE versionId=?',(vid,)).fetchone()
            if not hist: continue
            hn,hc=patch_workflow(hist[0],hist[1],name,cron,line)
            con.execute('UPDATE workflow_history SET nodes=?,connections=?,updatedAt=? WHERE versionId=?',(hn,hc,stamp,vid))
        con.commit(); con.close()
        subprocess.run(['docker','cp',str(db),'n8n:/home/node/.n8n/database.sqlite'],check=True,timeout=60)
        subprocess.run(['docker','run','--rm','--user','root','-v','n8n_data:/data','--entrypoint','chown','docker.n8n.io/n8nio/n8n','node:node','/data/database.sqlite'],check=True,timeout=60)
    finally:
        subprocess.run(['docker','start','n8n'],check=False,timeout=90)
        shutil_rmtree(tmp)
def queue_n8n_sync(saved):
    global _n8n_timer,_n8n_pending
    def run():
        with _n8n_lock:
            current=_n8n_pending
        if not current: return
        try: apply_n8n_schedule(current['schedule'],current['scheduleCron'],current['scheduleFrequency'],current['scheduleHour'],current['scheduleWeekday'],current['scheduleMonthday'])
        except Exception:
            traceback.print_exc()
    with _n8n_lock:
        _n8n_pending=saved
        if _n8n_timer: _n8n_timer.cancel()
        _n8n_timer=threading.Timer(1.2,run)
        _n8n_timer.daemon=True
        _n8n_timer.start()
def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path,ignore_errors=True)
def save_schedule(payload):
    mode=str(payload.get('frequency') or '')
    if mode not in ('每天','每周','每月'):raise ValueError('frequency')
    hour=int(payload.get('hour',9)); weekday=int(payload.get('weekday',1)); monthday=int(payload.get('monthday',1))
    if hour<0 or hour>23 or weekday<1 or weekday>7 or monthday<1 or monthday>28:raise ValueError('range')
    clock=f'{hour:02d}:00'
    if mode=='每周':
        text=f'每周{WEEKDAYS[weekday]} {clock}（北京时间）'; cron=f'0 {hour} * * {0 if weekday==7 else weekday}'
    elif mode=='每月':
        text=f'每月{monthday}日 {clock}（北京时间）'; cron=f'0 {hour} {monthday} * *'
    else:
        text=f'每天 {clock}（北京时间）'; cron=f'0 {hour} * * *'
    path=APP/'config.json'
    config=json.loads(path.read_text(encoding='utf-8'))
    config.update(schedule=text,scheduleFrequency=mode,scheduleHour=hour,scheduleWeekday=weekday,scheduleMonthday=monthday,scheduleCron=cron,timezone='Asia/Shanghai')
    path.write_text(json.dumps(config,ensure_ascii=False),encoding='utf-8')
    saved=dict(schedule=text,scheduleFrequency=mode,scheduleHour=hour,scheduleWeekday=weekday,scheduleMonthday=monthday,scheduleCron=cron)
    queue_n8n_sync(saved)
    return saved
class Handler(BaseHTTPRequestHandler):
    def reply(self,code,data,kind='application/json; charset=utf-8'):
        payload=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
        self.send_response(code);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(payload)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(payload)
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/api/jobs':return self.reply(200,dict(jobs=read('jobs.json',[]),status=read('status.json',{}),history=read('history.json',[]),config=json.loads((APP/'config.json').read_text(encoding='utf-8'))))
        if path=='/health':return self.reply(200,{'ok':True})
        if path in ('/','/index.html'):
            return self.reply(200,(APP/'index.html').read_bytes(),'text/html; charset=utf-8')
        return self.reply(404,{'error':'Not found'})
    def do_POST(self):
        path=urlsplit(self.path).path
        if path=='/api/schedule':
            origin=self.headers.get('Origin')
            if origin and origin not in ('http://127.0.0.1:8765','http://localhost:8765'):return self.reply(403,{'error':'Origin rejected'})
            size=int(self.headers.get('Content-Length','0'))
            if size>2048:return self.reply(413,{'error':'Request too large'})
            raw=self.rfile.read(size) if size else b''
            try:saved=save_schedule(json.loads(raw.decode('utf-8') or '{}'))
            except Exception:return self.reply(400,{'error':'Invalid schedule'})
            return self.reply(200,saved)
        if path!='/collect':return self.reply(404,{'error':'Not found'})
        if self.headers.get('X-Job-Run')!='1':return self.reply(403,{'error':'Missing run header'})
        origin=self.headers.get('Origin')
        if origin and origin not in ('http://127.0.0.1:8765','http://localhost:8765'):return self.reply(403,{'error':'Origin rejected'})
        size=int(self.headers.get('Content-Length','0'))
        if size>2048:return self.reply(413,{'error':'Request too large'})
        raw=self.rfile.read(size) if size else b''
        only=None
        if raw:
            try:
                payload=json.loads(raw.decode('utf-8'))
                if isinstance(payload,dict):
                    value=str(payload.get('keyword') or '').strip()
                    if value and len(value)<=40:only=value
            except Exception:
                only=None
        code,result=collect(only);self.reply(code,result)

if __name__=='__main__':
    bootstrap()
    print('Chengdu jobs: http://127.0.0.1:8765',flush=True)
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
