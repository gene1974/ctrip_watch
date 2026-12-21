// Run in a scratch deployment with disposable keys and database only.
const {chromium}=require('playwright-core'),fs=require('fs'),assert=require('assert/strict');
(async()=>{
 assert(process.env.BOARD_TEST_PORT && process.env.BOARD_TEST_PORT!=='18763');
 assert(!fs.existsSync('topic'));
 const base='http://127.0.0.1:'+process.env.BOARD_TEST_PORT+'/'+fs.readFileSync('.view-key','utf8').trim()+'/';
 const secret=fs.readFileSync('.hotel-key','utf8').trim();
 const b=await chromium.launch({channel:'chrome',headless:false,chromiumSandbox:true});
 try{
  const page=await b.newPage({locale:'zh-CN',viewport:{width:390,height:844},isMobile:true,hasTouch:true}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(7000);
  const at=sel=>page.locator(sel),click=sel=>at(sel).first().click();
  const api=(obj,key=secret)=>page.request.post(base+'hotel-api',{data:obj,headers:{'X-Hotel-Key':key}});
  assert.equal((await api({op:'list'},'')).status(),403);
  assert.equal((await api({op:'budget',date: 'invalid',amount:100},'')).status(),403);
  assert.equal((await api({op:'add'},'f'.repeat(48))).status(),403);
  assert.equal((await page.request.post(base+'routes.json')).status(),404);
  assert.equal((await page.request.get(base+'hotel-api')).status(),404);
  assert.equal((await page.request.get(base+'private/hotels.sqlite')).status(),404);
  await page.goto(base);await click('#hotelLink');
  await at('#unlock').waitFor();
  assert(await at('#workspace').isHidden());
  await page.goto(base+'hotels#manage='+secret);
  await at('#finder').waitFor();
  assert(!page.url().includes(secret));
  assert.equal((await (await api({op:'list'})).json()).items.length,0);
  const shoot=async name=>{
   for(const w of [1320,390,320,768]){
    await page.setViewportSize({width:w,height:880});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.waitForTimeout(180);
    assert(await page.evaluate(()=>document.body.scrollWidth<=innerWidth),'overflow '+w+' '+name);
    if(w===1320||w===390){
      if(name==='search')await page.evaluate(()=>document.querySelector('.bar').scrollIntoView());
      await page.screenshot({path:name+'-'+w+'.png',fullPage:name!=='search'});
    }
   }
  };
  await shoot('empty');await page.setViewportSize({width:390,height:844});
  await click('#byDate');
  await at('#amount').fill('1500');
  await click('#budgetSave');
  await at('#dateCaps button').waitFor();
  assert((await at('#dateCaps').innerText()).includes('1,500.00'));
  await click('#search');
  await at('#hits .rowend button').first().waitFor({timeout:45000});
  assert(await at('#hits .rowend button').count()>=2);
  console.log('offers',await at('#hits .rowend button').count());
  await shoot('search');
  await page.setViewportSize({width:390,height:844});
  await click('#hits .rowend .primary');await page.waitForFunction(()=>document.querySelector('#count').textContent==='1');
  await click('#hits .card:has(.rowend .primary) .budgetBtn');
  await at('#amount').fill('1600.55');await click('#budgetSave');await page.waitForFunction(()=>document.querySelector('#count').textContent==='2');
  await page.reload();await at('#trend').waitFor();await shoot('compare');
  assert.equal(await at('#chart circle').count(),2);
  assert.equal(await at('#subscriptions .budgetBtn').filter({hasText:'日期预算'}).count(),1);
  const single=at('#subscriptions .budgetBtn').filter({hasText:'单独预算'});
  assert((await single.innerText()).includes('1,600.55'));
  await single.click();await click('#budgetClear');
  await page.waitForFunction(()=>document.querySelectorAll('#subscriptions .budgetBtn').length===2&&
    [...document.querySelectorAll('#subscriptions .budgetBtn')].every(b=>b.innerText.includes('日期预算')));
  await page.setViewportSize({width:390,height:844});
  await click('#byDate');
  await page.screenshot({path:'budget-390.png'});
  assert((await at('#budgetContext').innerText()).includes('2 条'));
  await at('#amount').fill('0');await click('#budgetSave');await at('#budgetError').waitFor();
  await at('#amount').fill('1450');await click('#budgetSave');
  await page.waitForFunction(()=>document.querySelector('#dateCaps').innerText.includes('1,450.00'));
  await click('#dateCaps button');await click('#budgetClear');
  await at('#dateCaps').waitFor({state:'hidden'});
  await click('#subscriptions .budgetBtn');
  await at('#amount').fill('1550');await click('#budgetSave');
  await single.waitFor();
  assert((await single.innerText()).includes('1,550.00'));
  await at('#chart').press('ArrowLeft');assert(await at('#tooltip').isVisible());
  await click('.stop');await click('#back');assert.equal(await at('.stop').count(),2);
  for(let i=1;i>=0;i--){
    await click('.stop');await click('#confirm');
    await page.waitForFunction(n=>document.querySelectorAll('.stop').length===n,i);
  }
  await page.reload();await at('#empty').waitFor();
  await click('#logout');await at('#unlock').waitFor();
  assert.deepEqual(errors,[]);
  console.log("hotel browser PASS");
 }finally{await b.close()}
})().catch(e=>{console.error(e.stack.replace(/[a-f0-9]{48}/ig,'...').slice(0,850));process.exitCode=1});
