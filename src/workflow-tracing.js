// OTLP/HTTP JSON spans. Explicit contexts keep concurrent requests isolated.
const hex = n => Array.from(crypto.getRandomValues(new Uint8Array(n)), b => b.toString(16).padStart(2,'0')).join('');
const safe = (x, env = {}) => { let text = String(x ?? ''); for (const [k,v] of Object.entries(env)) if (/(token|secret|password|api.?key)/i.test(k) && typeof v === 'string' && v.length >= 4) text = text.split(v).join('[redacted]'); return text.replace(/https?:\/\/\S+|Bearer\s+\S+|(?:token|secret|password|api[_-]?key)\s*[=:]\s*\S+|gh[pousr]_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{12,}/gi,'[redacted]').slice(0,500); };
export class WorkflowTrace {
 constructor(workflow, project, env = {}, incoming = '', state = null, parent = '') {
  const m=/^00-([0-9a-f]{32})-([0-9a-f]{16})-0[01]$/.exec(incoming || '');
  this.state=state || {workflow,project,env,traceId:m && !/^0+$/.test(m[1]) && !/^0+$/.test(m[2]) ? m[1]:hex(16),runId:hex(16),spans:[]};
  this.parent=parent || (m && !/^0+$/.test(m[2]) ? m[2]:'');
 }
 get traceparent(){return `00-${this.state.traceId}-${this.parent}-01`;}
 async span(name, operation) {
  const start=Date.now(),id=hex(8),s=this.state;let error='';
  const child=new WorkflowTrace(null,null,null,'',s,id);
  try{return await operation(child);}catch(e){error=safe(e.message || e, s.env);throw e;}finally{
   const a={run_id:s.runId,workflow:s.workflow,project:s.project,'git.sha':s.env.CF_VERSION_METADATA?.id || s.env.GIT_SHA || 'unknown','git.branch':s.env.GIT_BRANCH || 'unknown',machine:'cloudflare-worker','user.id':'anonymous',status:error?'error':'ok','error.message':error,duration_ms:Date.now()-start};
   s.spans.push({traceId:s.traceId,spanId:id,...(this.parent?{parentSpanId:this.parent}:{}),name,kind:1,startTimeUnixNano:String(start*1e6),endTimeUnixNano:String(Date.now()*1e6),attributes:Object.entries(a).map(([key,v])=>({key,value:typeof v==='number'?{doubleValue:v}:{stringValue:safe(v,s.env)}})),status:{code:error?2:1,message:error}});
  }
 }
 async flush(){
  const s=this.state,payload={resourceSpans:[{resource:{attributes:[{key:'service.name',value:{stringValue:s.project}}]},scopeSpans:[{scope:{name:'scout.workflows'},spans:s.spans}]}]};
  if(s.env.TRACE_SINK){try{await s.env.TRACE_SINK(payload);}catch{}return;}
  const endpoint=s.env.OTEL_EXPORTER_OTLP_ENDPOINT;
  if(endpoint){try{const r=await fetch(endpoint.replace(/\/$/,'')+'/v1/traces',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(payload)});if(r.ok)return;}catch{}}
  // Workers have no local filesystem. Retain sanitized OTLP in observability logs.
  console.log(JSON.stringify({telemetry_outbox:payload}));
 }
}
export async function workflow(name,project,env,incoming,fn){
 const t=new WorkflowTrace(name,project,env,incoming);
 try{return await t.span(name,fn);}finally{await t.flush();}
}
