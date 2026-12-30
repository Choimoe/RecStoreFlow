const zoneNames={'idc-a':'IDC-A','idc-b':'IDC-B','idc-c':'IDC-C'}
const zones=Object.keys(zoneNames)
const drColors=['#2462e8','#069f87','#9b6ad7']
const drState={appkey:'recflow.inference',source:'drill',seconds:'300',version:'0',origin:'',since:0}
let drSnapshot,drTicket=0,drBatch
const drApi=(path,body)=>api('/dr/'+path,body?'POST':'GET',body,drState.appkey)
const drRate=(n,d)=>d?(100*n/d).toFixed(1)+'%':'—'
const drVersion=v=>'V'+v
const zoneText=id=>zoneNames[id]||esc(id)
function drPage(){
  const config=page==='routing'
  const apps=Object.fromEntries(data.applications.filter(a=>a.workload==='online').map(a=>[a.appkey,a.appkey]))
  const versions=Object.fromEntries(data.versions.map(v=>[v.version,drVersion(v.version)]))
  return head(config?'流量路由':'容灾观测',config?'先按用户选择模型版本，再优先选择来源机房的健康副本。':'单机模拟三个逻辑机房，展示同版本推理请求的实际去向。',btn(config?'查看容灾观测':'配置路由','go:'+(config?'dr':'routing')))+
    '<div class="box obs-filters" id="drFilters">'+obsSelect('appkey','线上应用',apps,drState.appkey,'obs-app')+
    obsSelect('source','流量来源',{drill:'隔离演练',live:'在线预测',demo:'演示预测'},drState.source)+
    (config?'':obsSelect('seconds','统计窗口',{60:'近 1 分钟',300:'近 5 分钟',900:'近 15 分钟',3600:'近 1 小时',86400:'近 24 小时'},drState.seconds)+
    obsSelect('version','模型版本',{0:'全部版本',...versions},drState.version))+'</div>'+
    '<div id="drTools"></div><div id="drBody">'+empty('正在读取路由…')+'</div>'
}
function initDR(){
  one('#drFilters').onchange=e=>{
    stopDrill()
    drState[e.target.name]=e.target.value
    drState.since=0
    drSnapshot=null
    drTools()
    loadDR()
  }
  drTools()
  loadDR()
}
function drTools(){
  const host=one('#drTools')
  if(!host)return
  const drill=drState.source==='drill'
  const actions=drill&&page==='dr'?
    '<select id="drOrigin" aria-label="演练来源机房">'+optionList({'':'按权重生成来源',...zoneNames},drState.origin)+'</select>'+
    btn(drBatch?'停止流量':'生成演练流量','dr-generate','primary')+btn('注入故障','dr-fault')+btn('全部恢复','dr-reset'):
    btn('编辑权重','dr-weights','primary')+(page==='dr'?btn('单次预测','predict'):'')
  host.innerHTML='<div class="row dr-toolbar"><div><b>'+(drill?'隔离演练':'在线路由')+'</b>　<small>'+
    (drill?'使用真实副本，不计入线上曝光、点击或请求质量。':'在线与演示预测共用权重，演练故障不生效。')+'</small></div><div class="actions">'+actions+'</div></div>'+
    '<div class="row dr-legend"><small id="drStatus"></small><div class="actions"><small id="drProgress"></small>'+
    (page==='dr'?link(drState.since?'返回完整窗口':'从现在统计','dr-window'):'')+'</div></div>'
  if(one('#drOrigin'))one('#drOrigin').onchange=e=>{drState.origin=e.target.value}
}
function stopDrill(){
  drBatch=null
}
async function generateDrill(){
  if(drBatch){stopDrill();drTools();return}
  const batch=drBatch={}
  drTools()
  let count=0,errors=0
  while(batch===drBatch&&count<300){
    try{await drApi('request',{origin:drState.origin||null})}
    catch(error){
      errors++
      if(error.message.includes('Publish')||error.message.includes('未上线')||error.message.includes('网关')){
        notify(error.message)
        break
      }
    }
    count++
    if(batch!==drBatch)return
    one('#drProgress').textContent='本轮 '+count+' / 300 · 失败 '+errors
    await new Promise(resolve=>setTimeout(resolve,150))
  }
  if(batch===drBatch){
    stopDrill();drTools()
    one('#drProgress').textContent='本轮结束 · '+count+' 次，失败 '+errors+' 次'
    loadDR()
  }
}
async function drAction(action,key){
  if(action==='dr-generate')return generateDrill()
  if(action==='dr-window'){
    drState.since=drState.since?0:drSnapshot?.now||Date.now()/1000
    drTools()
    return loadDR()
  }
  if(!drSnapshot)return notify('等待网关数据')
  const send=async (path,body)=>{
    await drApi(path,body)
    await loadDR()
  }
  if(action==='dr-weights'){
    const scope=drState.source==='drill'?'drill':'live'
    return dialog(scope==='live'?'修改在线及演示流量':'修改隔离演练权重',
      '<p>作用于 '+esc(drState.appkey)+'。合计 100%，权重为零会摘除该机房。未指定来源时按比例生成请求来源，故障时按剩余权重转移。</p>'+
      zones.map(z=>number(z,zoneNames[z]+' (%)',drSnapshot.weights[z],0,100)).join(''),'应用权重',inputs=>{
        const weights=Object.fromEntries(zones.map(z=>[z,Number(inputs[z])]))
        if(Object.values(weights).reduce((a,b)=>a+b)!==100)throw Error('机房权重之和须为 100%')
        return send('policy',{scope,weights})
      })
  }
  if(action==='dr-reset')return send('fault',{target:'all',mode:'reset'})
  if(action==='dr-recover')return send('fault',{target:key,mode:'recover'})
  if(action==='dr-fault'){
    const targets={...zoneNames,...Object.fromEntries(drSnapshot.targets.map(t=>[t.instance,t.idc+' / '+t.instance]))}
    dialog('注入演练故障','<p>只影响当前应用的隔离演练。到期后用 20 秒逐步回切。</p>'+
      '<label>机房或实例<select name="target">'+optionList(targets,key||'idc-b')+'</select></label>'+
      '<label>故障类型<select name="mode">'+optionList({down:'模拟不可用',error:'随机请求失败',delay:'增加请求耗时'})+'</select></label>'+
      number('percent','失败概率 (%)',10,1,100)+number('delay_ms','附加延迟 (ms)',100,1,2000)+
      number('duration','持续秒数',120,5,900),'开始演练',inputs=>send('fault',inputs))
    const mode=one('dialog [name=mode]')
    mode.onchange=()=>{
      one('dialog [name=percent]').parentElement.hidden=mode.value!=='error'
      one('dialog [name=delay_ms]').parentElement.hidden=mode.value!=='delay'
    }
    mode.onchange()
  }
}
function drTopology(r){
  const successCount=r.summary.requests-r.summary.failed
  const nodes=zones.map((z,i)=>{
    const zone=r.zones[z],targets=r.targets.filter(t=>t.idc===z)
    const ready=targets.filter(t=>t.available&&t.versions.length&&(!Number(drState.version)||t.versions.includes(Number(drState.version))))
    const ramp=ready.some(t=>t.factor<1)
    const flag=ready.length?(ramp?pill('回切中','wait'):pill('可路由')):pill(r.weights[z]?'不可用':'零权重','bad')
    const ratio=successCount?100*zone.served/successCount:0
    return `<article style="--accent:${drColors[i]}"><div class="row"><b>${zoneNames[z]}</b>${flag}</div>
      <div class="row dr-value"><strong>${drRate(zone.served,successCount)}</strong><small>目标 ${r.weights[z]}%</small></div>
      <div class="dr-bar"><i style="width:${ratio}%"></i></div>
      <div class="row"><span>${zone.served} 次承接</span><span>${zone.errors} 次报错</span></div>
      <small>${ready.length}/${targets.length} 可路由实例 · TP99 ${millis(zone.p99)}</small></article>`
  }).join('')
  return box('流量拓扑',`<div class="dr-map"><div class="dr-root">Traffic Gateway　·　${r.summary.requests} 次请求</div>
    <svg viewBox="0 0 900 52" preserveAspectRatio="none" aria-hidden="true">${zones.map((z,i)=>`<path d="M450 0 V8 Q450 24 ${450+(i-1)*30} 24 H${450+(i-1)*290} Q${450+(i-1)*306} 24 ${450+(i-1)*306} 44 V52" stroke="${drColors[i]}" stroke-width="2" fill="none"/>`).join('')}</svg>
    <div class="dr-zones">${nodes}</div></div>`,link('修改权重','dr-weights'))
}
function drMatrix(r){
  return box('来源 → 承接机房',table(['来源',...Object.values(zoneNames),'失败'],zones.map(z=>{
    const d=r.zones[z]
    return [zoneNames[z],...zones.map(dest=>{
      const n=r.matrix[z][dest]
      return `<div class="dr-heat" style="background:rgba(36,98,232,${.035+.23*n/(d.incoming||1)})"><b>${drRate(n,d.incoming)}</b><small>${n} 次</small></div>`
    }),d.failed]
  }))+'<p class="pad">每行按来源请求数计算，失败请求单列。重试只计最终承接机房。</p>')
}
function drTargets(r){
  return box('副本与路由',table(['机房','实例','健康检查','路由状态','可用模型','恢复进度','机房权重'],r.targets.map(t=>[
    zoneText(t.idc),esc(t.instance),t.healthy?pill('正常'):pill('异常','bad'),
    !t.enabled?'已摘除':t.available&&t.versions.length?'可用':'暂停',t.versions.map(drVersion).join(' / ')||'—',
    t.available?percent(t.factor):'—',r.weights[t.idc]+'%'
  ])),link('管理实例','go:services'))
}
function drView(r){
  const s=r.summary
  const banner=r.rules.map(rule=>`<div class="row dr-warning"><b>${zoneText(rule.target)} · ${{down:'模拟宕机',error:'失败 '+rule.percent+'%',delay:'延迟 '+rule.delay_ms+' ms'}[rule.mode]}</b>
    <span>剩余 ${Math.max(0,Math.ceil(rule.expires-r.now))} 秒　${btn('逐步恢复','dr-recover:'+rule.target)}</span></div>`).join('')
  const events=box('路由与演练记录',table(['时间','范围','变更'],r.events.map(e=>[date(e.ts),{all:'全局',live:'在线',drill:'演练'}[e.scope],esc(e.message)])))
  const topology=drTopology(r)
  if(page==='routing')return banner+'<div class="stack">'+topology+drTargets(r)+events+'</div>'
  const kpis=cards([['请求总数',s.requests,'成功 '+(s.requests-s.failed)+' 次','routing'],['跨机房占比',drRate(s.cross,s.requests-s.failed),s.cross+' 次跨机房成功','dr'],
    ['最终失败',s.failed,'失败率 '+drRate(s.failed,s.requests),'quality'],['尝试报错',s.errors,s.retries+' 次重试 · '+s.diverted+' 次转移成功','traffic']])
  const lines=zones.map((z,i)=>sampleLine(r.series.map(p=>[p.ts*1000,p[z]]),zoneNames[z],drColors[i]))
  lines.push(sampleLine(r.series.map(p=>[p.ts*1000,p.failed]),'最终失败','#df5746'))
  const details=box('机房流量明细',table(['机房','来源请求','来源转移成功','来源最终失败','尝试次数','尝试报错','尝试失败率','成功承接','平均 QPS','承接占比'],zones.map(z=>{
    const d=r.zones[z]
    return [zoneNames[z],d.incoming,d.diverted,d.failed,d.attempts,d.errors,drRate(d.errors,d.attempts),d.served,
      (d.served/r.window).toFixed(3),drRate(d.served,s.requests-s.failed)]
  })))
  const recent=box('最近请求',table(['时间','版本','来源','尝试顺序','最终承接','耗时'],r.recent.map(row=>[
    clock(row.ts),drVersion(row.version),zoneText(row.origin),
    row.attempts.map(a=>esc(a.instance)+' · '+a.status+' '+esc(a.reason)).join(' → ')||'无健康副本',
    row.destination?zoneText(row.destination):pill('失败','bad'),millis(row.latency)
  ])))
  return banner+kpis+'<div class="stack">'+topology+'<div class="grid dr-grid">'+box('承接量与失败趋势',plot(lines,'time'),'<small>每 '+r.width+' 秒 · 次</small>')+drMatrix(r)+'</div>'+
    details+drTargets(r)+events+recent+'</div>'
}
async function loadDR(){
  const host=one('#drBody')
  if(!host)return
  const ticket=++drTicket
  try{
    const {source,seconds,version,since}=drState
    const r=await drApi('report?'+new URLSearchParams({source,seconds,version:page==='routing'?0:version,since}))
    if(ticket!==drTicket||!host.isConnected)return
    drSnapshot=r
    host.innerHTML=drView(r)
    one('#drStatus').textContent='更新于 '+clock(r.now)+' · 每 2 秒刷新'+(since?' · 从 '+clock(since)+' 开始统计':'')
  }catch(error){
    if(ticket===drTicket&&host.isConnected)host.innerHTML=empty(esc(error.message))
  }
}
setInterval(()=>{if(!document.hidden&&!modal.open&&one('#drBody'))loadDR()},2000)
