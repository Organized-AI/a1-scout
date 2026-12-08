import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../src/index.js';
test('bench receiver continues W3C trace and reports missing workflows honestly',async()=>{
 const batches=[],DB={prepare(){const q={bind(){return q},async first(){return null},async run(){return {}},async all(){return {results:[]}}};return q},async batch(q){return Promise.all(q.map(x=>x.run()))}};
 const traceId='a'.repeat(32),parent='b'.repeat(16);
 const res=await worker.fetch(new Request('https://worker.invalid/api/bench/consider',{method:'POST',headers:{authorization:'Bearer fake',traceparent:`00-${traceId}-${parent}-01`},body:JSON.stringify({machine:{chip:'M4 Pro',memory_gb:48}})}),{DB,SCOUT_TOKEN:'fake',TRACE_SINK:p=>batches.push(p)});
 assert.equal((await res.json()).fit,'unknown');const s=batches[0].resourceSpans[0].scopeSpans[0].spans;
 assert.deepEqual(s.map(x=>x.name),['validate payload','simulate workflows','verdict','a1-scout.bench']);
 assert.ok(s.every(x=>x.traceId===traceId));assert.equal(s.at(-1).parentSpanId,parent);
});
