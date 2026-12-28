import {observations,refreshCalendar} from "./observations.js";
import "./decisions.js";
import "./budgets.js";
import {refreshTrend} from "./trend.js";
import {$,el,link,button,price,money,signed,stamp,localTime,details,api,formData,submit} from "./desk.js";

let state,loading=false;
const status={live:"有效",missing:"缺报价",stale:"已过期",closed:"休市",error:"来源异常",unavailable:"暂停折算"};
const forms={bank:"银行积存金",online:"互联网黄金",bar:"金条",coin:"金币"};
const tone=n=>Number(n)>0?"increase":Number(n)<0?"decrease":"";

function instrument(title,symbol,q,trace){
  const box=el("div",null,"instrument"),data=el("div"),spark=el("div",null,"spark");
  const head=el("h2",title),amount=el("div",null,"amount");
  head.append(el("span",symbol),el("em",status[q.state],q.state));
  amount.append(el("strong",price(q.price)),el("small",q.unit));
  data.append(head,amount);
  if(trace.length>1){
    const points=trace.map(t=>t[1]),low=Math.min(...points),high=Math.max(...points);
    const width=trace.at(-1)[0]-trace[0][0]||1;
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("viewBox","0 0 200 56");
    const path=document.createElementNS(svg.namespaceURI,"path");
    path.setAttribute("d",trace.map(([t,p],i)=>{
      const verb=!i||t-trace[i-1][0]>120?"M":"L";
      return verb+((t-trace[0][0])*200/width)+" "+(high===low?28:53-50*(p-low)/(high-low));
    }).join(" "));
    path.setAttribute("fill","none");path.setAttribute("stroke","#f2d187");path.setAttribute("stroke-width","2");
    svg.append(path);spark.append(svg,el("small","近一小时　"+price(low)+" – "+price(high)));
  }
  box.append(data);
  if(spark.childElementCount)box.append(spark);
  const info=el("p",q.source||"等待首次报价");
  if(q.ts)info.append(el("time",stamp(q.ts)));
  box.append(info);
  return box;
}
function market(s){
  const m=s.markets,q=m.items;
  $("markets").replaceChildren(instrument("国内金价","Au99.99",q["Au99.99"],s.traces["Au99.99"]),
    instrument("国际现货","XAU/USD",q["XAU/USD"],s.traces["XAU/USD"]));
  const fx=q["USD/CNY"],cn=q["XAU/CNY"];
  const cells=[["美元兑人民币",price(fx.price,4),status[fx.state]+"　"+stamp(fx.ts)],
    ["国际折算",cn.state==="live"?money(cn.price)+"/克":"—","国际现货 × 汇率 ÷ 31.1034768"],
    ["国内价差",m.spread==null?"—":signed(m.spread)+"/克",m.spread==null?"等待三路同期有效报价":"国内减折算　"+price(m.premium)+"%"]];
  $("formula").replaceChildren(...cells.map(([label,value,note])=>{
    const d=el("div",label);d.append(el("b",value),el("small",note));return d;
  }));
  const {current,previous,delta}=s.spread_change,explain=$("attribution");
  explain.hidden=!previous;
  if(previous){
    explain.querySelector("summary").textContent=(delta?"与上次可比报价对照　":"上次可比价差　"+signed(previous.value)+"/克　")+stamp(previous.at);
    const diff=(n,k=2)=>(n>0?"+":"")+price(n,k);
    explain.querySelector("div").replaceChildren(details(delta?[
      ["本次时间",stamp(current.at)],["国际现货",diff(delta.spot)+" 美元/盎司"],["美元兑人民币",diff(delta.fx,4)],
      ["折算变化",signed(delta.converted)+"/克"],["国内变化",signed(delta.domestic)+"/克"],["价差变化",signed(delta.spread)+"/克"]
    ]:[["国内价",money(previous.domestic)+"/克"],["折算价",money(previous.converted)+"/克"],["本次变化","等待同期有效报价"]]));
  }
  const gap=s.gaps[0],notes=[m.at?"末次采集 "+stamp(m.at):"等待首次采集"];
  if(!m.native)notes.push("菜单栏未连接");
  else if(!m.notify||m.permission!=="authorized")notes.push("请检查通知权限");
  if(gap)notes.push("采集空档 "+stamp(gap.previous)+" 至 "+stamp(gap.at)+"，期间越线情况未知");
  $("health").textContent=notes.join("　");
}
function asset(item){
  const row=el("details",null,"record"),head=el("summary",item.name+"　"+item.quantity+item.unit);
  head.append(el("b",signed(item.change),tone(item.change)));
  head.append(el("small",["市值 "+money(item.current),item.reason,item.price_day&&"估值日 "+item.price_day].filter(Boolean).join("　")));
  const fields=[["剩余成本",item.cost==null?"未知":money(item.cost)],["基准市值",money(item.previous)+"　"+(item.base_day||"")],
    ["报价",item.price?item.price+"　"+item.source:"尚无可用报价"],["买入实付",money(item.buys)],["卖出实收",money(item.sells)]];
  if(item.channels)fields.push(["渠道克重",Object.entries(item.channels).map(([c,q])=>c+" "+q+" 克").join("，")+(item.unallocated?"　存在未分配流水":"")]);
  if(item.flows.length)fields.push([item.flow_count>30?"今日流水（最近 30 笔）":"今日流水",item.flows.map(id=>"#"+id).join("、")]);
  row.append(head,details(fields));
  if(item.lots?.length){
    const list=el("div");
    for(const l of item.lots)list.append(el("p","#"+l.id+"　"+forms[l.form]+"　"+l.channel+"　"+
      ({opening:"期初",buy:"买入",sell:"卖出"})[l.side]+" "+l.quantity+" 克"+
      (l.pieces?"，"+l.pieces+" 件，纯度 "+l.purity+"%":"")+(l.premium?"，含溢价 "+money(l.premium):"")));
    row.append(list);
  }
  row.append(el("p","今日估算盈亏 = 当前市值 − 基准市值 + 实收 − 实付。"));
  return row;
}
function render(s){
  market(s);
  $("date").textContent=s.performance.day;
  $("clock").textContent="北京时间 "+stamp(s.as_of).slice(-8);
  const p=s.performance,a=p.items;
  $("daily").textContent=signed(p.total);$("daily").className=tone(p.total);
  $("covered").textContent=p.coverage.total?"已计算 "+p.coverage.count+" / "+p.coverage.total+" 项":"暂无可比资产";
  $("assets-total").textContent=money(p.value);
  $("valuation-status").textContent=!a.length?"暂无持仓":p.unpriced?p.unpriced+" 项缺少估值":"按各项最近参考价";
  const open=new Set([...$("assets").querySelectorAll("details[open]")].map(t=>t.dataset.key));
  $("assets").replaceChildren(...a.map(v=>{const d=asset(v);d.dataset.key=v.key;d.open=open.has(v.key);return d;}));
  if(!a.length)$("assets").append(link("尚未登记持仓。前往账本录入期初或导入交易 ↗","/ledger","row"));
  $("tasks").replaceChildren();
  for(const r of s.tasks.pending)$("tasks").append(link(r.channel+"　申购 "+money(r.amount)+" 待确认","/ledger#funds","row"));
  for(const plan of s.plans.filter(p=>!p.paused)){
    for(const batch of plan.batches.filter(b=>!b.completion&&b.hit)){
      const target=link(plan.name+"　第 "+batch.ordinal+" 批","/ledger#plan-"+plan.id,"row");
      target.append(el("small","上次到价 "+batch.last_price+"　"+stamp(batch.last_at)+"，请复核当前价"));
      $("tasks").append(target);
    }
  }
  if(!$("tasks").children.length)$("tasks").append(el("p","暂无待确认申购或到价批次。","empty"));
  $("events").replaceChildren(...s.tasks.events.map(e=>{
    const row=link(e.message,"/monitor?event="+e.id,"row");row.append(el("small",stamp(e.at)));return row;
  }));
  if(!s.tasks.events.length)$("events").append(link("设置本机提醒 ↗","/monitor#rules","row"));
  $("quotes").replaceChildren(...s.channel_quotes.map(q=>{
    const title=el("div",q.channel+"　"+(q.asset==="gold"?"投资金":q.asset));
    const d=el("div",null,"row");
    d.append(title,el("p","买入 "+(q.ask||"—")+"　卖出 "+(q.bid||"—")+"　"+q.source+"　"+q.at),
      button("撤销报价",async()=>{
        if(!confirm("确认撤销这条手动报价？"))return;
        try{await api("today/quotes/"+q.id+"?version="+s.ledger_version,null,"DELETE");await refresh();}
        catch(e){warn(e.message);}
      }));
    return d;
  }));
  document.dispatchEvent(new CustomEvent("desk:today",{detail:s}));
}
function warn(message){
  $("problem").textContent=message;$("problem").hidden=!message;
}
async function refresh(force=false){
  if(loading)return;
  loading=true;
  refreshCalendar();
  refreshTrend(force===true);
  try{state=await api("today");render(state);warn("");}
  catch(e){warn("刷新失败。"+e.message+"。请核对上次更新时间。");}
  finally{loading=false;}
}
const modal=$("price-modal"),form=$("price-form");
function openQuote(q){
  if(!state)return;
  form.reset();form.querySelector(".error").textContent="";
  const assets=new Map([["gold","投资金（元/克）"]]);
  for(const item of state.performance.items)if(item.key!=="gold")assets.set(item.key,item.name+"（元/"+item.unit+"）");
  for(const p of state.plans)if(!assets.has(p.asset))assets.set(p.asset,p.name+"（元/份）");
  form.elements.asset.replaceChildren(...[...assets].map(([v,k])=>new Option(k,v)));
  form.elements.at.value=localTime(Date.now()/1000);
  $("prefill-note").hidden=!q;
  if(q){
    form.elements.channel.value=q.name;
    form.elements.source.value="本人核对 · "+q.name+"积存金";
    const age=Date.now()/1000-q.at;
    if(q.fresh && age>=0 && age<=300){
      form.elements.ask.value=q.ask;form.elements.bid.value=q.bid;
      form.elements.at.value=localTime(q.at);
    }else form.elements.at.value="";
  }
  modal.showModal();
}
$("add-quote").onclick=()=>openQuote(null);
observations(openQuote,()=>state?.channel_quotes||[]);
modal.querySelector(".close").onclick=()=>modal.close();
form.onsubmit=e=>{
  e.preventDefault();
  submit(form,async()=>{
    await api("today/quotes",{version:state.ledger_version,...formData(form)});
    modal.close();await refresh();
  });
};
function privacy(hide){
  $("personal").hidden=hide;$("private-note").hidden=!hide;
  $("privacy").querySelector("span").textContent=hide?"显示金额":"隐藏金额";
  $("privacy").setAttribute("aria-pressed",String(hide));
  localStorage.setItem("hide-personal",String(hide));
}
privacy(localStorage.getItem("hide-personal")==="true");
$("privacy").onclick=()=>privacy(!$("personal").hidden);
$("reload").onclick=()=>refresh(true);
document.addEventListener("desk:refresh",refresh);
function periodic(){if(!document.hidden&&!document.querySelector("dialog[open]"))refresh();}
document.addEventListener("visibilitychange",periodic);
setInterval(periodic,30000);
refresh();
