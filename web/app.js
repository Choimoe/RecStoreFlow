const one = selector => document.querySelector(selector)
const main = one('main'), modal = one('dialog')
const pages = {home:'运行概览',applications:'应用管理',datasets:'数据集管理',train:'训练任务',models:'模型仓库',ab:'在线实验',tasks:'实验管理',queues:'队列管理',flows:'流程编排',runs:'执行记录',quality:'质量大盘',dr:'容灾观测',offline:'服务监控',services:'微服务管理',routing:'流量路由',configs:'配置中心'}
const dashboardTabs = {offline:'线下',traffic:'线上'}
let monitorMode='offline'
const titles = {backup:'训练与归档',publish:'模型发布',evaluate:'实验评估',rollback:'版本回滚'}
const actions = {
 'training.train':'训练模型','archive.save':'归档快照','archive.load':'下载快照',
 'inference.restore':'恢复推理副本','inference.check':'校验推理副本',
 'experiment.route':'流量分配','experiment.replay':'回放评估','experiment.select':'评估并择优上线'
}
const canonical=step=>({'parameter.train':'training.train','parameter.restore':'inference.restore','parameter.check':'inference.check'}[step]||step)
const services = {training:'训练服务',inference:'推理服务',configuration:'配置中心',dataset:'数据集服务',parameter:'参数服务',archive:'存储服务',experiment:'实验服务',observability:'观测服务',gateway:'流量网关'}
const paths = {
 configs:'M3 6h6m4 0h8M9 4h4v4H9z M3 12h12m4 0h2M15 10h4v4h-4z M3 18h3m4 0h11M6 16h4v4H6z',
 datasets:'M3 6a9 3 0 1 0 18 0a9 3 0 1 0 -18 0 M3 6v12a9 3 0 0 0 18 0V6 M3 12a9 3 0 0 0 18 0',
 dr:'M12 2l9 4v6c0 5-5 8-9 10-4-2-9-5-9-10V6z M8 12l3 3 5-6',
 routing:'M3 7h13l-4-4m4 4-4 4 M21 17H8l4-4m-4 4 4 4',
 applications:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 17h7 M17.5 14v7',
 quality:'M2 12h5l3-9 4 18 3-9h5',
 offline:'M3 3v18h18 M6 6l4 7 4-3 6 7',
 ps:'M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
 traffic:'M2 12h5l3-9 4 18 3-9h5',
 home:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
 flows:'M3 3h7v6H3z M14 15h7v6h-7z M6 9v6q0 3 3 3h5 M10 6h6q2 0 2 2v3m-3-3 3 3 3-3',
 runs:'M3 11a9 9 0 1 1 2 7 M3 4v7h6 M12 7v6l4 2',
 train:'M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3 M2 6h3 M2 12h3 M2 18h3',
 models:'M3 7l9-5 9 5-9 5z M3 7v10l9 5 9-5V7 M12 12v10 M7.5 4.5l9 5',
 ab:'M3 20h18 M5 16V9m7 7V4m7 12v-5',
 services:'M3 3h18v7H3z M3 14h18v7H3z M7 6.5h1 M7 17.5h1',
 tasks:'M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3',queues:'M3 4h18v4H3z M3 12h18 M3 17h18',
 play:'M6 4l14 8-14 8z',plus:'M12 4v16M4 12h16',refresh:'M20 10a8 8 0 1 0-1 7 M20 4v6h-6',
 close:'M5 5l14 14M5 19 19 5',up:'M5 15l7-7 7 7',down:'M5 9l7 7 7-7'
}
const icon = key=>`<svg aria-hidden="true" class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[key]}"/></svg>`
const tile = key=>`<span class="tile ${key}">${icon(({training:'train',inference:'traffic',parameter:'services',archive:'models',experiment:'ab'})[key]||key)}</span>`
const esc = value=>String(value??'').replace(/[&<>"']/g,letter=>'&#'+letter.charCodeAt(0)+';')
const title = name=>esc(Object.hasOwn(titles,name)?titles[name]:name)
const btn = (text,op,kind='',disabled=false)=>`<button type="button" data-do="${esc(op)}" class="${kind}" ${disabled?'disabled':''}>${text}</button>`
const link = (text,op)=>btn(text,op,'link')
const primary = (text,op,key='play')=>btn(icon(key)+text,op,'primary')
const pill = (text,kind='')=>`<span class="pill ${kind}"><i class="dot"></i>${text}</span>`
const empty = text=>`<div class="empty">${text}</div>`
const date = stamp=>new Date(stamp*1000).toLocaleString('zh-CN',{hour12:false})
const pretty = obj=>`<pre>${esc(JSON.stringify(obj,null,2))}</pre>`
const number = (key,text,value,min,max)=>`<label>${text}<input type="number" name="${key}" required min="${min}" max="${max}" value="${value}"></label>`
const head = (text,desc,tools='')=>`<div class="heading"><div><h1>${text}</h1><p>${desc}</p></div><div class="actions">${tools}</div></div>`
const box = (title,body,tools='')=>`<div class="box"><div class="section"><h2>${title}</h2>${tools}</div>${body}</div>`
const table = (cols,rows)=>rows.length?`<div class="scroll"><table><thead><tr>${cols.map(col=>'<th>'+col+'</th>').join('')}</tr></thead><tbody>${rows.map(row=>'<tr>'+row.map(cell=>'<td>'+cell+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`:empty('暂无记录')
const stateLabel = status=>pill(({completed:'已完成',running:'运行中',failed:'失败',interrupted:'已中断',stopped:'已停止'})[status],status==='completed'?'':status==='running'?'wait':'bad')
const colors = ['#2868ed','#12b59c']
const data = {}
let page, draft, timer, generation=0, busy=false
const active = ()=>data.routes[0]||{}
const latest = name=>data.flows.find(flow=>flow.name===name)
const names = ()=>[...new Set(data.flows.map(flow=>flow.name))]
const isOnline = version=>[active().baseline,active().candidate].includes(version)
const traffic = version=>version===active().candidate?active().percent:version===active().baseline?(active().candidate?100-active().percent:100):0
function notify(message){
  const notice=one('#notice')
  notice.textContent=message
  notice.className='show'
  clearTimeout(timer)
  timer=setTimeout(()=>notice.className='',5000)
}
async function api(path,method='GET',body,appkey){
  const response=await fetch(path,{method,headers:{'Content-Type':'application/json',...(appkey?{'X-AppKey':appkey}:{})},body:JSON.stringify(body)})
  const result=await response.json().catch(()=>null)
  if(!response.ok) throw Error(typeof result?.detail==='string'?result.detail:JSON.stringify(result?.detail||response.status))
  return result
}
function dialog(text,body,confirm,handler){
  modal.innerHTML=`<div class="row"><h2>${text}</h2>${link(icon('close'),'close')}</div><form>${body}<div class="actions">${btn('关闭','close')}${confirm?'<button type="submit" class="primary">'+confirm+'</button>':''}</div></form>`
  modal.querySelector('form').onsubmit=event=>{
    event.preventDefault()
    const inputs=Object.fromEntries(new FormData(event.target))
    modal.close()
    execute(()=>handler(inputs))
  }
  modal.showModal()
}
async function execute(task){
  if(busy&&!['tasks','queues'].includes(page)) return notify('当前操作正在执行')
  try{await task()}catch(error){notify(error.message)}
}
async function refresh(){
  const ticket=++generation
  if(['tasks','queues'].includes(page)){
    try{
      const [queues,tasks,platform]=await Promise.all([
        api('/k8s/queues'),page==='tasks'?api('/k8s/experiments?'+new URLSearchParams(taskFilters)):[],api('/platform')
      ])
      if(ticket!==generation)return
      Object.assign(data,{queues,tasks,platform})
      one('#environment').textContent=platform.native?'原生 PS · MinIO':'本地演示模式'
      one('#sync').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN')
      render()
    }catch(e){notify(e.message)}
    return
  }
  const sources=['platform','services','flows','runs','versions','instances','routes','metrics']
  sources.push('applications','configs','datasets')
  if(page==='train')sources.push('jobs')
  if(page==='applications')sources.push('sources')
  if(page==='home')sources.push('traffic')
  const results=await Promise.allSettled(sources.map((source,index)=>api((index<4||['traffic','applications','sources'].includes(source)?'/':'/inspect/')+source)))
  if(ticket!==generation)return
  const failures=[]
  results.forEach((result,index)=>{
    const key=sources[index]
    if(result.status==='rejected') failures.push(key)
    data[key]=result.value||(key==='platform'?{}:[])
  })
  one('#sync').textContent=failures.length?'读取失败：'+failures.join(', '):'更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false})
  one('#environment').textContent=data.platform.native?'原生 PS · MinIO':'本地演示模式'
  for(const flow of data.flows)flow.steps=flow.steps.map(canonical)
  if(page==='train')includeOlderJobs()
  render()
}
function dashboardHead(description,tools){
  const tabs=Object.entries(dashboardTabs).map(([key,label])=>
    `<a href="#${key}" ${monitorMode===key?'aria-current="page"':''}>${label}</a>`).join('')
  return `<div class="heading"><div><div class="actions"><h1>服务监控</h1>
    <div class="dashboard-tabs" role="group" aria-label="大盘视图">${tabs}</div></div>
    <div class="monitor-links">${Object.entries({[monitorMode]:monitorMode==='offline'?'训练任务':'推理流量',[monitorMode==='traffic'?'onlinePS':'ps']:'参数服务',[monitorMode==='offline'?'custom':'onlineMetrics']:'服务打点'}).map(([key,label])=>`<a href="#${key}" class="${page===key?'selected':''}">${label}</a>`).join('')}</div>
    <p>${description}</p></div><div class="actions">${tools}</div></div>`
}
function navigate(){
  stopSamples()
  stopDrill()
  const hash=location.hash.slice(1)
  const dashboard=['offline','traffic','ps','onlinePS','custom','onlineMetrics'].includes(hash)
  monitorMode=['onlineMetrics','onlinePS','traffic'].includes(hash)?'traffic':'offline'
  page=dashboard||Object.hasOwn(pages,hash)?hash:'home'
  const section=dashboard?'offline':page
  one('nav').innerHTML=Object.entries(pages).map(([key,label])=>
    ({applications:'<small>业务管理</small>',tasks:'<small>K8s 调度</small>',flows:'<small>工作流</small>',quality:'<small>可观测性</small>',services:'<small>微服务治理</small>'}[key]||'')+
    `<a href="#${key===section?page:key}" class="${section===key?'active':''}">${icon(key)}${label}</a>`).join('')
  one('#crumb').innerHTML='<span class="muted">控制台　/　</span>'+pages[section]
  refresh()
}
function render(){
  main.innerHTML=({home,tasks:taskPage,queues:queuePage,configs:configPage,datasets:datasetPage,dr:drPage,routing:drPage,applications:applicationPage,quality:qualityPage,custom:customPage,onlineMetrics:customPage,offline:monitorPage,ps:monitorPage,onlinePS:monitorPage,traffic:trafficPage,flows:editor,runs:historyPage,train:training,models:repository,ab:experiments,services:registry})[page]()
  if(['quality','custom','onlineMetrics'].includes(page))initObservation()
  if(['offline','ps','onlinePS'].includes(page))loadMonitor()
  if(page==='traffic')loadTraffic()
  if(['dr','routing'].includes(page))initDR()
  if(page==='flows')bindDrag()
}
function runTable(rows,compact=false){
  return table(['流程 / 修订','状态','开始时间',...(compact?[]:['节点耗时','执行进度']),'操作'],rows.map(run=>[
    `<b>${title(run.name)}</b>　<small style="display:inline">r${run.revision}</small>`,stateLabel(run.status),date(run.started),
    ...(compact?[]:[run.trace.reduce((sum,node)=>sum+(node.seconds||0),0).toFixed(2)+' s',run.trace.filter(node=>node.ok).length+' / '+(data.flows.find(flow=>flow.name===run.name&&flow.revision===run.revision)?.steps.length||'—')]),
    link('详情','trace:'+run.id)]))
}
function split(){
  const route=active()
  if(!route.baseline)return empty('尚未上线模型，请先发布一个基线版本')
  const versions=[route.baseline,route.candidate].filter(Boolean)
  return `<div class="split"><div class="ring" style="background:conic-gradient(${colors[0]} ${traffic(route.baseline)}%,${colors[1]} 0)"><div><b>${versions.length}</b><small>分流版本</small></div></div><div class="legend">${versions.map((version,index)=>`<div class="row list"><span><i class="dot" style="background:${colors[index]}"></i> ${index?'候选':'基线'} V${version}</span><b>${traffic(version)}%</b></div>`).join('')}</div></div>`
}
function comparison(){
  const route=data.metrics[0]?.route
  const config=data.routes.find(row=>row.id===route)
  const rows=data.metrics.filter(row=>row.route===route).slice(0,config?.candidate?2:1)
    .sort((left,right)=>Number(right.version===config?.baseline)-Number(left.version===config?.baseline))
  if(!rows.length)return empty('暂无回放结果，请先运行实验评估')
  const max=Math.max(...rows.map(row=>row.logloss),.001)
  return `<div class="pad"><div class="row"><small>路由 #${route} · LogLoss 越低越好</small><small>合成样本回放</small></div>${rows.map((row,index)=>`<div class="row caption"><b>V${row.version} · ${row.samples.toLocaleString()} 条</b><b>${row.logloss.toFixed(5)}</b></div><div class="bar"><div style="width:${row.logloss/max*100}%;background:${colors[index]}"></div></div>`).join('')}</div>`
}
function home(){
  const completed=data.runs.filter(run=>run.status==='completed').length
  const stats=[['services','可用微服务',data.services.filter(row=>row.enabled&&row.healthy).length+' / '+data.services.length,'健康且已启用'],
    ['flows','已部署流程',names().length,data.flows.length+' 个修订版本'],['models','模型版本',data.versions.length,data.platform.native?data.instances.filter(row=>row.healthy).length+' 个健康推理实例':'本地参数后端'],
    ['runs','执行成功率',data.runs.length?Math.round(completed/data.runs.length*100)+'%':'—','最近 '+data.runs.length+' 次执行 · '+completed+' 次成功']]
  return head('运行概览','RecStore 参数训练、模型发布与在线实验',btn('编排流程','go:flows')+primary('新建训练','train','plus'))+
    `<div class="stats">${stats.map(([key,label,value,info])=>`<a href="#${key}" class="kpi"><div>${label}${tile(key)}</div><strong>${value}</strong><small>${info}</small></a>`).join('')}</div>
    ${trafficPreview()}<div class="grid">${box('目标分流配置',split(),link('管理分流 →','go:ab'))}${box('最近一次评估',comparison(),link('执行评估','evaluate'))}</div>`+
    box('近期执行',runTable(data.runs.slice(0,5),true),link('全部记录 →','go:runs'))
}
function registry(){
  return head('微服务管理','启用或停用服务发现，不会终止后台进程。')+box('注册中心',table(['服务','地址','探活','服务发现','操作'],Object.entries(services).map(([name,label])=>{
    const item=data.services.find(service=>service.name===name)
    return [`<b>${label}</b><small>${name}</small>`,esc(item?.address||'—'),item?.healthy?pill('健康'):pill('不可达','bad'),item?.enabled?'已启用':'已停用',item?btn(item.enabled?'下线':'上线','toggle:'+name):btn('注册','register:'+name)]
  })))+replicaTable()
}
function historyPage(){
  return head('执行记录','最近 50 次流程执行，保留运行时使用的修订号和节点输出。')+box('流程实例',runTable(data.runs))
}
function traceBody(run){
  const steps=data.flows.find(flow=>flow.name===run.name&&flow.revision===run.revision)?.steps||[]
  return run.trace.map(node=>{
    const duration=node.seconds??(run.status==='running'&&node.started?Math.max(0,Date.now()/1000-node.started):null)
    const status=node.ok==null?stateLabel(run.status):node.ok?pill('完成'):pill('失败','bad')
    return `<div class="list"><div class="row"><b>${actions[canonical(node.step)]||esc(node.step)}</b>${status}</div>
      <small>${esc(node.step)} · ${duration?.toFixed(2)??'—'} s</small>
      ${node.output?.curve?curve(node.output.curve):''}
      ${node.error?pretty(node.error):node.output?pretty(node.output):''}</div>`
  }).join('')+steps.slice(run.trace.length).map(step=>`<div class="list row">${actions[step]}<small>${run.status==='running'?'等待执行':'未执行'}</small></div>`).join('')
}
function trace(id){
  const run=data.runs.find(row=>row.id===Number(id))
  if(!run)return
  dialog('执行 #'+id+' · '+title(run.name)+' r'+run.revision,'<div id="trace">'+traceBody(run)+'</div>')
  if(run.status!=='running')return
  const body=one('#trace')
  const interval=setInterval(async()=>{
    if(!modal.open||!body.isConnected)return clearInterval(interval)
    try{
      const latestRun=(await api('/runs')).find(row=>row.id===run.id)
      if(!latestRun)return clearInterval(interval)
      body.innerHTML=traceBody(latestRun)
      if(latestRun.status!=='running')clearInterval(interval)
    }catch(error){clearInterval(interval);body.textContent=error.message}
  },1000)
}
function curve(values){
  const low=Math.min(...values), high=Math.max(...values)
  const points=values.map((value,index)=>[60+440*index/(values.length-1),125-102*(value-low)/(high-low||1)])
  return `<div class="pad"><div class="row">训练 Loss <b>${values[0].toFixed(5)} → ${values.at(-1).toFixed(5)}</b></div><svg class="chart" viewBox="0 0 530 160">${[0,.5,1].map(ratio=>`<path stroke="#dbe4f0" d="M60 ${23+102*ratio}h440"/><text x="0" y="${27+102*ratio}">${(high-(high-low)*ratio).toFixed(3)}</text>`).join('')}<path fill="#edf4ff" d="M60 125 L${points.join(' ')} L500 125Z"/><polyline points="${points.join(' ')}" stroke="#2462e8" stroke-width="3" fill="none"/><text x="60" y="148">Epoch 0</text><text x="446" y="148">Epoch ${values.length-1}</text></svg></div>`
}
function training(){
  const jobs=data.runs.filter(run=>run.trace.some(node=>canonical(node.step)==='training.train'))
  const values=jobs.flatMap(run=>run.trace).find(node=>node.output?.curve)?.output.curve
  return head('训练任务','查看任务输入与验证结果，选择两次训练比较参数和损失曲线。',btn('线下训练大盘','go:offline')+primary('新建训练','train','plus'))+
   '<div class="stack">'+jobTable()+box('最近训练曲线',values?curve(values):empty('完成一次原生训练后显示每轮实际 Loss'))+box('包含训练节点的执行',runTable(jobs))+'</div>'
}
function repository(){
  const rows=data.versions.map(row=>[`<b>V${row.version}</b><small>${esc(row.checkpoint_id||'MF')}</small>`,row.epochs,row.loss?.toFixed(5)??'—',esc(row.created)+' UTC',isOnline(row.version)?pill('流量 '+traffic(row.version)+'%'):pill('已归档','wait'),link('详情','model:'+row.version)+'　'+btn('发布','publish:'+row.version)])
  const instances=data.instances.map(row=>['V'+row.version,esc(row.idc)+' / '+esc(row.instance),row.ps_pid,row.worker_pid,row.ports.join(' / '),row.healthy?pill('健康'):pill('异常','bad'),btn('释放该版本全部副本','unload:'+row.version,'',isOnline(row.version))])
  return head('模型仓库','发布历史版本并分配 100% 流量即可回滚。',primary('新建训练','train','plus'))+
    '<div class="stack">'+box('版本目录',table(['模型版本','Epoch','训练 Loss','归档时间','状态','操作'],rows))+
    (data.platform.native?box('推理实例',table(['版本','机房 / 实例','PS PID','Worker PID','分片端口','状态','操作'],instances)):'')+'</div>'
}
function experiments(){
  const rows=data.routes.map(route=>['#'+route.id,'V'+route.baseline,route.candidate?'V'+route.candidate:'—',route.candidate?route.percent+'%':'全量基线',btn('回到基线','publish:'+route.baseline)])
  return head('在线实验','用户 ID 稳定分桶，实际样本占比可能与目标比例不同。',btn('单次预测','predict')+primary('回放评估','evaluate'))+
    `<div class="grid">${box('流量配置',split(),link('调整分流','publish'))}${box('最近一次评估',comparison())}</div>`+
    '<div class="stack">'+box('路由历史',table(['路由','基线','候选','候选比例','操作'],rows.slice(0,10)))+box('回放记录',table(['路由','模型','请求数','LogLoss'],data.metrics.slice(0,20).map(row=>['#'+row.route,'V'+row.version,row.samples,row.logloss.toFixed(6)])))+'</div>'
}
