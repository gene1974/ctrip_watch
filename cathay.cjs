const home = 'https://www.cathaypacific.com/cx/en_HK.html';
const booking = 'https://www.cathaypacific.com/cx/en_HK/book-a-trip.handler.html';

async function calendar(page, from, to, date, url) {
  const when = new Date(date + 'T00:00Z');
  const label = when.toLocaleDateString('en-US', {dateStyle:'full', timeZone:'UTC'});
  const display = when.toLocaleDateString('en-GB', {day:'2-digit',month:'short',year:'numeric', timeZone:'UTC'});
  const text = s => page.getByText(s,{exact:true}).filter({visible:true}).first();
  const fields = page.locator('input[id^="bookTripPanel-inputValue-"]:visible');
  const pause = n => page.waitForTimeout(n);
  const dismiss=page.locator('.signin-popup-Lg__close:visible').first();
  await page.addLocatorHandler(dismiss,async()=>dismiss.click());
  await page.goto(url, {waitUntil:'domcontentloaded', timeout:30000});
  await fields.first().waitFor();
  // The initial location lookup can replace the origin after the form mounts.
  await pause(11500);
  const overlay=page.locator('.bookTripPanel__odInputFieldSmall:visible').first();
  if(await overlay.count()) await overlay.click();
  else await fields.first().click();
  await pause(400);
  for(const [i,code] of [from,to].entries()){
    const f=fields.nth(i);
    await f.fill('');
    await f.pressSequentially(code,{delay:120});
    await page.locator('[role=option]:visible').filter({hasText:'('+code+')'}).first().click();
    await pause(1450);
  }
  const airports=await fields.evaluateAll(ls=>ls.map(e=>e.value));
  if(![from,to].every((c,i)=>airports[i]?.endsWith('('+c+')')))throw Error('airports');
  await text('Return').click();
  await text('One way').click();
  await text('Economy, 1 Adult').waitFor();
  await page.locator('button[aria-label=Calendar]').first().click();
  const target=page.locator('[aria-label="'+label+'"]:visible').first();
  await page.locator('.c-calendar__cell-button:visible').first().waitFor();
  await pause(4000);
  for(let i=0;i<12 && !(await target.count());i++){
    const next=page.locator('button.c-calendar__next:visible');
    if(!await next.count())break;
    await next.press('Enter');
    await pause(1900);
  }
  const field=target.locator('.dayPicker__day__priceValue');
  await field.waitFor({timeout:17000});
  const amount=Number((await field.innerText()).replaceAll(',',''));
  if(!Number.isSafeInteger(amount)||amount<=0)throw Error('amount');
  await target.press('Enter');
  await pause(800);
  const body=await page.locator('body').innerText();
  const match=body.match(/Price per passenger from\s*([A-Z]{3})\s*([\d,]+)/);
  if(!match||Number(match[2].replaceAll(',',''))!==amount)throw Error('currency');
  if(!body.includes(display) || !/Trip type\s+One way/.test(body))throw Error('date');
  return {date,from,to,currency:match[1],amount};
}

const fs=require('node:fs');
const {execFileSync}=require('node:child_process');

function itinerary(id, config) {
  if(!/^[a-z]{3}-[a-z]{3}$/.test(id)) throw Error('route');
  const codes=id.toUpperCase().split('-');
  if(!codes.includes('HKG'))return null;
  const date=config[id]?.date;
  if(!/^\d{4}-\d\d-\d\d$/.test(date)||new Date(date).toISOString().slice(0,10)!==date)throw Error('date');
  const primary={BJS:'PEK',SHA:'PVG',CTU:'TFU',TYO:'NRT',OSA:'KIX',SEL:'ICN',LON:'LHR',NYC:'JFK',PAR:'CDG',ROM:'FCO',MIL:'MXP',SPK:'CTS',JKT:'CGK',MOW:'SVO',CHI:'ORD',YTO:'YYZ',YMQ:'YUL',WAS:'IAD',SIA:'XIY'};
  const [from,to]=codes.map(c=>primary[c]||c);
  return {from,to,date};
}

function convert(xml,currency,amount,now=Date.now()){
  const fxDate=xml.match(/time=['"](\d{4}-\d\d-\d\d)['"]/)?.[1];
  const age=now-Date.parse(fxDate);
  if(!(age>=0 && age<8*86400000))throw Error('stale');
  const rate=c=>c==='EUR'?1:Number(xml.match(new RegExp("currency=['\"]"+c+"['\"]\\s+rate=['\"]([0-9.]+)"))?.[1]);
  const price=Math.round(amount*rate('CNY')/rate(currency));
  if(!Number.isSafeInteger(price)||price<=0)throw Error('rate');
  return {price,fxDate};
}

async function main(){
  const {chromium}=require('playwright-core');
  process.umask(0o077);
  const id=process.argv[2],dynamic=/^[a-f0-9]{20}$/.test(id);
  const config=JSON.parse(fs.readFileSync(dynamic?'private/flights/active.json':'routes.local.json','utf8'));
  if(!Object.hasOwn(config,id))return;
  const code=dynamic?(config[id].src+'-'+config[id].dst).toLowerCase():id;
  const trip=itinerary(code,{[code]:config[id]});
  if(!trip||trip.date<new Date(Date.now()+28800000).toISOString().slice(0,10))return;
  const {from,to,date}=trip, start=Date.now();
  const file='private/cathay/'+id+'-'+date+'.jsonl';
  fs.mkdirSync('private/cathay',{recursive:true});
  let result;
  try {
    const browser=await chromium.launch({headless:false,channel:'chrome',chromiumSandbox:true});
    try{
      for(const url of [home, booking]){
        const page=await browser.newPage({locale:'en-HK',timezoneId:'Asia/Shanghai',viewport:{width:1360,height:900}});
        page.setDefaultTimeout(12500);
        try{
          result=await calendar(page,from,to,date,url);
          break;
        } catch(e) {
          if(url===booking)throw e;
          console.warn('No calendar quote on home page, checking booking form');
        } finally {await page.close()}
      }
    } finally {await browser.close()}
  } catch(e){
    console.error('Calendar unavailable',e.name);
    process.exitCode=1;
  }
  const row={start,at:Date.now(),...trip};
  if(result && /^[A-Z]{3}$/.test(result.currency)){
    const {currency,amount}=result;
    Object.assign(row,{currency,amount});
    if(currency==='CNY') row.price=amount;
    else try{
      const xml=execFileSync('curl',['-fsS','--max-time','15','https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'],{encoding:'utf8'});
      Object.assign(row,convert(xml,currency,amount));
    }catch{console.warn('No fresh ECB rate, keeping native currency only')}
  }
  fs.appendFileSync(file,JSON.stringify(row)+'\n');
  console.log(row.currency||'unavailable',row.amount||'-',row.price||'-');
}
module.exports={itinerary,convert};
if(require.main===module)main().catch(e=>{console.error(e.name);process.exitCode=1});
