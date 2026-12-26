// Run only on the private scratch server with disposable keys and no notifications.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict'),fs=require('node:fs');
(async()=>{
  assert(process.env.BOARD_TEST_PORT && process.env.BOARD_TEST_PORT!=='18763' && !fs.existsSync('topic'));
  const url='http://127.0.0.1:'+process.env.BOARD_TEST_PORT+'/'+fs.readFileSync('.view-key','utf8').trim()+'/';
  const key=fs.readFileSync('.hotel-key','utf8').trim();
  const b=await chromium.launch({channel:'chrome',headless:false,chromiumSandbox:true});
  try{
    const p=await b.newPage({locale:'zh-CN',viewport:{width:390,height:844},isMobile:true,hasTouch:true});
    const errors=[];
    p.on('pageerror',e=>errors.push(e.name));
    const at=s=>p.locator(s),click=s=>at(s).click();
    p.setDefaultTimeout(7500);
    const date=new Date(Date.now()+25*86400000).toISOString().slice(0,10);
    const api=(data,secret=key)=>p.request.post(url+'flight-api',{data,headers:{'X-Hotel-Key':secret}});
    const payload={op:'add',src:'SHA',dst:'HKG',date,start:0,end:24,cadence:3};
    assert.equal((await api(payload,'')).status(),403);
    assert.equal((await api({op:'cancel',id:'bad'},'f'.repeat(48))).status(),403);
    assert.equal((await api({op:'list'})).status(),400);
    assert((await (await api({...payload,src:'../'})).json()).error);
    assert((await (await api({op:'cancel',id:'bjs-hkg'})).json()).error);
    assert.equal((await p.request.get(url+'private/flights/active.json')).status(),404);
    await p.goto(url);
    await at('.rank').first().waitFor();
    assert.equal(await at('#cities option[value="西安 XIY"]').count(),1);
    for(const [src,dst,hk,pair] of [['上海','HKG',true,'sha-hkg'],['BJS','上海',false,'bjs-sha'],['深圳 SZX','西安 XIY',false,'szx-xiy']]){
      await click('#addFlight');
      await at('#src').fill(src);await at('#dst').fill(dst);
      await at('#flyDay').fill(date);await at('#cadenceHours').selectOption('3');
      if(hk){
        await p.screenshot({path:'flight-form.png'});
        await at('#authKey').fill(key);
      }else assert(await at('#authBlock').isHidden());
      await click('#saveFlight');
      await at('#stopFlight').waitFor({timeout:43000}).catch(async()=>{throw Error('Add failed '+(await at('#flightError').textContent()))});
      await at('.rank').first().waitFor();
      assert.equal(await at('#tabs button').count(),3);
      assert.equal(await at('#fareKind').isHidden(),hk);
      assert.equal(await at('#compare').isVisible(),hk);
      assert((await at('#cadence').innerText()).includes('3 小时'));
      assert((await at('.book').getAttribute('href')).includes(pair));
      const d=await (await p.request.get(url+'routes.json')).json(),id=p.url().split('#')[1];
      assert.equal(d.routes[id].rows.length,1);
      assert.equal(d.extra[id].cadence,3);
      assert(!JSON.stringify(d).includes(key));
      if(hk)assert.match((await (await api(payload)).json()).error,/已订阅/);
      for(const width of [320,390,768,1320]){
        await p.setViewportSize({width,height:844});
        assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth));
        if(width===390)await p.screenshot({path:hk?'flight-hk.png':'flight-local.png'});
      }
      await p.reload();await at('#stopFlight').waitFor();
      assert.equal(await at('#tabs button[aria-pressed=true]').getAttribute('data-route'),id);
      await click('#stopFlight');await click('#backFlight');await click('#stopFlight');await click('#saveFlight');
      await p.waitForFunction(()=>document.querySelectorAll('#tabs button').length===2&&!document.querySelector('#content').hidden);
      const updated=await (await p.request.get(url+'routes.json')).json();
      assert(!updated.extra[id]);
      console.log(src,dst,'add, refresh and cancel OK');
      await p.setViewportSize({width:390,height:844});
    }
    assert.deepEqual(errors,[]);
  }finally{await b.close()}
})().catch(e=>{console.error(e.stack.replace(/[a-f0-9]{48}/ig,'...').slice(0,680));process.exitCode=1});
