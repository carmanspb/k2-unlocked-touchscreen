"""Read-only on-printer CPU/load sampler for wizard verification; never controls hardware."""
import os,time,json,socket,select
from pathlib import Path
hz=os.sysconf('SC_CLK_TCK');last_proc={};last_sys=None;last_at=None;stream=None;buffer=b'';wizard={}
started=time.monotonic();next_sample=started;ready_at=None
while time.monotonic()-started<1800:
 if stream is None:
  try:
   stream=socket.socket(socket.AF_UNIX);stream.settimeout(2);stream.connect('/tmp/openklipper-screen.sock');stream.setblocking(False);buffer=b''
  except OSError:
   if stream:stream.close()
   stream=None
 if stream is not None:
  try:
   if select.select([stream],[],[],max(0,min(1,next_sample-time.monotonic())))[0]:
    data=stream.recv(262144)
    if not data:stream.close();stream=None
    else:
     buffer+=data
     while b'\n' in buffer:
      raw,buffer=buffer.split(b'\n',1);f=json.loads(raw);v=f.get('bed_screws',f.get('set',{}).get('bed_screws'))
      if v:wizard={k:v.get(k) for k in ('active','stage','session_id','message','live_message','step_id','progress_steps')}
  except (OSError,ValueError):
   stream.close();stream=None
 if stream is None:time.sleep(min(1,max(0,next_sample-time.monotonic())))
 if time.monotonic()<next_sample:continue
 now=time.monotonic();dt=None if last_at is None else now-last_at
 system=[int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
 total=sum(system);idle=system[3]+system[4]
 entry={'elapsed_s':round(now-started,1),'epoch':time.time(),'cores':os.cpu_count(),'load':list(os.getloadavg()),'wizard':wizard}
 if last_sys and total>last_sys[0]:entry['system_busy_pct']=round(100*(1-(idle-last_sys[1])/(total-last_sys[0])),2)
 for name,pidfile in (('backend','openklipper-screen-service'),('ui','openklipper-screen')):
  try:
   pid=int(Path('/tmp/'+pidfile+'.pid').read_text());parts=Path('/proc/'+str(pid)+'/stat').read_text().split(') ',1)[1].split();ticks=int(parts[11])+int(parts[12]);previous=last_proc.get(name)
   entry[name]={'pid':pid,'rss_kib':int(parts[21])*os.sysconf('SC_PAGE_SIZE')//1024}
   if previous and previous[0]==pid and dt:entry[name]['cpu_pct_one_core']=round(100*(ticks-previous[1])/hz/dt,2)
   last_proc[name]=(pid,ticks)
  except (OSError,ValueError):pass
 print(json.dumps(entry),flush=True)
 last_sys=(total,idle);last_at=now;next_sample=now+5
 if wizard.get('active') and wizard.get('stage')==5:
  # Capture a minute of stationary guidance before ending the observation.
  if ready_at is None:ready_at=now
  if now-ready_at>=60:break
