/* Offline DOM contract checks; no browser, network or trading dependency. */
const assert=require('node:assert/strict'), fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.join(__dirname,'../web');
class El{
 constructor(){this.children=[];this.textContent='';this.value='';this.dataset={};this.handlers={};this.hidden=false;}
 replaceChildren(){this.children=[];this.textContent='';} append(...items){this.children.push(...items);} setAttribute(k,v){this[k]=v;}
 addEventListener(k,v){this.handlers[k]=v;} closest(){return null;}
 get allText(){return [this.textContent,...this.children.map(e=>e.allText)].join(' ');}
}
const nodes=Object.fromEntries([...fs.readFileSync(path.join(root,'index.html'),'utf8').matchAll(/id="([^"]+)"/g)].map(m=>[m[1],new El()]));
const tabs=['overview','tickets','holdings','history','setup'].map(tab=>Object.assign(new El(),{dataset:{tab}}));
let state={user:'udit',mode:'Manual Approval',dry:false,foreign:false};const calls=[];
const document={getElementById:id=>{assert.ok(nodes[id],id);return nodes[id];},createElement:()=>new El(),querySelectorAll:()=>tabs,activeElement:new El(),hidden:false};
async function fetch(url,opts){const body=opts.body?JSON.parse(opts.body):null;calls.push([url,body]);let data,status=200;
 if(url.endsWith('/auth/session'))data={authenticated:true,user:state.user,csrf:'test-csrf'};
 else if(url.endsWith('/status'))data={user:state.foreign?'aman':state.user,mode:state.mode,operations:{connection:{observed_egress:'1.1.1.1',route_mode:'connect_proxy'},health:{readiness:'REVIEW REQUIRED',observed_at:'2026-12-15T17:00:00+05:30'},runner:{state:'STALE'},observation:{funds:{equity_paise:300000000},holdings:[{symbol:'ABC',quantity:28,personal_quantity:2,sector:'<img src=x>'}],personal_holdings:[{symbol:'YESBANK',quantity:2}],history:[]},telegram:{paired:true,deliveries:[]}}};
 else if(url.endsWith('/plan'))data={user:state.user,actionable:true,dry_run:state.dry,tickets:[{side:'BUY',symbol:'ABC',quantity:5,limit_price:'100.05',order_type:'LIMIT',state:'PREVIEW',version:'a'.repeat(64)}],orders:[{side:'SELL',symbol:'ABC',quantity:28,filled:0,state:'ACK',order_type:'MARKET',cancel_state:'NONE'}]};
 else {assert.equal(opts.headers['X-Trinity-CSRF'],'test-csrf');assert.equal(opts.headers['X-Trinity-Action'],'executor-v1');data={user:state.user};if(url.endsWith('/pause'))state.mode=body.paused?'Paused':'Manual Approval';if(url.endsWith('/test-dhan')){status=503;data={...data,connected:false,reason:'egress_mismatch'};}}
 return {ok:status===200,status,json:async()=>data};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{vm.runInNewContext(fs.readFileSync(path.join(root,'executor.js'),'utf8'),{document,fetch,Intl,Number,Date,String,Error,JSON,Object,setInterval:()=>{}});await tick();assert.match(nodes.identity.textContent,/UDIT/);assert.match(nodes.ops.allText,/STALE/);assert.match(nodes.ops.allText,/1.1.1.1/);assert.match(nodes.ops.allText,/connect_proxy/);assert.match(nodes.ops.allText,/REVIEW REQUIRED/);assert.match(nodes.ticketRows.allText,/LIMIT.*\(\+2%\)/);assert.match(nodes.orderRows.allText,/MARKET.*Filled 0\/28/);assert.match(nodes.holdingRows.allText,/Strategy 28 · Personal 2/);assert.match(nodes.personalRows.allText,/YESBANK/);assert.match(nodes.holdingRows.allText,/<img src=x>/);const approve=nodes.ticketRows.children[0].children[1];assert.equal(approve.textContent,'Approve');await approve.handlers.click();await tick();assert.deepEqual(calls.find(c=>c[0].endsWith('/approve'))[1],{version:'a'.repeat(64)});state.dry=true;await nodes.refresh.onclick();assert.equal(nodes.ticketRows.children[0].children.length,1);await nodes.pause.onclick();assert.match(nodes.identity.textContent,/Paused/);assert.ok(!calls.some(c=>c[0].endsWith('/test-dhan')));await nodes.test.onclick();assert.match(nodes.connection.textContent,/egress_mismatch/);state.foreign=true;await nodes.refresh.onclick();assert.equal(nodes.identity.textContent,'Private session unavailable');assert.equal(nodes.holdingRows.allText,'');assert.ok(!calls.some(c=>c[0].endsWith('/orders')));console.log('UI DOM fixture PASS: private status, separate personal holdings, approval, pause, DRY RUN, explicit read-only check, foreign response denial');})().catch(e=>{console.error(e);process.exitCode=1});
