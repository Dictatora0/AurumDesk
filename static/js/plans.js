"use strict";

// Initialized by ledger.js. All writes share the ledger version and refresh cycle.
function initPlans(){
  const select=$("plan-selector"), editor=$("plan-editor"), draft=$("plan-draft");
  const linkForm=$("link-form"), available=$("available-trades");
  const links=new Map();
  const instrument=key=>data.funds.items.find(s=>s.key===key);
  const unit=key=>key==="gold"?"克":"份";
  const selected=()=>$("plan-asset").value||"gold";
  const precision=()=>instrument(selected())?.precision||2;
  let current, linking, initial=true, needsTrial=false;

  function render(){
    links.clear();
    for(const p of data.plans)for(const b of p.batches)for(const id of b.trades){
      links.set(id,p.name+" · 第"+b.ordinal+"批");
    }
    $("new-plan").disabled=false;
    select.hidden=data.plans.length<2;
    select.replaceChildren(...data.plans.map(p=>new Option(
      "#"+p.id+" "+p.name+(p.paused?"（已暂停）":p.completed===p.batches.length?"（已完成）":""),p.id)));
    const requested=initial&&location.hash.match(/^#plan-([0-9]+)$/);
    const choice=requested?Number(requested[1]):current?.id;
    current=data.plans.find(p=>p.id===choice)||data.plans[0];
    if(current)select.value=current.id;
    showPlan();
    if(requested)$("plan-panel").scrollIntoView({block:"nearest"});
    initial=false;
  }
  select.onchange=()=>{
    current=data.plans.find(p=>p.id===+select.value);
    showPlan();
  };

  function showPlan(){
    const root=$("plans"), p=current;
    root.replaceChildren();
    if(!p){
      root.append(el("p","为投资金、黄金 ETF 或联接基金设置每批目标价和预算。多批同时到价时合并提醒，登记买入后按含费实付扣减预算。","plan-empty"));
      return;
    }
    const head=el("div",null,"line between plan-head");
    const title=el("div",null,"line");
    title.append(el("h3",p.name),el("span",p.paused?"已暂停":p.completed===p.batches.length?"全部完成":p.completed+" / "+p.batches.length+" 批完成","phase"));
    head.append(title);
    if(p.completed!==p.batches.length){
      head.append(button(p.paused?"恢复提醒":"暂停提醒",()=>execute(null,async()=>{
        await api("plans/"+p.id+"/pause","POST",{version:data.version,enabled:!p.paused});
        return p.paused?"已恢复，等待该标的的新报价":"已暂停该计划的到价提醒";
      })));
    }
    const fund=instrument(p.asset),per="元/"+unit(p.asset);
    const summary=[fund?fund.name+" "+fund.code:"Au99.99","初始参考 "+p.reference+" "+per];
    if(p.average)summary.push("计划均价 "+p.average+" "+per,"预算 "+cash(p.budget));
    summary.push("已付 "+cash(p.spent));
    if(p.remaining!=null)summary.push("未完成批次剩余 "+cash(p.remaining));
    if(+p.overrun)summary.push("超支 "+cash(p.overrun));
    if(p.unbudgeted)summary.push(p.unbudgeted+" 批无预算"+(p.average?"，均价仅计有预算的批次":""));
    root.append(head,el("p",summary.join("　·　"),"plan-facts"));
    for(const b of p.batches){
      const row=el("div",null,"installment");
      const target=el("div",null,"line price-step");
      target.append(el("span","第"+b.ordinal+"批"),el("b","≤ "+b.target),el("small",per));
      const status=b.completion==="manual"?"手动完成":b.completion?"预算已满":p.paused||fund?.enabled===false?"已暂停":
        b.hit?"已到价":b.last_at?"等待到价":"等待报价";
      const chip=el("span",status,"phase"+(b.completion?" done":b.hit&&!p.paused?" reached":""));
      const outcome=el("div",null,"batch-state");
      outcome.append(chip);
      if(b.last_at&&!b.completion)outcome.append(el("small",dateAt(b.last_at).slice(5,16)+" · "+b.last_price));
      const progress=el("div",null,"batch-meter");
      progress.append(el("span",cash(b.spent)+(b.budget?" / "+cash(b.budget):" 已支付")));
      if(b.budget){
        const meter=el("progress");
        meter.max=+b.budget;
        meter.value=+b.spent;
        meter.setAttribute("aria-label","第"+b.ordinal+"批已用预算");
        progress.append(meter);
      }
      const rest=el("b",+b.overrun?"超支 "+cash(b.overrun):!b.budget?"无预算":b.completion==="manual"?"已结束":"余 "+cash(b.remaining),+b.overrun?"up":"");
      const ops=el("div",null,"line plan-ops");
      if(!b.completion&&fund?.share)ops.append(button("登记申购",()=>fundsUI.subscribe(fund,b.id),""));
      if(!b.completion)ops.append(button("登记买入",()=>trade("buy",fund?{kind:fund.kind,details:fund}:null,null,false,b.id),fund?.share?"link":""));
      if(!b.completion||b.trades.length)ops.append(button("关联流水"+(b.trades.length?" ("+b.trades.length+")":""),()=>openLinks(p,b)));
      if(b.completion!=="budget")ops.append(button(b.completion?"重新开启":"手动完成",()=>{
        if(!confirm((b.completion?"重新开启":"手动结束")+"第"+b.ordinal+"批？已有流水不变。"))return;
        execute(null,async()=>{
          await api("plans/batches/"+b.id+"/manual","POST",{version:data.version,enabled:!b.completion});
          return b.completion?"已重新核对预算":"该批已手动完成，停止到价提醒";
        });
      }));
      row.append(target,outcome,progress,rest,ops);
      root.append(row);
    }
    const note=el("p",null,"plan-note");
    note.append(document.createTextNode("仅监控有效 Au99.99 报价。到价后需先回到目标上方，再次跌到目标才会重报。"));
    if(fund)note.textContent=!fund.enabled?"该标的已暂停采集，请在基金详情中恢复。":
      fund.share?"仅依据新公布的单位净值提醒，修订和补录不重报。申购待确认时预留额度，确认后改按实付计算。":"仅用交易时段内有效的场内报价触发。收盘参考不触发提醒。";
    else if(!data.benchmark?.live)note.prepend("暂无实时国内价，保留上次状态。");
    const activity=el("a","查看提醒记录 ↗");
    activity.href="/monitor#log";
    note.append(activity);
    root.append(note);
  }

  function prepareTrade(batchId,key){
    const box=$("trade-plan");
    box.replaceChildren(new Option("不关联计划",""));
    for(const p of data.plans)if(p.asset===key)for(const b of p.batches)if(!b.completion){
      box.add(new Option("#"+p.id+" "+p.name+" · 第"+b.ordinal+"批 · "+b.target+" 元/"+unit(key)+(p.paused?"（已暂停）":""),b.id));
    }
    if(batchId&&[...box.options].some(o=>o.value===String(batchId)))box.value=batchId;
  }
  const tradeInfo=t=>"#"+t.id+"　"+t.at.slice(0,10)+"　"+(t.channel||"投资金")+"　"+t.quantity+" "+t.unit+" · "+cash(t.cash);
  async function openLinks(p,b){
    const query=new URLSearchParams({asset:p.asset,side:"buy",batch_id:b.id});
    let result;
    try{
      result=await api("transactions/candidates?"+query);
      if(result.version!==data.version)throw Error("账本已变化，请刷新后重试");
    }catch(e){inform(e.message,true);return;}
    if(document.querySelector("dialog[open]"))return;
    linking=b;
    linkForm.querySelector(".error").textContent="";
    write("link-name",p.name+" · 第"+b.ordinal+"批");
    write("link-info","按含手续费的实付金额计入。解除关联只调整批次进度，保留原始流水。");
    const existing=$("linked-trades");
    existing.replaceChildren();
    for(const t of result.linked){
      const id=t.id;
      const row=el("div",null,"line between");
      row.append(el("span",tradeInfo(t)),button("解除关联",()=>{
        if(!confirm("确认解除流水 #"+id+" 的关联？"))return;
        execute(linkForm,async()=>{
          await api("plans/batches/"+b.id+"/links/"+id+"?version="+data.version,"DELETE");
          return "已解除关联并重算批次进度";
        });
      }));
      existing.append(row);
    }
    const eligible=result.items;
    const more=$("more-trades");
    more.hidden=!!b.completion||result.total<=eligible.length;
    more.onclick=async()=>{
      more.disabled=true;
      try{
        const offset=available.options.length-1;
        const extra=await api("transactions/candidates?"+query+"&offset="+offset);
        if(linking!==b)return;
        if(extra.version!==data.version)throw Error("账本已变化，请刷新后重试");
        available.append(...extra.items.map(r=>new Option(tradeInfo(r),r.id)));
        more.hidden=available.options.length-1>=extra.total;
      }catch(e){linkForm.querySelector(".error").textContent=e.message;}
      finally{more.disabled=false;}
    };
    const hide=!!b.completion||!eligible.length;
    available.replaceChildren(new Option("选择一笔买入",""),...eligible.map(r=>new Option(tradeInfo(r),r.id)));
    $("choose-trade").hidden=available.disabled=linkForm.querySelector("[type=submit]").hidden=hide;
    write("no-trade",b.completion?"该批已完成。":hide?"还没有可关联的买入，可从该批登记买入或导入历史。":"");
    $("link-modal").showModal();
  }
  linkForm.onsubmit=e=>{
    e.preventDefault();
    if(!available.value)return;
    execute(linkForm,async()=>{
      await api("plans/batches/"+linking.id+"/links","POST",{version:data.version,trade_id:+available.value});
      return "已计入批次进度，未重复记账";
    });
  };

  const error=msg=>{editor.querySelector(".error").textContent=msg;};
  function openPlan(key="gold"){
    editor.reset();
    const pick=$("plan-asset");
    pick.replaceChildren(new Option("投资金 · Au99.99","gold"),...data.funds.items.map(s=>new Option(s.name+" · "+s.code+(s.enabled?"":"（已暂停）"),s.key)));
    pick.value=key;
    pick.onchange=preset;
    preset();
    $("plan-modal").showModal();
  }
  function preset(){
    error("");
    draft.replaceChildren();
    needsTrial=false;
    const instrumentRow=instrument(selected());
    const ref=instrumentRow?(instrumentRow.stale?null:instrumentRow.quote):data.benchmark;
    write("plan-price-label","初始参考价（元/"+unit(selected())+"）");
    write("plan-target-label","目标（元/"+unit(selected())+"）");
    $("plan-name").value=(instrumentRow?.name||"投资金")+"计划 "+(1+data.plans.length);
    $("plan-reference").value=ref?.price||"";
    write("plan-hint",ref?ref.source+" · "+ref.at+"，保存后目标价将保持不变。":"可手动填写参考价，待收到有效报价后开始监控。");
    if(ref)generate();
    else updateTrial();
  }
  function showDraft(rows){
    draft.replaceChildren();
    rows.forEach((b,i)=>{
      const row=el("div",null,"draft-row");
      const n="第"+(i+1)+"批";
      row.append(el("span",n));
      for(const k of ["target","budget"]){
        const input=el("input");
        input.name=k;input.inputMode="decimal";input.required=k==="target";
        input.value=b[k]??"";
        input.placeholder=k==="budget"?"可留空":"元/"+unit(selected());
        input.setAttribute("aria-label",n+(k==="target"?"目标价":"预算"));
        row.append(input);
      }
      draft.append(row);
    });
    needsTrial=false;
    updateTrial();
  }
  function generate(){
    error("");
    const count=+$("plan-count").value, step=+$("plan-step").value;
    const ref=+$("plan-reference").value, raw=$("plan-budget").value.trim();
    if(!Number.isInteger(count)||count<1||count>10||!Number.isFinite(step)||step<0||step>=100||!$("plan-step").value.trim()||!(ref>0))return error("请填写正数参考价、1 至 10 批及 0 到 100 之间的降幅。");
    if(raw&&!/^\d{1,12}(\.\d{1,2})?$/.test(raw))return error("预算以元计，最多两位小数。");
    const cents=Math.round(+raw*100);
    if(raw&&cents<count)return error("每批预算至少为 0.01 元，或留空后手动完成。");
    showDraft(Array.from({length:count},(_,i)=>({
      target:(ref*(1-step/100)**i).toFixed(precision()),
      budget:raw?((Math.floor(cents/count)+(i<cents%count?1:0))/100).toFixed(2):null
    })));
  }
  function draftRows(){
    return [...draft.children].map(row=>({target:row.querySelector("[name=target]").value.trim(),
      budget:row.querySelector("[name=budget]").value.trim()||null}));
  }
  function updateTrial(){
    const rows=draftRows(), funded=rows.filter(b=>b.budget);
    let total=0,grams=0;
    for(const b of funded){total+=+b.budget;grams+=+b.budget/+b.target;}
    const ok=rows.length>0&&rows.every(b=>+b.target>0&&(b.budget==null||+b.budget>0));
    editor.querySelector("[type=submit]").disabled=needsTrial||!ok;
    write("trial-summary",needsTrial||!rows.length?"请点击「重新试算」生成批次":!ok?"请核对每批目标价和预算":
      !funded.length?"未设预算，按目标价提醒":"已设预算 "+cash(total.toFixed(2))+"　约 "+grams.toFixed(3)+" "+unit(selected())+"　均价 "+(total/grams).toFixed(precision())+" 元/"+unit(selected())+"（未计费用）");
  }
  editor.querySelector(".fields").oninput=e=>{
    if(e.target.id!=="plan-name"){needsTrial=true;updateTrial();}
  };
  draft.oninput=updateTrial;
  $("generate-plan").onclick=generate;
  $("new-plan").onclick=()=>openPlan();
  editor.onsubmit=e=>{
    e.preventDefault();
    if(needsTrial)return;
    execute(editor,async()=>{
      const result=await api("plans","POST",{name:$("plan-name").value,reference:$("plan-reference").value.trim(),
        asset:selected(),batches:draftRows(),version:data.version});
      current={id:result.id};
      $("plan-panel").scrollIntoView({block:"start"});
      return "计划已保存，各批将按下一笔有效报价独立判断";
    });
  };
  return {render,links,prepareTrade,openPlan};
}
