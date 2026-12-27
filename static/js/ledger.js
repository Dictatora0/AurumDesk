"use strict";
const $ = id => document.getElementById(id);
const write=(id,value)=>{$(id).textContent=value;};
const el=(tag,value,cls)=>{
  const node=document.createElement(tag);
  if(value!=null) node.textContent=value;
  if(cls) node.className=cls;
  return node;
};
function button(label,handler,cls="link"){
  const b=el("button",label,cls);
  b.type="button";
  b.onclick=handler;
  return b;
}
const now=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,19);
const dateAt=t=>new Date((t+28800)*1000).toISOString().slice(0,19).replace("T"," ");
const sideNames={buy:"买入",sell:"卖出",opening:"期初"};
const states={corrected:"已更正",void:"已撤销",replaced:"已替换期初"};
const modeNames={piece:"整件",gram:"每克",share:"每份"};
const fund=a=>["etf","fund"].includes(a.kind);
const cash=(v,sign=false)=>{
  if(v==null)return "—";
  const parts=String(v).split(".");
  const whole=parts[0].replace(/^-/, "").replace(/\B(?=(\d{3})+(?!\d))/g,",");
  return (v<0?"−":sign&&v>0?"+":"")+"¥"+whole+"."+(parts[1]||"").padEnd(2,"0");
};
const tone=x=>x>0?"up":x<0?"down":"";
let data, page=0, busy=false, generation=0, timer, editRow, quoted, preview;
function inform(msg,sticky=false){
  clearTimeout(timer);
  write("feedback",msg);
  $("feedback").hidden=false;
  if(!sticky) timer=setTimeout(()=>$("feedback").hidden=true,4200);
}
async function api(path,method="GET",body){
  const res=await fetch("/api/v2/"+path,{method,cache:"no-store",
    headers:{"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
  if(res.status===401)throw Error("会话已过期，请从菜单栏重新打开个人账本");
  const result=await res.json().catch(()=>null);
  if(!res.ok||result==null)throw Error(typeof result?.detail==="string"?result.detail:"操作失败，请核对输入和本机服务");
  return result;
}
async function refresh(){
  const req=++generation;
  try{
    const next=await api("ledger");
    if(req!==generation||document.querySelector("dialog[open]"))return;
    data=next;
    write("connection","本机账本 · "+now().slice(11,16)+" 更新");
    render();
  }catch(err){
    write("connection","本机连接异常");
    inform(err.message,true);
  }
}
async function execute(form,fn){
  if(busy)return;
  busy=true;
  const err=form?.querySelector(".error");
  if(err)err.textContent="";
  try{
    const message=await fn();
    if(!message)return;
    form?.closest("dialog").close();
    page=0;
    inform(message);
    await refresh();
  }catch(e){
    if(err) err.textContent=e.message;
    else inform(e.message,true);
  }finally{busy=false;}
}
function render(){
  const t=data.totals;
  const ref=data.benchmark;
  write("value",cash(t.reference));
  write("coverage",t.count?(t.count-t.unpriced)+" / "+t.count+" 项已估值"+(t.unpriced?" · 合计仅含已估值资产":" · 按资产分别计量"):"暂无持仓 · 仅汇总已估值资产");
  write("cost",cash(t.cost));
  write("cost-note",t.unknown_cost?t.unknown_cost+" 项成本未知，未计入":"含买入手续费");
  write("unrealized",cash(t.unrealized,true));
  write("float-note",t.no_profit?t.no_profit+" 项待核对，未计入":"参考市值减持仓成本");
  write("realized",cash(t.realized,true));
  write("closed-note",t.unknown_realized?t.unknown_realized+" 项成本未知，未计入":"扣除卖出手续费");
  write("liquidation",cash(t.liquidation));
  write("cash-note",t.no_buyback?t.no_buyback+" 项待报价 · 不含基金":"仅投资金和首饰");
  write("benchmark",ref?ref.source+"　"+cash(ref.price)+" / 克　·　"+ref.at:"暂无有效 Au99.99 报价或官方日线");
  $("legacy").hidden=!data.legacy;
  if(data.legacy)write("legacy-text","旧版持仓待核对　"+data.legacy.quantity+" 克，成本 "+cash(data.legacy.amount)+"。当前合计暂未计入。");
  $("empty").hidden=!!t.count;
  $("opening").hidden=!t.count;
  const holdings=$("holdings");
  holdings.replaceChildren();
  for(const a of data.assets.filter(a=>+a.quantity>0)){
    const row=el("div",null,"asset");
    function cell(label,amount,note,cls){
      const item=el("div");
      item.append(el("small",label),el("b",amount,cls),el("small",note));
      row.append(item);
    }
    const jewelry=a.kind==="jewelry";
    cell(a.name,a.quantity+" "+a.unit,jewelry?"含金 "+a.fine_grams+" 克":(a.average==null?"均价未知":"均价 "+a.average+" 元/"+a.unit));
    cell("剩余成本",a.cost==null?"成本未知":cash(a.cost),"已实现 "+cash(a.realized,true));
    cell("参考市值",a.reference==null?"待估值":cash(a.reference),"浮动 "+cash(a.unrealized,true),tone(a.unrealized));
    if(fund(a)){
      const feed=data.funds.items.find(f=>f.key===a.key);
      const missing=!feed?"仅支持手动报价":!feed.enabled?"自动采集已暂停":feed.stale?"自动报价已过期":feed.error||"等待自动报价";
      cell(a.kind==="etf"?"每份价格":"份额净值",a.quote?a.quote.price+" 元":"—",a.quote?.auto?a.quote.source:a.quote?"手动报价":missing);
    }else{
      cell("预计变现净额",a.liquidation==null?"待报价":cash(a.liquidation),"变现盈亏 "+cash(a.net_gain,true),tone(a.net_gain));
    }
    const tools=el("div",null,"line");
    tools.append(button(fund(a)?"更新价格":jewelry?"回收报价":"回购报价",()=>showQuote(a),""),
      button("卖出",()=>trade("sell",a)));
    row.append(tools);
    const notes=[];
    if(jewelry)notes.push("毛重 "+a.details.weight+" 克　纯度 "+a.details.purity+"%　已含工费 "+cash(a.details.craft));
    const q=a.quote;
    if(q){
      if(!a.quote_valid)notes.push("持仓发生变化，需重新报价");
      notes.push(q.source+" · "+q.at+" · "+modeNames[q.mode]+" "+q.price+" 元"+
        (fund(a)?"":q.included?" · 已扣费":" · 另扣 "+cash(q.fee)));
    }
    if(notes.length)row.append(el("p",notes.join("　|　"),"fine"));
    holdings.append(row);
  }
  const filter=$("filter"),key=filter.value;
  filter.replaceChildren(new Option("全部资产",""),...data.assets.map(a=>new Option(a.name,a.key)));
  if(data.assets.some(a=>a.key===key))filter.value=key;
  write("audit-label","更正与撤销记录 · "+data.audit.length);
  $("audit").replaceChildren(...data.audit.map(r=>{
    const p=el("p","#"+r.id+"　"+r.name+"　"+sideNames[r.side]+"　"+r.quantity+r.unit+"　"+states[r.state]+"　"+r.changed.replace("T"," ").slice(0,19)+"　");
    p.append(button("查看原记录",()=>detail(r)));
    return p;
  }));
  write("batch-label","历史导入记录 · "+data.imports.length);
  $("batches").replaceChildren(...data.imports.map(r=>el("p",r.filename+"　"+dateAt(r.confirmed))));
  plansUI.render();
  fundsUI.render();
  historyRows();
}
function historyRows(){
  if(!data)return;
  const list=data.transactions.filter(r=>(!$("filter").value||$("filter").value===r.key)&&(!$("direction").value||$("direction").value===r.side));
  const start=page*30, rows=$("rows");
  rows.replaceChildren();
  for(const r of list.slice(start,start+30)){
    const tr=el("tr");
    const name=el("td",r.name);
    name.append(el("small",r.channel||"未填渠道"));
    if(plansUI.links.has(r.id))name.append(el("small",plansUI.links.get(r.id),"trade-batch"));
    const ops=el("td");
    ops.append(button("详情",()=>detail(r)),button("更正",()=>trade(r.side,null,r)),button("撤销",()=>{
      if(!confirm("撤销 #"+r.id+" "+r.name+" 的"+sideNames[r.side]+"记录？后续流水会重算，原记录保留。"))return;
      execute(null,async()=>{
        await api("transactions/"+r.id+"?version="+data.version,"DELETE");
        return "已撤销并重新核算";
      });
    }));
    tr.append(el("td",r.at),name,el("td",sideNames[r.side]),el("td",r.quantity+" "+r.unit),el("td",cash(r.cash)),
      el("td",cash(r.fee)),el("td",cash(r.profit,true),tone(r.profit)),ops);
    [...tr.children].forEach((cell,i)=>{cell.dataset.label=["成交时间","资产 / 渠道","方向","数量","实付 / 实收","手续费","已实现盈亏",""][i];});
    rows.append(tr);
  }
  $("no-rows").hidden=!!list.length;
  write("count","共 "+list.length+" 笔"+(list.length>30?"　·　第 "+(page+1)+" 页":""));
  $("prev").disabled=page===0;
  $("next").disabled=start+30>=list.length;
}
function detail(r){
  const list=$("details");
  list.replaceChildren();
  const batch=data.imports.find(b=>b.token===r.batch);
  const fields=[["流水编号","#"+r.id],["关联计划",plansUI.links.get(r.id)],["原流水",r.previous?"#"+r.previous:null],["资产",r.name],["成交时间",r.at],["方向",sideNames[r.side]],
    ["数量",r.quantity+" "+r.unit],["金额",cash(r.amount)],["金额口径",r.side==="opening"?"期初总成本":r.basis==="net"?"已含手续费":"未含手续费"],
    ["手续费",cash(r.fee)],["已含工费",r.craft?cash(r.craft):null],["首饰毛重",r.weight?r.weight+" 克":null],["纯度",r.purity?r.purity+"%":null],
    ["结转成本",r.transferred?cash(r.transferred):null],["已实现盈亏",r.side==="sell"?cash(r.profit,true):null],["剩余数量",r.balance],
    ["剩余成本",r.balance?cash(r.remaining_cost):null],["渠道",r.channel],["成交编号",r.external_id],["来源",batch?batch.filename+" 第 "+r.line+" 行":"手动录入"],["备注",r.note]];
  for(const [k,v] of fields)if(v)list.append(el("dt",k),el("dd",v));
  $("detail").showModal();
}
const form=$("trade"),field=k=>form.elements.namedItem(k);
function trade(side,asset=null,record=null,legacy=false,batchId=null){
  if(!data)return;
  form.reset();
  editRow=record;
  $("trade-plan").replaceChildren();
  write("trade-title",record?"更正流水 #"+record.id:side==="opening"?"登记期初持仓":sideNames[side]+"记录");
  form.querySelector(".error").textContent="";
  const values=record||(legacy?data.legacy:asset?{kind:asset.kind,...asset.details,quantity:asset.quantity}:{});
  field("side").value=side;
  field("kind").disabled=false;
  for(const k of ["kind","form","pieces","premium","quantity","channel","code","share","item","weight","purity","craft","external_id","note","basis","fee","amount"]){
    if(values[k]!=null)field(k).value=values[k];
  }
  field("at").value=values.at?values.at.replace(" ","T"):now();
  field("kind").disabled=!!record;
  setup(batchId);
  $("trade-modal").showModal();
}
function setup(batchId=null){
  const kind=field("kind").value,side=field("side").value,initial=side==="opening",item=kind==="jewelry";
  const key=kind==="gold"?"gold":kind+":"+field("code").value.trim()+":"+(kind==="fund"?field("share").value.trim().toUpperCase():"");
  plansUI.prepareTrade(batchId||$("trade-plan").value,key);
  const bullion=kind==="gold" && ["coin","bar"].includes(field("form").value);
  const scopes={item,bullion,gold:kind==="gold",purity:bullion||(item&&side!=="sell"),batch:!editRow&&side==="buy"&&$("trade-plan").options.length>1,physical:item&&side!=="sell",fund:["etf","fund"].includes(kind),share:kind==="fund",deal:!initial,
    price:!initial&&field("basis").value==="gross"};
  for(const label of form.querySelectorAll("[data-for]")){
    label.hidden=!scopes[label.dataset.for];
    label.querySelector("input,select").disabled=label.hidden;
  }
  field("quantity").readOnly=item;
  if(item)field("quantity").value="1";
  const unit=item?"件":kind==="gold"?"克":"份";
  write("qty-label",bullion?"合计纯金克重（克）":"数量（"+unit+"）");
  write("time-label",(initial?"期初截止时间":"成交时间")+" · 北京时间");
  write("price-label","或填单价（元/"+unit+"）");
  write("amount-label",initial?"含费总成本（可留空）":field("basis").value==="gross"?"成交金额（元）":side==="buy"?"实付金额（元）":"实收金额（元）");
  write("trade-tip",initial?"此时间及以前的交易已包含在期初中。成本未知请留空。":
    (scopes.price?"金额和单价可任选一项。":"已含手续费的金额不会重复加减费用。")+
    (item?"首饰金额应已包含工费。":"")+(kind==="gold"?"投资金按纯金克重合并计成本，保留渠道与实物明细。":""));
  estimate();
}
function estimate(){
  const q=+field("quantity").value, side=field("side").value;
  const amount=+field("amount").value||(!field("unit_price").disabled?+field("unit_price").value*q:0);
  const delta=field("basis").value==="gross"?+field("fee").value*(side==="buy"?1:-1):0;
  write("trade-sum",side!=="opening"&&amount>0&&Number.isFinite(amount+delta)?
    (side==="buy"?"预计实付　":"预计实收　")+cash((amount+delta).toFixed(2)):"");
}
function approveLegacy(){
  return !data.legacy||confirm("旧版有 "+data.legacy.quantity+" 克持仓。新账本将成为投资金持仓的计算依据，旧记录仍保留。已核对并确认切换？");
}
form.onsubmit=e=>{
  e.preventDefault();
  execute(form,async()=>{
    const entry=Object.fromEntries(new FormData(form));
    entry.kind=field("kind").value;
    const association=entry.batch_id?{batch_id:Number(entry.batch_id)}:{};
    delete entry.batch_id;
    if(editRow&&plansUI.links.has(editRow.id)&&entry.side!=="buy"&&!confirm("改为非买入流水将解除批次关联并重算预算。确认更正？"))return;
    const approved=entry.kind==="gold"&&!!data.legacy;
    if(approved&&!approveLegacy())return;
    await api("transactions"+(editRow?"/"+editRow.id:""),editRow?"PUT":"POST",
      {version:data.version,entry,approve_legacy:approved,...association});
    $("filter").value="";$("direction").value="";
    return association.batch_id?"已记录买入并计入批次实付":"已保存，持仓和盈亏已重算";
  });
};

const qform=$("quote");
const qf=k=>qform.elements.namedItem(k);
function quoteFees(){
  $("deduct").hidden=fund(quoted)||qf("included").value==="true";
  if($("deduct").hidden)qf("fee").value="0";
}
function showQuote(a){
  quoted=a;qform.reset();
  qform.querySelector(".error").textContent="";
  const modes=fund(a)?["share"]:a.kind==="gold"?["gram"]:["gram","piece"];
  qf("mode").replaceChildren(...modes.map(m=>new Option(modeNames[m],m)));
  qf("at").value=now();
  if(a.quote&&!a.quote.auto){
    for(const k of ["mode","source","price","fee","included"])qf(k).value=String(a.quote[k]);
  }
  write("quote-title",fund(a)?"更新基金参考价":"登记回收报价");
  write("quote-for",a.name+"　"+a.quantity+" "+a.unit+(a.kind==="jewelry"?" · 含金 "+a.fine_grams+" 克":""));
  write("quote-tip",fund(a)?"手动报价会优先用于估值。清除后恢复可用的自动报价，提醒始终以行情源为准。":
    "报价适用于当前整笔持仓，按含金克数或整件计算。实物持仓变化后请重新报价。");
  $("revoke").hidden=!a.quote||!!a.quote.auto;
  $("included-label").hidden=fund(a);quoteFees();
  $("quote-modal").showModal();
}
qf("included").onchange=quoteFees;
qform.onsubmit=e=>{
  e.preventDefault();
  execute(qform,async()=>{
    const args=Object.fromEntries(new FormData(qform));
    args.included=args.included==="true";
    if(quoted.quote&&!quoted.quote.auto&&args.at.replace("T"," ")<quoted.quote.at.slice(0,args.at.length)){
      throw Error("已有更新的报价，请检查报价时间或清除旧报价");
    }
    await api("ledger/quotes","POST",{...args,asset:quoted.key,version:data.version});
    return "已更新估值";
  });
};
$("revoke").onclick=()=>execute(qform,async()=>{
  if(!confirm("清除该项当前报价？持仓与交易流水不变。"))return;
  await api("ledger/quotes/"+quoted.quote.id+"?version="+data.version,"DELETE");
  return "报价已清除";
});
function resetPreview(clearMap=false){
  preview=null;
  $("confirm-import").disabled=true;
  $("result").replaceChildren();
  $("import").querySelector(".error").textContent="";
  if(clearMap){$("mapping").hidden=true;$("column-map").replaceChildren();}
}
function openImport(){
  if(!data)return;
  $("import").reset();
  resetPreview(true);
  $("mapping").open=false;
  $("import-modal").showModal();
}
function importData(file){
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve(reader.result.split(",")[1]);
    reader.onerror=()=>reject(Error("无法读取此文件"));
    reader.readAsDataURL(file);
  });
}
function renderPreview(p){
  const box=$("result");box.replaceChildren();
  if(p.already){box.append(el("p","此文件已经入账，本次新增 0 笔。"));return;}
  const map=$("column-map");
  map.replaceChildren();$("mapping").hidden=false;
  for(const [key,name] of Object.entries(p.columns)){
    const label=el("label",name),select=el("select");
    select.name=key;
    select.append(new Option("未映射",""),...p.headers.map(h=>new Option(h,h)));
    select.value=p.mapping[key]||"";
    select.onchange=()=>resetPreview();
    label.append(select);map.append(label);
  }
  if(p.errors.length){
    $("import").querySelector(".error").textContent=p.errors.slice(0,25).join("\n")+
      (p.errors.length>25?"\n共 "+p.errors.length+" 处问题，请核对后重新预览":"");
    box.append(el("p","本批未写入账本，请调整映射或修正原表。"));
    return;
  }
  $("mapping").open=false;
  box.append(el("h3","待入账 "+p.added+" 笔 · 已跳过 "+p.skipped.length+" 笔 · 替换期初 "+p.replaced.length+" 项"));
  if(p.skipped.length)box.append(el("p","重复成交所在行　"+p.skipped.join("、")));
  for(const op of p.replaced)box.append(el("p",op.name+" 截至 "+op.at+"，数量 "+op.quantity+"，原成本 "+cash(op.old_cost)+"，流水结余 "+cash(op.new_cost)));
  if(!p.added)return;
  const table=el("table"),scroll=el("div",null,"scroll"),head=el("thead"),tr=el("tr");
  for(const label of ["行","时间","资产","方向","数量","金额","口径","手续费","渠道","成交编号"])tr.append(el("th",label));
  head.append(tr);table.append(head);
  const body=el("tbody");
  for(const {line,entry:r} of p.rows){
    const row=el("tr");
    for(const item of [line,r.at,r.name,sideNames[r.side],r.quantity+r.unit,cash(r.amount),r.side==="opening"?"期初":r.basis==="gross"?"未含费":"已含费",cash(r.fee),r.channel,r.external_id])row.append(el("td",item));
    body.append(row);
  }
  table.append(body);scroll.append(table);box.append(scroll);
  box.append(el("p","核对无误后确认。系统会先备份工作库，再一次性写入本批流水。"));
  if(p.matches?.length){
    box.append(el("h3","同步确认待处理申购"),el("p","只勾选同一笔交易。确认后按实际成交扣款。"));
    for(const m of p.matches){
      const row=el("label",null,"choice"),boxInput=el("input");
      boxInput.type="checkbox";boxInput.dataset.matchOrder=m.order_id;boxInput.dataset.line=m.line;
      row.append(boxInput,el("span","第 "+m.line+" 行　"+m.channel+" 实付 "+cash(m.cash)+"，对应申购 #"+m.order_id+" 预留 "+cash(m.application)));
      box.append(row);
    }
  }
  preview=p;
  $("confirm-import").disabled=!p.token;
}
$("preview").onclick=()=>execute($("import"),async()=>{
  const file=$("file").files[0];
  resetPreview();
  if(!file||file.size>4194304)throw Error("请选择 4 MB 以内的 CSV 或 XLSX 文件");
  const mapping=Object.fromEntries([...$("column-map").querySelectorAll("select")].map(n=>[n.name,n.value]));
  const replace=$("replace").checked;
  const controls=[...$("import").querySelectorAll("input,select,#preview")];
  controls.forEach(n=>n.disabled=true);
  try{
    const result=await api("imports/preview","POST",{name:file.name,content:await importData(file),mapping,replace});
    if($("import-modal").open&&$("file").files[0]===file)renderPreview(result);
  }finally{controls.forEach(n=>n.disabled=false);}
});
$("import").onsubmit=e=>{
  e.preventDefault();
  execute($("import"),async()=>{
    if(!preview?.token)return;
    if(preview.replaced.length&&!confirm("将以核对过的历史明细替换对应期初。确认导入？"))return;
    const approve=!!data.legacy&&preview.rows.some(r=>r.entry.kind==="gold");
    if(approve&&!approveLegacy())return;
    const matches=[...document.querySelectorAll("#result [data-match-order]:checked")].map(x=>(
      {order_id:+x.dataset.matchOrder,line:+x.dataset.line,accept_difference:true}));
    const result=await api("imports/confirm","POST",{token:preview.token,approve_legacy:approve,matches});
    $("filter").value="";$("direction").value="";
    return "导入完成，新增 "+result.added+" 笔";
  });
};
const plansUI=initPlans();
const fundsUI=initFunds();
$("file").onchange=()=>resetPreview(true);
$("replace").onchange=()=>resetPreview();
$("create").onclick=()=>trade("buy");
$("opening").onclick=$("start-opening").onclick=()=>trade("opening");
$("adopt").onclick=()=>trade("opening",null,null,true);
$("open-import").onclick=$("first-import").onclick=openImport;
$("refresh").onclick=refresh;
$("filter").onchange=$("direction").onchange=()=>{page=0;historyRows();};
$("prev").onclick=()=>{page--;historyRows();};
$("next").onclick=()=>{page++;historyRows();};
form.onchange=()=>setup();
form.oninput=e=>["code","share"].includes(e.target.name)?setup():estimate();
for(const b of document.querySelectorAll(".close"))b.onclick=()=>{if(!busy)b.closest("dialog").close();};
for(const d of document.querySelectorAll("dialog"))d.oncancel=e=>{if(busy)e.preventDefault();};
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&!busy)refresh();});
setInterval(()=>{if(!document.hidden&&!busy&&!document.querySelector("dialog[open]"))refresh();},30000);
refresh();
