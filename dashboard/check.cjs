const {chromium}=require('playwright-core'),fs=require('fs'),assert=require('assert/strict');
const {pathToFileURL}=require('url');
const config=JSON.parse(fs.readFileSync('routes.local.json','utf8'));
const outbound=config['bjs-hkg'].date,inbound=config['hkg-bjs'].date;
const fmt=n=>'¥'+n.toLocaleString('en-US');
(async()=>{
 const b=await chromium.launch({headless:false,channel:'chrome',chromiumSandbox:true});
 try{
 const t=await b.newPage({locale:"zh-CN",isMobile:true,hasTouch:true}),errors=[];
 t.setDefaultTimeout(5000);
 t.on('pageerror',e=>errors.push(e.message));
 const base="http://127.0.0.1:"+(process.env.BOARD_TEST_PORT||18763)+"/",url=base+fs.readFileSync('.view-key','utf8').trim()+'/';
 for(const route of [base,base+'prices.json',base+'routes.json',url+'topic',url+'private/cathay/bjs-hkg-'+outbound+'.jsonl',url+'state.json',url+'../history.jsonl',url+'routes.local.json',url+'hkg-bjs-'+inbound.replaceAll('-','')+'/history.jsonl',url+'.git/config'])assert.equal((await t.request.get(route)).status(),404);
 const data=await (await t.request.get(url+'routes.json')).json();
 assert(!/ntfy|UO234|香港快运|notified_low/.test(JSON.stringify(data)));
 const legacy=await (await t.request.get(url+'prices.json')).json();
 assert.deepEqual(legacy.rows,data.routes['bjs-hkg'].rows);
 let reads=0;
 t.on('request',req=>{if(req.url()===url+'routes.json')reads++});
 await t.goto(url);
 const read=id=>t.locator('#'+id).innerText();
 for(const [id,day,prefix] of [['bjs-hkg',outbound,''],['hkg-bjs',inbound,'return-']]){
   const {rows}=data.routes[id],q=rows.at(-1).q,low=q[0],cx=q.find(f=>f.flight.startsWith('CX'));
   await t.locator('[data-route="'+id+'"]').click();
   await t.waitForSelector('.rank');
   assert.equal(await t.locator('.rank').count(),q.length);
   assert.equal(await t.locator('#filter').inputValue(),'');
   assert.equal(await read('allPrice'),fmt(low.price));
   assert.equal(await read('cxPrice'),cx?fmt(cx.price):'—');
   const calendar=data.routes[id].direct,offer=calendar.at(-1);
   if(offer?.price)assert((await read('directPrice')).includes(fmt(offer.price)));
   assert((await read('directNote')).includes('全天起价'));
   assert.equal(await read('gap'),cx?fmt(cx.price-low.price):'—');
   assert.equal(await t.locator('#singlePoint').isVisible(),rows.length===1);
   assert((await t.locator('.book').getAttribute('href')).includes(id+'?depdate='+day));
   for(const [w,h] of [[1320,940],[390,844],[320,640],[768,1024],[900,900],[1024,810],[375,812]]){
     await t.setViewportSize({width:w,height:h});
     await t.waitForTimeout(150);
     if([1320,390,320].includes(w))await t.screenshot({path:'dashboard-'+prefix+w+'.png',fullPage:true});
     assert(await t.evaluate(()=>document.body.scrollWidth<=innerWidth),'overflow '+id+' '+w);
   }
   console.log(id,rows.length,q.length,await read('allPrice'),await read('cxPrice'),await read('gap'));
   await t.locator('#graph').press('ArrowLeft');
   assert((await read('tip')).includes(low.flight));
   if(cx)assert((await read('tip')).includes(cx.flight));
   await t.locator('[data-flight="'+low.flight+'"]').click();
   assert.equal(await t.locator('#filter').inputValue(),low.flight);
   await t.locator('#filter').selectOption('cx');
   if(cx)assert((await read('price')).includes(cx.price.toLocaleString('en-US')));
   await t.locator('#sort').selectOption('depart');
   await t.locator('[data-days="1"]').click();
   await t.locator('[data-days="0"]').click();
   await t.locator('#sort').selectOption('price');
   const [file]=await Promise.all([t.waitForEvent('download'),t.locator('#export').click()]);
   assert(file.suggestedFilename().includes(day));
   const csv=fs.readFileSync(await file.path(),'utf8');
   assert.equal(csv.split('\n').length,1+calendar.filter(d=>d.amount).length+rows.reduce((s,r)=>s+r.q.length,0));
   assert(!csv.includes('UO234'));
 }
 await t.waitForFunction(()=>!document.querySelector('#refresh').disabled);
 assert.equal(reads,2);
 await t.locator('#sort').selectOption('depart');
 await t.locator('[data-days="7"]').click();
 await t.locator('[data-route="bjs-hkg"]').click();
 assert.equal(await t.locator('#filter').inputValue(),'cx');
 assert.equal(await t.locator('#sort').inputValue(),'price');
 await t.locator('[data-route="hkg-bjs"]').click();
 assert.equal(await t.locator('#sort').inputValue(),'depart');
 assert.equal(await t.locator('[data-days="7"]').getAttribute('aria-pressed'),'true');
 assert.equal(reads,2);
 await t.locator('#refresh').click();
 await t.waitForFunction(()=>!document.querySelector('#refresh').disabled);
 assert.equal(reads,3);
 await t.goto(pathToFileURL('snapshot.html').href+'#hkg-bjs');
 await t.waitForSelector('.rank');
 assert(await t.locator('#refresh').isHidden());
 assert((await t.title()).includes(inbound));
 await t.locator('[data-route="bjs-hkg"]').tap();
 assert((await t.title()).includes(outbound));
 // Synthetic samples only in browser memory. No production history is changed.
 const samples=data.routes['hkg-bjs'],last=samples.rows.at(-1);
 samples.direct=[0,12,24,36,60].map(h=>({start:last.t+h*3600000,at:last.t+h*3600000+30000,
   ...(h===24?{}:{currency:'HKD',amount:2000,price:1800,fxDate:'2030-04-01'})}));
 const nonCX=last.q.filter(o=>!o.flight.startsWith('CX'));
 const same=last.q.find(o=>o.flight.startsWith('CX'));
 const shifted=(hours,q=last.q)=>({t:last.t+hours*3600000,q});
 samples.rows=[last,shifted(12.25),shifted(24,nonCX),shifted(36),shifted(60,[same])];
 await t.route('**/routes.json',r=>r.fulfill({json:data}));
 await t.goto(url+'#hkg-bjs');
 await t.waitForSelector('.rank');
 assert.equal(await t.locator('[data-series="q"]').count(),1);
 assert.equal(await t.locator('[data-series="cx"]').count(),1);
 assert.equal(await t.locator('[data-dot="cx"]').count(),4);
 assert.equal(await read('gap'),'¥0');
 assert.equal(await read('directPrice'),'≈¥1,800');
 assert.equal(await t.locator('[data-dot="direct"]').count(),4);
 assert.equal(await t.locator('[data-series="direct"]').count(),1);
 assert((await read('directFlight')).includes('HKD'));
 await t.locator('#graph').press('ArrowLeft');
 await t.locator('#graph').press('ArrowLeft');
 await t.locator('#graph').press('ArrowLeft');
 assert((await read('tip')).includes('暂无'));
 await t.locator('#filter').selectOption('direct');
 assert.equal(await read('price'),'≈¥1,800');
 assert.equal(await read('count'),'4');
 assert.deepEqual(errors,[]);
 console.log('PASS');
 }finally{await b.close()}
})().catch(e=>{console.error(e.stack.replace(/[0-9a-f]{48}/g,'...'));process.exitCode=1})
