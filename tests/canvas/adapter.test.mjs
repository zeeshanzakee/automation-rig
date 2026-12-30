import test from 'node:test';
import assert from 'node:assert/strict';
import {snapshot} from '../../monitoring/frontend/canvas/adapter.mjs';
const p={manifest:{id:'proj'},kpi:{available:false},backlog:[]};
const data={mode:'central',generated_at:'now',projects:[p],sessions:[{session_id:'private'}],agents:[]};
test('single-workspace filter excludes central records and usage',()=>{
 const result=snapshot(data,{usage_status:'available'},1,true);
 assert.equal(result.scope.kind,'workspace');
 assert.equal(result.views.usage,undefined);
 assert.equal(result.views.overview.metrics[0].value,null);
 assert.ok(!JSON.stringify(result).includes('private'));
 assert.throws(()=>snapshot({...data,projects:[p,p]},null,1,true));
});
test('long usage history keeps dated window and exact daily records',()=>{
 const daily=Array.from({length:55},(_,i)=>({day_utc:new Date(2026,0,i+1).toISOString().slice(0,10),overall:{attempts:i},agents:{Adam:{attempts:i}}}));
 const s=snapshot(data,{usage_status:'available',overall:{attempts:1485},daily},1);
 assert.equal(s.views.usage.charts[0].rows.length,40);
 assert.equal(s.views.usage.tables[0].rows.length,55);
 assert.equal(s.views.usage.tables[0].rows[0].input,null);
});
