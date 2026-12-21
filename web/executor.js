'use strict';
(() => {
 const $=id=>document.getElementById(id), prefix='/api/trinity-executor';
 let identity=null, csrf=null, state=null, plan=null, busy=false, loading=false, starting=null, classifications={};
 const text=(id,value)=>{$(id).textContent=value??'—';};
 const status=(id,value,kind='unknown')=>{text(id,value);$(id).setAttribute('data-state',kind);};
 const money=v=>Number.isSafeInteger(v)?new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format(v/100):'—';
 const show=v=>v===null||v===undefined?'Not observed':String(v);
 // Display translations only: raw API values and execution comparisons stay unchanged.
 const display=(v,labels)=>v===null||v===undefined?'Not observed':Object.prototype.hasOwnProperty.call(labels,v)?labels[v]:String(v);
 const taskLabel=v=>display(v,{prepare:'Ticket preparation',execute:'Order execution',cutoff:'Order cutoff',reconcile:'Trade reconciliation',maintenance:'Broker maintenance',backup:'Backup',verification:'Verification'});
 const reportLabel=v=>display(v,{STALE:'Status report outdated',NOT_OBSERVED:'Awaiting first report',OK:'Completed',FAILED:'Review required',LOCKED:'Not authorized'});
 const orderLabel=v=>display(v,{PREVIEW:'Pending execution',APPROVED:'Approved',CLAIMED:'Submission in progress',UNKNOWN:'Awaiting broker confirmation',ACK:'Accepted by broker',PARTIAL:'Partially filled',FILLED:'Filled',CANCEL_PENDING:'Cancellation pending',CANCELLED:'Cancelled',EXPIRED:'Expired',REJECTED:'Rejected',NOT_SENT:'Not sent'});
 const authorizationLabel=v=>display(v,{ABSENT:'Not configured',INVALID:'Needs review',PRESENT_UNREVIEWED:'Not approved for this release',REVIEWED_TEST_MODE:'Available; currently TEST',APPROVED:'LIVE approved',FIXTURE_APPROVED:'Test fixture only'});
 const reasonLabel=v=>display(v,{'Awaiting verified Dhan cash allocation':'Awaiting verified cash allocation','Awaiting actual portfolio funding':'Awaiting strategy funding','Verified eligible cash unavailable':'Eligible cash unverified','No allocated strategy cash available':'No allocated strategy cash','Insufficient eligible cash after fees/reservations':'Insufficient cash after charges and reservations','Insufficient eligible cash or configured allocation after reservations':'Insufficient eligible capital after reservations','Verified executable quote/instrument unavailable':'Verified price or instrument data unavailable','Verified executable quote unavailable':'Verified trading price unavailable','Verified sellable ownership or quote unavailable':'Sellable quantity or price unverified','No eligible strategy shares':'No eligible strategy holdings to sell','Outstanding SELL still committed':'Outstanding sell order','Slot, symbol or sector already committed':'Position or sector allocation limit reached','Verified sizing risk unavailable':'Position sizing not verified','Verified equity unavailable':'Strategy equity unverified','Invalid upper circuit or limit evidence':'Exchange price limits unverified','Already processed or committed this session':'Already processed or committed this session','No current ticket plan':'No current ticket plan','Ticket window closed, paused or settings changed':'Ticket window closed, paused or settings changed','Ticket window closed or settings changed':'Ticket window closed or settings changed','No current unsubmitted ticket':'No current unsubmitted ticket','Awaiting capital — no verified cash allocation; no orders':'Awaiting verified capital allocation; no orders','Paused; no new tickets':'Paused — no new tickets'});
 const routeLabel=v=>display(v,{direct:'Direct',bind:'Private IP',connect_proxy:'Proxy'});

 const stamp=v=>v?new Intl.DateTimeFormat('en-IN',{dateStyle:'medium',timeStyle:'medium',timeZone:'Asia/Kolkata'}).format(new Date(v))+' IST':'Not observed';
 function clear(id){$(id).replaceChildren();}
 function record(id,title,detail,action){const row=document.createElement('div');row.className='record';const col=document.createElement('div'),b=document.createElement('strong'),p=document.createElement('p');b.textContent=title;p.textContent=detail;col.append(b,p);row.append(col);if(action){const btn=document.createElement('button');btn.textContent=action.label;btn.disabled=busy;btn.addEventListener('click',action.run);row.append(btn);}$(id).append(row);}
 function rows(id,items,fn,empty){clear(id);if(!items||!items.length){record(id,empty,'');return;}items.forEach(fn);}
 function facts(data,id='ops'){clear(id);for(const [k,v] of Object.entries(data)){let a=document.createElement('dt'),b=document.createElement('dd');a.textContent=k;b.textContent=v;$(id).append(a,b);}}
 async function request(path,body,allowFailure=false){const opts={credentials:'same-origin',cache:'no-store',redirect:'error'};if(body!==undefined){opts.method='POST';opts.headers={'Content-Type':'application/json','X-Trinity-CSRF':csrf,'X-Trinity-Action':'executor-v1'};opts.body=JSON.stringify(body);}const res=await fetch(path,opts);if(!res.ok&&!(allowFailure&&(res.status===503||(allowFailure==='holdings'&&res.status===409))))throw Error(res.status===401||res.status===403?'Session unavailable. Sign in again.':res.status===409?'Conflict: refresh and verify current settings or holdings.':'Request unavailable ('+res.status+').');return res.json();}
 const expiryLabel=v=>v?new Intl.DateTimeFormat('en-IN',{day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true,timeZone:'Asia/Kolkata'}).format(new Date(v)).replace(/\b(am|pm)\b/gi,s=>s.toUpperCase())+' IST':'Not observed';
 function renderProfile(){
 const valid=state&&identity;
 const mode=valid?({ 'Manual Approval':'MANUAL',Automatic:'AUTO',Paused:'PAUSED'}[state.mode]||'—'):'—';
 const product=valid&&['CNC','MTF'].includes(state.product)?state.product:'—';
 const env=valid?(state.dry_run===true||state.live_enabled===false?'test':state.live_enabled===true&&state.dry_run===false?'live':'unknown'):'unknown';
 const label=env==='live'?'LIVE MODE':env==='test'?'TEST MODE':'Status unknown';
 text('identity',valid?identity.toUpperCase():'Private session unavailable');text('profileInitial',valid?identity[0].toUpperCase():'?');text('profileMenuInitial',valid?identity[0].toUpperCase():'?');
 text('profileMode',mode);text('profileProduct',product);text('profileExecution',valid&&mode!=='—'?state.mode:'—');text('profileFullProduct',product);
 text('release',label);$('release').setAttribute('data-state',env);$('profileTrigger').setAttribute('data-state',env);
 $('profileTrigger').setAttribute('aria-label',(valid?identity.toUpperCase():'Account')+' · '+label+' · '+mode+' · '+product+' · Account details');
 }
 function render(){const c=state.credential_status||{}, saved=c.saved||{};
 const masked=typeof c.client_id_masked==='string'&&/^\*\*\*\d{0,4}$/.test(c.client_id_masked)?c.client_id_masked:'—';
 text('dhanAccountId',masked);
 const credentialReady=masked!=='—'&&(saved.access_token||(saved.pin&&saved.totp_secret));
 text('credentialStatus',(credentialReady?'Saved':'Incomplete')+(state.route?.mode==='connect_proxy'?' · Proxy login '+(saved.proxy_username&&saved.proxy_password?'Saved':'Not saved'):''));
 text('tokenValidTill',expiryLabel(c.expiry_time));
 const routeNames={direct:'Direct',bind:'Private IP',connect_proxy:'Proxy'};
 text('routeStatus',state.route?(routeNames[state.route.mode]||show(state.route.mode))+' · '+show(state.route.expected_ip):'Not configured');const o=state.operations||{},obs=o.observation||{},run=o.runner||{},tg=o.telegram||{},a=plan.accounting||{};renderProfile();text('dhanBadge','Dhan '+(typeof c.client_id_masked==='string'&&/^\*\*\*\d{0,4}$/.test(c.client_id_masked)?c.client_id_masked:'—'));const connected=state.broker_connected??obs.connected;const connectionStatus=state.broker_status;text('connectionBadge',connected===true?'Last check connected':connected===false?'Last check failed':connectionStatus==='NOT_CONFIGURED'?'Not configured':'Not observed');$('connectionBadge').setAttribute('data-state',connected===true?'connected':connected===false?'failed':'unknown');$('test').disabled=!!state.dry_run;text('equity',money(plan.equity_paise??obs.funds?.equity_paise));
 const hasPlan=typeof plan.observed_at==='string'||!!plan.signal_date;
 // Saved plan values are observations, not a continuously refreshed broker balance.
 text('configuredCash',money(state.capital_paise??plan.allocated_capital_paise));text('capitalContext',hasPlan?'Last prepared: '+expiryLabel(plan.observed_at)+(plan.reason?' · '+reasonLabel(plan.reason):''):'Eligible budget is calculated during ticket preparation.');text('cash',Number.isSafeInteger(plan.eligible_buy_cash_paise)?money(plan.eligible_buy_cash_paise):'Awaiting plan');const brokerCash=plan.broker_cash_cap_paise??obs.funds?.eligible_broker_cash_paise;text('brokerCash',Number.isSafeInteger(brokerCash)?money(brokerCash):'Not recorded');text('ledgerCash',money(plan.strategy_ledger_cash_paise));
 const paired=tg.paired===true?'Paired':tg.paired===false?'Not paired':'Not verified',release=state.live_enabled===true&&!state.dry_run?'LIVE Mode':'TEST Mode';
 status('telegramBadge',paired,tg.paired===true?'good':'unknown');text('quoteProvider','Trinity');status('executionBadge',release,state.live_enabled===true&&!state.dry_run?'good':'locked');
 const tickets=Array.isArray(plan.tickets)?plan.tickets:[],valid=tickets.filter(t=>t.state==='PREVIEW'||t.state==='APPROVED'),buys=valid.filter(t=>t.side==='BUY'),sells=valid.filter(t=>t.side==='SELL');
 text('buyCount',hasPlan?String(buys.length):'—');text('sellCount',hasPlan?String(sells.length):'—');text('reservedCash',money(plan.reserved_buy_paise));text('previewAt',hasPlan?'Generated '+stamp(plan.observed_at):'No current ticket plan');
 const decision=(plan.reason?reasonLabel(plan.reason):'')||(!hasPlan?'No current ticket plan':!valid.length?'No executable tickets':state.dry_run?'Isolated TEST Mode':!state.live_enabled?'TEST Mode · No real orders':state.mode==='Manual Approval'&&valid.some(t=>t.state==='PREVIEW')?'Manual approval required':'Review current tickets');text('decision',decision);
 const health=o.health||{},connection=o.connection||{},checkLabel=connected===true?'Connected':connected===false?'Connection failed':'Not verified';
 const observedIP=connection.observed_egress,expectedIP=state.route?.expected_ip;
 const ipStatus=observedIP&&expectedIP?(observedIP!==expectedIP?'Mismatch':connection.egress_warning?'Review required':connected===true?'Matched':'Last observed match'):'Not verified';
 const lastOperation=run.job?taskLabel(run.job)+' · '+(run.state==='STALE'&&run.outcome==='RUNNING'?'Overdue':reportLabel(run.outcome)):'Not recorded';
 const report=health.readiness||'Not recorded';
 facts({'Broker Connection':checkLabel,'Last Broker Check':expiryLabel(obs.broker_checked_at),'Static IP':ipStatus,'Token Valid Until':expiryLabel(c.expiry_time),'Last Scheduled Job':lastOperation+(run.observed_at?' · '+expiryLabel(run.observed_at):''),'Daily Health Report':report+(health.observed_at?' · '+expiryLabel(health.observed_at):'')});
 const note=[];
 if(report.includes('REVIEW REQUIRED')){
   const issues=[['authentication','Authentication'],['identity','Account identity'],['master_ok','Instrument master'],['expiry_through_next_session','Token validity']].filter(([k])=>health[k]===false).map(([,label])=>label);
   if(health.broker_ip_registration_verified===false)issues.push('Dhan IP registration');
   note.push(issues.length?'Report checks requiring review: '+issues.join(', ')+'.':'Reason not recorded in the saved health report.');
   if(health.observed_at&&obs.broker_checked_at&&Date.parse(obs.broker_checked_at)>Date.parse(health.observed_at))note.push('A newer broker connection check is shown above.');
 }
 if(connection.broker_ip_registration_verified===false)note.push('Dhan IP registration mismatch. Verify in the Dhan portal.');
 else if(connected===true&&connection.broker_ip_registration_verified===null)note.push('Confirm IP registration in the Dhan portal; the API cannot verify it.');
 text('healthNote',note.join(' '));$('healthNote').hidden=note.length===0;
 const adjusted=Array.isArray(plan.adjustedSymbols)?plan.adjustedSymbols:[];text('feedAdvisory',adjusted.length?'Adjusted-price advisory: '+adjusted.join(', ')+' · Verified price data accepted':'');$('feedAdvisory').hidden=!adjusted.length;
 text('ticketSignal',show(plan.signal_date));text('ticketGenerated',stamp(plan.observed_at));text('ticketStatus',decision);text('ticketBudget',money(plan.eligible_buy_cash_paise));text('approvalMode',state.mode);text('approvalRelease',release);text('approvalRoute',routeLabel(state.route?.mode));
 const drawTicket=(id,t)=>record(id,`[${t.product||'CNC'}] ${t.side} ${t.symbol} × ${t.quantity}`,`${t.order_type==='MARKET'?'MARKET · Reference Price ₹'+show(t.reference_cmp):'LIMIT ₹'+show(t.limit_price)+' (+2%) · Reference Price ₹'+show(t.reference_cmp)} · ${orderLabel(t.state)} · Est. Charges ${money(t.fee_reserve_paise)}`,plan.actionable&&!plan.dry_run&&!state.dry_run&&t.state==='PREVIEW'?{label:'Approve',run:()=>act('/approve',{version:t.version})}:null);
 rows('ticketRows',tickets.filter(t=>t.side==='BUY'),t=>drawTicket('ticketRows',t),'No current buy tickets');rows('sellRows',tickets.filter(t=>t.side==='SELL'),t=>drawTicket('sellRows',t),'No current sell tickets');
 const blocked=(plan.recommendations||[]).filter(r=>r.quantity===0&&r.reason);
 rows('recommendationRows',blocked,r=>record('recommendationRows',r.symbol+' · Skipped','Reference Price '+(r.reference_cmp==null?'Not observed':'₹'+r.reference_cmp)+' · Budget '+money(r.effective_allocation_paise??r.intended_allocation_paise)+' · Qty 0 · '+reasonLabel(r.reason)),'No skipped stocks recorded');
 const blockedSymbols=new Set(blocked.map(r=>r.symbol));rows('reasons',Object.entries(plan.reasons||{}).filter(([k])=>!blockedSymbols.has(k)),r=>record('reasons',r[0],reasonLabel(r[1])),'No additional exceptions');
 const imported=a.import_confirmed===true?'Confirmed':a.import_confirmed===false?'Not confirmed':'Not observed';text('importBadge',imported);text('setupImport',imported);text('holdingObserved','Portfolio snapshot · '+stamp(obs.observed_at));text('historyJob',taskLabel(run.job));text('historyAt',stamp(run.observed_at));text('historyOutcome',reportLabel(run.outcome));text('historyPairing',paired);text('pendingAccounting',show(a.pending_count));text('provisionalFees',a.provisional_fee_symbols?.join(', ')||'—');text('historyImport',imported);const live=state.live_enabled===true&&!state.dry_run,available=state.live_available===true&&!state.dry_run;
 $('testModeButton').setAttribute('aria-pressed',String(!live));$('liveModeButton').setAttribute('aria-pressed',String(live));
 $('testModeButton').disabled=!live;$('liveModeButton').disabled=!available||live;
 if(!available||live)$('liveConfirmPanel').hidden=true;
 text('setupLock',state.dry_run?'Isolated TEST Mode · No broker contact.':live?'LIVE enabled — scheduled CNC execution authorized.':available?'TEST — no real orders. LIVE authorization available.':'TEST — no real orders. LIVE authorization required.');$('capital').placeholder=Number.isSafeInteger(state.capital_paise)?(state.capital_paise/100).toFixed(2)+' (unchanged)':'Unchanged';
 rows('orderRows',plan.orders,r=>record('orderRows',`[${r.product||'CNC'}] ${r.side} ${r.symbol} · ${orderLabel(r.state)}`,`${r.order_type==='MARKET'?'MARKET':'LIMIT ₹'+show(r.limit_price)} · Filled ${r.filled}/${r.quantity} · Remaining ${r.quantity-r.filled} · Cancellation: ${display(r.cancel_state,{NONE:'Not requested',NOT_REQUESTED:'Not requested',PENDING:'Pending',CANCELLED:'Cancelled'})} · ${r.reason||''}`),'No recorded orders');rows('holdingRows',obs.holdings,h=>record('holdingRows',`${h.symbol} · ${h.sector||'—'}`,`Strategy ${show(h.quantity)} · Personal ${show(h.personal_quantity)} · Cost Basis ${money(h.basis)} · ${h.action||'—'} ${h.active_ema?'EMA'+h.active_ema:''}`),obs.holdings===null||obs.holdings===undefined?'Holdings not observed':'No strategy holdings recorded');rows('personalRows',obs.personal_holdings,h=>record('personalRows',h.symbol,`Personal ${show(h.quantity)} · excluded from strategy`),obs.personal_holdings?'No recorded personal holdings':'Personal holdings not verified');rows('historyRows',obs.history,h=>record('historyRows',`${h.date} · ${h.type} ${h.symbol||''}`,`Qty ${show(h.quantity)} · Price ${money(h.price)} · Fees ${money(h.fees)} · Realized P&L ${money(h.realized)}`),obs.history?'No recorded trades':'History not observed');rows('deliveryRows',tg.deliveries,d=>record('deliveryRows',d.key,`${d.state} · ${stamp(d.updated)} · Attempts ${d.attempts}`),'No recorded deliveries');text('pairing',tg.paired===true?'Telegram paired':tg.paired===false?'Not paired':'Telegram pairing unverified');$('pause').textContent=state.mode==='Paused'?'Resume':'Pause';if(document.activeElement?.closest('form')===null){$('mode').value=state.mode;$('productMode').value=state.product||'CNC';}}
 async function load(){if(busy||loading)return;loading=true;try{const session=await request('/api/trinity-v2/auth/session');if(session.authenticated!==true||!['udit','aman'].includes(session.user)||!session.csrf)throw Error('Sign in to Trinity.');if(identity&&identity!==session.user)throw Error('Account changed. Reload the page.');identity=session.user;csrf=session.csrf;const [s,p]=await Promise.all([request(prefix+'/status'),request(prefix+'/plan')]);if(s.user!==identity||p.user!==identity)throw Error('Account mismatch.');state=s;plan=p;render();}catch(e){identity=csrf=state=plan=starting=null;classifications={};clear('startingRows');$('confirmHoldings').disabled=true;text('startingStatus','—');for(const id of ['ops','ticketRows','sellRows','orderRows','holdingRows','personalRows','historyRows','deliveryRows','reasons','recommendationRows'])clear(id);for(const id of ['equity','cash','brokerCash','ledgerCash','configuredCash','capitalContext','decision','previewAt','buyCount','sellCount','reservedCash','telegramBadge','quoteProvider','executionBadge','ticketSignal','ticketGenerated','ticketStatus','ticketBudget','approvalMode','approvalRelease','approvalRoute','importBadge','setupImport','holdingObserved','historyJob','historyAt','historyOutcome','historyPairing','pendingAccounting','provisionalFees','historyImport','setupLock','pairing','connection','dhanAccountId','credentialStatus','tokenValidTill','routeStatus'])text(id,'—');for(const id of ['clientId','token','pin','totp','proxyUser','proxyPassword','capital','expectedIp','localAddress','proxyUrl','routeMode'])$(id).value='';$('capital').placeholder='Unchanged';text('feedAdvisory','');$('feedAdvisory').hidden=true;text('healthNote','');$('healthNote').hidden=true;for(const id of ['telegramBadge','executionBadge'])$(id).setAttribute('data-state','unknown');renderProfile();text('dhanBadge','Dhan —');text('connectionBadge','Not observed');$('connectionBadge').setAttribute('data-state','unknown');$('testModeButton').disabled=true;$('liveModeButton').disabled=true;$('testModeButton').setAttribute('aria-pressed','false');$('liveModeButton').setAttribute('aria-pressed','false');$('liveConfirmPanel').hidden=true;text('release','Session unavailable');text('notice',e.message);}finally{loading=false;}}
 async function act(path,body){if(!csrf||busy||loading)return;busy=true;try{await request(prefix+path,body);text('notice','Saved. No order submitted.');}catch(e){text('notice',e.message);}finally{busy=false;await load();}}
 function selectTab(tab){$('profile').open=false;document.querySelectorAll('[data-tab]').forEach(b=>{const on=b.dataset.tab===tab;b.setAttribute('aria-selected',String(on));$(b.dataset.tab).hidden=!on;});$('executorContent').scrollTop=0;}
 document.querySelectorAll('[data-tab]').forEach(btn=>btn.onclick=()=>selectTab(btn.dataset.tab));
 $('openSetup').onclick=()=>selectTab('setup');
 $('testModeButton').onclick=()=>{if(state?.live_enabled===true&&!state.dry_run)return act('/execution-mode',{environment:'TEST'});};
 $('liveModeButton').onclick=()=>{if(state?.live_available===true&&!state.dry_run&&!state.live_enabled)$('liveConfirmPanel').hidden=false;};
 $('cancelLive').onclick=()=>{$('liveConfirmPanel').hidden=true;};
 $('confirmLive').onclick=()=>{if(state?.live_available===true&&!state.dry_run&&!state.live_enabled&&!$('liveConfirmPanel').hidden){$('liveConfirmPanel').hidden=true;return act('/execution-mode',{environment:'LIVE',confirmed:true});}};
 $('refresh').onclick=()=>{$('profile').open=false;return load();};$('profileClose').onclick=()=>{$('profile').open=false;$('profileTrigger').focus();};$('profileSetup').onclick=()=>{$('profile').open=false;selectTab('setup');};document.addEventListener('click',e=>{if($('profile').open&&!$('profile').contains(e.target))$('profile').open=false;});document.addEventListener('keydown',e=>{if(e.key==='Escape'&&$('profile').open){$('profile').open=false;$('profileTrigger').focus();}});document.addEventListener('visibilitychange',()=>{if(!document.hidden)load();});$('pause').onclick=()=>state&&act('/pause',{paused:state.mode!=='Paused'});
 $('preferences').onsubmit=e=>{e.preventDefault();const body={mode:$('mode').value,product:$('productMode').value||'CNC'};const v=$('capital').value.trim();if(v){if(!/^\d{1,12}(\.\d{1,2})?$/.test(v)){text('notice','Enter valid rupee capital.');return;}const [r,p='']=v.split('.');body.capital_paise=Number(r)*100+Number(p.padEnd(2,'0'));if(!Number.isSafeInteger(body.capital_paise)){text('notice','Capital out of range.');return;}}act('/setup',body);};
 $('credentials').onsubmit=async e=>{e.preventDefault();const credentials={client_id:$('clientId').value};for(const [id,k] of [['token','access_token'],['pin','pin'],['totp','totp_secret'],['proxyUser','proxy_username'],['proxyPassword','proxy_password']])if($(id).value)credentials[k]=$(id).value;const body={credentials};if($('routeMode').value)body.route={mode:$('routeMode').value,expected_ip:$('expectedIp').value.trim(),local_address:$('localAddress').value.trim()||null,proxy_url:$('proxyUrl').value.trim()||null};for(const id of ['clientId','token','pin','totp','proxyUser','proxyPassword'])$(id).value='';await act('/setup',body);};
 $('test').onclick=async()=>{if(!csrf||busy||loading)return;busy=true;try{const result=await request(prefix+'/test-dhan',{},true);if(result.user!==identity)throw Error('Account mismatch.');text('connection',`Connection check: ${result.connected?'Connected':'Not connected'}\nObserved IP: ${show(result.observed_egress)}\nExpected IP: ${show(result.intended_egress)}\nDhan IP registration: ${result.broker_ip_registration_verified===true?'Verified':result.broker_ip_registration_verified===false?'Not verified':'Not verified via API; check Dhan portal'}\nAccount identity: ${result.funds_identity_verified===true?'Verified':result.funds_identity_verified===false?'Not verified':'Not checked'}${result.reason?'\nReason: '+display(result.reason,{egress_mismatch:'Public IP does not match the configured route',account_identity_mismatch:'Dhan account does not match',broker_unavailable:'Dhan is unavailable'}):''}${result.broker_code?' · '+result.broker_code:''}`);}catch(e){text('connection',e.message);}finally{busy=false;await load();}};
 const holdingsReason=reason=>({
   position_book_not_flat:'Dhan has same-day trades or carried positions. Starting ownership cannot be confirmed yet. Review the separate broker books below. Manual strategy trades require ownership reconciliation before Executor can use them.',
   launch_already_recorded:'Starting ownership is already recorded. This is a read-only broker view. Manual strategy trades require ownership reconciliation. No quantities were changed.',
   route_or_credentials_unavailable:'Dhan route or credentials could not be verified. Use Test Dhan connection, then retry.',
   account_identity_mismatch:'Dhan returned an unexpected account identity. No holdings are shown.',
   broker_holdings_unavailable:'Dhan holdings could not be retrieved. Retry the broker check.',
   broker_positions_unavailable:'Dhan positions could not be retrieved. We cannot confirm ownership without this book.',
   broker_quantities_unverified:'Dhan returned incomplete or invalid quantity evidence. Confirmation is blocked.',
   actual_ledger_unavailable:'The existing Trinity portfolio could not be read. Check the portfolio and server health.',
   instrument_master_unavailable:'Instrument master integrity could not be verified. Ask the operator to check the managed master.',
   starting_quantities_unverified:'Broker holding quantities or instrument mappings could not be verified. Review before confirming.',
   holdings_changed:'Holdings changed. Fetch again before confirming.',
   classification_conflict:'Quantities must match actual Trinity trades and existing ownership. Review before confirming.',
   private_settings_unavailable:'Private account storage or configuration is unavailable. Retry or check server health.'
 })[reason]||'Holdings verification unavailable. Retry or check server health.';
 function displayBrokerBooks(result){
   const group=(title,items,format)=>{
     const h=document.createElement('h3');h.textContent=title;$('startingRows').append(h);
     if(!items.length){const p=document.createElement('p');p.textContent='No rows reported';$('startingRows').append(p);}
     for(const r of items){const p=document.createElement('p');p.textContent=format(r);$('startingRows').append(p);}
   };
   group('Dhan holdings (broker-reported)',result.broker_holdings,r=>r.symbol+' · Total '+show(r.quantity));
   group('Dhan positions (separate book)',result.broker_positions,r=>r.symbol+' · '+r.product+' · Net '+show(r.net_quantity)+' · Bought '+show(r.day_buy_quantity)+' · Sold '+show(r.day_sell_quantity));
 }
 $('fetchHoldings').onclick=async()=>{
   if(!csrf||busy||loading||state?.dry_run)return;
   busy=true;starting=null;classifications=Object.create(null);clear('startingRows');$('confirmHoldings').disabled=true;$('confirmHoldings').textContent='Confirm holdings';
   text('startingStatus','Checking Dhan holdings and positions…');
   try{
     const result=await request(prefix+'/starting-holdings/fetch',{},'holdings');
     if(result.user!==identity)throw Error('Account mismatch.');
     if(result.confirmation_allowed===false){
       if(Array.isArray(result.broker_holdings)&&Array.isArray(result.broker_positions))displayBrokerBooks(result);
       text('startingStatus',holdingsReason(result.reason));
       return;
     }
     if(result.confirmation_allowed!==true||!Array.isArray(result.rows)||!result.digest)throw Error('Holdings verification unavailable.');
     starting=result;
     for(const r of result.rows){
       const row=document.createElement('div'),label=document.createElement('label'),input=document.createElement('input');
       label.textContent=r.symbol+' · Total '+r.quantity+' · Strategy quantity (remaining Personal — Do Not Touch)';
       input.type='number';input.min='0';input.max=String(r.quantity);input.step='1';input.value=String(r.strategy_quantity);
       classifications[r.symbol]=input;label.append(input);row.append(label);$('startingRows').append(row);
     }
     text('startingStatus',result.empty?'No holdings or open positions at Dhan.':'Review strategy-owned quantities.');
     $('confirmHoldings').textContent=result.empty?'Confirm Empty Portfolio':'Confirm holdings';$('confirmHoldings').disabled=false;
   }catch(e){text('startingStatus',e.message);}finally{busy=false;}
 };
 $('confirmHoldings').onclick=async()=>{if(!csrf||busy||loading||!starting||state?.dry_run)return;busy=true;try{const strategy_quantities=Object.create(null);for(const r of starting.rows){const raw=classifications[r.symbol].value;const q=Number(raw);if(!/^\d+$/.test(raw)||!Number.isSafeInteger(q)||q<0||q>r.quantity)throw Error('Invalid strategy quantity.');strategy_quantities[r.symbol]=q;}const result=await request(prefix+'/starting-holdings/confirm',{digest:starting.digest,strategy_quantities,confirm_empty:starting.empty},'holdings');if(result.user!==identity)throw Error('Account mismatch.');if(result.confirmed!==true){starting=null;classifications={};clear('startingRows');$('confirmHoldings').disabled=true;throw Error(holdingsReason(result.reason));}text('startingStatus','Starting holdings confirmed. No orders submitted.');starting=null;classifications={};clear('startingRows');$('confirmHoldings').disabled=true;}catch(e){starting=null;classifications={};clear('startingRows');$('confirmHoldings').disabled=true;text('startingStatus',e.message);}finally{busy=false;await load();}};
 load();setInterval(()=>{if(!document.hidden)load();},30000);
})();
