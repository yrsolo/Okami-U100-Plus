'use strict';
const $ = id => document.getElementById(id);
const statusNames = {Standby:'Ожидает задачу',Pause:'На паузе',AutoClean:'Убирает',BackCharging:'Возвращается на базу',PileCharging:'На базе',DirCharging:'Заряжается',Hibernating:'Спящий режим',Malfunction:'Нужна помощь',SpotClean:'Точечная уборка',PlanningRect:'Уборка области',SelectClean:'Уборка комнат',PlanningLocation:'Переходит к точке',DirectionControl:'Ручное управление',LocationAlarm:'Нужна помощь',Unknown:'Состояние неизвестно'};
const fanNames = {0:'Обычное',1:'Высокое',2:'Тихое',10:'Пауза',11:'—'};
const waterNames = {0:'Средняя',1:'Высокая',2:'Низкая',3:'Максимальная',10:'Пауза',11:'—'};
let token = '', state = null, renderedVersion = null, image = null, zoom = 1, rotation = 0, pan = {x:0,y:0}, dragging = null;
let selectedTab = 'classic', deepLoadedUrl = null;
let commandSending = false, localCommand = null;
let navigation = null, navigationSignature = null, showPath = true, showCoverage = true, follow = false, coverageImage = null;
const actionNames = {clean:'Уборка',pause:'Пауза',dock:'На базу'};
const commandStatuses = {pending:'Отправляем',sending:'Отправляем',queued:'Ожидаем состояние',confirmed:'Состояние подтверждено',rejected:'Команда отклонена',unknown:'Результат неизвестен'};
const canvas = $('mapCanvas'), viewport = $('mapViewport'), context = canvas.getContext('2d');
const text = (id,value) => { $(id).textContent = value; };
const timeOf = at => new Date(at*1000).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
const ageOf = at => { if(!at) return '—'; const seconds=Math.max(0,Math.floor(Date.now()/1000-at)); return seconds<3?'Только что':seconds<60?`${seconds} сек. назад`:seconds<3600?`${Math.floor(seconds/60)} мин. назад`:`${Math.floor(seconds/3600)} ч. назад`; };
const duration = value => { if(!Number.isFinite(value)) return '—'; const m=Math.floor(value/60); return m>=60?`${Math.floor(m/60)} ч ${m%60} мин`:`${m} мин`; };
function toast(message){text('toast',message);$('toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').hidden=true,5500);}
async function api(path, value){const options=value===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Okami-Token':token},body:JSON.stringify(value)};const response=await fetch(path,options);const result=await response.json();if(!response.ok){const error=new Error(result.error||'Запрос не выполнен');error.status=response.status;throw error;}return result;}
function render(value){
 state=value; const wireConnected=value.connection==='connected',connected=wireConnected&&!value.stale, connecting=value.connection==='connecting';
 $('connectionBadge').className='badge'+(connected?' online':value.connection==='error'?' error':'');
 $('connectionBadge').lastElementChild.textContent=connected?'На связи':wireConnected?'Данные устарели':connecting?'Подключаемся':value.connection==='error'?'Нет связи':'Отключён';
 text('connectButton',wireConnected?'Отключить':connecting?'Подключение…':'Подключиться');$('connectButton').disabled=connecting;
 const telemetry=value.telemetry, available=telemetry&&telemetry.available&&telemetry.initialized;
 text('robotOnline',connected?'Подключён':'Нет связи');$('robotOnline').className='tiny-status'+(connected?' online':'');
 text('robotState',available?(statusNames[telemetry.work_status]||'Состояние неизвестно'):connecting?'Ожидаем подключение':'Нет данных о состоянии');
 text('robotStateSub',available?(value.stale?'Последнее известное состояние':telemetry.work_status==='PileCharging'?'Робот находится на зарядной базе':'Состояние получено от робота'):'Подключитесь, чтобы получить данные');
 const battery=available?telemetry.battery_percent:null;
 $('batteryValue').replaceChildren(document.createTextNode(battery===null?'—':String(battery)),Object.assign(document.createElement('small'),{textContent:'%'}));
 $('batteryFill').style.width=(battery===null?0:Math.min(100,Math.max(0,battery)))+'%';
 text('batteryCaption',available?(value.stale?'Последний полученный заряд':battery===100?'Аккумулятор полностью заряжен':'Уровень заряда от робота'):'Нет актуальных данных');
 text('fanValue',available?(fanNames[telemetry.fan_raw]||'—'):'—');text('waterValue',available?(waterNames[telemetry.water_raw]||'—'):'—');
 text('uptimeValue',duration(value.diagnostics?.uptime_s));text('updatedValue',ageOf(value.received_at));text('robotAddress',value.robot_host);
 const processes=value.diagnostics?.processes; text('servicesValue',processes?(processes.app_server&&processes.slam&&!processes.rescue?'Запущены':processes.rescue?'Восстановление':'Требуют внимания'):'—');
 const map=value.map; const mapStatus={connected:'Соединение открыто',connecting:'Подключение…',error:'Нет соединения',stopped:'Отключён'};
 text('mapConnection',mapStatus[map.connection]||'—');
 const hasMap=Boolean(map.map), live=hasMap&&map.source==='live';
 text('mapKind',hasMap?(live?'От робота':'Сохранённая'):'Ожидание');text('mapTimestamp',hasMap?'Получена '+new Date(map.last_map_at*1000).toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'Ожидаем данные от робота');
 $('mapIndicator').className='map-indicator'+(live&&connected&&map.connection==='connected'?' live':'');$('mapIndicator').lastElementChild.textContent=live?'Последняя полученная карта':hasMap?'Последняя сохранённая карта':'Нет данных';
 text('mapFrameInfo',map.connection==='connected'?`Получено кадров: ${map.frames}`:map.connection==='error'?'Канал карты недоступен':'Поток карты не подключён');
 if(hasMap){text('mapDimensions',`${map.map.width} × ${map.map.height} ячеек`);const signature=JSON.stringify([map.version,map.navigation?.trajectory_version,map.navigation?.cleaning_version]);if(signature!==navigationSignature)loadMap();}
 const positionAt=map.navigation?.received_at,positionFresh=connected&&map.connection==='connected'&&positionAt&&Date.now()/1000-positionAt<6;
 if(navigation&&map.navigation?.trajectory_version===navigation.trajectory_version)navigation.received_at=positionAt;
 text('positionInfo',map.navigation?.position?(positionFresh?`Позиция по траектории · точек: ${map.trajectory_points}`:`Последняя позиция · ${ageOf(positionAt)}`):'Ожидаем координаты');
 $('positionInfo').classList.toggle('position-stale',!positionFresh);draw();
 const event=value.events[0];text('lastEvent',event?.text||'Ожидаем первое подключение');text('lastEventTime',event?timeOf(event.at):'');
 const error=value.error; $('errorBanner').hidden=!error;if(error)text('errorBanner',error);
 renderDiagnostics(value);
 renderControls(value);
}
function renderControls(value){
 const availability=value.command_availability||{};
 const fresh=value.connection==='connected'&&!value.stale;
 for(const action of ['clean','pause','dock']){const button=$(action+'Button'),allowed=availability[action];button.disabled=commandSending||!fresh||!allowed?.enabled;button.title=fresh?(allowed?.reason||''):'Нет свежего состояния робота';}
 $('cleanButton').lastElementChild.textContent=value.telemetry?.work_status==='Pause'?'Продолжить уборку':'Начать уборку';
 const anyEnabled=Object.values(availability).some(item=>item.enabled);
 text('controlHint',!fresh?'Нет свежего состояния робота':commandSending?'Передаём команду…':anyEnabled?'Команды выполняются штатной прошивкой.':availability.clean?.reason||'Ожидаем состояние робота');
 const latest=value.commands?.[0];
 if(localCommand&&latest?.id===localCommand.id)localCommand=null;
 const command=localCommand||latest;
 $('commandResult').hidden=!command;
 if(command){$('commandResult').dataset.status=command.status;text('commandTitle',`${actionNames[command.action]||'Команда'} · ${commandStatuses[command.status]||command.status}`);
 const detail=command.status==='confirmed'?(statusNames[command.detail?.work_status]||'Нужное состояние получено от робота'):command.status==='unknown'?'Проверьте состояние робота. Автоматического повтора не будет.':command.status==='rejected'?'Робот не принял команду. Подробности доступны в диагностике.':command.status==='queued'?'Доставка подтверждена, ждём новое состояние робота.':'Ждём ответ приложения.';
 text('commandDetail',detail);}
}
async function sendCommand(action){
 if(commandSending||state?.stale||state?.connection!=='connected'||!state?.command_availability?.[action]?.enabled)return;
 commandSending=true;localCommand={id:crypto.randomUUID(),action,status:'sending'};renderControls(state);
 try{const result=await api('/api/command',{action,request_id:localCommand.id});localCommand=result;await refresh();}
 catch(error){localCommand={...localCommand,status:error.status===400||error.status===403?'rejected':'unknown'};toast(error.message);}
 finally{commandSending=false;if(state)renderControls(state);}
}
for(const action of ['clean','pause','dock'])$(action+'Button').onclick=()=>sendCommand(action);
function diagnosticRow(list,name,value){const row=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=name;dd.textContent=value;row.append(dt,dd);list.append(row);}
function renderDiagnostics(value){const d=value.diagnostics,t=value.telemetry;const list=document.createElement('dl');
 diagnosticRow(list,'Модель','Okami U100 Plus');diagnosticRow(list,'Прошивка',d?.compatible?'yubot-ywls 1.6.0 · сборка подтверждена':'Не подтверждена');
 diagnosticRow(list,'Последний снимок',value.received_at?new Date(value.received_at*1000).toLocaleString('ru-RU'):'—');
 diagnosticRow(list,'Работа с включения',duration(d?.uptime_s));diagnosticRow(list,'Пик памяти помощника',d?`${d.helper_max_rss_kib} КиБ`:'—');
 diagnosticRow(list,'Данные состояния',t?.available?'Снимок штатной прошивки':'Не получены');
 diagnosticRow(list,'Очереди связи',d?d.queues.map(q=>`${q.project}: ${q.available?q.messages+' сообщений':'недоступна'}`).join(' · '):'—');
 diagnosticRow(list,'Точек траектории',String(value.map.trajectory_points));
 diagnosticRow(list,'Счётчик площади (без единиц)',t?.available?String(t.clean_area_raw):'—');diagnosticRow(list,'Счётчик времени (без единиц)',t?.available?String(t.clean_time_raw):'—');
 diagnosticRow(list,'Координаты карты',value.map.navigation?'Привязаны к растру U100+ 1.6.0':'Ожидаем подтверждённый поток');
 diagnosticRow(list,'Положение робота','Последняя точка траектории; угол корпуса не передаётся');
 $('diagnosticsSummary').replaceChildren(list);text('rawDiagnostics',JSON.stringify({diagnostics:d,map:value.map,commands:value.commands},null,2));
 const events=value.events.map(event=>{const li=document.createElement('li'),when=document.createElement('time'),message=document.createElement('span');when.textContent=timeOf(event.at);message.textContent=event.text;li.append(when,message);return li;});$('eventsList').replaceChildren(...events);
}
let loadingMap=false;
async function loadMap(){if(loadingMap)return;loadingMap=true;try{const data=await api('/api/map');if(!data.map)return;const {width,height,cells_base64}=data.map;const raw=atob(cells_base64);if(raw.length!==width*height)throw new Error('Карта повреждена');const offscreen=document.createElement('canvas');offscreen.width=width;offscreen.height=height;const ctx=offscreen.getContext('2d'),pixels=ctx.createImageData(width,height);
 for(let i=0;i<raw.length;i++){const v=raw.charCodeAt(i),p=i*4;if(v===128){pixels.data[p+3]=0;continue;}const shade=Math.max(0,Math.min(1,(v-45)/210));pixels.data[p]=Math.round(58+shade*191);pixels.data[p+1]=Math.round(83+shade*169);pixels.data[p+2]=Math.round(98+shade*155);pixels.data[p+3]=255;}
 ctx.putImageData(pixels,0,0);const firstImage=!image;image=offscreen;renderedVersion=data.version;navigation=data.navigation;navigationSignature=JSON.stringify([data.version,navigation?.trajectory_version,navigation?.cleaning_version]);buildCoverage(raw,width,height);$('mapEmpty').hidden=true;if(firstImage)fit();else draw();
 }catch(error){toast(error.message);}finally{loadingMap=false;}}
function resize(){const ratio=window.devicePixelRatio||1;canvas.width=Math.round(viewport.clientWidth*ratio);canvas.height=Math.round(viewport.clientHeight*ratio);draw();}
function fit(){zoom=1;pan={x:0,y:0};follow=false;$('followRobot').setAttribute('aria-pressed','false');draw();}
function pathLine(ctx,points){let previous=null;ctx.beginPath();for(const point of points||[]){if(!point){previous=null;continue;}if(previous&&Math.hypot(point[0]-previous[0],point[1]-previous[1])<=20)ctx.lineTo(...point);else ctx.moveTo(...point);previous=point;}ctx.stroke();}
function buildCoverage(raw,width,height){coverageImage=null;if(!navigation)return;const layer=document.createElement('canvas');layer.width=width;layer.height=height;const ctx=layer.getContext('2d');ctx.lineCap='round';ctx.lineJoin='round';ctx.strokeStyle='#64b7a5';ctx.lineWidth=6;pathLine(ctx,navigation.points);
 ctx.strokeStyle='#369b81';ctx.lineWidth=3;for(const group of navigation.cleaning_groups||[]){ctx.beginPath();for(const [x,y,xx,yy] of group){ctx.moveTo(x,y);ctx.lineTo(xx,yy);}ctx.stroke();}
 const mask=document.createElement('canvas');mask.width=width;mask.height=height;const maskCtx=mask.getContext('2d'),pixels=maskCtx.createImageData(width,height);for(let i=0;i<raw.length;i++)pixels.data[i*4+3]=raw.charCodeAt(i)>128?255:0;maskCtx.putImageData(pixels,0,0);ctx.globalCompositeOperation='destination-in';ctx.drawImage(mask,0,0);coverageImage=layer;}
function draw(){const ratio=window.devicePixelRatio||1,w=viewport.clientWidth,h=viewport.clientHeight;context.setTransform(ratio,0,0,ratio,0,0);context.clearRect(0,0,w,h);if(!image)return;const swap=rotation%2!==0,iw=swap?image.height:image.width,ih=swap?image.width:image.height,scale=Math.min((w-95)/iw,(h-80)/ih)*zoom;
 const angle=rotation*Math.PI/2,position=navigation?.position;
 let offset=pan;if(follow&&position){const dx=(position[0]-image.width/2)*scale,dy=(position[1]-image.height/2)*scale;offset={x:-dx*Math.cos(angle)+dy*Math.sin(angle),y:-dx*Math.sin(angle)-dy*Math.cos(angle)};}
 context.translate(w/2+offset.x,h/2+offset.y);context.rotate(angle);context.scale(scale,scale);context.translate(-image.width/2,-image.height/2);context.imageSmoothingEnabled=false;context.drawImage(image,0,0);
 context.save();context.beginPath();context.rect(0,0,image.width,image.height);context.clip();if(showCoverage&&coverageImage){context.globalAlpha=.28;context.drawImage(coverageImage,0,0);context.globalAlpha=1;}if(showPath&&navigation){context.strokeStyle='#38a28c';context.lineWidth=1.8/scale;context.lineCap='round';context.lineJoin='round';pathLine(context,navigation.points);}
 if(position){const at=navigation.received_at,fresh=state?.connection==='connected'&&!state.stale&&state.map.connection==='connected'&&at&&Date.now()/1000-at<6;context.globalAlpha=fresh?1:.5;const r=Math.max(3.4,10/scale);context.fillStyle='#ffffff';context.strokeStyle=fresh?'#268f79':'#81969d';context.lineWidth=2/scale;context.beginPath();context.arc(...position,r,0,Math.PI*2);context.fill();context.stroke();context.fillStyle=fresh?'#268f79':'#81969d';context.beginPath();context.arc(position[0],position[1],r*.28,0,Math.PI*2);context.fill();context.globalAlpha=1;}context.restore();}
function changeZoom(factor){zoom=Math.max(.25,Math.min(8,zoom*factor));draw();}
$('zoomIn').onclick=()=>changeZoom(1.25);$('zoomOut').onclick=()=>changeZoom(.8);$('fitMap').onclick=fit;$('rotateMap').onclick=()=>{rotation=(rotation+1)%4;fit();};
$('gridMap').onclick=()=>{const hidden=viewport.classList.toggle('no-grid');$('gridMap').setAttribute('aria-pressed',String(!hidden));};
 $('togglePath').onclick=()=>{showPath=!showPath;$('togglePath').setAttribute('aria-pressed',String(showPath));draw();};$('toggleCoverage').onclick=()=>{showCoverage=!showCoverage;$('toggleCoverage').setAttribute('aria-pressed',String(showCoverage));draw();};$('followRobot').onclick=()=>{follow=!follow;$('followRobot').setAttribute('aria-pressed',String(follow));if(!follow)pan={x:0,y:0};draw();};
canvas.addEventListener('wheel',event=>{event.preventDefault();changeZoom(event.deltaY<0?1.1:1/1.1);},{passive:false});
canvas.addEventListener('pointerdown',event=>{follow=false;$('followRobot').setAttribute('aria-pressed','false');dragging={x:event.clientX,y:event.clientY,px:pan.x,py:pan.y};canvas.setPointerCapture(event.pointerId);canvas.classList.add('dragging');});
canvas.addEventListener('pointermove',event=>{if(dragging){pan={x:dragging.px+event.clientX-dragging.x,y:dragging.py+event.clientY-dragging.y};draw();}});
for(const name of ['pointerup','pointercancel'])canvas.addEventListener(name,()=>{dragging=null;canvas.classList.remove('dragging');});
new ResizeObserver(resize).observe(viewport);
for(const id of ['infoButton','detailsButton'])$(id).onclick=()=>$('diagnosticsDialog').showModal();$('closeDialog').onclick=()=>$('diagnosticsDialog').close();
$('diagnosticsDialog').addEventListener('click',event=>{if(event.target===$('diagnosticsDialog')){const box=$('diagnosticsDialog').getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)$('diagnosticsDialog').close();}});
$('connectButton').onclick=async()=>{try{$('connectButton').disabled=true;await api(state?.connection==='connected'?'/api/disconnect':'/api/connect',{});await refresh();}catch(error){toast(error.message);$('connectButton').disabled=false;}};
async function refresh(){try{render(await api('/api/state'));}catch(error){if(state)render({...state,connection:'error',stale:true,error:'Нет связи с локальным приложением. Проверьте, что оно запущено.'});$('connectionBadge').className='badge error';$('connectionBadge').lastElementChild.textContent='Приложение недоступно';$('connectButton').disabled=true;}}
async function probeDeep(){const mount=$('deepFrameMount');try{const listing=await api('/api/v1/modules');const module=listing.modules.find(item=>item.id==='deep');const available=Boolean(module?.available);$('deepUnavailable').hidden=available;mount.hidden=!available;text('deepStatus',available?'Модуль подключён':'Модуль не запущен');if(available&&deepLoadedUrl!==module.ui_url){const frame=document.createElement('iframe');frame.id='deepFrame';frame.className='deep-frame';frame.title='Модуль исследования робота';frame.src=module.ui_url;frame.setAttribute('sandbox','allow-scripts allow-same-origin allow-forms allow-downloads');mount.replaceChildren(frame);deepLoadedUrl=module.ui_url;}else if(!available){mount.replaceChildren();deepLoadedUrl=null;}}catch(error){$('deepUnavailable').hidden=false;mount.hidden=true;text('deepStatus','Модуль не подключён');}}
function selectTab(name){selectedTab=name==='deep'?'deep':'classic';const deep=selectedTab==='deep';$('classicView').hidden=deep;$('deepView').hidden=!deep;for(const id of ['classic','deep']){$(id+'Tab').classList.toggle('nav-active',id===selectedTab);$(id+'Tab').setAttribute('aria-selected',String(id===selectedTab));}history.replaceState(null,'','#'+selectedTab);if(deep)probeDeep();else resize();}
$('classicTab').onclick=()=>selectTab('classic');$('deepTab').onclick=()=>selectTab('deep');$('probeDeep').onclick=probeDeep;
for(const id of ['classicTab','deepTab'])$(id).addEventListener('keydown',event=>{if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();selectTab(selectedTab==='deep'?'classic':'deep');$(selectedTab+'Tab').focus();}});
selectTab(location.hash==='#deep'?'deep':'classic');
(async()=>{try{token=(await api('/api/session')).token;await refresh();setInterval(refresh,1500);}catch(error){toast(error.message);}})();
