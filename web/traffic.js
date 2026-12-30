let windowSeconds=300, sourceFilter='all', trafficTicket=0, sampleBatch=null, snapshot
const percent=value=>value==null?'—':(value*100).toFixed(1)+'%'
const millis=value=>value==null?'—':value.toFixed(2)+' ms'
const clock=stamp=>new Date(stamp*1000).toLocaleTimeString('zh-CN',{hour12:false})
const success=stats=>percent(stats.requests?1-stats.failures/stats.requests:null)
const average=report=>(report.summary.requests/report.seconds).toFixed(2)
function trafficPreview(){
  const report=data.traffic
  if(!report?.summary)return empty('流量数据暂不可用')
  return `<a class="box traffic-preview row" href="#traffic"><b>${icon('traffic')} 近 5 分钟 · 全部流量</b>
    <span>${report.summary.requests} 请求（演示 ${report.demo}）</span><span>${average(report)} QPS</span>
    <span>P95　${millis(report.summary.p95)}</span><span>成功率　${success(report.summary)}</span>
    <span class="link">流量大盘 →</span></a>`
}
function trafficPage(){
  const sources={all:'全部来源',live:'在线请求',demo:'演示请求'}
  const filters=`<select id="source" aria-label="请求来源">${Object.entries(sources).map(([key,name])=>`<option value="${key}" ${sourceFilter===key?'selected':''}>${name}</option>`).join('')}</select>
    <select id="window" aria-label="统计窗口">${[60,300,900,3600].map(seconds=>`<option value="${seconds}" ${windowSeconds===seconds?'selected':''}>近 ${seconds/60} 分钟</option>`).join('')}</select>`
  return dashboardHead('按预测完成时间统计，每 2 秒刷新。离线回放不计入流量。',filters+btn('单次预测','predict')+btn(sampleBatch?'停止演示':'生成演示流量','samples','primary'))+
    `<div id="sampleInfo" class="caption"></div><div id="trafficBody">${empty('读取打点中…')}</div>`
}
function trend(report,latency){
  const series=report.series
  const values=series.map(point=>latency?point.p95:point.qps)
  const maximum=Math.max(.01,...values)
  const height=value=>112*value/maximum
  const grid=[1,.5,0].map(factor=>`<path d="M54 ${130-factor*112}H534" stroke="#e4ebf3" stroke-dasharray="3 3"/><text x="47" y="${134-factor*112}" text-anchor="end">${(maximum*factor).toFixed(2)}</text>`).join('')
  const marks=series.map((point,index)=>{
    const value=values[index], left=54+8*index
    if(value==null)return ''
    const hint=clock(point.time)+' · '+(latency?millis(value):value.toFixed(2)+' QPS · 错误 '+point.errors.toFixed(2)+' /s')
    if(latency){
      const previous=values[index-1]
      return `<g><title>${hint}</title>${previous==null?'':`<path stroke="#079f89" stroke-width="2" d="M${left-4} ${130-height(previous)}L${left+4} ${130-height(value)}"/>`}<circle cx="${left+4}" cy="${130-height(value)}" r="3" fill="#079f89"/></g>`
    }
    return `<g><title>${hint}</title><rect x="${left+1}" width="6" rx="2" y="${130-height(value)}" height="${height(value)}" fill="#3976ed"/><rect x="${left+1}" width="6" y="${130-height(point.errors)}" height="${height(point.errors)}" fill="#eb5366"/></g>`
  }).join('')
  const axis=[0,.5,1].map(factor=>`<text x="${54+480*factor}" y="153" text-anchor="${factor===1?'end':factor?'middle':'start'}">${clock(report.end-(1-factor)*report.seconds)}</text>`).join('')
  return `<div class="pad">${values.some(value=>value!=null&&value>0)?`<svg class="chart" viewBox="0 0 550 164">${grid}${marks}${axis}</svg>`:`<div class="empty chart">窗口内暂无${latency?'成功':''}请求</div>`}
    <small>${report.seconds/60} 秒 / 点 · ${latency?'仅统计成功请求，空白表示没有样本':'蓝色为成功请求，红色为失败请求'}</small></div>`
}
function dashboard(report){
  const stats=report.summary
  const cards=[
    ['窗口平均 QPS',average(report),stats.requests+' 请求 · '+stats.users+' 位用户','traffic'],
    ['请求成功率',success(stats),stats.failures+' 次失败 · '+report.demo+' 次演示请求','services'],
    ['P95 耗时 (ms)',stats.p95?.toFixed(2)??'—','P50 '+millis(stats.p50)+' / P99 '+millis(stats.p99),'runs'],
    ['点击率 CTR',percent(stats.ctr),stats.exposures+' 次曝光 · '+stats.clicks+' 次点击','ab']]
  const breakdown=report.versions.map(row=>['#'+row.route,'V'+row.version,row.target+'%',percent(row.share),row.requests,success(row),millis(row.p95),row.exposures,row.clicks,percent(row.ctr)])
  const events=report.recent.map(row=>[clock(row.created),row.source==='demo'?pill('演示','wait'):pill('在线'),
    row.route?'#'+row.route+' / V'+row.version:'—',row.user+' / '+row.item,
    row.status===200?row.probability.toFixed(4):pill(row.status,'bad'),millis(row.latency),
    row.click?'已点击':row.exposure?'已曝光':row.status===200?'仅预测':'失败',
    link(row.request_id.slice(0,10),'event:'+row.request_id)])
  return `<div class="stats">${cards.map(([label,value,info,key])=>`<div class="kpi"><div>${label}${tile(key)}</div><strong>${value}</strong><small>${info}</small></div>`).join('')}</div>
  <div class="grid">${box('请求速率 · QPS',trend(report,false))}${box('推理耗时 · P95 (ms)',trend(report,true))}</div>
  <div class="stack">
    ${box('实测分流与转化',table(['路由','版本','目标比例','实测比例','请求','成功率','P95','曝光','点击','CTR'],breakdown),'<small>按路由分别计算，未命中路由的失败请求不参与分流</small>')}
    ${box('请求打点',table(['完成时间','来源','路由 / 版本','用户 / 物品','概率或错误码','耗时','行为','请求 ID'],events),'<small>最近 30 条 · 点击请求 ID 查看详情</small>')}
    <p>耗时从实验服务开始处理到取得推理结果，含分流、服务发现和参数查询。CTR = 有点击的曝光请求数 / 曝光请求数，按请求 ID 去重。</p>
  </div>`
}
async function loadTraffic(){
  const body=one('#trafficBody')
  if(!body)return
  const ticket=++trafficTicket
  one('#source').onchange=event=>{sourceFilter=event.target.value;loadTraffic()}
  one('#window').onchange=event=>{windowSeconds=Number(event.target.value);loadTraffic()}
  try{
    const report=await api('/traffic?seconds='+windowSeconds+'&source='+sourceFilter)
    if(ticket!==trafficTicket||!body.isConnected)return
    snapshot=report
    const positions=[...body.querySelectorAll('.scroll')].map(node=>node.scrollLeft)
    body.innerHTML=dashboard(report)
    body.querySelectorAll('.scroll').forEach((node,index)=>node.scrollLeft=positions[index]||0)
    one('#sync').textContent='更新于 '+clock(report.end)
  }catch(error){
    if(ticket===trafficTicket)body.textContent='打点读取失败：'+error.message
  }
}
function eventDetails(token){
  const row=snapshot?.recent.find(event=>event.request_id===token)
  if(!row)return notify('请求已移出最近记录')
  const points=[['完成预测',row.created],['曝光',row.exposure],['点击',row.click]].filter(([,stamp])=>stamp)
  dialog('请求打点详情',points.map(([label,stamp])=>`<div class="list row">${label}<small>${date(stamp)}</small></div>`).join('')+pretty(row))
}
async function submitEvent(request_id,event){
  const feedback=one('#feedback')
  try{
    await api('/events','POST',{request_id,event},one('#feedback')?.dataset.appkey)
    feedback.innerHTML=event==='exposure'?pill('已曝光')+' '+btn('上报点击','click:'+request_id):pill('已点击')
    if(page==='traffic')loadTraffic()
  }catch(error){feedback.textContent=error.message}
}
function stopSamples(){
  sampleBatch=null
  const button=one('[data-do="samples"]')
  if(button)button.textContent='生成演示流量'
}
function toggleSamples(){
  if(sampleBatch){
    stopSamples()
    one('#sampleInfo').textContent='已停止发出新请求'
    return
  }
  dialog('生成演示流量','<p class="list">随机请求当前线上模型，实际调用推理服务。每次成功计一次演示曝光，按合成标签模拟点击，不影响在线来源的统计。离开此页停止。</p>'+
    number('count','请求数（最多 300）',60,1,300)+number('rate','每秒最多发送',5,1,10),'开始演示',async inputs=>{
    if(page!=='traffic')return
    if(sourceFilter==='live'){
      sourceFilter='demo'
      one('#source').value='demo'
    }
    const batch={}
    sampleBatch=batch
    one('[data-do="samples"]').textContent='停止演示'
    try{
      for(let index=1;index<=Number(inputs.count)&&sampleBatch===batch;index++){
        one('#sampleInfo').textContent='演示请求 '+index+' / '+inputs.count+' · 曝光和点击为合成行为'
        await api('/sample','POST',{})
        if(index<Number(inputs.count))await new Promise(resolve=>setTimeout(resolve,1000/Number(inputs.rate)))
      }
      if(sampleBatch===batch)one('#sampleInfo').textContent='已完成 '+inputs.count+' 次演示请求 · 可切换来源查看独立统计'
    }catch(error){
      if(sampleBatch===batch)one('#sampleInfo').textContent='生成停止：'+error.message
    }finally{
      if(sampleBatch===batch){stopSamples();loadTraffic()}
    }
  })
}
setInterval(()=>{
  if(page==='traffic'&&!document.hidden&&!modal.open)loadTraffic()
},2000)
