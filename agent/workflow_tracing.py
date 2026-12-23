"""Small OTLP/HTTP JSON exporter. No command arguments or environment recorded."""
import contextlib, json, os, re, socket, subprocess, time, uuid, urllib.request
from pathlib import Path
REQUIRED = {'run_id','workflow','project','git.sha','git.branch','machine','status','error.message','duration_ms'}
SECRET = re.compile(r'(?i)(bearer\s+\S+|(?:api[_-]?key|token|password|secret)\s*[=:]\s*\S+|gh[pousr]_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,}|https?://[^\s]+)')
def clean(s):
 s=str(s)
 for k,v in os.environ.items():
  if len(v)>=8 and re.search(r'(?i)(token|secret|password|api.?key)',k):s=s.replace(v,'[redacted]')
 return SECRET.sub('[redacted]',s)[:1000]
def git(field,cwd):
 r=subprocess.run(['git','-C',str(cwd),'rev-parse',field],capture_output=True,text=True)
 return r.stdout.strip() if r.returncode==0 else 'unknown'
def attrs(span):return {x['key']:next(iter(x['value'].values())) for x in span['attributes']}
class Trace:
 def __init__(self,workflow,project='workspace',cwd=None):
  self.workflow=workflow;self.project=project;self.cwd=Path(cwd or Path.cwd());self.run_id=os.getenv('SCOUT_RUN_ID') or uuid.uuid4().hex
  self.trace_id=os.getenv('SCOUT_TRACE_ID') or uuid.uuid4().hex;self.spans=[]
  self.parent=os.getenv('SCOUT_PARENT_SPAN_ID','')
 @contextlib.contextmanager
 def span(self,name,project=None,parent=None,extra=None):
  start=time.time_ns();sid=uuid.uuid4().hex[:16];previous=self.parent
  p=self.parent if parent is None else parent;self.parent=sid
  a={'run_id':self.run_id,'workflow':self.workflow,'project':project or self.project,'git.sha':git('HEAD',self.cwd),'git.branch':git('--abbrev-ref=HEAD',self.cwd),'machine':socket.gethostname(),'status':'ok','error.message':'','duration_ms':0}
  if extra:a.update(extra)
  try:yield sid
  except BaseException as e:a.update(status='error',**{'error.message':clean(e)});raise
  finally:
   end=time.time_ns();a['duration_ms']=(end-start)/1e6
   s={'traceId':self.trace_id,'spanId':sid,'name':name,'kind':1,'startTimeUnixNano':str(start),'endTimeUnixNano':str(end),'attributes':[{'key':k,'value':({'doubleValue':v} if isinstance(v,(int,float)) else {'stringValue':clean(v)})} for k,v in a.items()],'status':{'code':2 if a['status']=='error' else 1,'message':a['error.message']}}
   if p:s['parentSpanId']=p
   self.spans.append(s);self.parent=previous
 def command(self,cmd):
  env={**os.environ,'SCOUT_RUN_ID':self.run_id,'SCOUT_TRACE_ID':self.trace_id,'SCOUT_PARENT_SPAN_ID':self.parent,'PYTHONUNBUFFERED':'1'}
  # Capture stderr only to retain sanitized failure text; never record argv.
  r=subprocess.run(cmd,env=env,stderr=subprocess.PIPE,text=True)
  if r.stderr:print(r.stderr,end='',file=__import__('sys').stderr)
  if r.returncode:raise RuntimeError(clean(r.stderr[-1000:] or f'command exited {r.returncode}'))
 def export(self,outbox=None):
  payload={'resourceSpans':[{'resource':{'attributes':[{'key':'service.name','value':{'stringValue':'scout-workspace'}}]},'scopeSpans':[{'scope':{'name':'scout.tracing','version':'1'},'spans':self.spans}]}]}
  if not send(payload):
   p=Path(outbox or os.getenv('SCOUT_TRACE_OUTBOX',str(Path(__file__).resolve().parents[1]/'traces/outbox.jsonl')));p.parent.mkdir(parents=True,exist_ok=True)
   # O_APPEND keeps independent process exports from overwriting each other.
   data=(json.dumps(payload,separators=(',',':'))+'\n').encode();fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)
   try:os.write(fd,data)
   finally:os.close(fd)
  return payload
def send(payload):
 endpoint=os.getenv('OTEL_EXPORTER_OTLP_ENDPOINT','').rstrip('/')
 if not endpoint:return False
 try:
  request=urllib.request.Request(endpoint+'/v1/traces',json.dumps(payload).encode(),{'Content-Type':'application/json'},method='POST')
  with urllib.request.urlopen(request,timeout=3) as response:
   body=response.read();result=json.loads(body) if body else {}
   return response.status in (200,202) and not result.get('partialSuccess',{}).get('rejectedSpans',0)
 except Exception:return False
