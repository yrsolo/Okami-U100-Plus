const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('okami_control/static/app.js', 'utf8');
const code = source.slice(source.indexOf('async function waitPresetCommand'), source.indexOf('function diagnosticRow'));

function fixture(options = {}) {
  const sent = [], labels = {}, selected = [];
  const state = {connection:'connected', stale:false, robot_host:'robot', map:{map:{frame_id:'map'}},
    telemetry:{fan_raw:0}, diagnostics:{map_configuration:{forbidden_available:true, forbidden_points:[]}}, commands:[]};
  const preset = {name:'Kitchen', robot:'robot', frame:'map', fan:'strong', zones:[[[1,2],[12,13]],[[15,16],[25,26]]], forbidden:[[0,0],[5,0],[5,5],[0,5]]};
  const context = {state, presetBusy:false, zoneDraft:[], Date, JSON, Error,
    setTimeout: fn=>fn(), frameReady:()=>true, cancelEditing:()=>{}, renderControls:()=>{}, renderSettings:()=>{},
    renderSelection:()=>{}, renderPresets:()=>{}, draw:()=>{}, text:(key,value)=>{labels[key]=value;},
    selectMode: mode=>selected.push(mode),
    sendCommand:async(action,parameters)=>{sent.push(action); const record={id:String(sent.length),action,parameters,status:'queued'};state.commands.unshift(record);return record;},
    refresh:async()=>{const record=state.commands[0];record.status=options.reject===record.action?'unknown':'confirmed';if(record.status==='confirmed'){if(record.action==='fan')state.telemetry.fan_raw=1;if(record.action==='forbidden')state.diagnostics.map_configuration.forbidden_points=record.parameters.points;}if(options.changeFrame===record.action)state.map.map.frame_id='new-map';}
  };
  vm.createContext(context);vm.runInContext(code,context);
  return {context,state,preset,sent,labels,selected};
}

test('preset confirms power then forbidden zones and prepares area without starting cleaning', async()=>{
  const f=fixture();await f.context.applyPreset(f.preset);
  assert.deepEqual(f.sent,['fan','forbidden']);assert.deepEqual(f.selected,['zone']);
  assert.deepEqual(JSON.parse(JSON.stringify(f.context.zoneDraft)),f.preset.zones);
  assert.match(f.labels.presetStatus,/нажмите «Убрать выбранное»/);
});

test('uncertain power command stops the sequence without sending zones', async()=>{
  const f=fixture({reject:'fan'});await f.context.applyPreset(f.preset);
  assert.deepEqual(f.sent,['fan']);assert.deepEqual(f.selected,[]);assert.match(f.labels.presetStatus,/не полностью/);
});

test('a changed coordinate frame stops before replacing forbidden zones', async()=>{
  const f=fixture({changeFrame:'fan'});await f.context.applyPreset(f.preset);
  assert.deepEqual(f.sent,['fan']);assert.deepEqual(f.selected,[]);assert.match(f.labels.presetStatus,/Координаты карты изменились/);
});

test('an unconfirmed forbidden-zone update does not prepare a cleaning area', async()=>{
  const f=fixture({reject:'forbidden'});await f.context.applyPreset(f.preset);
  assert.deepEqual(f.sent,['fan','forbidden']);assert.deepEqual(f.selected,[]);assert.match(f.labels.presetStatus,/не полностью/);
});

test('unchanged settings do not generate commands', async()=>{
  const f=fixture();f.state.telemetry.fan_raw=1;f.state.diagnostics.map_configuration.forbidden_points=f.preset.forbidden;
  await f.context.applyPreset(f.preset);
  assert.deepEqual(f.sent,[]);assert.deepEqual(f.selected,['zone']);
});
