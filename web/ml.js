const checkedJobs=new Set()
function includeOlderJobs(){
  const ids=new Set(data.jobs.map(j=>j.id))
  for(const run of data.runs)for(const step of run.trace){
    const out=step.output
    if(canonical(step.step)!=='training.train'||!out?.curve||!out.config||ids.has(out.training))continue
    if(!out.training||!out.validation)continue
    ids.add(out.training)
    const appkey=run.appkey||'recflow.train'
    const inputs=out.lineage||{appkey,options:out.config,dataset:{name:'synthetic',training:out.config.samples,validation:512}}
    data.jobs.push({id:out.training,appkey,started:step.started||run.started,ended:(step.started||run.started)+step.seconds,status:'completed',inputs,result:out})
  }
}
const presetName=p=>p?p.name+' · r'+p.revision:'手动配置'
const datasetName=d=>d?.id?d.name+' · v'+d.revision:'内置合成数据'
const byID=(items,id)=>items.find(x=>x.id===Number(id))
const inputOptions=(items,first,label)=>'<option value="">'+first+'</option>'+items.map(x=>`<option value="${x.id}">${esc(label(x))}</option>`).join('')
function lineageSummary(input){
  return `<span>配置 <b>${esc(presetName(input.preset))}</b></span><span>数据集 <b>${esc(datasetName(input.dataset))}</b></span>
    <span>训练 / 验证 <b>${input.dataset.training} / ${input.dataset.validation}</b></span>`
}
function replayInputs(info){
  const ref=info.lineage||info.inputs
  return {...(ref?.options||info.config),config_id:ref?.preset?.id,dataset_id:ref?.dataset?.id,appkey:ref?.appkey}
}
function paramsForm(params){
  if(data.platform.native)return trainingForm(params)
  return trainingForm({...params,embedding_dim:8,optimizer:'SGD'}).replaceAll(/<label>(PS 优化器|向量维度|KV 线程数|打点步间隔).*?<\/label>/g,'')+'<small>轻量模式固定使用 8 维 SGD。</small>'
}
function inputSelection(params){
  const preset=byID(data.configs,params.config_id)
  const select=(name,label,list,first,text)=>`<label>${label}<select name="${name}">${inputOptions(list,first,text).replace('value="'+params[name]+'"','value="'+params[name]+'" selected')}</select></label>`
  return select('config_id','配置版本',data.configs,'手动配置',c=>presetName(c)+' / '+c.appkey)+
    select('dataset_id','数据集版本',data.datasets,'内置合成数据',d=>datasetName(d)+' / '+d.training+' 训练')+
    '<small class="dataset-hint"></small>'+paramsForm({...preset?.params,...params})
}
function bindInputs(host,editing){
  const config=host.querySelector('[name=config_id]')
  if(!config)return
  const dataset=host.querySelector('[name=dataset_id]')
  const app=host.querySelector('[name=appkey]')
  config.onchange=()=>{
    const preset=byID(data.configs,config.value)
    if(!preset)return
    if(app)app.value=preset.appkey
    for(const [key,value] of Object.entries(preset.params)){
      const field=host.querySelector('[name='+key+']')
      if(field)field.value=value
      if(editing&&field)editing.params[key]=value
    }
  }
  dataset.onchange=()=>{
    const d=byID(data.datasets,dataset.value)
    host.querySelector('.dataset-hint').textContent=d?'训练 '+d.training+' 条 · 验证 '+d.validation+' 条 · 读取固定版本快照':'按随机种子生成训练和验证样本'
    host.querySelector('[name=samples]').parentElement.hidden=!!d
  }
  dataset.onchange()
}
function configPage(){
  const current=new Set()
  const rows=data.configs.map(c=>{
    const group=c.appkey+'/'+c.name,top=!current.has(group)
    current.add(group)
    return [`<b>${esc(c.name)}</b><small>${esc(c.appkey)}</small>`,'r'+c.revision+' '+(top?pill('最新'):'')+(c.parent?'<small>回滚生成</small>':''),
      c.params.optimizer+' · '+c.params.epochs+' 轮',c.params.learning_rate,c.params.batch_size,date(c.created),
      link('对比','ml-diff:'+c.id)+link('新修订','ml-config:'+c.id)+(!top?link('回滚','ml-rollback:'+c.id):'')+btn('训练','ml-fromConfig:'+c.id)]
  })
  return head('配置中心','每次保存生成新修订。任务和工作流固定使用选定版本，回滚不会修改历史记录。',primary('新建配置','ml-config','plus'))+
    box('训练配置',table(['配置 / 应用','版本','优化器','学习率','Batch Size','发布时间','操作'],rows))
}
function datasetPage(){
  const rows=data.datasets.map(d=>[`<b>${esc(d.name)}</b><small>${esc(d.source.toUpperCase())} · ${d.uri.startsWith('s3://')?'对象存储':'本地'}</small>`,
    'v'+d.revision,d.training,d.validation,percent(d.positives/(d.training+d.validation)),esc(d.digest.slice(0,12)),date(d.created),
    link('预览','ml-preview:'+d.id)+link('新版本','ml-import:'+d.id)+btn('训练','ml-fromData:'+d.id)])
  return head('数据集管理','同名导入生成新版本。训练读取已校验的快照，源文件后续修改不影响历史版本。',primary('导入数据','ml-import','plus'))+
    '<div class="stack">'+box('数据集版本',table(['名称 / 来源','版本','训练样本','验证样本','正样本率','SHA-256','创建时间','操作'],rows))+
    box('内置合成数据','<p class="pad">64 个用户 × 64 个物品，按随机种子抽取训练样本并留出 512 个验证样本。</p>',btn('新建训练','train'))+'</div>'
}
function jobTable(){
  const rows=data.jobs.map(j=>{
    const info=j.inputs
    return [`<input type="checkbox" aria-label="对比 ${j.id.slice(0,8)}" data-compare="${j.id}" ${checkedJobs.has(j.id)?'checked':''} ${j.status==='completed'?'':'disabled'}>`,
      `<b>${j.id.slice(0,8)}</b><small>${esc(j.appkey)}</small>`,stateLabel(j.status),esc(datasetName(info.dataset)),esc(presetName(info.preset)),
      formatMetric(j.result.validation?.val_loss),formatMetric(j.result.validation?.auc),date(j.started),
      link('详情','ml-job:'+j.id)+btn('复用','ml-reuse:'+j.id)]
  })
  return box('训练服务 · 最近任务',table(['选择','任务 / 应用','状态','数据集','配置','验证 Loss','AUC','开始时间','操作'],rows),btn('比较任务','ml-compare','primary'))
}
document.addEventListener('change',e=>{
  const id=e.target.dataset.compare
  if(!id)return
  if(!e.target.checked)checkedJobs.delete(id)
  else if(checkedJobs.size<2)checkedJobs.add(id)
  else{e.target.checked=false;notify('最多选择两个任务')}
})
function compareJobs(){
  const jobs=[...checkedJobs].map(key=>data.jobs.find(j=>j.id===key)).filter(Boolean)
  if(jobs.length!==2)return notify('请先勾选两个已完成任务')
  const [a,b]=jobs.map(j=>j.inputs)
  const same=a.dataset.digest&&a.dataset.digest===b.dataset.digest||!a.dataset.id&&!b.dataset.id&&a.options.seed===b.options.seed
  const rows=[['数据集',j=>esc(datasetName(j.inputs.dataset))],['配置',j=>esc(presetName(j.inputs.preset))],['训练样本',j=>j.inputs.dataset.training],
    ['平均吞吐 (样本/s)',j=>formatMetric(j.result.perf?.throughput)],['平均步耗时 (ms)',j=>formatMetric(j.result.perf?.step_ms)],
    ['Checkpoint (ms)',j=>formatMetric(j.result.perf?.checkpoint_ms)],['总耗时 (s)',j=>(j.ended-j.started).toFixed(2)],['验证 Loss',j=>formatMetric(j.result.validation.val_loss)],
    ['验证 AUC',j=>formatMetric(j.result.validation.auc)],['准确率',j=>percent(j.result.validation.accuracy)],
    ...Object.keys(trainingNames).filter(k=>k!=='samples').map(k=>[trainingNames[k],j=>esc(j.inputs.options[k])])]
  dialog('训练任务对比',(same?'':'<p class="danger">验证数据不同，指标差异不能直接归因于训练参数。</p>')+
    plot(jobs.map((j,i)=>sampleLine(j.result.curve.map((y,x)=>[x,y]),j.id.slice(0,8)+' · Loss',colors[i])),'Epoch')+
    table(['指标 / 配置',...jobs.map(j=>j.id.slice(0,8))],rows.map(([name,read])=>[name,...jobs.map(read)])))
}
async function manageML(op,key){
  const c=byID(data.configs,key),d=byID(data.datasets,key),j=data.jobs?.find(x=>x.id===key)
  const save=async (action,body)=>{
    const result=await api('/manage/'+action,'POST',body)
    await refresh()
    notify('已保存 '+result.name+' · 版本 '+result.revision)
  }
  if(op==='ml-job')return dialog('训练任务 '+key.slice(0,8),pretty(j))
  if(op==='ml-reuse')return launch(latest('backup'),replayInputs(j))
  if(op==='ml-compare')return compareJobs()
  if(op==='ml-fromConfig')return launch(latest('backup'),{config_id:c.id})
  if(op==='ml-fromData')return launch(latest('backup'),{dataset_id:d.id})
  if(op==='ml-config'){
    dialog(c?'发布新修订':'新建配置',businessSelector('offline')+`<label>配置名称<input name="name" required maxlength="48" value="${esc(c?.name)}"></label>`+paramsForm(c?.params||{}),'发布',({appkey,name,...inputs})=>{
      const params=values(inputs)
      if(!data.platform.native)params.embedding_dim=8
      return save('configs',{appkey,name,params})
    })
    if(c)one('dialog [name=appkey]').value=c.appkey
  }
  if(op==='ml-diff'){
    const prev=data.configs.find(other=>other.name===c.name&&other.appkey===c.appkey&&other.revision<c.revision)
    dialog('配置 · '+esc(presetName(c)),table(['参数',prev?'r'+prev.revision:'之前','r'+c.revision],
      Object.entries(c.params).map(([k,v])=>[trainingNames[k]||esc(k),esc(prev?.params[k]??'—'),prev&&v!==prev.params[k]?'<b class="link">'+esc(v)+'</b>':esc(v)])))
  }
  if(op==='ml-rollback'&&confirm('将 '+presetName(c)+' 重新发布为最新修订？'))return save('rollback',{id:c.id})
  if(op==='ml-preview'){
    const snapshot=await api('/manage/read','POST',{id:d.id})
    dialog(esc(datasetName(d))+' · 样本预览',sampleView({...snapshot.meta,rows:snapshot.rows})+
      '<p class="ml-uri">快照 '+esc(d.uri)+'</p>')
  }
  if(op==='ml-import')importDataset(d,save)
}

function sampleView({details={},training,validation,rows}){
  const fields=Object.entries(details.columns||{}).map(([k,v])=>esc(k)+' ('+esc(v)+')').join('，')
  return (details.path?'<p class="ml-uri">'+esc(details.path)+'</p>':'')+
    (fields?'<p>'+esc(details.format.toUpperCase())+' · '+details.files+' 个文件</p><p>'+fields+'</p>':'')+
    '<p>训练 '+training+' 条，验证 '+validation+' 条。每组最多显示 6 条。</p>'+
    table(['分组','用户','物品','标签'],Object.entries(rows).flatMap(([split,items])=>
      items.slice(0,6).map(row=>[esc(split),...row])))
}

function importDataset(d,save){
  dialog('导入数据集',`<label>数据集名称<input name="name" maxlength="48" required value="${esc(d?.name)}"></label>
    <label>导入来源<select name="source"><option value="csv">上传或粘贴 CSV</option><option value="parquet">上传 Parquet</option><option value="s3">MinIO / S3 · imports/</option><option value="hdfs">HDFS 文件或目录</option></select></label>
    <div id="mlCSV"><button type="button" id="mlExample">填入示例</button> <input type="file" accept=".csv" aria-label="选择 CSV"><label>CSV 内容<textarea name="content" rows="6" required placeholder="user,item,label,split&#10;0,1,1,train&#10;2,3,0,validation"></textarea></label></div>
    <label hidden>Parquet 文件<input type="file" id="mlParquet" accept=".parquet" required disabled></label>
    <label hidden><span id="mlLocation"></span><input name="path" maxlength="2048" required disabled></label>
    <label hidden>文件格式<select name="format" disabled><option value="auto">按扩展名识别</option><option value="csv">CSV</option><option value="parquet">Parquet</option></select></label>
    <p id="mlHelp"></p>
    <p>user 和 item 为 0–63 的整数，组合不可重复。label 为 0 或 1。可选 split 为 train 或 validation，省略时取合并后的末尾约 20% 验证。</p>
    <button type="button" id="mlInspect">预览数据</button>
    <div id="mlSample" aria-live="polite"></div><p id="mlError" role="alert"></p>`,'校验并导入',()=>{})
  const form=one('dialog form'), {source,path,content,format}=form.elements
  const parquet=one('#mlParquet'), view=one('#mlSample'), error=one('#mlError')
  const inspect=one('#mlInspect'), submit=form.querySelector('[type=submit]')
  let digest
  function reset(){
    view.replaceChildren()
    error.textContent=''
    digest=undefined
  }
  function choose(){
    reset()
    const hdfs=source.value==='hdfs',remote=hdfs||source.value==='s3'
    for(const input of [path,format])input.disabled=input.parentElement.hidden=!remote
    parquet.disabled=parquet.parentElement.hidden=source.value!=='parquet'
    content.disabled=one('#mlCSV').hidden=source.value!=='csv'
    one('#mlLocation').textContent=hdfs?'HDFS 完整 URI、绝对路径或相对路径':'imports/ 下的相对文件路径'
    path.placeholder=hdfs?'hdfs://cluster/user/rec/dt=20261230/':'clicks.parquet'
    one('#mlHelp').textContent=(hdfs?'只读配置的导入根目录。递归读取，混合目录请指定格式。最多 32 个文件，合计 8 MiB。':'')+
      '单个 UTF-8 CSV 最多 512 KiB，Parquet 最多 8 MiB。'
  }
  if(d){
    source.value=d.source
    path.value=d.details?.path||''
    format.value=d.details?.format||'auto'
  }
  choose()
  form.oninput=e=>{if(e.target.name!=='name')reset()}
  source.onchange=()=>{path.value='';format.value='auto';choose()}
  one('#mlExample').onclick=()=>{
    reset()
    content.value='user,item,label,split\n'+Array.from({length:256},(_,i)=>[Math.floor(i/16),i%16,Number(Math.floor(i/16)%4===i%4),i<208?'train':'validation'].join(',')).join('\n')
  }
  one('#mlCSV [type=file]').onchange=async e=>{
    const file=e.target.files[0]
    if(!file)return
    reset()
    content.value=''
    if(file.size>524288){error.textContent='文件不能超过 512 KiB';return}
    content.value=await file.text()
    reset()
  }
  async function request(preview){
    const body=Object.fromEntries(new FormData(form))
    const controls=Array.from(form.elements).filter(el=>!el.disabled)
    controls.forEach(el=>el.disabled=true)
    error.textContent=preview?'正在读取并校验…':'正在导入…'
    try{
      if(body.source==='parquet'){
        const file=parquet.files[0]
        if(!file)throw Error('请选择 Parquet 文件')
        if(file.size>8388608)throw Error('文件不能超过 8 MiB')
        const bytes=new Uint8Array(await file.arrayBuffer())
        let binary=''
        for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768))
        body.content=btoa(binary)
      }
      if(preview){
        reset()
        view.textContent='正在读取并校验…'
        const sample=await api('/manage/preview','POST',body)
        digest=sample.digest
        view.innerHTML=sampleView(sample)
        view.scrollIntoView({block:'nearest'})
      }else{
        await save('datasets',{...body,preview_digest:digest})
        if(form.isConnected)modal.close()
      }
    }catch(e){
      if(preview)view.replaceChildren()
      error.textContent=e.message
    }finally{
      controls.forEach(el=>el.disabled=false)
    }
  }
  inspect.onclick=()=>request(true)
  form.onsubmit=e=>{e.preventDefault();if(!submit.disabled)request(false)}
}
