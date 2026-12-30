const monitorSelection={offline:'',ps:'',onlinePS:''}
let currentReport, monitorTicket=0, psWindow=0, metricSearch='', focusMetric='', focusStat='mean', stepMetric='throughput'
const trainingNames={epochs:'训练轮数',batch_size:'Batch Size',optimizer:'PS 优化器',learning_rate:'学习率',embedding_dim:'向量维度',seed:'随机种子',init_std:'初始化标准差',clip_norm:'梯度裁剪阈值',samples:'合成训练样本数',ps_threads:'KV 线程数',log_interval:'打点步间隔'}
const stepNames={throughput:'训练吞吐 · 样本/s',batch_loss:'批次 LogLoss',gradient_norm:'裁剪前梯度范数',step_ms:'每步耗时 · ms',forward_ms:'前向含 Pull · ms',backward_ms:'反向与裁剪 · ms',update_ms:'Update 等待 · ms',unique_ratio:'去重后 ID 占比',sparse_ids_ms:'ID 准备 · ms',sparse_grads_ms:'梯度准备 · ms',sparse_ops_submit_ms:'稀疏提交 · ms'}
const optionList=(items,value)=>Object.entries(items).map(([key,label])=>`<option value="${esc(key)}" ${String(value)===key?'selected':''}>${esc(label)}</option>`).join('')
function trainingForm(params){
  const field=(key,value,min,max,step=1)=>`<label>${trainingNames[key]}<input name="${key}" type="number" step="${step}" min="${min}" max="${max}" required value="${esc(params[key]??value)}"></label>`
  const choice=(key,choices,value)=>`<label>${trainingNames[key]}<select name="${key}">${optionList(Object.fromEntries(choices.map(item=>[item,item])),params[key]??value)}</select></label>`
  return `<div class="training-fields">
    ${field('epochs',6,1,100)}${field('batch_size',64,8,512)}
    ${choice('optimizer',['SGD','AdamW','RowWiseAdagrad'],'SGD')}${field('learning_rate',.1,.00001,1,'any')}
    ${choice('embedding_dim',[8,16,32,64,128],16)}${field('samples',2048,128,3584)}
    ${field('init_std',.2,.001,1,'any')}${field('clip_norm',0,0,1000,'any')}
    ${field('seed',42,0,2147483647)}${field('ps_threads',4,1,16)}
    ${field('log_interval',10,1,1000)}
  </div><small>内置数据留出 512 个验证样本，导入数据按实际划分 · 裁剪设 0 关闭。每任务最多 10,000 步。</small>`
}
const formatMetric=value=>value==null?'—':Number(value.toPrecision(5)).toLocaleString('en-US',{maximumFractionDigits:6})
const metricKey=row=>JSON.stringify([row.role,row.category,row.stage,row.metric])
const sampleLine=(points,label,color)=>({points,label,color})
function plot(lines,axis='step'){
  const available=lines.flatMap(line=>line.points)
  if(!available.length)return empty('当前窗口没有样本')
  const horizontal=available.map(point=>point[0]),vertical=available.map(point=>point[1])
  const low=Math.min(...vertical),high=Math.max(...vertical)
  const start=Math.min(...horizontal),end=Math.max(...horizontal)
  const x=value=>start===end?304:80+(value-start)/(end-start)*448
  const y=value=>low===high?92:158-(value-low)/(high-low)*132
  const tick=value=>axis==='time'?new Date(value).toISOString().slice(11,23):Math.round(value)
  const grid=(low===high?[.5]:[0,.5,1]).map(ratio=>`<path d="M80 ${158-ratio*132}h448" stroke="#e0e8f4" stroke-dasharray="4 4"/><text x="72" y="${162-ratio*132}" text-anchor="end">${formatMetric(low+ratio*(high-low))}</text>`).join('')
  const curves=lines.map(line=>{
    const stride=Math.max(1,Math.ceil(line.points.length/360))
    const points=line.points.filter((point,index)=>index%stride===0||index===line.points.length-1)
    return `<polyline points="${points.map(([stamp,value])=>[x(stamp),y(value)]).join(' ')}" fill="none" stroke="${line.color}" stroke-width="2.2"/>${points.map(([stamp,value])=>`<circle cx="${x(stamp)}" cy="${y(value)}" r="${points.length>80?2:3.3}" fill="${line.color}"><title>${esc(line.label)} · ${tick(stamp)} · ${formatMetric(value)}</title></circle>`).join('')}`
  }).join('')
  return `<div class="monitor-plot"><div class="row">${lines.map(line=>`<small><i class="dot" style="background:${line.color}"></i> ${esc(line.label)}　<b>${formatMetric(line.points.at(-1)?.[1])}</b></small>`).join('')}</div>
    <svg viewBox="0 0 550 202" class="chart">${grid}${curves}
    <text x="80" y="187">${tick(start)}</text><text x="303" y="187" text-anchor="middle">${axis==='time'?'UTC':axis}</text><text x="528" y="187" text-anchor="end">${tick(end)}</text></svg></div>`
}
function cards(items){
  return `<div class="stats">${items.map(([label,value,desc,key])=>`<div class="kpi"><div>${label}${tile(key)}</div><strong>${value}</strong><small>${desc}</small></div>`).join('')}</div>`
}
function inspectMetrics(id){
  monitorSelection.ps=id
  metricSearch=''
  psWindow=0
  location.hash='ps'
}
function exportMetrics(){
  const url=URL.createObjectURL(new Blob([JSON.stringify(currentReport)],{type:'application/json'}))
  const anchor=document.createElement('a')
  anchor.href=url
  anchor.download='recstore-'+currentReport.info.id+'.json'
  anchor.click()
  setTimeout(()=>URL.revokeObjectURL(url),1000)
}
function monitorPage(){
  const offline=page==='offline'
  const filters=offline?primary('新建训练','train','plus'):`<select id="psWindow" aria-label="观测范围">${optionList({0:'完整记录',60:'近 1 分钟',300:'近 5 分钟',3600:'近 1 小时'},psWindow)}</select>`
  const heading=offline?dashboardHead('按任务跟踪模型收敛、验证效果和训练性能。',filters)
    :dashboardHead('按实例区分 PS、客户端与进程资源，时间轴使用 UTC。',filters)
  return heading+
    `<div class="box monitor-toolbar row"><select id="jobList" aria-label="选择观测对象"></select><div class="actions" id="jobTools"></div></div>
    <div id="monitorBody">${empty('正在读取指标…')}</div>`
}
async function loadMonitor(){
  const body=one('#monitorBody')
  if(!body)return
  const offline=page==='offline',ticket=++monitorTicket
  const picker=one('#jobList')
  picker.onchange=()=>{
    monitorSelection[page]=picker.value
    focusMetric=''
    metricSearch=''
    loadMonitor()
  }
  if(!offline)one('#psWindow').onchange=event=>{psWindow=Number(event.target.value);loadMonitor()}
  try{
    const list=(await api('/observations')).filter(item=>offline?(item.mode==='train'||item.has_training):item.mode==='external'||(monitorMode==='offline'?item.mode==='train':item.mode==='serve'))
    if(!body.isConnected||ticket!==monitorTicket)return
    const modes={train:'训练',serve:'推理',external:'外部'}
    const options={'':offline||monitorMode==='offline'?'自动跟踪最新训练':'优先跟踪在线实例'}
    for(const item of list){
      const model=data.versions.find(row=>row.training?.job===item.name)
      const label=item.mode==='train'?(model?'V'+model.version+' · ':'')+item.name.slice(0,8):item.name
      options[item.id]=`${modes[item.mode]} · ${label} · ${item.idc||""} · ${date(item.started)}${item.status==='running'?' · 运行中':''}`
    }
    const choices=optionList(options,monitorSelection[page])
    if(picker.dataset.options!==choices){picker.innerHTML=choices;picker.dataset.options=choices}
    const activeInstance=offline?null:list.find(item=>item.mode==='serve'&&item.status==='running')
    const id=list.find(item=>item.id===monitorSelection[page])?.id||activeInstance?.id||list[0]?.id
    if(!id){body.innerHTML=empty(offline?'暂无原生任务，请在 --native 模式下新建训练。':'暂无观测对象，启动原生实例或通过 observe.py 接入外部 JSONL。');return}
    const report=await api('/observations/'+id+'?seconds='+(offline?0:psWindow))
    if(!body.isConnected||ticket!==monitorTicket)return
    currentReport=report
    const info=report.info
    one('#jobTools').innerHTML=stateLabel(info.status)+(offline?link('PS 详情','monitor:'+info.id)+(info.has_training?'':btn('复用参数','reuse')):'')+btn('导出 JSON','export')
    one('#sync').textContent='更新于 '+clock(Date.now()/1000)
    const scroll=one('#seriesRows .scroll')?.scrollLeft||0
    const vertical=one('#seriesRows .scroll')?.scrollTop||0
    if(offline)body.innerHTML=offlinePanel(report)
    else{
      if(!one('#seriesRows')){
        body.innerHTML='<div id="psCards"></div><div id="seriesPlot"></div>'+box('打点明细','<div id="seriesRows"></div>','<input id="metricSearch" aria-label="搜索指标" placeholder="搜索阶段、指标或来源">')
        one('#metricSearch').value=metricSearch
        one('#metricSearch').oninput=event=>{metricSearch=event.target.value;renderRows()}
      }
      one('#psCards').innerHTML=psCards(report)
      renderRows()
      showSeries(report.series.findIndex(item=>metricKey(item)===focusMetric))
      if(one('#seriesRows .scroll'))one('#seriesRows .scroll').scrollLeft=scroll
      if(one('#seriesRows .scroll'))one('#seriesRows .scroll').scrollTop=vertical
    }
  }catch(error){if(ticket===monitorTicket)body.textContent='指标读取失败：'+error.message}
}
function offlinePanel(report){
  const {training,info,series}=report
  const epochs=training.filter(row=>row.loss!=null||row.auc!=null||row.val_loss!=null||row.accuracy!=null), batches=training.filter(row=>row.throughput!=null||row.step_ms!=null)
  const custom=new Set(training.flatMap(row=>Object.keys(row)).filter(name=>!['time','step','epoch'].includes(name)))
  const options=Object.fromEntries([...custom].map(name=>[name,Object.hasOwn(stepNames,name)?stepNames[name]:name]))
  if(!Object.hasOwn(options,stepMetric)&&custom.size)stepMetric=custom.has('throughput')?'throughput':[...custom][0]
  const metrics=epochs.at(-1)||{}, latestBatch=batches.at(-1)||{}
  const configuration=Object.entries(info.config).filter(([k])=>k!=="samples"||!info.lineage?.dataset?.id).map(([key,value])=>`<span>${esc(trainingNames[key]||key)} <b>${esc(value)}</b></span>`).join('')
  const line=(key,label,color)=>sampleLine(epochs.filter(row=>row[key]!=null).map(row=>[row.epoch,row[key]]),label,color)
  const stepSeries=sampleLine(training.filter(row=>row[stepMetric]!=null).map(row=>[row.step,row[stepMetric]]),options[stepMetric]||stepMetric,colors[0])
  const rows=epochs.slice(-100).reverse().map(row=>[row.epoch,row.step,formatMetric(row.loss),formatMetric(row.val_loss),formatMetric(row.auc),percent(row.accuracy)])
  const summary=cards([
    ['训练进度',`${metrics.epoch??0} / ${info.config.epochs??'—'}`,'Step '+(training.at(-1)?.step||0),'train'],
    ['验证 LogLoss',formatMetric(metrics.val_loss),'训练 '+formatMetric(metrics.loss),'offline'],
    ['验证 AUC',formatMetric(metrics.auc),'准确率 '+percent(metrics.accuracy),'ab'],
    ['最近样本/s',formatMetric(latestBatch.throughput),'每步 '+millis(latestBatch.step_ms),'runs']])
  const breakdown=['forward_ms','backward_ms','update_ms','sparse_ids_ms','sparse_grads_ms','sparse_ops_submit_ms'].map(key=>[stepNames[key],formatMetric(latestBatch[key])])
  const native=series.filter(row=>row.category!=='process')
  return summary+`<div class="grid">${box('训练与验证损失',plot([line('loss','训练',colors[0]),line('val_loss','验证',colors[1])],'Epoch'))}
    ${box('验证效果',plot([line('auc','AUC',colors[0]),line('accuracy','准确率',colors[1])],'Epoch'))}
    ${box('训练步骤',plot([stepSeries]),`<select id="stepSelect" onchange="stepMetric=this.value;loadMonitor()">${optionList(options,stepMetric)}</select>`)}
    ${box('最近间隔耗时',table(['阶段（稀疏子项已含在 Update 中）','每步均值'],breakdown))}
    </div><div class="stack">${box('运行参数',`<div class="config-grid">${info.lineage?lineageSummary(info.lineage):''}${configuration||'外部任务 · '+esc(info.name)+' · 仅展示已有指标'}</div>`,link(native.length+' 项原生指标 →','monitor:'+info.id))}
    ${box('验证历史',table(['Epoch','Step','训练 Loss','验证 Loss','AUC','准确率'],rows),'<small>Checkpoint 耗时 '+millis(training.at(-1)?.checkpoint_ms)+'</small>')}</div>`
}
function psCards(report){
  const {series,info}=report
  const lookup=(stage,metric)=>series.find(row=>row.stage===stage&&row.metric===metric)
  const reads=lookup('EmbRead','recserver_us'),writes=lookup('EmbUpdate','recserver_us')
  const resource=metric=>formatMetric(lookup('ps_server',metric)?.points.at(-1)?.[1])
  const native=series.filter(row=>row.category!=='process')
  const summary=cards([
    ['PS 读取 · 次',formatMetric(reads?.count),'平均 '+formatMetric(reads?.mean)+' μs','ps'],
    ['PS 更新 · 次',formatMetric(writes?.count),'平均 '+formatMetric(writes?.mean)+' μs','flows'],
    ['PS RSS · MiB',resource('rss_mib'),'线程 '+resource('threads'),'services'],
    ['PS CPU · %',resource('cpu_percent'),'单核满载为 100%','traffic']])
  return summary+`<div class="caption">${esc(info.name)} · ${native.length} 项原生指标 · 丢弃 ${info.rejected} 条无效记录 · 分片调用次数包含初始化和探活，不等同于线上请求数。${info.collector_error?'采集器异常，请检查日志。':!native.length?'当前没有原生事件，请检查窗口或 USE_PERF_REPORT 构建。':''}</div>`
}
function renderRows(){
  const rows=currentReport.series.map((row,index)=>({...row,index})).filter(row=>metricKey(row).toLowerCase().includes(metricSearch.toLowerCase())).sort((left,right)=>right.role.localeCompare(left.role)||left.category.localeCompare(right.category))
  one('#seriesRows').innerHTML=table(['来源','阶段 / 指标表','指标（点击查看趋势）','样本','均值','最小','最大'],rows.map(row=>[
    row.role==='ps'?pill('PS'):pill('Client','wait'),esc(row.stage)+'<small>'+esc(row.category)+'</small>',link(esc(row.metric),'series:'+row.index),
    row.count,formatMetric(row.mean),formatMetric(row.min),formatMetric(row.max)]))
}
function showSeries(index){
  const rows=currentReport.series
  const row=rows[index]||rows.find(item=>item.metric==='recserver_us'&&item.stage==='EmbRead')||rows[0]
  if(!row){one('#seriesPlot').innerHTML=empty('尚未采集到打点');return}
  focusMetric=metricKey(row)
  const column={mean:1,count:2,max:3}[focusStat]
  const stats={mean:'分桶均值',count:'分桶样本数',max:'分桶最大值'}
  const line=sampleLine(row.points.map(point=>[point[0],point[column]]),stats[focusStat],colors[0])
  one('#seriesPlot').innerHTML=box(esc(row.role+' / '+row.stage+' / '+row.metric),plot([line],'time'),`<select aria-label="统计方式" id="statSelect">${optionList(stats,focusStat)}</select>`)
  one('#statSelect').onchange=event=>{focusStat=event.target.value;showSeries(rows.indexOf(row))}
}
setInterval(()=>{
  if(['offline','ps','onlinePS'].includes(page)&&!document.hidden&&!modal.open&&document.activeElement?.tagName!=='SELECT')loadMonitor()
},2500)
