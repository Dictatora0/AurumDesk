import {$,el,link,button,price,money,signed,details,stamp,api,formData,submit} from "./desk.js";

const modal=$("decision-modal"),form=$("decision-form"),f=form.elements;
const saved=$("saved-modal"),content=$("saved-content"),goals=$("goal-modal");
const labels={price:"渠道卖价达到",cap:"持仓超过",drawdown:"卖价回撤"};
let state,thresholds=[],preview,origin,shown=false,epoch=0;
const refresh=()=>document.dispatchEvent(new Event("desk:refresh"));
const alert=(e,node=$("decision-error"))=>node.textContent=e.message;
function run(fn,node){
  return async()=>{try{await fn();}catch(e){alert(e,node);}};
}
for(const d of [modal,saved,goals,$("basket-modal")])d.querySelector(".close").onclick=()=>d.close();

function assets(){
  const a=new Map([["gold","投资金 · 克"]]);
  for(const x of state.performance.items)a.set(x.key,x.name+" · "+x.unit);
  for(const p of state.plans)if(!a.has(p.asset))a.set(p.asset,p.asset+" · 份");
  return [...a].map(([v,k])=>new Option(k,v));
}
function batches(){
  return state.plans.flatMap(p=>p.batches.map(b=>({...b,plan:p})));
}
function goalName(g){return [g.channel,labels[g.kind],g.value+(g.kind==="drawdown"?"%":"")].filter(Boolean).join(" ");}
function update(){
  const sell=f.side.value==="sell",asset=f.asset.value;
  $("choose-batch").hidden=f.batch_id.disabled=sell;
  $("choose-goal").hidden=f.goal_id.disabled=!sell;
  $("sellable-label").hidden=f.sellable.disabled=!sell;
  $("limit-type").textContent=sell?"最低卖出价":"最高买入价";
  f.batch_id.replaceChildren(new Option("仅试算，不使用计划额度",""),...batches().filter(b=>b.plan.asset===asset).map(b=>
    new Option(b.plan.name+" · 第 "+b.ordinal+" 批 · 目标 "+b.target+(b.completion?"（已完成）":""),b.id)));
  f.goal_id.replaceChildren(new Option("仅试算",""),...thresholds.filter(g=>g.asset===asset&&!g.disabled).map(g=>new Option(goalName(g),g.id)));
  const channels=state.channel_quotes.filter(c=>c.asset===asset);
  $("desk-channels").replaceChildren(...channels.map(q=>new Option(q.channel,q.channel)));
  f.channel.value=channels.length===1?channels[0].channel:"";
  if(asset.startsWith("jewelry:"))f.step.value="1";
}
function invalidate(){
  ++epoch;preview=null;$("keep-decision").hidden=true;
  $("preview-result").replaceChildren(el("p","填入本次交易假设，查看持仓、预算和费用变化。只读试算不会预留资金。"));
}
function open(inputs={},event){
  if(!state)return;
  form.reset();invalidate();
  form.querySelector(".error").textContent="";
  origin=event?.id||inputs.event_id;
  $("source-event").textContent=event?"触发记录 #"+event.id+"　"+event.message:"";
  f.asset.replaceChildren(...assets());
  if(inputs.asset&&![...f.asset.options].some(o=>o.value===inputs.asset))f.asset.add(new Option(inputs.asset,inputs.asset));
  f.asset.value=inputs.asset||"gold";f.side.value=inputs.side||"buy";
  update();
  for(const [k,v] of Object.entries(inputs))if(f.namedItem(k)&&v!=null)f.namedItem(k).value=v;
  if(inputs.tiers?.length){f.threshold.value=inputs.tiers[0].from_amount;f.tierfee.value=inputs.tiers[0].fee;}
  modal.showModal();
}
f.asset.onchange=()=>{
  origin=null;$("source-event").textContent="";
  for(const k of ["limit","price","step","quantity","sellable","fee","minimum_fee","rate","threshold","tierfee"])f.namedItem(k).value="";
  update();
};
f.side.onchange=()=>{origin=null;$("source-event").textContent="";f.price.value="";f.limit.value="";update();};
form.oninput=invalidate;
$("decision-open").onclick=()=>open();
function explain(r,root){
  const q=r.channel_quote,s=r.scenario;
  root.append(el("h3",r.title),el("p","核对时间 "+stamp(r.as_of)+"　账本版本 "+r.ledger_version));
  if(r.blockers?.length)root.append(el("p",r.blockers.join("。"),"caution"));
  const rows=[["当前持仓",r.quantity+" "+r.unit],["参考价",r.reference?.price??"待核对"],
    ["渠道报价",q?q.channel+" "+(r.side==="buy"?q.ask:q.bid)+" · "+(q.state==="live"?"有效":"已过期"):"未指定"],
    ["报价时间",q?.at],["符合条件的数量",r.executable_quantity==null?"暂不提供":r.executable_quantity+" "+r.unit]];
  if(r.side==="buy")rows.push(["共同可用额度",money(r.balances.available)],["假设可容纳",r.hypothetical_max==null?"—":r.hypothetical_max+" "+r.unit]);
  root.append(details(rows));
  if(s){
    root.append(el("h3","假设按 "+s.price+" 元成交"),details([
      ["数量",s.quantity+" "+r.unit],["其中费用",money(s.fee)],["现金变化",signed(s.cash)],
      ["成交后持仓",s.quantity_after+" "+r.unit],["成交后均价",s.average_after],
      ...(r.side==="buy"?[["剩余总额度",money(s.remaining.total)],["计划 / 批次",money(s.remaining.plan)+" / "+money(s.remaining.batch)]]:[["预计已实现",money(s.profit)]])
    ]));
  }
  for(const [title,items] of [["依据",r.support],["风险",r.risks],["需重新核对",r.invalid_if]])
    if(items?.length)root.append(el("p",title+"　"+items.join("。")));
  if(r.alternatives?.length){
    const more=el("details");more.append(el("summary","查看其他情景"));
    for(const a of r.alternatives)more.append(el("p",a.label+"　"+a.quantity+" "+r.unit+"　现金 "+signed(a.cash)+(a.over_budget?"（超额）":"")));
    root.append(more);
  }
}
form.onsubmit=e=>{
  e.preventDefault();invalidate();const id=epoch;
  submit(form,async()=>{
    const q=Object.fromEntries(Object.entries(formData(form)).filter(([,v])=>v.trim()));
    if(q.batch_id)q.batch_id=+q.batch_id;
    if(q.goal_id)q.goal_id=+q.goal_id;
    if(origin)q.event_id=origin;
    if(q.threshold||q.tierfee)q.tiers=[{from_amount:q.threshold,fee:q.tierfee}];
    delete q.threshold;delete q.tierfee;
    const result=await api("decisions/preview",q);
    if(id!==epoch)return;
    preview={...q,digest:result.digest};
    $("preview-result").replaceChildren();explain(result,$("preview-result"));
    $("keep-decision").hidden=false;
    if(innerWidth<740)$("preview-result").scrollIntoView({block:"start"});
  });
};
$("keep-decision").onclick=run(async()=>{
  if(!preview)return;
  const r=await api("decisions/save",preview);modal.close();await detail(r.id);
},form.querySelector(".error"));
async function detail(id){
  const r=await api("decisions/"+id);
  content.replaceChildren();$("saved-title").textContent="判断 #"+id;
  saved.querySelector(".error").textContent="";
  if(!saved.open)saved.showModal();
  explain(r.original,content);
  if(r.expired){
    const now=el("details");
    now.append(el("summary","查看当前条件"),el("p",(r.changes||[]).join("。")));
    if(r.current)explain(r.current,now);
    content.append(el("p","原始判断已过期，请重新试算。","caution"),now);
  }
  const actions=el("div",null,"line");
  actions.append(button("重新试算",()=>{saved.close();open(r.original.inputs);}),
    link("登记成交 ↗",r.original.plan?.id?"/ledger#plan-"+r.original.plan.id:"/ledger"),
    button("全部方案",run(()=>historyList(),saved.querySelector(".error"))));
  const log=el("div");log.id="outcomes";
  for(const o of r.outcomes)log.append(el("p",stamp(o.created)+"　"+(o.reason||"流水 #"+o.trade_id+(o.valid?" 已关联":" 已变更，请重新核对"))));
  content.append(actions,log);
  const reason=el("input");reason.id="defer-reason";reason.placeholder="本次暂缓的原因";reason.maxLength=200;
  const outcome=async q=>{await api("decisions/"+id+"/outcomes",q);await detail(id);};
  const defer=button("记录暂缓",run(()=>outcome({reason:reason.value}),saved.querySelector(".error")),"");
  defer.id="defer-save";content.append(reason,defer);
  const query="transactions/candidates?"+new URLSearchParams({asset:r.original.asset,side:r.original.side});
  const result=await api(query);
  const trades=result.items;
  if(!log.isConnected)return;
  if(trades.length){
    const choice=el("select");choice.id="link-trade";choice.setAttribute("aria-label","选择已有流水");
    choice.append(new Option("选择本人已登记的成交",""),...trades.map(t=>new Option("#"+t.id+"　"+t.at+"　"+t.channel+"　"+money(t.cash),t.id)));
    const more=button("加载更早的成交",run(async()=>{
      const offset=choice.options.length-1;
      const extra=await api(query+"&offset="+offset);
      if(extra.version!==result.version)throw Error("账本已变化，请刷新后重试");
      if(choice.options.length-1!==offset)return;
      choice.append(...extra.items.map(t=>new Option("#"+t.id+"　"+t.at+"　"+t.channel+"　"+money(t.cash),t.id)));
      more.hidden=choice.options.length-1>=extra.total;
    },saved.querySelector(".error")));
    more.hidden=trades.length>=result.total;
    content.append(choice,more,button("关联已登记成交",run(async()=>{
      if(choice.value&&confirm("确认这笔成交对应当前判断？"))await outcome({trade_id:+choice.value});
    },saved.querySelector(".error")),""));
  }
}
async function historyList(before){
  const r=await api("decisions/history"+(before?"?before_id="+before:""));
  if(!before){content.replaceChildren();$("saved-title").textContent="已存方案";if(!saved.open)saved.showModal();}
  if(!r.items.length)content.append(el("p","暂无更多判断。"));
  for(const item of r.items)content.append(button("#"+item.id+"　"+stamp(item.visible_at)+"　"+item.title,run(()=>detail(item.id),saved.querySelector(".error")),"row link"));
  if(r.items.length===50)content.append(button("更早的判断",ev=>{ev.target.remove();run(()=>historyList(r.items.at(-1).id))();}));
}
$("log-open").onclick=run(()=>historyList());
async function renderGoals(){
  const r=await api("decisions/goals");
  thresholds=r.goals.filter(g=>!g.disabled);
  $("goals").replaceChildren();
  for(const g of thresholds){
    const row=el("div",null,"line between");
    row.append(el("span",g.asset+"　"+goalName(g)),button("停用",run(async()=>{
      await api("decisions/goals/"+g.id+"/disable",{version:r.version});$("goal-form").dataset.version=await renderGoals();refresh();
    },goals.querySelector(".error"))));
    $("goals").append(row);
  }
  return r.version;
}
$("goal-open").onclick=run(async()=>{
  const box=$("goal-form");box.reset();box.elements.asset.replaceChildren(...assets());
  box.dataset.version=await renderGoals();goals.showModal();
});
$("goal-form").onsubmit=e=>{
  e.preventDefault();const box=e.target;
  submit(box,async()=>{
    await api("decisions/goals",{version:+box.dataset.version,...formData(box)});
    box.reset();box.dataset.version=await renderGoals();refresh();
  });
};
$("basket-open").onclick=()=>{
  $("basket-result").replaceChildren();$("basket-rows").replaceChildren();
  $("basket-choices").replaceChildren(...batches().filter(b=>!b.plan.paused&&!b.completion)
    .map(b=>new Option(b.plan.name+" 第 "+b.ordinal+" 批 · 目标 "+b.target,b.id)));
  $("basket-form").querySelector(".error").textContent=$("basket-choices").options.length?"":"请先添加未完成的计划批次。";
  $("basket-modal").showModal();
};
$("basket-add").onclick=()=>{
  const choice=$("basket-choices").selectedOptions[0];if(!choice)return;
  const row=el("div",null,"row"),fields=el("div",null,"fields");
  row.dataset.batch=choice.value;row.append(el("b",choice.text),button("移除",()=>{
    row.remove();$("basket-choices").add(choice);$("basket-result").replaceChildren();
  }));
  choice.remove();
  for(const [key,text] of [["price","假设单价"],["step","最小单位"],["fee","固定费用"],["rate","比例费率 %"],["minimum_fee","最低佣金"],["threshold","分档起点"],["tierfee","该档固定费"]]){
    const label=el("label",text),input=el("input");input.name=key;input.required=["price","step","fee"].includes(key);input.inputMode="decimal";label.append(input);fields.append(label);
  }
  row.append(fields);$("basket-rows").append(row);$("basket-result").replaceChildren();
};
$("basket-form").oninput=()=>$("basket-result").replaceChildren();
$("basket-form").onsubmit=e=>{
  e.preventDefault();const box=e.target;
  submit(box,async()=>{
    const rows=[...$("basket-rows").children];
    if(!rows.length)throw Error("请加入要比较的批次");
    const items=rows.map(row=>{
      const line={batch_id:+row.dataset.batch};
      for(const i of row.querySelectorAll("input"))if(i.value.trim())line[i.name]=i.value.trim();
      if(line.threshold||line.tierfee)line.tiers=[{from_amount:line.threshold,fee:line.tierfee}];
      delete line.threshold;delete line.tierfee;
      return line;
    });
    const r=await api("budgets/allocate",{version:state.ledger_version,items});
    $("basket-result").replaceChildren(details(r.items.map((v,i)=>[rows[i].querySelector("b").textContent,v.reason||v.quantity+" 单位 · 含费 "+money(v.cash)+"（费用 "+money(v.fee)+"）"])),el("p","剩余总额度 "+money(r.remaining)));
  });
};
async function discover(){
  if(!state||$("personal").hidden||document.hidden)return;
  const [r,g]=await Promise.all([api("decisions/discover",{}),api("decisions/goals")]);
  thresholds=g.goals.filter(t=>!t.disabled);
  $("decision-error").textContent="";
  $("insights").replaceChildren();
  for(const d of r.items){
    const line=el("div",null,"line between");
    line.append(el("p",d.title+"　"+[...d.support,...d.blockers].slice(0,2).join("。")),
      button("查看判断 #"+d.id,run(()=>detail(d.id))));
    $("insights").append(line);
  }
  if(!r.items.length)$("insights").append(el("p","暂无新条件触发。可设置分批计划或减仓条件，也可直接试算。"));
  if(shown)return;
  shown=true;
  const params=new URLSearchParams(location.search);
  if(/^[1-9]\d*$/.test(params.get("decision")))return detail(+params.get("decision"));
  if(!/^[1-9]\d*$/.test(params.get("event")))return;
  const t=(await api("events/"+params.get("event"))).events[0];
  const asset=t.condition?.asset||t.quote?.symbol||"gold";
  if(!asset.startsWith("etf:")&&!asset.startsWith("fund:")&&asset!=="gold"&&asset!=="Au99.99"){
    $("decision-error").textContent="这条提醒为市场参考，请按实际持仓选择试算标的。";return;
  }
  open({asset:asset==="Au99.99"?"gold":asset,batch_id:t.current?.batches?.find(b=>b.match)?.id},t);
}
document.addEventListener("desk:today",e=>{state=e.detail;run(discover)();});
$("privacy").addEventListener("click",()=>queueMicrotask(run(discover)));
