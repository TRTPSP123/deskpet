import json,glob,sqlite3,shutil,tempfile,pathlib,datetime,re,collections,statistics
r=json.load(open(sorted(glob.glob(r'E:\2026-11-16-19-34-31\deskpet-server\eval\world_model_explore\report_*.json'))[-1],encoding='utf-8'))
eps=[json.loads(x) for x in open(r['episodes_path'],encoding='utf-8') if x.strip()]
src=pathlib.Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db"); d=pathlib.Path(tempfile.mkdtemp()); dst=d/src.name; shutil.copy2(src,dst)
for s in ('-wal','-shm'):
    if src.with_name(src.name+s).exists(): shutil.copy2(src.with_name(src.name+s), d/(src.name+s))
c=sqlite3.connect(str(dst)); c.row_factory=sqlite3.Row
def bigrams(s):
    s=re.sub(r'[\s\W]+','',s or '')
    return {s[i:i+2] for i in range(len(s)-1)}
def overlap(a,b):
    A,B=bigrams(a),bigrams(b)
    return len(A&B)/max(1,len(A|B))
rows=[]
for e in eps:
    sid=e['session_id']; t=e['start_time']
    pro=" ".join(e['texts'])
    nxt=c.execute("SELECT time,content FROM messages WHERE session_id=? AND role='user' AND time>? ORDER BY time LIMIT 1",(sid,t)).fetchone()
    if not nxt: continue
    dt=(nxt['time']-t)/1000
    ov=overlap(pro,nxt['content'])
    rows.append((dt,ov,pro[:35],(nxt['content'] or '')[:35],e['replied_start_10m']))
print("next_user_n",len(rows),"within10m",sum(x[4] for x in rows))
in10=[x for x in rows if x[4]]
print("dt_sec", sorted(round(x[0],1) for x in in10))
print("dt buckets", collections.Counter('<3s' if x[0]<3 else '3-10s' if x[0]<10 else '10-60s' if x[0]<60 else '1-5m' if x[0]<300 else '5-10m' for x in in10))
print("overlap buckets", collections.Counter('0' if x[1]==0 else '>0-0.05' if x[1]<=0.05 else '>0.05-0.15' if x[1]<=0.15 else '>0.15' for x in in10))
print("overlap median", statistics.median(x[1] for x in in10) if in10 else None)
print("sample low overlap:")
for x in in10[:15]: print(round(x[0],1),round(x[1],3),x[2],"=>",x[3])
c.close()