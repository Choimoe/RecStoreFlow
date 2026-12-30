const taskFilters={tenant:'',queue:'',status:'',offset:0}
const taskStates={queued:'排队中',starting:'启动中',running:'运行中',stopping:'停止中',stopped:'已停止',failed:'失败',interrupted:'已中断',completed:'已完成'}
const placement=kind=>Object.fromEntries(['bj','sh','gz'].map(site=>{
  const name=site+'-recstore-'+kind
  return [name,name]
}))
function resourceFields(prefix,r){
  return '<div class="ks-res">'+number(prefix+'cpu','CPU 核数',r.cpu,1,4096)+number(prefix+'memory','内存 GiB',r.memory,1,65536)+number(prefix+'gpu','A100 卡数',r.gpu,0,512)+'</div>'
}
const creatorField=value=>`<label>创建人<input required name="creator" maxlength="32" pattern="[a-z][a-z0-9_\\-]{0,31}" value="${esc(value)}"></label>`
function schedulingFields(steps,params){
  const train=steps.includes('training.train'),serve=steps.includes('inference.restore')
  if(!train&&!serve)return ''
  let html='<h3>K8s 调度</h3>'+creatorField(params.creator||(train?'alice':'bob'))
  if(train)html+='<label>训练队列<select name="training_queue">'+optionList(placement('training'),params.training_queue)+'</select></label>'+resourceFields('training_',{cpu:params.training_cpu??4,memory:params.training_memory??8,gpu:params.training_gpu??1})
  if(serve)html+='<label>推理队列<select name="inference_queue">'+optionList({'':'全部启用机房',...placement('inference')},params.inference_queue)+'</select></label><small>每个机房分别占用配额，已有副本沿用原配置。</small>'+resourceFields('inference_',{cpu:params.inference_cpu??2,memory:params.inference_memory??4,gpu:params.inference_gpu??0})
  return html
}
function queuePage(){
  const quota=(q,k)=>`<b>${q.scheduled[k]}</b> / ${q[k]}<meter min="0" max="${q[k]||1}" value="${q.scheduled[k]}"></meter>`
  return head('队列管理','资源按调度量 / 交付量显示。CPU、内存和 A100 均为模拟配额。',btn('查看实验','go:tasks'))+
    box('机房与租户',table(['队列','位置','CPU 核','内存 GiB','A100 卡','排队数','操作'],data.queues.map(q=>[
      link(q.name,'ks-filter:'+q.name),q.site+' · '+q.idc,...['cpu','memory','gpu'].map(k=>quota(q,k)),q.waiting,link('调整交付量','ks-resize:'+q.name)
    ])))
}
function taskPage(){
  const filter=(key,label,items)=>`<select aria-label="${label}" data-filter="${key}">${optionList({'':label,...items},taskFilters[key])}</select>`
  const queues=data.queues.filter(q=>!taskFilters.tenant||q.tenant===taskFilters.tenant)
  const filters=filter('tenant','全部租户',{'recstore-training':'recstore-training','recstore-inference':'recstore-inference'})+
    filter('queue','全部队列',Object.fromEntries(queues.map(q=>[q.name,q.name])))+filter('status','全部状态',taskStates)
  return head('实验管理','训练按作业调度，推理按机房和版本保留副本。训练归档后显示正式版本号。',btn('队列管理','go:queues')+btn('发布推理','ks-publish','',busy)+btn('提交训练','ks-train','primary',busy))+
    box('实验列表',table(['实验名称','创建人','提交时间','状态','队列','操作'],data.tasks.map(r=>[
      `<div class="ks-name">${esc(r.name)}</div>`,esc(r.creator),date(r.created),
      pill(taskStates[r.status],['failed','interrupted'].includes(r.status)?'bad':['queued','starting','stopping'].includes(r.status)?'wait':''),
      esc(r.queue),link('详情','ks-detail:'+r.id)+link('克隆','ks-clone:'+r.id)+
      (['queued','running'].includes(r.status)||r.status==='starting'&&r.kind==='training'?link('停止','ks-stop:'+r.id):['stopped','failed','interrupted'].includes(r.status)?link('恢复','ks-resume:'+r.id):'')
    ]))+`<div class="section">第 ${taskFilters.offset/100+1} 页<div class="tools">${btn('上一页','ks-prev','',!taskFilters.offset)+btn('下一页','ks-next','',data.tasks.length<100)}</div></div>`,filters)
}
main.addEventListener('change',e=>{
  const k=e.target.dataset.filter
  if(!k||page!=='tasks')return
  taskFilters[k]=e.target.value
  if(k==='tenant')taskFilters.queue=''
  taskFilters.offset=0
  refresh()
})
function taskDetails(r){
  const shared=r.pids.length===1
  const logs=r.events.map(e=>date(e.ts)+'  '+e.msg).join('\n')
  const config={appkey:r.appkey,queue:r.queue,cpu:r.cpu,memoryGiB:r.memory,A100:r.gpu,...r.inputs.lineage?.options}
  return `<div class="ks-detail"><b>${esc(r.name)}</b><p>${esc(r.creator)} · ${taskStates[r.status]} · ${date(r.created)}</p>
    <p>启动 ${r.started?date(r.started):'—'}　结束 ${r.ended?date(r.ended):'—'}</p>
    <p>实验 ID　${r.id} ${r.parent?link('来源实验','ks-detail:'+r.parent):''}</p>
    <details open><summary>运行配置参数</summary>${pretty(config)}</details>
    <details open><summary>运行日志</summary><pre>${esc(logs)}</pre>${Object.entries(r.logs).map(([k,v])=>'<b>'+k+'</b><pre>'+esc(v)+'</pre>').join('')}</details>
    <details><summary>输入输出</summary><b>输入</b>${pretty(r.inputs)}<b>输出</b>${pretty(r.output)}</details>
    <details open><summary>资源监控</summary><p>${shared?'共享服务进程，包含并发任务':r.pids.length?'Worker 与 PS 进程合计':'等待采样'} · A100 仅模拟配额</p>
    ${table(['采样时间','CPU 核','RSS MiB'],r.samples.slice().reverse().map(s=>[date(s.ts),s.cores??'—',s.rss]))}</details></div>`
}
async function clusterAction(action,id){
  if(action==='train'||action==='publish'){
    const [flows,applications,configs,datasets,versions,routes]=await Promise.all(
      ['/flows','/applications','/inspect/configs','/inspect/datasets','/inspect/versions','/inspect/routes'].map(path=>api(path)))
    if(action==='publish'&&!versions.length)return notify('请先训练并归档模型')
    for(const flow of flows)flow.steps=flow.steps.map(canonical)
    Object.assign(data,{flows,applications,configs,datasets,versions,routes})
    return handle(action)
  }
  if(action==='filter'){
    Object.assign(taskFilters,{queue:id,tenant:'',status:'',offset:0})
    location.hash='tasks'
    return
  }
  if(['next','prev'].includes(action)){
    taskFilters.offset+=action==='next'?100:-100
    return refresh()
  }
  if(action==='resize'){
    const q=data.queues.find(q=>q.name===id)
    return dialog('调整交付量',q.name+resourceFields('',q),'保存',async inputs=>{
      await api('/k8s/queues/'+id,'PUT',values(inputs))
      await refresh()
    })
  }
  const url='/k8s/experiments/'+id
  if(action==='detail'){
    const r=await api(url)
    return dialog('实验详情　'+link('刷新','ks-detail:'+id),taskDetails(r))
  }
  const r=data.tasks.find(r=>r.id===id)
  let body='<p>'+esc(r.name)+'</p>'
  if(action==='clone'){
    body+=creatorField(r.creator)+'<label>目标队列<select name="queue">'+optionList(placement(r.kind),r.queue)+'</select></label>'+resourceFields('',r)
    if(r.kind==='inference')data.versions=await api('/inspect/versions')
    if(r.kind==='inference')body+='<label>模型版本<select name="version">'+optionList(Object.fromEntries(data.versions.map(v=>[v.version,'V'+v.version])),r.version)+'</select></label><p>选择尚未部署该版本的机房。克隆只加载副本，不切换流量。</p>'
  }else if(action==='resume')body+='<p>'+(r.kind==='training'?'按原配置从头训练并归档新版本。':'在原队列重新加载该版本，不切换流量。')+'</p>'
  else body+='<p>已接入线上流量的版本需要先切换流量。</p>'
  const title={clone:'克隆',resume:'恢复',stop:'停止'}[action]
  dialog(title+'实验',body,'确认'+title,async inputs=>{
    notify('正在'+title+'实验')
    try{
      await api(url+'/'+action,'POST',values(inputs))
      notify(title+'请求已执行')
    }finally{await refresh()}
  })
}
