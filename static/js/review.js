"use strict";

const $=id=>document.getElementById(id);
const tag=(name,txt,cls)=>{
  const el=document.createElement(name);
  if(txt!=null)el.textContent=txt;
  if(cls)el.className=cls;
  return el;
};
const write=(id,v)=>{$(id).textContent=v;};
const num=(v,n=2)=>v==null?"—":Number(v).toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n});
const money=v=>v==null?"—":"¥"+num(v);
const pct=v=>v==null?"—":num(v)+"%";
const signed=v=>(v>0?"+":"")+num(v);
const clock=ts=>new Date(ts*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false});
const shift=(day,n)=>new Date(Date.parse(day)+86400000*n).toISOString().slice(0,10);
const state={pending:"待评估",valid:"有效",closed:"休市",missing:"缺价"};
let data,selectedRun,busy=false;

async function request(path="",values){
  const r=await fetch("/api/v2/review"+path,values?{method:"POST",body:JSON.stringify(values),headers:{"Content-Type":"application/json"}}:{cache:"no-store"});
  if(r.status===401)throw Error("会话已过期，请从菜单栏重新打开。");
  const result=await r.json();
  if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"请核对输入和日期后重试。");
  return result;
}
async function act(fn){
  if(busy)return;
  busy=true;
  write("feedback-review","");
  $("review-content").inert=true;
  try{await fn();}
  catch(e){write("feedback-review",e.message);$("feedback-review").scrollIntoView({block:"nearest"});}
  finally{busy=false;$("review-content").inert=false;}
}

function table(root,heads,rows,empty){
  if(!rows.length){root.append(tag("p",empty,"empty-state"));return;}
  const box=tag("div",null,"scroll"),t=tag("table"),head=t.createTHead().insertRow(),body=t.createTBody();
  for(const h of heads)head.append(tag("th",h));
  for(const cols of rows){
    const row=body.insertRow();
    for(const v of cols)row.append(tag("td",v??"—"));
  }
  box.tabIndex=0;
  box.setAttribute("role","region");
  box.setAttribute("aria-label",heads.slice(0,3).join("、")+"等明细");
  box.append(t);root.append(box);
}
function stats(root,values){
  root.replaceChildren();
  for(const [label,n] of values){
    const block=tag("div");
    block.append(tag("small",label),tag("strong",n));
    root.append(block);
  }
}

function chart(m){
  const node=$("week-chart");
  node.replaceChildren();
  if(!m.bars.length){node.append(tag("p","本周尚无官方收盘记录。","empty-state"));return;}
  const el=(name,attrs={},txt)=>{
    const e=document.createElementNS("http://www.w3.org/2000/svg",name);
    for(const k in attrs)e.setAttribute(k,attrs[k]);
    if(txt!=null)e.textContent=txt;
    return e;
  };
  const svg=el("svg",{viewBox:"0 0 570 174",role:"img","aria-label":m.bars.map(b=>b.day+" 收盘 "+b.close+" 元").join("，")});
  const defs=el("defs"),fill=el("linearGradient",{id:"haze",x1:0,x2:0,y1:0,y2:1});
  for(const [offset,o] of [[0,.22],[1,.01]])fill.append(el("stop",{offset,"stop-color":"#c49635","stop-opacity":o}));
  defs.append(fill);svg.append(defs);
  const prices=m.bars.map(b=>b.close),lo=Math.min(...prices),hi=Math.max(...prices);
  const padding=Math.max((hi-lo)*.18,.05),span=hi-lo+2*padding;
  const y=v=>15+111*(hi+padding-v)/span;
  for(let i=0;i<=2;i++){
    const v=hi+padding-span*i/2;
    svg.append(el("path",{d:"M68 "+y(v)+" H552",stroke:"#e3e8e2","stroke-dasharray":"4 4"}),el("text",{x:0,y:y(v)+4},num(v)));
  }
  const days=Array.from({length:7},(_,i)=>shift(m.start,i)).filter(d=>m.bars.some(b=>b.day===d)||m.missing.includes(d));
  const x=i=>days.length===1?305:81+450*i/(days.length-1);
  let run=[];
  const lines=()=>{
    if(run.length>1){
      const d="M"+run.map(p=>p.join(" ")).join(" L");
      svg.append(el("path",{d:d+" V133 H"+run[0][0]+" Z",fill:"url(#haze)"}),
        el("path",{d,stroke:"#b08326",fill:"none","stroke-width":2.8,"stroke-linejoin":"round"}));
    }
    run=[];
  };
  const markers=[];
  days.forEach((day,i)=>{
    const b=m.bars.find(b=>b.day===day);
    svg.append(el("text",{x:x(i),y:160,"text-anchor":"middle"},day.slice(5).replace("-","/")));
    if(!b){lines();return;}
    run.push([x(i),y(b.close)]);
    const point=el("circle",{cx:x(i),cy:y(b.close),r:5,stroke:"#ae8126",fill:"#fff","stroke-width":2.5});
    point.append(el("title",{},day+" 收盘 "+num(b.close)+" 元/克"));
    markers.push(point);
  });
  lines();svg.append(...markers);node.append(svg);
}

function weekly(){
  const m=data.market,p=data.personal,a=m.spread;
  write("range",m.start+"  —  "+m.end);
  write("journal-version","周一至周日 · "+(m.end===data.today?"本周截至今天":"历史周报")+" · 账本版本 "+p.version);
  $("week-picker").value=m.start;
  $("week-picker").max=data.today;
  $("next-week").disabled=m.end===data.today;
  $("prev-week").disabled=m.start<"1900-01-08";
  write("coverage",m.expected?"日线 "+m.covered+" / "+m.expected+" 天 · "+pct(m.coverage):"暂无已核交易日");
  write("last",num(m.last));
  write("movement",m.change==null?"":signed(m.change)+"%");
  $("movement").className=m.change>0?"up":m.change<0?"down":"";
  write("last-note",(m.bars.length?m.bars.at(-1).day+" 收盘 · 元/克":"元/克")+"　"+(m.previous?"上周收盘 "+num(m.previous):"缺少上周收盘价"));
  write("gap-days",[m.missing.length?"待补日线 "+m.missing.join("、"):"",m.unknown.length?"休市表未核 "+m.unknown.length+" 日":""].filter(Boolean).join(" · "));
  chart(m);
  const h=m.history;
  write("history-coverage",h?"历史日线 "+h.count+" 条 · 已核交易日覆盖 "+pct(h.coverage):"日线明细");
  write("history-range",h?h.first+" 至 "+h.last+" · 已核交易日 "+h.covered+" / "+h.expected+" · 日历未核 "+h.unknown+" 个工作日":"暂无日线");
  $("ohlc-days").replaceChildren();
  table($("ohlc-days"),["本周日期","开盘","最高","最低","收盘"],m.bars.map(b=>[b.day,num(b.open),num(b.high),num(b.low),num(b.close)]),"本周暂无日线");
  write("spread",a?signed(a.value)+" 元/克":"暂无配对");
  write("pair-detail",a?clock(a.at)+" · 国内 "+num(a.domestic)+" − 外盘折算 "+num(a.converted)+" · 相差 "+a.gap+" 秒":"国内价、现货和汇率需要在同一 2 分钟内均有效。");
  const n=p.assets.length;
  write("marks",n?"参考市值 · 已报价 "+p.marked+" / "+n+" 项":"参考市值 · 暂无持仓");
  write("market-value",money(p.value));
  stats($("position-stats"),[["剩余成本",money(p.cost)],["浮动盈亏",money(p.unrealized)],["本周已实现",money(p.realized)],["本周手续费",money(p.fees)],["本周买入实付",money(p.buys)],["本周卖出实收",money(p.sells)]]);
  write("mark-note",n?"缺报价或成本时，相关合计显示为 —。自动估价最多回看 7 天。":"登记期初或实际成交后，持仓与盈亏会自动更新。");
  for(const id of ["positions","trades","deviations"])$(id).replaceChildren();
  table($("positions"),["资产","数量","报价日期","计价来源","参考价","剩余成本","参考市值","浮动盈亏"],
    p.assets.map(e=>[e.name,e.quantity+e.unit,e.at,e.source||"待报价",e.price,money(e.cost),money(e.value),money(e.unrealized)]),"截至这周末没有未清仓的资产。");
  table($("trades"),["流水","时间","资产","方向","数量","含费金额","手续费","结转成本","已实现","剩余成本"],
    p.entries.map(e=>["#"+e.id,e.at,e.name,({opening:"期初",buy:"买入",sell:"卖出"})[e.side],e.quantity+e.unit,money(e.cash),money(e.fee),money(e.transferred),money(e.profit),money(e.remaining_cost)]),"这一周没有期初或已确认的成交流水。");
  table($("deviations"),["计划","批次","目标价","成交均价","金额偏差","本周实付","累计实付","批次预算"],
    p.plans.map(b=>[b.name+" · v"+b.version,b.ordinal,b.target+" 元/"+b.unit,b.average,signed(b.deviation),money(b.week),money(b.spent),money(b.budget)]),"这一周没有关联到计划的买入。");
}

function result(root,r,raw){
  const block=tag("div",null,"stats");root.append(block);
  stats(block,[["有效 / 总数",r.valid+" / "+r.count],[raw?"平均涨跌":"平均净收益",pct(r.average)],["正收益占比",pct(r.positive)],["缺价 / 休市 / 待评估",[r.missing,r.closed,r.pending].join(" / ")]]);
  if(!raw)root.append(tag("p","有 "+r.unavailable+" 个交易日缺少当时可用的完整均线数据。"));
  const list=[...r.rows,...r.gaps].sort((a,b)=>b.entry.localeCompare(a.entry));
  table(root,[raw?"信号时间":"决策日",raw?"信号价":"开盘日",...(raw?[]:["开盘价"]),"目标日","目标收盘","涨跌",...(raw?[]:["扣费后"]),"状态"],
    list.map(e=>[raw?e.timestamp:e.decision,raw?e.price:e.entry,...(raw?[]:[e.price]),e.target,e.close,pct(e.gross),...(raw?[]:[pct(e.net)]),state[e.status||"valid"]]),raw?"该时段没有原始买入信号。":"没有满足条件且具备当时数据的样本。");
}
function strategy(r){
  const root=$("run-result"),signals=$("signal-result");
  root.replaceChildren();signals.replaceChildren();
  if(!r){
    root.append(tag("p","选择参数运行，查看模拟结果和同期信号。","empty-state"));
    return;
  }
  const title=tag("p","#"+r.id+" · "+r.start+" 至 "+r.end+" · "+r.strategy+" · 持有 "+r.horizon+" 自然日 · 单边费用 "+r.fee+" bp · 滑点 "+r.slippage+" bp");
  title.dataset.run=r.id;
  root.append(title,tag("small","生成于 "+clock(r.created)+" · 数据版本 "+r.data_version.slice(0,16)));
  result(root,r,false);result(signals,r.signals,true);
}
function saved(){
  const select=$("saved-runs");
  select.hidden=!data.runs.length;
  select.replaceChildren(...data.runs.map(r=>new Option("#"+r.id+" · "+r.end+" · "+(r.strategy.includes("trend")?"高于":"低于")+" · "+r.horizon+" 天 · "+r.fee+"/"+r.slippage+" bp",r.id)));
  select.value=selectedRun?.id||"";
  strategy(selectedRun);
}
function forecast(){
  const f=data.forecast;
  const observed=$("forward-models");
  observed.replaceChildren(tag("p","缺少可核验版本或时间的信号 "+data.signals.unverified+" 条，已排除。"));
  table(observed,["来源","周期","训练期","样本","有效","待到期","缺报价","布里尔分数","说明"],
    data.signals.models.map(m=>[(m.source==="heuristic"?"规则 ":"模型 ")+m.version,m.horizon+" 天",
      m.span?.join(" 至 ")||"—",m.samples??"—",m.valid,m.pending,m.missing,num(m.brier,4),m.reason||"—"]),"暂无可核验的样本。");
  write("toggle-capture",data.enabled?"暂停自动留存":"恢复自动留存");
  write("capture-note",(data.enabled?"自动留存已开启":"已暂停新预测，原有记录保留")+" · 每个官方收盘日最多一条。目标日为起点后 7 个自然日，休市不顺延。");
  write("model-version","模型 "+f.model+" · 上金所 Au99.99 · 单位为元/克。");
  for(const kind of ["live","replay"]){
    const m=f[kind],live=kind==="live";
    stats($(kind+"-stats"),[["有效 / 总数",m.valid+" / "+m.total],["缺失率",pct(m.missing_rate)],["区间覆盖率",pct(m.coverage)],["待评估",m.pending],["平均绝对误差",num(m.mae,4)],["不变基线误差",num(m.baseline_mae,4)],["目标日缺价",m.missing],["目标日休市",m.closed]]);
    const root=$(kind+"-table");
    root.replaceChildren();
    if(m.valid){
      const diff=Number((m.mae-m.baseline_mae).toFixed(4));
      const comparison=diff===0?"与价格不变基线相同":"比价格不变基线"+(diff>0?"高 ":"低 ")+num(Math.abs(diff),4)+" 元/克";
      root.append(tag("p","在 "+m.valid+" 个有效样本中，预测平均绝对误差"+comparison+"。","comparison"));
    }else if(m.total){
      root.append(tag("p","尚无可以核对的目标日收盘价，暂不评价预测误差。","comparison"));
    }
    table(root,[...(live?["出具时间"]:[]),"起点","目标日","基线","预测中值","80% 参考区间","实际收盘","状态"],
      m.rows.map(r=>[...(live?[clock(r.issued)]:[]),r.origin,r.target,num(r.reference),num(r.point),num(r.lower)+" – "+num(r.upper),num(r.actual),r.status==="pending"&&r.holiday?"预计休市":state[r.status]]),
      live?"还没有实际预测，历史回放不会补成实际记录。":"相隔一周的有效价格对不足 30 组。");
  }
}
async function refresh(week,run){
  data=await request(week?"?week="+week:"");
  $("until").max=data.today;
  if(!$("until").value)$("until").value=data.today;
  const id=selectedRun?.id||data.runs[0]?.id;
  selectedRun=run||(id?await request("/runs/"+id):null);
  weekly();saved();forecast();decisions();
  $("review-content").hidden=false;
}
function show(){
  const names=["weekly","strategy","forecast"];
  const key=names.find(n=>"#"+n===location.hash)||"weekly";
  for(const name of names){
    $(name).hidden=key!==name;
    $("tab-"+name).setAttribute("aria-pressed",String(key===name));
  }
}
for(const name of ["weekly","strategy","forecast"]){
  $("tab-"+name).onclick=()=>{history.replaceState(null,"","#"+name);show();};
}
$("prev-week").onclick=()=>act(()=>refresh(shift(data.market.start,-7)));
$("next-week").onclick=()=>act(()=>refresh(shift(data.market.start,7)));
$("week-picker").onchange=e=>{if(e.target.validity.valid&&e.target.value)act(()=>refresh(e.target.value));};
$("this-week").onclick=()=>act(()=>refresh());
$("refresh-review").onclick=()=>act(()=>refresh(data.market.end===data.today?null:data.market.start));
$("simulation").onsubmit=e=>{
  e.preventDefault();
  act(async()=>{
    const run=await request("/simulate",{mode:$("mode").value,end:$("until").value,window:+$("window").value,horizon:+$("horizon").value,fee:+$("fee-bps").value,slippage:+$("slippage").value});
    await refresh(data.market.start,run);
  });
};
$("saved-runs").onchange=e=>act(async()=>{selectedRun=await request("/runs/"+e.target.value);strategy(selectedRun);});
$("toggle-capture").onclick=()=>act(async()=>{await request("/settings",{enabled:!data.enabled});await refresh(data.market.start);});
show();
act(()=>refresh());

function decisions(){
  const d=data.decisions;
  stats($("decision-stats"),[["分批到价",d.triggers],["已核对",d.reviewed+" / "+d.rows.length],
    ["关联成交",d.fills],["记录暂缓",d.deferred],["重复受理",d.duplicates],["超出当时可用额度",money(d.over)]]);
  const root=$("decision-week");root.replaceChildren();
  if(d.events.length){
    const block=tag("details");block.append(tag("summary","分批到价和系统受理记录"));
    for(const evt of d.events){
      const a=tag("a",clock(evt.at)+"　"+evt.message+"　有据可查的系统受理 "+evt.submissions+" 次 ↗");
      a.href="/monitor?event="+evt.id;
      const p=tag("p");p.append(a);block.append(p);
    }
    root.append(block);
  }
  for(const row of d.rows){
    const line=tag("div",null,"observation"),a=tag("a","#"+row.id+"　"+row.title+" ↗");
    a.href="/today?decision="+row.id;
    line.append(a,tag("small",clock(row.at)+"　"+row.status));
    const note=[];
    if(row.target)note.push("参考目标 "+row.target);
    if(row.channel_limit)note.push("渠道限价 "+row.channel_limit);
    if(row.fill_price)note.push("成交单价 "+Number(row.fill_price).toFixed(4));
    for(const action of row.timeline)note.push(clock(action.at)+"　"+action.label+(action.trade?" #"+action.trade:""));
    if(row.trades.length)note.push("流水 "+row.trades.map(id=>"#"+id).join("、")+"　含费 "+money(row.actual)+"　费用 "+money(row.fees)+"　与试算差额 "+money(row.deviation));
    if(row.invalid.length)note.push("已更正或撤销 "+row.invalid.map(i=>"#"+i).join("、"));
    if(note.length)line.append(tag("p",note.join("　")));
    root.append(line);
  }
  if(!d.rows.length)root.append(tag("p","这周尚未留存个人判断。"));
  $("compare-decisions").hidden=!d.rows.length;$("compare-result").replaceChildren();
}
$("compare-form").onsubmit=e=>{
  e.preventDefault();
  act(async()=>{
    const horizon=+$("compare-days").value,slippage=+$("compare-slip").value;
    const root=$("compare-result"),rows=[];
    root.replaceChildren(tag("p","正在核对历史报价…"));
    let valid=0,pending=0;
    for(const r of data.decisions.rows){
      const a=await request("/decisions/simulate",{decision_id:r.id,horizon,slippage});
      if(a.state==="valid"){
        valid++;
        rows.push(["#"+r.id, a.samples+" 笔报价",money(a.decision.delta),money(a.hold.delta),
          a.plan?money(a.plan.delta):a.plan_note,money(a.decision.fee),money(a.decision.turnover),pct(a.decision.drawdown_pct)]);
      }else{
        if(a.state==="pending")pending++;
        rows.push(["#"+r.id,a.reason,"—","—","—","—","—","—"]);
      }
    }
    root.replaceChildren(tag("p","有效 "+valid+"　待到期 "+pending+"　无法验证 "+(rows.length-pending-valid)+"。金额为相对持有的市值差，已扣交易成本。"));
    table(root,["判断","覆盖","个人方案","维持持仓","原计划","费用","成交额","最大回撤"],rows,"暂无可比较方案");
  });
};

$("track-form").oninput=()=>clearPerformance($("track-results"));
$("track-form").onsubmit=e=>{
  e.preventDefault();
  const f=e.currentTarget.elements,root=$("track-results");
  act(async()=>{
    clearPerformance(root);
    const result=await request("/decisions/performance",{
      days:+f.days.value,horizon:+f.horizon.value,slippage:+f.slippage.value
    });
    renderPerformance(root,result);
  });
};

function clearPerformance(root){
  root.replaceChildren();
}

function renderPerformance(root,result){
  if(!result.total){
    root.append(tag("p","所选时段还没有留存的判断。在今日页保存一次方案后，可在这里追踪表现。","empty-state"));
    return;
  }
  root.append(tag("p",(result.truncated?"仅列最近 ":"共 ")+result.total+" 次判断。模拟待到期 "+result.pending+
    " 次，无法验证 "+result.missing+" 次。以下三组分别统计可比样本。"));
  const panel=tag("div",null,"track-metrics");
  for(const [title,r] of [["模拟方案与持有",result.vs_hold],["模拟方案与原计划",result.vs_plan],["关联成交与持有",result.actual]]){
    const card=tag("div");
    card.append(tag("b",title),tag("strong",r.count?money(r.median):"暂无样本"),tag("small","差额中位数 · "+r.count+" 笔"));
    if(r.count){
      const bar=tag("div",null,"track-bar");
      for(const key of ["better","equal","worse"]){
        const segment=tag("span",null,key);segment.style.width=100*r[key]/r.count+"%";bar.append(segment);
      }
      card.append(bar,tag("small","较高 "+r.better+"　持平 "+r.equal+"　较低 "+r.worse));
    }
    panel.append(card);
  }
  root.append(panel,tag("p","成交按观察期内已关联且仍有效的流水扣费计算，按评估日同渠道卖价估值。滑点只影响模拟。判断可能重叠，不能相加为账户收益。"));
  const detail=tag("details");detail.append(tag("summary","核对每笔判断和缺失原因"));
  table(detail,["判断","留存时间","渠道","模拟 − 持有","模拟 − 原计划","成交 − 持有","说明"],
    result.rows.map(r=>["#"+r.id+" "+(r.side==="buy"?"买入":"卖出"),clock(r.visible_at),r.channel||"—",
      money(r.vs_hold),money(r.vs_plan),money(r.actual),
      [r.reason||r.plan_note||(r.vs_plan==null?"缺可比原计划":""),r.actual_note].filter(Boolean).join("，")||"可比"]),"");
  root.append(detail);
}
