import { execFile } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { fileURLToPath } from 'node:url';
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
export function filterHistory(raw,id='bjs-hkg') {
  const spec=routes[id], rows=[];
  let skipped=0;
  for(const line of raw.split('\n')){
    if(!line.trim()) continue;
    try {
      const {time,quotes}=JSON.parse(line);
      if(!stamp(time)||!Array.isArray(quotes)||!quotes.length) throw Error();
      const seen=new Set();
      const clean=quotes.filter(eligible).map(({flight,price,airline,origin,depart,arrive,destination=spec.defaultTo,next_day=false})=>{
        if(![flight,airline,origin,depart,arrive,destination].every(v=>typeof v==='string')
          || !/^[A-Z0-9]{2}\d{2,5}$/.test(flight) || seen.has(flight)
          || !Number.isSafeInteger(price) || price<=0 || !spec.depart.test(depart) || !clock.test(arrive)
          || !spec.from.test(origin) || !spec.to.test(destination) || typeof next_day!=='boolean'
          || !/^[\p{L}\d][\p{L}\d ·｜-]{0,31}$/u.test(airline)) throw Error();
        seen.add(flight);
        return {flight,price,airline,origin,depart,arrive,destination,next_day};
      }).sort((a,b)=>a.price-b.price || a.next_day-b.next_day || a.arrive.localeCompare(b.arrive));
      if(clean.length)rows.push({t:Date.parse(time),q:clean});
    } catch {skipped++}
  }
  return {rows:rows.sort((a,b)=>a.t-b.t),skipped};
}

// Calendar fares cover the whole day. Never mix them into flight-specific quotes.
export function calendarHistory(raw,id,day) {
  const [origin,destination]=id.toUpperCase().split('-').map(c=>c==='BJS'?'PEK':c);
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

function loadRoute(id){
  const day=routes[id].day;
  let direct=[];
  try{direct=calendarHistory(read('private/cathay/'+id+'-'+day+'.jsonl'),id,day)}catch{}
  return {...loadCtrip(id),direct};
}

function loadCtrip(id){
  const {dir}=routes[id];
  let result;
  try {result=filterHistory(read(dir+'history.jsonl'),id)}
  catch {return {rows:[],skipped:0,failed:true}}
  try {return {...result,failed:JSON.parse(read(dir+'state.json')).failures>0}}
  catch {return {...result,failed:true}}
}
function data(){
  return {at:Date.now(),routes:Object.fromEntries(Object.keys(routes).map(id=>[id,loadRoute(id)]))};
}

function hotelAPI(secret) {
  let busy=false, searches=[];
  return async (req,res)=>{
    res.setHeader('Content-Type','application/json; charset=utf-8');
    function error(status,message){
      res.writeHead(status);
      res.end(JSON.stringify({error:message}));
    }
    const supplied=Buffer.from(req.headers['x-hotel-key']||'');
    if(!secret||supplied.length!==secret.length||!timingSafeEqual(secret,supplied))
      return error(403,'请先用酒店管理链接授权');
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
      if(!['list','search','add','cancel','budget'].includes(payload.op))throw Error();
    }catch{return error(400,'请求格式无效')}
    const search=payload.op==='search';
    if(search){
      searches=searches.filter(t=>t>Date.now()-60000);
      if(busy||searches.length>=12)return error(429,'搜索较频繁，请稍后再试');
      searches.push(Date.now());
      busy=true;
    }
    const worker=execFile('/usr/bin/python3',['-I','hotels.py','--api'],
      {cwd:root,timeout:35000,maxBuffer:8*1024*1024},(err,out)=>{
        if(search)busy=false;
        if(err)return error(503,'暂时无法读取酒店数据，请稍后重试');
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
  const html=read('dashboard/index.html').replace('const dates=null;', 'const dates='+JSON.stringify(dates)+';');
  if(process.argv.includes('--snapshot')){
    const payload=JSON.stringify(data()).replaceAll('<','\\u003c');
    process.stdout.write(html.replace('const snapshot=null;', 'const snapshot='+payload+';'));
    return;
  }
  const hotelHtml=read('dashboard/hotels.html').replace('__CHECKIN__',dates['bjs-hkg']);
  const hotelSecret=read('.hotel-key').trim();
  if(!/^[a-f0-9]{48}$/.test(hotelSecret))throw Error('Check hotel key');
  const hotels=hotelAPI(Buffer.from(hotelSecret));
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
    const isAPI=suffix==='hotel-api'&&req.method==='POST';
    const isPage=(isData||suffix===''||suffix==='hotels')&&['GET','HEAD'].includes(req.method);
    if(!(isAPI||isPage)||path.length<route.length||!timingSafeEqual(path.subarray(0,route.length),route)){
      res.writeHead(404);res.end('Not found');return;
    }
    if(isAPI)return hotels(req,res);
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
