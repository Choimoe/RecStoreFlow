function applicationPage(){
  const apps=data.applications.map(a=>[
    '<b>'+esc(a.title)+'</b>',esc(a.appkey),a.workload==='offline'?'线下训练':'线上推理',
    link('编辑','appEdit:'+a.appkey)])
  const sources=data.sources.map(r=>[esc(r.appkey),esc(r.service),esc(r.instance),esc(r.env),esc(r.idc),
    esc(r.job||'—'),'<code>/report/'+esc(r.source_id)+'</code>'])
  return head('应用管理','AppKey 标识业务，多个应用可以共享同一个微服务。',primary('新建应用','appEdit','plus'))+
    '<div class="stack">'+box('业务应用',table(['应用','AppKey','监控分组','操作'],apps))+
    box('RecStore 上报来源','<p class="pad">外部 RecStore 可将 remote.endpoint 指向观测服务的对应路径。本机默认地址为 http://127.0.0.1:8714。</p>'+
      table(['AppKey','服务','实例','环境','机房','任务','上报路径'],sources),btn('绑定来源','sourceNew'))+'</div>'
}
const replicas=()=>data.services.flatMap(row=>row.instances||[])
function replicaTable(){
  return '<div class="obs-detail">'+box('服务实例',table(['服务','实例','环境','机房','地址','探活','上报丢弃','操作'],replicas().map((r,i)=>[
    esc(r.name),esc(r.instance),esc(r.env),esc(r.idc),esc(r.address),r.healthy?pill('健康'):pill('不可达','bad'),
    r.dropped??'—',btn(r.enabled?'摘除':'启用','replica:'+i)
  ])),btn('登记实例','replicaNew'))+'</div>'
}
async function manageObservation(action,key){
  const input=(name,label,value='',attr='required')=>`<label>${label}<input name="${name}" value="${esc(value)}" ${attr}></label>`
  if(action==='replica'){
    const r=replicas()[Number(key)]
    await api('/services/'+r.name+'/'+encodeURIComponent(r.instance)+'?enabled='+!r.enabled,'PUT')
    return refresh()
  }
  if(action==='replicaNew')return dialog('登记本机实例','<label>服务<select name="service">'+optionList(services)+'</select></label>'+
    number('port','监听端口',8721,1024,65535),'探活并登记',async r=>{
      await api('/register/'+r.service+'?port='+r.port,'POST',{})
      await refresh()
    })
  if(action==='sourceNew')return dialog('绑定上报来源',
    '<label>业务<select name="appkey">'+optionList(Object.fromEntries(data.applications.map(a=>[a.appkey,a.appkey])))+'</select></label>'+
    input('source_id','来源 ID（唯一）')+input('service','服务','parameter')+input('instance','实例','ps-01')+
    input('env','环境','local')+input('idc','机房','idc-a')+input('job','任务（可选）','',''),'保存',async r=>{
      if(data.sources.some(s=>s.source_id===r.source_id))throw Error('来源 ID 已使用')
      await api('/sources/'+encodeURIComponent(r.source_id),'PUT',r)
      await refresh()
    })
  const app=data.applications.find(a=>a.appkey===key)
  return dialog(app?'编辑应用':'新建应用',input('title','名称',app?.title)+input('appkey','AppKey',key,app?'readonly':'required')+
    '<label>监控分组<select name="workload" '+(app?'disabled':'')+'>'+optionList({offline:'线下',online:'线上'},app?.workload)+'</select></label>','保存',async r=>{
      if(!app&&data.applications.some(a=>a.appkey===r.appkey))throw Error('AppKey 已注册')
      await api('/applications/'+encodeURIComponent(r.appkey),'PUT',{title:r.title,workload:app?.workload||r.workload})
      await refresh()
    })
}

const observationStates={}
let obsTicket=0
function qualityPage(){
  return head('质量大盘','按服务端完成的业务调用统计，包含内部调用和失败请求。健康检查、管理查询不计入。')+observationLayout()
}
function customPage(){
  return dashboardHead('服务上报的指标自动生成图表。可按任务、机房和实例筛选。','')+observationLayout()
}
function observationLayout(){
  return '<div id="obsFilters" class="box obs-filters"></div><div class="obs-status" id="obsStatus"></div><div id="obsCharts">'+empty('正在读取观测数据…')+'</div>'
}
const obsSelect=(key,label,options,value,cls='')=>`<label class="${cls}">${label}<select name="${key}">${optionList(options,value)}</select></label>`
const obsApi=(resource,params)=>api('/observe/'+resource+'?'+new URLSearchParams(params))
async function initObservation(update=true){
  const panel=one('#obsFilters')
  if(!panel)return
  const ticket=++obsTicket
  const current=()=>ticket===obsTicket&&panel.isConnected
  const quality=page==='quality'
  const state=observationStates[page]??={seconds:3600,appkey:quality?'':page==='custom'?'recflow.train':'recflow.inference'}
  const apps=data.applications.filter(a=>quality||a.workload===(page==='custom'?'offline':'online'))
  const appOptions=Object.fromEntries(apps.map(a=>[a.appkey,a.appkey]))
  const keys=quality?['service','env','idc','instance']:['service','env','idc','instance','job']
  const base={seconds:state.seconds,appkey:state.appkey}
  const params=()=>({...base,...Object.fromEntries(keys.map(k=>[k,state[k]||'']))})
  const view=one('#obsCharts')
  const status=one('#obsStatus')
  panel.onchange=event=>{
    const key=event.target.name
    state[key]=event.target.value
    if(key==='appkey'||key==='service'||key==='seconds'){
      for(const k of keys)if(k!==key)delete state[k]
    }
    initObservation()
  }
  try{
    const [health,dims]=await Promise.all([api('/observe/healthz'),obsApi('v1/dimensions',{...base,quality})])
    if(!current())return
    status.textContent=`${health.storage} · 接收 ${health.accepted} · 已写入 ${health.written} · 排队 ${health.buffered} · 写入失败 ${health.failed} · 拒绝 ${health.rejected}　每 10 秒刷新 · ${clock(Date.now()/1000)}`
    if(health.error)throw Error('存储异常，请检查观测服务日志')
    const labels={service:'服务',instance:'实例',env:'环境',idc:'机房',job:'任务 / 版本'}
    let controls=obsSelect('appkey','AppKey',quality?{'':'全部应用',...appOptions}:appOptions,state.appkey,'obs-app')
    for(const key of keys){
      const matches=dims.filter(d=>key==='service'||!state.service||d.service===state.service)
      const values=new Set([...matches.map(d=>d[key]),state[key]].filter(Boolean))
      controls+=obsSelect(key,labels[key],{'':'全部',...Object.fromEntries([...values].map(v=>[v,v]))},state[key])
    }
    controls+=obsSelect('seconds','时间范围',{60:'近 1 分钟',300:'近 5 分钟',3600:'近 1 小时',86400:'近 24 小时',604800:'近 7 天'},state.seconds)
    if(quality){
      const result=await obsApi('v1/quality',params())
      if(!current())return
      view.innerHTML=qualityContent(result,Number(state.seconds))
    }else{
      const catalog=await obsApi('v1/metrics/catalog',params())
      if(!current())return
      const names=Object.fromEntries(catalog.map(m=>[JSON.stringify([m.service,m.name,m.kind,m.unit]),m.service+' / '+m.name+' · '+m.kind+(m.unit?' ('+m.unit+')':'')]))
      if(!Object.hasOwn(names,state.metric))state.metric=Object.keys(names).find(k=>k.includes('train.loss')||k.includes('server_latency'))||Object.keys(names)[0]
      if(state.metric){
        controls+=obsSelect('metric','指标 · '+catalog.length+' 项',names,state.metric,'obs-name')
        const [service,name,kind,unit]=JSON.parse(state.metric)
        const report=await obsApi('v1/metrics/query',{...params(),service,name,kind,unit})
        if(!current())return
        const fields=kind==='histogram'?{mean:'平均',p99:'TP99',p999:'TP999'}:kind==='counter'?{total:'增量合计'}:{mean:'均值'}
        view.innerHTML=box('<span class="obs-title">'+esc(name)+(unit?' · '+esc(unit):'')+'</span>',
          seriesPlot(report,fields),'<small>每 '+report.width+' 秒聚合 · '+report.points.reduce((a,b)=>a+b.samples,0)+' 个样本</small>')
      }else view.innerHTML=empty('当前筛选范围暂无打点。可切换时间范围，或在应用管理中绑定上报来源。')
    }
    if(update||!panel.children.length||!panel.contains(document.activeElement))panel.innerHTML=controls
  }catch(error){
    if(current())view.innerHTML=empty(esc(error.message))
  }
}
function seriesPlot(report,fields){
  return plot(Object.entries(fields).map(([key,label],i)=>sampleLine(report.points.map(p=>[p.ts*1000,p[key]]),label,[...colors,'#e38429'][i])),'time')
}
function qualityContent(report,seconds){
  const s=report.summary
  if(!s.samples)return empty('暂无业务请求。可发起训练、预测，或调整筛选条件。')
  const rate=r=>(100*r.failures/r.samples).toFixed(3)+'%'
  const qps=r=>(r.samples/seconds).toFixed(3)
  const stats=cards([
    ['请求次数',s.samples.toLocaleString(),'窗口均值 '+qps(s)+' QPS','services'],
    ['失败率',rate(s),s.failures+' 次 HTTP 4xx / 5xx','quality'],
    ['平均耗时',millis(s.mean),'全部业务调用','offline'],
    ['TP99',millis(s.p99),'TP999　'+millis(s.p999),'traffic']])
  const points=report.points.map(p=>({...p,qps:p.samples/report.width,error:100*p.failures/p.samples}))
  const cols=['请求数','QPS','失败次数','失败率','平均耗时','TP99','TP999']
  const cells=r=>[r.samples,qps(r),r.failures,rate(r),millis(r.mean),millis(r.p99),millis(r.p999)]
  return stats+'<div class="grid">'+box('请求量 · QPS',seriesPlot({points},{qps:'每秒请求'}))+
    box('失败率 · %',seriesPlot({points},{error:'失败率'}))+
    box('耗时 · ms',seriesPlot(report,{mean:'平均',p99:'TP99',p999:'TP999'}))+
    box('HTTP 状态码',table(['状态码','请求数','占比'],(report.codes||[]).map(r=>[
      pill(r.status,r.status>=400?'bad':''),r.samples,percent(r.samples/s.samples)])))+'</div>'+
    '<div class="stack">'+box('服务质量',table(['服务',...cols],report.services.map(r=>[esc(r.service),...cells(r)])))+
    box('接口与实例',table(['服务 / 实例','环境 / 机房','接口',...cols],report.details.map(r=>[
      esc(r.service)+'<small>'+esc(r.instance)+'</small>',esc(r.env)+' / '+esc(r.idc),esc(r.name),...cells(r)])),
      '<small>趋势仅展示有请求的时间桶 · 样本不足 1,000 时 TP999 参考价值有限</small>')+'</div>'
}
setInterval(()=>{
  if(!document.hidden&&!modal.open&&one('#obsFilters'))initObservation(false)
},10000)
