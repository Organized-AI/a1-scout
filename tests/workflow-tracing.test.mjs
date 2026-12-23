import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/index.js';
test('bench consider continues the W3C trace and keeps its own token',async()=>{
 const batches=[],DB={prepare(sql){const q={bind(){return q},async first(){return /^INSERT/.test(sql)?{id:1}:null},async run(){return {}},async all(){return {results:[]}}};return q},async batch(q){return Promise.all(q.map(x=>x.run()))}};
 const traceId='a'.repeat(32),parent='b'.repeat(16),token='consider-token';
 const hash=Buffer.from(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(token))).toString('hex');
 const env={DB,SCOUT_TOKEN:'fake',A1_CONSIDER_TOKENS:hash,TRACE_SINK:p=>batches.push(p)};
 const ask=t=>worker.fetch(new Request('https://worker.invalid/api/bench/consider',{method:'POST',headers:{authorization:`Bearer ${t}`,traceparent:`00-${traceId}-${parent}-01`},body:JSON.stringify({machine:{chip:'M4',variant:'Pro',memory_gb:48}})}),env);
 assert.equal((await ask('fake')).status,401);
 const res=await ask(token);assert.equal(res.status,200);assert.equal((await res.json()).measured,false);
 for(const b of batches){const s=b.resourceSpans[0].scopeSpans[0].spans;
  assert.deepEqual(s.map(x=>x.name),['consider','a1-scout.bench']);
  assert.ok(s.every(x=>x.traceId===traceId));assert.equal(s.at(-1).parentSpanId,parent);}
 assert.equal(batches.length,2);assert.ok(!JSON.stringify(batches).includes(token));
});
