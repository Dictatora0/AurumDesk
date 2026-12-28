"use strict";

function initFunds(){
  let filter="", initial=true, watched, order, ruleAsset, applying;
  const info=k=>data.funds.items.find(s=>s.key===k);
  const caption=s=>s.name+" · "+s.code;
  const status=s=>!s.enabled?"已暂停":s.error?"更新异常":!s.quote?"等待更新":s.stale?"已过期":
    s.share?"单位净值":s.live?"场内成交":s.quote.quality==="close"?"收盘参考":"上次成交";
  const stamp=t=>t?dateAt(t):"暂无";
  const pending=$("pending-orders"), rules=$("fund-rules");
  const sub=$("subscription"), receipt=$("receipt"), rule=$("fund-rule");
  const fields=form=>Object.fromEntries(new FormData(form));
  const show=form=>{
    form.querySelector(".error").textContent="";
    form.closest("dialog").showModal();
  };
  const save=(form,path,values,message,method="POST")=>execute(form,async()=>{
    await api("funds/"+path,method,method==="DELETE"?null:{...values,version:data.version});
    return message;
  });
  for(const b of document.querySelectorAll(".fund-filters button")){
    b.onclick=()=>{
      filter=b.dataset.kind;
      for(const sib of b.parentElement.children)sib.setAttribute("aria-pressed",String(sib===b));
      if(data)render();
    };
  }

  function render(){
    const funds=data.funds;
    const prices=$("fund-prices");
    prices.replaceChildren();
    for(const s of funds.items.filter(x=>!filter||x.kind===filter)){
      const row=el("div",null,"fund-row");
      row.dataset.code=s.code;
      const head=el("div"), q=s.quote;
      head.append(el("b",s.name),el("small",s.code+" · "+s.source));
      const current=el("div",null,"fund-price");
      current.append(el("strong",q?q.price:"—"),el("small","元/份"));
      const detail=el("div",null,"fund-asof");
      detail.append(el("span",status(s),"phase"+(s.live?" done":s.error?" reached":"")),
        el("small",q?(s.share?"所属日 ":"")+q.at:"尚无有效样本"));
      const ops=el("div",null,"line fund-ops");
      if(s.enabled){
        ops.append(button("设提醒",()=>openRule(s)),button("建计划",()=>plansUI.openPlan(s.key)));
      }
      ops.append(button(s.share?"登记申购":"登记买入",()=>s.share?subscribe(s):trade("buy",{kind:s.kind,details:s}),""),
        button("详情",()=>details(s)));
      row.append(head,current,detail,ops);
      prices.append(row);
    }
    pending.replaceChildren();
    const waiting=funds.orders.filter(o=>o.status==="pending");
    if(waiting.length)pending.append(el("h3","待确认申购 · "+waiting.length),el("p","已预留额度，确认后记入份额和实付。撤单仅修改本机记录。"));
    for(const o of waiting){
      const row=el("div",null,"line between fund-record");
      const label=el("div");
      label.append(el("b",caption(info(o.asset))+"　"+cash(o.amount)),el("small",o.channel+" · "+o.at+(o.batch_id?" · 已预选批次":"")));
      const ops=el("div",null,"line");
      ops.append(button("确认份额",()=>openReceipt(o),"primary"),button("撤单",()=>{
        if(confirm("仅撤销本机申请记录，不会向平台发出指令。确认？"))save(null,"orders/"+o.id+"/cancel",{},"已撤销申请并释放预留，持仓未变");
      }));
      row.append(label,ops);
      pending.append(row);
    }
    const processed=funds.orders.filter(o=>o.status!=="pending");
    write("order-count","已处理申购 · "+processed.length);
    const results={cancelled:"已撤单",confirmed:"已确认",reversed:"原成交已变更或撤销，请核对"};
    $("order-log").replaceChildren(...processed.map(o=>el("p",o.at+"　"+caption(info(o.asset))+"　申请 "+cash(o.amount)+"　"+results[o.status]+(o.trade_id?" · 流水 #"+o.trade_id:""))));
    rules.replaceChildren();
    if(funds.rules.length)rules.append(el("h3","到价提醒"));
    for(const r of funds.rules){
      const s=info(r.asset);
      const row=el("div",null,"line between fund-record");
      const label=el("div");
      label.append(el("b",caption(s)+(r.direction==="below"?"　≤ ":"　≥ ")+r.threshold+" 元/份"),
        el("small",!s.enabled?"标的已暂停":!r.enabled?"提醒已暂停":r.hit?"已到价，等待重新越线":s.share?"等待新净值":"等待场内报价"));
      const ops=el("div",null,"line");
      ops.append(button(r.enabled?"暂停":"恢复",()=>save(null,"rules/"+r.id,{enabled:!r.enabled},"已更新提醒")),
        button("删除",()=>{if(confirm("确认删除此提醒？"))save(null,"rules/"+r.id+"?version="+data.version,{},"已删除提醒","DELETE");}));
      row.append(label,ops);
      rules.append(row);
    }
    if(initial&&location.hash==="#funds")$("funds").scrollIntoView();
    initial=false;
  }

  function details(s){
    watched=s;
    const q=s.quote;
    write("fund-name",caption(s));
    write("fund-origin",s.source+" · "+status(s)+"。"+(s.share?"同日净值修订和历史补录只更新记录，不重发提醒。":"收盘参考和过期报价不触发提醒。"));
    const facts=[["每份价格",q?q.price+" 元":"待估值"],[s.share?"净值所属日":"行情时间",q?.at||"暂无"],
      ["本机首次获知",stamp(q?.known_at)],["报价状态",q?.reason||(q?.eligible?"已通过校验":"等待有效报价")],
      ["最近采集",stamp(s.last_poll)],["最近成功",stamp(s.last_ok)],["最近错误",s.error?s.error+" · "+stamp(s.since):"无"]];
    $("fund-facts").replaceChildren(...facts.flatMap(([key,value])=>[el("dt",key),el("dd",value)]));
    const history=$("nav-history");
    history.replaceChildren();
    if(s.share){
      history.append(el("h3","最近的净值版本"),el("p","首次采到该版本的北京时间，可能晚于管理人披露时间。"));
      for(const v of s.history){
        const line=el("div",null,"fund-record");
        line.append(el("b",v.day+"　"+v.price+" 元/份　"+({revision:"修订",new:"新净值",history:"历史"})[v.reason]+" · 版本 "+v.revision),
          el("small","首次采到 "+stamp(v.known_at)));
        history.append(line);
      }
    }
    history.append(el("p","暂停后停止该标的采集和提醒，自动估值暂停，手动报价仍保留。"));
    write("toggle-watch",s.enabled?"暂停该标的":"恢复采集");
    show($("fund-detail"));
  }
  $("toggle-watch").onclick=()=>save($("fund-detail"),"watch",{asset:watched.key,enabled:!watched.enabled},"已更新采集设置");

  function openRule(s){
    ruleAsset=s;
    rule.reset();
    write("rule-asset",caption(s)+(s.quote?" · 最近 "+s.quote.price+" 元/份":""));
    write("fund-rule-tip",(s.share?"仅在新公布的单位净值首次采到时判断。":"仅在交易时段收到有效场内价时判断。")+
      "目标最多 "+s.precision+" 位小数。持续越线不重报，静默时段只记事件。");
    show(rule);
  }
  rule.onsubmit=e=>{
    e.preventDefault();
    save(rule,"rules",{...fields(rule),asset:ruleAsset.key},"已启用基金到价提醒");
  };

  function subscribe(s,batchId=null){
    applying=s;
    sub.reset();
    write("sub-asset",caption(s));
    sub.elements.at.value=now();
    const box=sub.elements.batch_id;
    box.replaceChildren(new Option("不关联计划",""));
    for(const p of data.plans)if(p.asset===s.key)for(const b of p.batches)if(!b.completion){
      box.add(new Option(p.name+" · 第"+b.ordinal+"批 · "+b.target+" 元/份",b.id));
    }
    if(batchId)box.value=batchId;
    show(sub);
  }
  sub.onsubmit=e=>{
    e.preventDefault();
    const form=fields(sub);
    save(sub,"orders",{...form,asset:applying.key,batch_id:+form.batch_id||null},"已预留申购金额，确认后计入持仓");
  };
  function openReceipt(o){
    order=o;
    receipt.reset();
    write("receipt-asset",caption(info(o.asset))+" · "+o.channel+" · 申请 "+cash(o.amount));
    receipt.elements.at.value=now();
    receipt.elements.amount.value=o.amount;
    const p=data.plans.find(p=>p.batches.some(b=>b.id===o.batch_id));
    const b=p?.batches.find(b=>b.id===o.batch_id);
    $("receipt-choice").hidden=!p;
    receipt.elements.link.checked=!!b&&!b.completion;
    receipt.elements.link.disabled=!b||!!b.completion;
    if(b)write("receipt-link",p.name+" · 第"+b.ordinal+"批"+(b.completion?"已完成，本次仅记入账本":"，按实付金额扣减预算"));
    const matches=data.matches.filter(m=>m.order_id===o.id);
    const choice=$("match-choice");
    $("receipt-match").hidden=!matches.length;
    choice.replaceChildren(...matches.map(m=>new Option("#"+m.trade_id+"　"+m.at+"　实付 "+cash(m.cash)+"　"+m.external_id,m.trade_id)),
      new Option("新建成交（确认是另一笔）",""));
    choice.onchange=()=>{
      const useExisting=!!choice.value;
      receipt.querySelector(".fields").hidden=useExisting;
      for(const input of receipt.querySelectorAll(".fields input"))input.disabled=useExisting;
      receipt.querySelector("button[type=submit]").textContent=useExisting?"用已有流水确认":"确认入账";
    };
    choice.onchange();
    show(receipt);
  }
  receipt.onsubmit=e=>{
    e.preventDefault();
    const key=Number($("match-choice").value);
    if(key){
      const m=data.matches.find(m=>m.order_id===order.id&&m.trade_id===key);
      if(!confirm("将申购 #"+order.id+" 与成交 #"+key+" 关联。预留 "+cash(m.application)+"，实际支付 "+cash(m.cash)+"。确认已核对平台记录？"))return;
      return save(receipt,"orders/"+order.id+"/match",{trade_id:key,accept_difference:true,link:receipt.elements.link.checked},"已核对成交并释放预留");
    }
    const distinct=!$("receipt-match").hidden;
    if(distinct&&!confirm("确认这笔申购没有对应现有流水，仍要新建？"))return;
    save(receipt,"orders/"+order.id+"/confirm",{...fields(receipt),distinct,link:receipt.elements.link.checked},"已确认份额并记入账本");
  };
  return {render,subscribe};
}
