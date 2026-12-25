import { execFile } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import cathay from '../cathay.cjs';
import { resolve } from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
const read = p => readFileSync(resolve(root,p),'utf8');
const stamp = s => typeof s==='string' && /(?:Z|[+-]\d\d:\d\d)$/.test(s) && Number.isFinite(Date.parse(s));
const beijing=/^(大兴|首都)(T[0-9]+)?$/, hongKong=/^香港(T[0-9]+)?$/;
const clock=/^([01]\d|2[0-3]):[0-5]\d$/;
const routes={
  'bjs-hkg':{dir:'',from:beijing,to:hongKong,depart:/^(0[6-9]|1[01]):[0-5]\d$/,defaultTo:'香港'},
  'hkg-bjs':{from:hongKong,to:beijing,depart:clock}
};
// Old batches predate the exclusion in watch.py. Keep the raw logs intact.
function eligible({flight,airline}){
  return !/^UO/i.test(flight) && !/香港快[运運线線]|(?:HK|HONGKONG)EXPRESS/i.test(String(airline).replace(/[\s-]/g,''));
}
export function filterHistory(raw,id='bjs-hkg',spec=routes[id]) {
  const rows=[];
  let skipped=0;
  for(const line of raw.split('\n')){
    if(!line.trim()) continue;
    try {
      const {time,quotes}=JSON.parse(line);
      if(!stamp(time)||!Array.isArray(quotes)||!quotes.length) throw Error();
      const seen=new Set();
      const clean=quotes.filter(eligible).map(({flight,price,airline,origin,depart,arrive,destination=spec.defaultTo,next_day=false,previous_day=false})=>{
        if(![flight,airline,origin,depart,arrive,destination].every(v=>typeof v==='string')
          || !/^[A-Z0-9]{2}\d{2,5}$/.test(flight) || seen.has(flight)
          || !Number.isSafeInteger(price) || price<=0 || !spec.depart.test(depart) || !clock.test(arrive)
          || !spec.from.test(origin) || !spec.to.test(destination) || typeof next_day!=='boolean'||typeof previous_day!=='boolean'||(previous_day&&next_day)
          || !/^[\p{L}\d][\p{L}\d ·｜-]{0,31}$/u.test(airline)) throw Error();
        seen.add(flight);
        return {flight,price,airline,origin,depart,arrive,destination,next_day,...(previous_day?{previous_day}:{} )};
      }).sort((a,b)=>a.price-b.price || a.next_day-b.next_day || a.arrive.localeCompare(b.arrive));
      if(clean.length)rows.push({t:Date.parse(time),q:clean});
    } catch {skipped++}
  }
  return {rows:rows.sort((a,b)=>a.t-b.t),skipped};
}

// Calendar fares cover the whole day. Never mix them into flight-specific quotes.
export function calendarHistory(raw,id,day) {
  const {from:origin,to:destination}=cathay.itinerary(id,{[id]:{date:day}})||{};
  const rows=[];
  for(const line of raw.split('\n')){
    if(!line.trim())continue;
    try{
      const {from,to,date,start,at,currency,amount,price,fxDate}=JSON.parse(line);
      if(from!==origin||to!==destination||date!==day||!Number.isSafeInteger(start)
        ||!Number.isSafeInteger(at)||start<=0||at<start||at-start>300000||at>Date.now()+60000)continue;
      const r={start,at};
      if(typeof currency==='string' && /^[A-Z]{3}$/.test(currency)&&Number.isSafeInteger(amount)&&amount>0){
        Object.assign(r,{currency,amount});
        if(currency==='CNY')r.price=amount;
        else if(typeof fxDate==='string'&&/^\d{4}-\d\d-\d\d$/.test(fxDate)
          && Number.isSafeInteger(price)&&price>0&&at>=Date.parse(fxDate)&&at-Date.parse(fxDate)<8*86400000)
          Object.assign(r,{price,fxDate});
      }
      rows.push(r);
    }catch{}
  }
  return rows.sort((a,b)=>a.start-b.start);
}

function loadRoute(id,spec=routes[id]){
  const day=spec.day;
  let direct=[];
  if((spec.code||id).split('-').includes('hkg'))try{direct=calendarHistory(read('private/cathay/'+id+'-'+day+'.jsonl'),spec.code||id,day)}catch{}
  return {...loadCtrip(id,spec),direct};
}

function loadCtrip(id,spec){
  const {dir}=spec;
  let result;
  try {result=filterHistory(read(dir+'history.jsonl'),id,spec)}
  catch {return {rows:[],skipped:0,failed:true}}
  try {return {...result,failed:JSON.parse(read(dir+'state.json')).failures>0}}
  catch {return {...result,failed:true}}
}
const cities=Object.assign({},...Object.values(JSON.parse(read('cities.json'))));
const airport=/^[\p{L}\d ·_-]{1,28}$/u;
function data(){
  const results=Object.fromEntries(Object.keys(routes).map(id=>[id,loadRoute(id)])),extra={};
  let active={};
  try{active=JSON.parse(read('private/flights/active.json'))}
  catch(e){if(e.code!=='ENOENT')throw e}
  for(const [id,r] of Object.entries(active)){
    const {src,dst,date,start,end,cadence,endAt,domestic,due}=r;
    if(!/^[a-f0-9]{20}$/.test(id)||!Object.hasOwn(cities,src)||!Object.hasOwn(cities,dst)
      ||!/^\d{4}-\d\d-\d\d$/.test(date)||![start,end,cadence,endAt,due].every(Number.isSafeInteger)
      ||start<0||start>=end||end>24||![1,3,6,12,24].includes(cadence)||typeof domestic!=='boolean')continue;
    const depart={test:t=>clock.test(t)&&+t.slice(0,2)>=start&&+t.slice(0,2)<end};
    const code=(src+'-'+dst).toLowerCase();
    results[id]=loadRoute(id,{day:date,dir:'private/flights/'+id+'/',code,from:airport,to:airport,depart});
    extra[id]={src,dst,date,start,end,cadence,endAt,domestic,due};
  }
  return {at:Date.now(),routes:results,extra};
}

function managementAPI(secret,flight=false) {
  let busy=false, searches=[];
  return async (req,res)=>{
    res.setHeader('Content-Type','application/json; charset=utf-8');
    function error(status,message){
      res.writeHead(status);
      res.end(JSON.stringify({error:message}));
    }
    const supplied=Buffer.from(req.headers['x-hotel-key']||'');
    if(!secret||supplied.length!==secret.length||!timingSafeEqual(secret,supplied))
      return error(403,'请先用管理链接授权');
    if(!/^application\/json(?:;|$)/i.test(req.headers['content-type']||'') ||
        ![undefined,'same-origin','none'].includes(req.headers['sec-fetch-site']))
      return error(403,'请求来源或格式无效');
    let raw='', payload;
    try {
      req.setEncoding('utf8');
      for await(const chunk of req){
        raw+=chunk;
        if(raw.length>4096)return error(413,'请求过长');
      }
      payload=JSON.parse(raw);
      if(!(flight?['add','cancel']:['list','search','add','cancel','budget']).includes(payload.op))throw Error();
    }catch{return error(400,'请求格式无效')}
    const search=payload.op==='search'||(flight&&payload.op==='add');
    if(search){
      searches=searches.filter(t=>t>Date.now()-60000);
      if(busy||searches.length>=12)return error(429,'搜索较频繁，请稍后再试');
      searches.push(Date.now());
      busy=true;
    }
    const worker=execFile(flight?resolve(root,'.venv/bin/python'):'/usr/bin/python3',
      flight?['flights.py','--api']:['-I','hotels.py','--api'],
      {cwd:root,timeout:38000,maxBuffer:8*1024*1024},(err,out)=>{
        if(search)busy=false;
        if(err)return error(503,'暂时无法读取数据，请稍后重试');
        res.end(out);
      });
    worker.stdin.on('error',()=>{});
    worker.stdin.end(JSON.stringify(payload));
  };
}

function main(){
  if(process.argv.includes('--init') || process.argv.includes('--init-hotels')){
    const files=process.argv.includes('--init-hotels')?['.hotel-key']:['.view-key','.hotel-key'];
    for(const name of files){
      try{writeFileSync(resolve(root,name),randomBytes(24).toString('hex')+'\n',{flag:'wx',mode:0o600})}
      catch(e){if(e.code!=='EEXIST')throw e}
    }
    return;
  }
  const config=JSON.parse(read('routes.local.json'));
  const dates={};
  for(const id of Object.keys(routes)){
    const date=config[id].date;
    if(typeof date!=='string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)
        || new Date(date).toISOString().slice(0,10)!==date)throw Error('Invalid route date');
    routes[id].day=dates[id]=date;
  }
  routes['hkg-bjs'].dir='hkg-bjs-'+dates['hkg-bjs'].replaceAll('-','')+'/';
  const html=read('dashboard/index.html').replace('const cities=null;', 'const cities='+JSON.stringify(cities)+';').replace('const dates=null;', 'const dates='+JSON.stringify(dates)+';');
  if(process.argv.includes('--snapshot')){
    const payload=JSON.stringify(data()).replaceAll('<','\\u003c');
    process.stdout.write(html.replace('const snapshot=null;', 'const snapshot='+payload+';'));
    return;
  }
  const hotelHtml=read('dashboard/hotels.html').replace('__CHECKIN__',dates['bjs-hkg']);
  const hotelSecret=read('.hotel-key').trim();
  if(!/^[a-f0-9]{48}$/.test(hotelSecret))throw Error('Check hotel key');
  const hotels=managementAPI(Buffer.from(hotelSecret)),flights=managementAPI(Buffer.from(hotelSecret),true);
  const key=read('.view-key').trim();
  if(!/^[a-f0-9]{48}$/.test(key))throw Error('Check key');
  const route=Buffer.from('/'+key+'/');
  const server=createServer((req,res)=>{
    res.setHeader('Cache-Control','private, no-store');
    res.setHeader('Referrer-Policy','no-referrer');
    res.setHeader('X-Robots-Tag','noindex, nofollow');
    res.setHeader('X-Content-Type-Options','nosniff');
    res.setHeader('Content-Security-Policy',"default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
    const path=Buffer.from(req.url);
    const suffix=req.url.slice(route.length);
    const legacy=suffix==='prices.json';
    const isData=legacy||suffix==='routes.json';
    const isAPI=['hotel-api','flight-api'].includes(suffix)&&req.method==='POST';
    const isPage=(isData||suffix===''||suffix==='hotels')&&['GET','HEAD'].includes(req.method);
    if(!(isAPI||isPage)||path.length<route.length||!timingSafeEqual(path.subarray(0,route.length),route)){
      res.writeHead(404);res.end('Not found');return;
    }
    if(isAPI)return (suffix==='flight-api'?flights:hotels)(req,res);
    try {
      const body=isData?JSON.stringify(legacy?{...loadRoute("bjs-hkg"),at:Date.now()}:data())
        :suffix==='hotels'?hotelHtml:html;
      res.setHeader('Content-Type',(isData?'application/json':'text/html')+'; charset=utf-8');
      res.end(body);
    } catch {res.writeHead(503);res.end('Data unavailable')}
  });
  server.requestTimeout=10000;
  server.headersTimeout=8000;
  server.maxConnections=64;
  server.listen(Number(process.env.BOARD_PORT||18763),'127.0.0.1');
}
if(process.argv[1] && resolve(process.argv[1])===fileURLToPath(import.meta.url))main();
