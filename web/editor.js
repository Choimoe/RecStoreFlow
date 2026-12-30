function loadDraft(name,revision){
  const flow=data.flows.find(item=>item.name===name&&(!revision||item.revision===revision))
  draft=flow?{...flow,steps:[...flow.steps],params:{...flow.params}}:{name:'',steps:[],params:{},revision:0,dirty:true}
}
function workflowError(steps){
  if(!steps.length)return '从左侧选择一个节点'
  let trained=false, downloaded=false, restored=false
  for(const step of steps){
    if(step==='training.train')trained=true
    if(step==='archive.save'){
      if(!trained)return '归档前需要先训练模型'
      downloaded=false
      restored=false
    }
    if(step==='archive.load')downloaded=true
    if(step==='inference.restore'){
      if(!downloaded)return '恢复前需要下载快照'
      restored=true
    }
    if(downloaded&&!restored&&['inference.check','experiment.route'].includes(step))return '下载后需先恢复参数再检查或分流'
  }
  return ''
}
function needsVersion(steps){
  for(const step of steps){
    if(step==='archive.save')return false
    if(['archive.load','experiment.route','inference.check'].includes(step))return true
  }
  return false
}
function fields(steps,params,editing=false){
  let html=''
  if(steps.includes('training.train'))html+=inputSelection(params)
  if(needsVersion(steps)){
    const versions=data.versions.map(row=>`<option value="${row.version}" ${params.version===row.version?'selected':''}>V${row.version} · ${row.epochs} 轮</option>`).join('')
    html+=`<label>模型版本<select name="version" ${editing?'':'required'}><option value="">${editing?'运行时指定':'请选择版本'}</option>${versions}</select></label>`
  }
  if(steps.includes('experiment.route'))html+=number('percent','目标流量 (%)',params.percent??100,1,100)+'<p>100% 切换基线；其余比例将目标版本作为候选。</p>'
  if(steps.includes('experiment.select'))html+='<p class="danger">重新回放，LogLoss 更低的版本接收全部流量；持平则保留基线。</p>'
  return html
}
function editor(){
  if(!draft)loadDraft('publish')
  const {name,revision,steps,params,dirty}=draft
  const revisions=data.flows.filter(item=>item.name===name)
  const warning=workflowError(steps)
  const palette=Object.entries(actions).map(([key,label])=>`<button class="palette" data-add="${key}" draggable="true" data-do="add:${key}">${tile(key.split('.')[0])}${label}</button>`).join('')
  const nodes=steps.map((step,index)=>{
    const target=step.split('.')[0]
    return `<div class="edge"></div><div class="node row" draggable="true" data-index="${index}">
    <div class="actions">${tile(target)}<div>${index+1}. <b>${actions[step]}</b><small>${step}</small></div></div>
    <div class="actions">${btn(icon('up'),'up:'+index,'link',!index)}${btn(icon('down'),'down:'+index,'link',index===steps.length-1)}${btn(icon('close'),'remove:'+index,'link danger')}</div></div>`
  }).join('')
  const selectName=`<select id="flowName" aria-label="流程">${!revision?'<option value="">未部署草稿</option>':''}${names().map(key=>`<option value="${esc(key)}" ${key===name?'selected':''}>${title(key)}</option>`).join('')}</select>`
  const selectVersion=revision?`<select id="revision" aria-label="修订">${revisions.map(flow=>`<option value="${flow.revision}" ${flow.revision===revision?'selected':''}>r${flow.revision}${flow===revisions[0]?' · 最新':''}</option>`).join('')}</select>`:''
  return head('流程编排','选择服务节点，拖动排列执行顺序。部署后立即生效。',btn(icon('plus')+'新建','new')+btn('另存为','copy')+primary('部署流程','deploy','flows')+btn(icon('play')+'运行','run','',dirty||!revision))+
  `<div class="editor">
  ${box('服务节点',`<div class="pad"><small>点击追加或拖至画布</small>${palette}</div>`)}
  ${box(`<div class="actions">${selectName}${selectVersion}</div>`,`<div class="canvas"><div class="cap">开始</div>${nodes||empty('将服务节点拖到这里')}<div class="edge"></div><div class="cap">结束</div></div>`,dirty?pill('未部署','wait'):pill('已部署'))}
  ${box('流程设置',`<div class="pad"><label>流程标识<input id="draftName" maxlength="48" placeholder="如：灰度发布" value="${esc(name)}" ${revision?'readonly':''}></label>
  <div id="settings">${fields(steps,params,true)+schedulingFields(steps,params)}</div>
  <div class="caption">${steps.length} / 16 个节点 · ${new Set(steps.map(step=>step.split('.')[0])).size} 个服务</div>
  ${warning?'<p class="danger">'+warning+'</p>':'<p>输出自动传给下一节点，调用失败时停止。</p>'}
  <div class="list"><small>每次部署生成新修订。选择旧修订可直接运行或重新部署。</small></div></div>`)}
  </div>`
}
function change(mutator){
  mutator()
  draft.dirty=true
  render()
}
function insert(step,index,from){
  if(from==null&&draft.steps.length>=16)return notify('最多 16 个节点')
  change(()=>{
    if(from!=null)draft.steps.splice(from,1)
    draft.steps.splice(index,0,step)
  })
}
function bindDrag(){
  one('#draftName').oninput=event=>draft.name=event.target.value
  one('#flowName').onchange=event=>switchDraft(event.target.value)
  if(one('#revision'))one('#revision').onchange=event=>switchDraft(draft.name,Number(event.target.value))
  bindInputs(one('#settings'),draft)
  one('#settings').oninput=event=>{
    draft.params[event.target.name]=fieldValue(event.target.name,event.target.value)
    draft.dirty=true
    one('[data-do="run"]').disabled=true
    const badge=one('.editor>div:nth-child(2) .pill')
    badge.outerHTML=pill('未部署','wait')
  }
  let drag
  main.querySelectorAll('[draggable]').forEach(node=>{
    node.ondragstart=event=>{
      const from=node.dataset.index===undefined?null:Number(node.dataset.index)
      drag={from,step:node.dataset.add||draft.steps[from]}
      event.dataTransfer.setData('text/plain',drag.step)
    }
    node.ondragend=()=>{drag=null;highlight()}
  })
  function highlight(node){
    main.querySelectorAll('.over').forEach(item=>item.classList.remove('over'))
    node?.classList.add('over')
  }
  const canvas=one('.canvas')
  canvas.ondragover=event=>{
    if(!drag)return
    event.preventDefault()
    highlight(event.target.closest('.node'))
  }
  canvas.ondrop=event=>{
    event.preventDefault()
    if(!drag)return
    const node=event.target.closest('.node')
    let index=node?Number(node.dataset.index):draft.steps.length
    if(!node&&event.clientY<canvas.getBoundingClientRect().top+65)index=0
    insert(drag.step,index,drag.from)
  }
}
function switchDraft(name,revision){
  if(!draft.dirty||confirm('放弃未部署的草稿？'))loadDraft(name,revision)
  render()
}
function fieldValue(key,value){
  return (key==='optimizer'||key==='creator'||key.endsWith('_queue'))?value:Number(value)
}
function values(inputs){
  return Object.fromEntries(Object.entries(inputs).filter(([,value])=>value!=='').map(([key,value])=>[key,fieldValue(key,value)]))
}
async function deploy(){
  const name=draft.name.trim()
  if(!name)return notify('请填写流程标识')
  const warning=workflowError(draft.steps)
  if(warning)return notify(warning)
  const params={}
  for(const field of main.querySelectorAll('#settings [name]')){
    if(!field.reportValidity())return
    if(field.value)params[field.name]=fieldValue(field.name,field.value)
  }
  if(latest(name)&&latest(name).revision!==draft.revision&&!confirm('此标识已有其他修订，仍要部署为最新修订吗？'))return
  busy=true
  try{
    const revision=await api('/flows/'+encodeURIComponent(name),'PUT',{steps:draft.steps,params})
    draft={name,revision:revision.revision,steps:draft.steps,params}
    await refresh()
    notify('已部署 '+name+' r'+revision.revision)
  }finally{busy=false}
}
function businessSelector(workload){
  const options=data.applications.filter(a=>a.workload===workload).map(a=>[a.appkey,a.title+' · '+a.appkey])
  return '<label>业务应用<select name="appkey">'+optionList(Object.fromEntries(options),workload==='offline'?'recflow.train':'recflow.inference')+'</select></label>'
}
function launch(flow,overrides={}){
  const params={...flow.params,...overrides}
  const preset=data.configs.find(c=>c.id===params.config_id)
  if(overrides.config_id&&preset)Object.assign(params,preset.params,overrides)
  const offline=flow.steps.some(s=>['training.train','archive.save','experiment.replay'].includes(s))
  const text=businessSelector(offline?'offline':'online')+fields(flow.steps,params)+schedulingFields(flow.steps,params)
  const path=flow.steps.map(step=>actions[step]).join(' → ')
  dialog(title(flow.name)+' · r'+flow.revision,'<p class="list">'+path+'</p>'+text,'确认运行',({appkey,...inputs})=>{
    const args=values(inputs)
    for(const key of ['config_id','dataset_id','inference_queue'])if(key in inputs&&!inputs[key])args[key]=null
    return runFlow(flow,args,appkey)
  })
  if(flow.steps.includes('training.train')){
    bindInputs(modal)
    if(preset||overrides.appkey)modal.querySelector('[name=appkey]').value=overrides.appkey||preset.appkey
  }
}
async function runFlow(flow,inputs,appkey){
  busy=true
  notify('正在执行 '+flow.name+'，可在执行记录中查看节点进度')
  if(page==='tasks'){
    Object.assign(taskFilters,{queue:'',tenant:'',status:'',offset:0})
    refresh()
  }else if(data.platform.native&&flow.steps.includes('training.train')){
    monitorSelection.offline=''
    location.hash='offline'
  }else if(page!=='runs')location.hash='runs'
  try{
    const result=await api('/flows/'+encodeURIComponent(flow.name)+'/run?revision='+flow.revision,'POST',inputs,appkey)
    notify('执行 #'+result.run+' 完成'+(result.result.version?' · V'+result.result.version:''))
  }finally{
    busy=false
    await refresh()
  }
}
function predict(){
  dialog('单次在线预测',businessSelector('online')+'<label>请求来源<select name="origin">'+optionList({'':'按权重模拟',...zoneNames})+'</select></label>'+number('user','用户 ID',0,0,63)+number('item','物品 ID',4,0,63),'发起预测',async ({appkey,origin,...inputs})=>{
    const result=await api('/predict','POST',{...values(inputs),origin:origin||null},appkey)
    dialog('预测结果',`<div class="list"><small>命中 V${result.version} · 用户 ${inputs.user} / 物品 ${inputs.item} · ${result.latency_ms} ms</small><h1>${(100*result.probability).toFixed(3)}%</h1>点击概率</div>
      <p>${esc(result.routing?.origin)} → ${esc(result.routing?.idc)} · ${esc(result.routing?.instance)} · ${result.routing?.attempts} 次尝试</p><small>请求 ID：${esc(result.request_id||'打点失败')}</small><p>预测不等于曝光，仅在实际展示后上报行为。</p>
      <div id="feedback" data-appkey="${esc(appkey)}">${result.request_id?btn('上报曝光','exposure:'+result.request_id):''}</div>`)
  })
}
async function handle(op){
  const [action,key]=op.split(':'), index=Number(key)
  if(action.startsWith('ks-'))return clusterAction(action.slice(3),key)
  if(action.startsWith('dr-'))return drAction(action,key)
  if(action.startsWith('ml-'))return manageML(action,key)
  if(action==='close')return modal.close()
  if(action==='go'){location.hash=key;return}
  if(action==='refresh')return refresh()
  if(['appEdit','sourceNew','replica','replicaNew'].includes(action))return manageObservation(action,key)
  if(action==='monitor')return inspectMetrics(key)
  if(action==='reuse')return launch(latest('backup'),replayInputs(currentReport.info))
  if(action==='export')return exportMetrics()
  if(action==='series')return showSeries(index)
  if(action==='samples')return toggleSamples()
  if(action==='event')return eventDetails(key)
  if(action==='exposure'||action==='click')return submitEvent(key,action)
  if(action==='trace')return trace(key)
  if(action==='model')return dialog('模型版本 V'+index,pretty(data.versions.find(row=>row.version===index)))
  if(busy)return notify('请等待当前任务完成')
  if(action==='toggle'||action==='register'){
    const item=data.services.find(row=>row.name===key)
    if(item?.enabled&&!confirm('下线后，调用此服务的流程将停止。确认下线？'))return
    if(item)await api('/services/'+key+'?enabled='+!item.enabled,'PUT')
    else await api('/register/'+key,'POST',{})
    return refresh()
  }
  if(action==='unload'){
    if(!confirm('停止 V'+index+' 推理实例？快照将保留。'))return
    await api('/instances/'+key,'DELETE')
    return refresh()
  }
  if(action==='predict')return predict()
  if(action==='train')return launch(latest('backup'))
  if(action==='evaluate')return launch(latest('evaluate'))
  if(action==='publish')return launch(latest('publish'),key?{version:index,percent:100}:{version:active().candidate,percent:active().candidate?active().percent:100})
  if(action==='new')return switchDraft('')
  if(action==='copy')return change(()=>{draft.name='';draft.revision=0})
  if(action==='deploy')return deploy()
  if(action==='run')return launch(draft)
  if(action==='add')return insert(key,draft.steps.length)
  if(action==='remove')return change(()=>draft.steps.splice(index,1))
  if(action==='up'||action==='down')return insert(draft.steps[index],index+(action==='up'?-1:1),index)
}
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-do]')
  if(button)execute(()=>handle(button.dataset.do))
})
window.addEventListener('hashchange',navigate)
one('#refresh').innerHTML=icon('refresh')+'刷新'
setInterval(()=>{
  if(!document.hidden&&!modal.open&&['runs','train','home','queues','tasks'].includes(page)&&!main.contains(document.activeElement))refresh()
},2000)
navigate()
