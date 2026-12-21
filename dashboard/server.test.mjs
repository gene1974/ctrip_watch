import test from 'node:test';
import assert from 'node:assert/strict';
import {filterHistory} from './server.mjs';
const offer={flight:'MU6073',price:1500,origin:'大兴',airline:'东方航空',depart:'08:15',arrive:'11:40'};
const row=(t,q=offer)=>JSON.stringify({time:'2030-04-01T'+t+':00+08:00',quotes:[q],privateField:'private'});
test('only valid and public fields survive',()=>{
 const a=filterHistory([row('12:30'),row('11:30'),'{',row('13:30',{...offer,price:0}),row('10:30',{...offer,depart:'12:00'})].join('\n'));
 assert.equal(a.skipped,3);
 assert.equal(a.rows.length,2);
 assert(a.rows[0].t<a.rows[1].t);
 assert(!JSON.stringify(a).includes('private'));
});
test('empty file',()=>assert.deepEqual(filterHistory(''),{rows:[],skipped:0}));
const inbound={...offer,origin:'香港T1',destination:'大兴',depart:'22:15',arrive:'01:35',next_day:true,price:1200,flight:'CZ5010'};
const batch=quotes=>JSON.stringify({time:'2030-04-01T14:42:01+08:00',quotes});
test('reverse route accepts evening and overnight flights and rejects wrong airports',()=>{
 const a=filterHistory([row('12:30',inbound),row('13:30'),row('14:00',{...inbound,destination:'香港'})].join('\n'),'hkg-bjs');
 assert.equal(a.skipped,2);
 assert.deepEqual(a.rows[0].q,[inbound]);
 assert.equal(filterHistory(row('12:30',inbound)).skipped,1);
 assert.equal(filterHistory(row('12:30')).rows[0].q[0].destination,'香港');
});
test('filter HK Express before ranking historical fares, including aliases',()=>{
 const cx={...inbound,flight:'CX392',airline:'国泰航空',price:2100};
 const excluded=[{...inbound,flight:'UO234',price:500},...['香港快運航空','香港快线','HK Express','Hong Kong-Express','香港快运'].map(airline=>({...cx,airline,price:500}))];
 const a=filterHistory(batch([cx,...excluded,inbound])+'\n'+batch(excluded),'hkg-bjs');
 assert.equal(a.rows.length,1);
 assert.deepEqual(a.rows[0].q,[inbound,cx]);
 assert.equal(filterHistory(batch([{...offer,flight:'UO12'},offer])).rows[0].q.length,1);
});

import {calendarHistory} from './server.mjs';
import cathay from '../cathay.cjs';
test('Cathay defaults for either Hong Kong endpoint and checks dates',()=>{
  const date='2030-04-01';
  for(const [id,from,to] of [['hkg-bjs','HKG','PEK'],['bjs-hkg','PEK','HKG'],['nrt-hkg','NRT','HKG']]){
    assert.deepEqual(cathay.itinerary(id,{[id]:{date}}),{from,to,date});
  }
  assert.equal(cathay.itinerary('pek-nrt',{}),null);
  assert.throws(()=>cathay.itinerary('hkg-pek',{'hkg-pek':{date:'2030-02-30'}}));
});
test('native amounts, dated ECB conversion, strict calendar isolation',()=>{
  const xml="<Cube time='2030-04-01'><Cube currency='CNY' rate='7.2'/><Cube currency='HKD' rate='8'/></Cube>";
  const start=Date.parse('2030-04-02');
  assert.deepEqual(cathay.convert(xml,'HKD',1000,start),{price:900,fxDate:'2030-04-01'});
  assert.throws(()=>cathay.convert(xml,'HKD',1000,start+8*86400000));
  assert.throws(()=>cathay.convert(xml,'USD',1000,start));
  const date='2030-04-04',r={start:100,at:101,from:'PEK',to:'HKG',date,currency:'CNY',amount:1000,other:'private'};
  const data=[r,{...r,from:'PKX'},{...r,date:'2030-04-05'},{...r,currency:'HKD',price:1000},{...r,amount:null}];
  assert.deepEqual(calendarHistory(data.map(x=>JSON.stringify(x)).join('\n'),'bjs-hkg',date),[
    {start:100,at:101,currency:'CNY',amount:1000,price:1000},{start:100,at:101,currency:'HKD',amount:1000},{start:100,at:101}
  ]);
});
