const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('okami_control/static/app.js', 'utf8');
const code = source.slice(source.indexOf('function rectPoints'),source.indexOf('function selectMode'));
function fixture(){const context={forbiddenDraft:[],forbiddenSelected:-1};vm.createContext(context);vm.runInContext(code,context);return context;}
const plain = x=>JSON.parse(JSON.stringify(x));
test('moving a zone retains its shape and dimensions',()=>{
  const c=fixture(),r=[[2,3],[12,3],[12,13],[2,13]];
  assert.deepEqual(plain(c.moveForbidden(r,[5,5],[8,3])),[[5,1],[15,1],[15,11],[5,11]]);
  assert.deepEqual(r,[[2,3],[12,3],[12,13],[2,13]]);
});
test('resizing preserves the opposite corner and a valid rectangle',()=>{
  const c=fixture(),r=[[2,3],[12,3],[12,13],[2,13]];
  assert.deepEqual(plain(c.resizeForbidden(r,0,[-2,-1])),[[-2,-1],[12,-1],[12,13],[-2,13]]);
  assert.equal(c.resizeForbidden(r,0,[11,12]),null);
  assert.deepEqual(plain(c.resizeForbidden(r,0,[15,17])),[[12,13],[15,13],[15,17],[12,17]]);
});
test('selected handles take precedence and topmost rectangle is selected',()=>{
  const c=fixture();c.forbiddenDraft=[[[0,0],[10,0],[10,10],[0,10]],[[5,5],[15,5],[15,15],[5,15]]];
  assert.deepEqual(plain(c.forbiddenHit([7,7],.1)),{index:1,corner:null});
  c.forbiddenSelected=0;
  assert.deepEqual(plain(c.forbiddenHit([10,10],1)),{index:0,corner:2});
  assert.equal(c.forbiddenHit([30,30],1),null);
});
test('unsupported polygons are never treated as editable rectangles',()=>{
  const c=fixture();c.forbiddenDraft=[[[0,0],[10,0],[9,10],[0,10]]];
  assert.equal(c.forbiddenRect(c.forbiddenDraft[0]),false);
  assert.equal(c.forbiddenHit([5,5],2),null);
});
