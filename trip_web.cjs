/* Anonymous Trip.com web search when the public search tool is unavailable. */
const {chromium}=require('playwright-core');
const fs=require('node:fs');
const text=s=>s.replace(/\s+/g,' ').trim();
function verify(card,q,cityId){
  const url=new URL(card.href);
  if(url.origin!=='https://www.trip.com'||url.pathname.replace(/\/$/,'')!=='/hotels/detail')return;
  const v=url.searchParams,hotel=v.get('hotelId');
  if(!/^[1-9]\d{0,19}$/.test(hotel)||!card.name)return;
  const expected={cityId,checkIn:q.start,checkOut:q.end,crn:'1',adult:String(q.adults),children:String(q.kids.length),curr:'CNY'};
  for(const [k,x] of Object.entries(expected))if(!x||v.getAll(k).length!==1||v.get(k)!==x)return;
  if((v.get('ages')||'').split(/[|,]/).join(',')!==q.kids.join(','))return;
  const lines=card.lines.map(text);
  const totals=lines.filter(l=>/^Total \(incl\. taxes & fees\): CNY [\d,]+(?:\.\d{1,2})?$/.test(l));
  if(totals.length!==1||!lines.includes('Check Availability'))return;
  const price=Math.round(Number(totals[0].split(' ').pop().replaceAll(',',''))*100);
  if(!Number.isSafeInteger(price)||price<=0||price>1e12)return;
  const terms=lines.filter(l=>/^(Free cancellation|Breakfast included|Breakfast for 2 included)$/i.test(l));
  if(q.cancel&&!terms.some(l=>/free cancellation/i.test(l)))return;
  if(q.meal!=='any'&&!terms.some(l=>/breakfast/i.test(l)))return;
  if(q.meal==='two'&&!terms.some(l=>/breakfast for 2/i.test(l)))return;
  const params=new URLSearchParams({...expected,ages:q.kids.join(','),hotelid:hotel,locale:'en-US'});
  return {hotel,name:text(card.name),city:q.city,address:'',price,tax:null,terms,room:card.room||'',
    url:'https://www.trip.com/hotels/detail/?'+params,source:'web'};
}

async function search(p,q,page){
  // Start on the city list, then explicitly select the requested destination.
  const params=new URLSearchParams({city:'58',checkin:q.start,checkout:q.end,adult:q.adults,children:q.kids.length,
    crn:1,curr:'CNY',locale:'en-US'});
  if(q.kids.length)params.set('ages',q.kids.join(','));
  await p.goto('https://www.trip.com/hotels/list?'+params,{waitUntil:'domcontentloaded',timeout:15000});
  const field=p.getByPlaceholder('Where to?').first();
  await field.waitFor();
  await p.waitForTimeout(3900);
  await field.click();
  await field.fill(q.keyword||q.city);
  await p.waitForTimeout(2100);
  await field.press('ArrowDown');
  await field.press('Enter');
  await p.waitForTimeout(500);
  await p.getByRole('button',{name:'Search',exact:true}).first().click();
  await p.waitForURL(url=>url.searchParams.has('searchWord'));
  const dest=new URL(p.url()).searchParams,cityId=dest.get('cityId');
  if(!/^\d+$/.test(cityId)||dest.get('checkin')!==q.start||dest.get('checkout')!==q.end)throw Error('dates');
  const normalize=s=>s.toLowerCase().replace(/\s|市$/g,'');
  if(q.city==='香港'?cityId!=='58':!normalize(dest.get('cityName')||'').includes(normalize(q.city)))throw Error('city');
  if(q.keyword&&dest.get('searchType')==='CT')throw Error('keyword');
  const cards=p.locator('.list-item:visible');
  await cards.first().waitFor();
  for(const label of [q.cancel&&'Free cancellation',q.meal!=='any'&&'Breakfast included'].filter(Boolean)){
    await p.getByText(label,{exact:true}).first().click();
    await p.waitForTimeout(1250);
  }
  for(let i=1;i<page;i++){
    const prev=await cards.count();
    await cards.last().scrollIntoViewIfNeeded();
    await p.waitForTimeout(1700);
    if(await cards.count()<=prev)break;
  }
  await p.waitForTimeout(650);
  const raw=await cards.evaluateAll(ls=>ls.map(e=>{
    const a=e.querySelector('a.hotelName[href]');
    return {href:a?.href,name:a?.innerText,room:e.querySelector('.room-name')?.innerText,lines:e.innerText.split('\n')};
  }));
  const out=new Map();
  for(const card of raw.slice((page-1)*12,page*12)){
    if(!card.href)continue;
    const item=verify(card,q,cityId);
    if(item)out.set(item.hotel,item);
  }
  if(!out.size&&page===1)throw Error('no matching verified price');
  const count=(await p.locator('body').innerText()).match(/([\d,]+) properties found/i);
  return {web:[...out.values()],more:out.size>0&&Number(count?.[1].replaceAll(',',''))>page*12};
}
async function main(){
  const {q,page}=JSON.parse(fs.readFileSync(0,'utf8'));
  const browser=await chromium.launch({channel:'chrome',headless:false,chromiumSandbox:true});
  try{
    const p=await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1360,height:960}});
    p.setDefaultTimeout(8000);
    console.log("TRIP_WEB="+JSON.stringify(await search(p,q,page)));
  }finally{await browser.close()}
}
module.exports={verify,search};
if(require.main===module)main().catch(e=>{console.error(e.name,e.message.split('\n')[0].split('https')[0].slice(0,64));process.exitCode=1});
