import {$,el,link,button,price,money,stamp,localTime,details,api,submit} from "./desk.js";

const modal=$("budget-modal"), editor=$("budget-edit-modal"), form=$("budget-edit");
let view, command, preview, seq=0;
for(const d of [modal,editor])d.querySelector(".close").onclick=()=>d.close();
const refresh=()=>document.dispatchEvent(new Event("desk:refresh"));
document.addEventListener("desk:today",e=>{
  const b=e.detail.budget,setup=b.balance!=null;
  $("budget-summary").replaceChildren(el("h2",setup?"可用总额度":"投资预算"),
    el("strong",setup?money(b.balance):"待设置"),el("p","申购预留 "+money(b.reserved)));
  const tasks=$("tasks");
  const alert=(msg,fn=open)=>tasks.prepend(button(msg,fn));
  if(setup&&b.unallocated)alert(b.unallocated+" 笔卖出可回补");
  if(b.conflicts)tasks.prepend(link("申购与已有流水待匹配 ↗","/ledger#funds","row"));
  if(Number(b.prior_delta))alert("上期差额 "+money(b.prior_delta)+"，请核对");
  if(Number(b.balance)<0)alert("预算缺口 "+money(-Number(b.balance)));
  if(location.hash==="#budget"&&!$("personal").hidden){
    history.replaceState(null,"",location.pathname+location.search);open();
  }
});
async function open(){
  if(!modal.open)modal.showModal();
  const error=modal.querySelector(".error");
  error.textContent="";
  $("start-period").disabled=true;
  $("adjust").hidden=true;
  $("budget-rest").replaceChildren();
  $("budget-period").textContent="正在核对流水…";
  try{
    view=await api("budgets");
    render(view);$("start-period").disabled=false;
  }catch(e){error.textContent=e.message;}
}
$("budget-open").onclick=open;
function list(name,items,describe){
  const box=el("details"),rows=el("div",null,"ledger-lines");
  box.append(el("summary",name+"（"+items.length+"）"),rows);
  for(const item of items)rows.append(el("p",describe(item)));
  return box;
}
function render(s){
  const p=s.period,head=$("budget-period"),rest=$("budget-rest");
  $("start-period").textContent=p?"开始新周期":"设置总预算";
  $("adjust").hidden=!p;
  head.replaceChildren();
  if(!p){
    head.append(el("p","设置黄金投资总额度，再为各项计划设置独立上限。未绑定计划的买入也计入总支出，期初持仓不扣额度。"));
    return;
  }
  head.append(el("p","本轮自 "+p.at+" 起　·　计划和批次保留累计支出"),
    details([["初始额度",money(p.initial)],["手动调整",money(s.adjustments)],["已确认回补",money(s.replenished)],
      ["全部买入实付",money(s.spent)],["申购预留",money(s.reserved)],["可用总额度",money(s.balance)]]));
  if(Number(s.prior_delta))head.append(el("p","上期收支更正 "+money(s.prior_delta)+"，请在调整额度中核对。","caution"));
  if(Number(s.balance)<0)head.append(el("p","已超出总额度，暂停新增投入方案。","caution"));
  if(s.conflicts.length)head.append(link("申购与成交可能重复，前往匹配 ↗","/ledger#funds"));
  rest.append(el("h3","计划与批次"));
  if(!s.plans.length)rest.append(link("前往账本新建分批计划 ↗","/ledger#plan-panel"));
  for(const p of s.plans){
    const group=el("div",null,"row"),title=el("div",null,"line between");
    title.append(link(p.name+(p.paused?"（已暂停）":""),"/ledger#plan-"+p.id),button("设置计划上限",()=>edit("limits",p)));
    group.append(title,el("p","上限 "+money(p.limit)+"　实付 "+money(p.spent)+"　预留 "+money(p.reserved)+"　余额 "+money(p.balance)));
    for(const b of s.batches.filter(r=>r.plan_id===p.id)){
      const row=el("div",null,"line between");
      row.append(el("small","第 "+b.ordinal+" 批　余额 "+money(b.balance)+"　"+(b.reason||"单独可用 "+money(b.available))),
        button("批次上限 "+money(b.limit),()=>edit("limits",p,b)));
      group.append(row);
    }
    rest.append(group);
  }
  rest.append(el("h3","卖出回款"),el("p","按扣费后实收回补。只增加总额度，不改变已实现盈亏。"));
  if(!s.sales.length)rest.append(el("small","本轮暂无可处理的卖出流水。"));
  for(const sale of s.sales){
    const row=el("div",null,"row"),actions=el("div",null,"line");
    row.append(el("b","#"+sale.id+"　"+sale.asset+"　"+sale.channel+"　"+sale.at),
      el("p","实收 "+money(sale.cash)+"　已回补 "+money(sale.applied)+"　可回补 "+money(sale.remaining)), actions);
    if(Number(sale.remaining)>0)actions.append(button("全部或部分回补",()=>edit("replenishments",sale)));
    if(Number(sale.reversible)>0)actions.append(button("冲回本期回补",()=>edit("replenishments",sale,null,true)));
    rest.append(row);
  }
  rest.append(list("买入明细",s.buys,r=>"#"+r.id+"　"+r.at+"　"+r.name+"　"+r.channel+"　"+money(r.cash)),
    list("待确认申购",s.pending,r=>"#"+r.id+"　"+r.at+"　"+r.channel+"　"+money(r.amount)),
    list("回补记录",s.history,r=>stamp(r.created)+"　流水 #"+r.trade_id+"　"+r.reason+"　"+money(r.amount)),
    list("调整记录",s.changes,r=>stamp(r.created)+"　"+r.note+(r.plan_id?"　计划 #"+r.plan_id:"")+(r.batch_id?"　批次 #"+r.batch_id:"")+"　"+money(r.amount)));
}
$("start-period").onclick=()=>edit("periods");
$("adjust").onclick=()=>edit("adjustments");
function reset(){
  seq++;preview=null;$("budget-confirm").disabled=true;$("impact").replaceChildren();
  form.querySelector(".error").textContent="";
}
function edit(path,item,batch,reverse=false){
  reset();form.reset();
  const adjust=path==="adjustments",period=path==="periods";
  command={path,body:{version:view.version,request_id:crypto.randomUUID()}};
  for(const [id,active] of [["start-label",period],["direction-label",adjust],["reason-label",adjust]]){
    $(id).hidden=!active;$(id).querySelector("input,select").disabled=!active;
  }
  let title,caption="金额（元）",note="";
  if(period){
    title=view.period?"开始新周期":"设置总预算";
    caption="初始额度（元）";
    note="请填起点时可投入的总额。新周期不自动结转上期余额，已预留申购继续占用。";
    form.elements.at.value=localTime(Date.now()/1000);
  }else if(adjust){
    title="调整总额度";
    note="调整不改变真实收支。";
    if(Number(view.prior_delta)){
      note+="上期差额 "+money(view.prior_delta)+"。保存即确认已核对，若无需调整请输入 0。";
      command.body.acknowledge=true;
      form.elements.direction.value=Number(view.prior_delta)<0?"subtract":"add";
      form.elements.amount.value=Math.abs(Number(view.prior_delta));
    }
  }else if(path==="limits"){
    title=item.name+"　"+(batch?"第 "+batch.ordinal+" 批上限":"计划上限");
    form.elements.amount.value=(batch||item).limit||"";
    note="当前上限 "+money((batch||item).limit)+"。调整后保留全部已发生的支出。";
    Object.assign(command.body,{plan_id:item.id,batch_id:batch?.id});
  }else{
    title=reverse?"冲回回补":"确认回补";
    const max=reverse?item.reversible:item.remaining;
    note="卖出 #"+item.id+"　最多 "+money(max)+"，可改为部分金额。";
    form.elements.amount.value=max;
    Object.assign(command.body,{trade_id:item.id,reverse});
  }
  $("edit-title").textContent=title;$("budget-note").textContent=note;$("amount-caption").textContent=caption;
  editor.showModal();
}
form.oninput=reset;
form.onsubmit=e=>{
  e.preventDefault();reset();
  const id=seq;
  submit(form,async()=>{
    const {amount,at,note,direction}=form.elements;
    const q={...command.body,amount:amount.value};
    if(command.path==="periods")q.at=at.value;
    if(command.path==="adjustments")Object.assign(q,{note:note.value,subtract:direction.value==="subtract"});
    const result=await api("budgets/"+command.path,{...q,preview:true});
    if(seq!==id)return;
    const rows=[["当前可用",money(view.balance)],["操作后可用",money(result.balance)],["预留",money(result.reserved)],["买入实付",money(result.spent)]];
    if(q.plan_id){
      const changed=(q.batch_id?result.batches:result.plans).find(r=>r.id===(q.batch_id||q.plan_id));
      rows.push([q.batch_id?"批次余额":"计划余额",money(changed.balance)]);
    }
    $("impact").append(details(rows));
    if(command.path==="periods")$("impact").append(
      el("p","新起点 "+result.period.at+"　此前可用 "+money(view.balance)+"。新额度按本次填写值设置，回款需单独核对。"),
      list("计入的买入",result.buys,r=>r.at+"　"+r.channel+"　"+money(r.cash)),
      list("继续预留的申购",result.pending,r=>r.at+"　"+r.channel+"　"+money(r.amount)),
      list("卖出尚可回补",result.sales.filter(r=>Number(r.remaining)>0),r=>"#"+r.id+"　"+r.at+"　"+money(r.remaining)));
    preview=q;$("budget-confirm").disabled=false;
  });
};
$("budget-confirm").onclick=async()=>{
  if(!preview)return;
  $("budget-confirm").disabled=true;
  try{
    await api("budgets/"+command.path,preview);
    editor.close();await open();refresh();
  }catch(e){form.querySelector(".error").textContent=e.message;$("budget-confirm").disabled=false;}
};
