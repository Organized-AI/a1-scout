import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';
import worker from '../src/index.js';
const fixture = n => JSON.parse(readFileSync(process.env.SCOUT_CONTRACTS_DIR ? join(process.env.SCOUT_CONTRACTS_DIR,n) : new URL('./contracts/'+n,import.meta.url),'utf8'));
test('shared handoff loads into the real A1 browser validator',()=>{
 const data=fixture('ram-scout-a1-macs.json'),ctx={window:{},localStorage:{getItem:()=>null,setItem(){},removeItem(){}},location:{hash:''},document:{head:{appendChild(){}},createElement:()=>({})},console};
 vm.runInNewContext(readFileSync(new URL('../public/ram-scout-macs.js',import.meta.url),'utf8'),ctx);
 ctx.window.RamScoutMacs.accept(data,'json');
 assert.deepEqual(Array.from(ctx.window.RamScoutMacs.list(),m=>m.id),data.macs.map(m=>m.id));
});
test('shared picks fixture exercises Worker serialization',async()=>{
 const f=fixture('a1-picks.json'),real=globalThis.fetch;
 globalThis.fetch=async u=>new Response(JSON.stringify(String(u).includes('/commits/')?f.commit:f.github));
 const DB={prepare(){const q={bind(){return q},async first(){return null},async all(){return {results:[]}},async run(){return {}}};return q}};
 try{const r=await worker.fetch(new Request('https://worker.invalid/api/picks/add',{method:'POST',headers:{authorization:'Bearer t'},body:JSON.stringify(f.request)}),{DB,SCOUT_TOKEN:'t'});const b=await r.json();for(const [k,v] of Object.entries(f.expected))assert.equal(b[k],v);}finally{globalThis.fetch=real;}
});
