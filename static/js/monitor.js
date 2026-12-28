"use strict";
const el = id => document.getElementById(id);
const write = (id,text) => {el(id).textContent=text;};
const element = (tag,text,cls) => {
  const node=document.createElement(tag);
  node.textContent=text;
  if(cls) node.className=cls;
  return node;
};
const labels={live:"更新中",stale:"停更",closed:"休市",missing:"等待报价",error:"采集失败",unavailable:"暂不可比",
  filtered:"已过滤，未投递",partial:"仅部分批次已提交",
  pending:"待提交",sending:"提交中",submitted:"系统已接受",failed:"提交失败",unknown:"结果未知",expired:"已过期",denied:"权限被拒",
  quiet:"夜间静默",cooldown:"冷却中",send:"已触发",authorized:"已授权",ok:"成功"};
const stamp=s=>s?new Date(s*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"暂无";
const value=(x,d=2)=>x==null?"—":Number(x).toFixed(d);
let timer, range=90, chart, chartType="candle", chartRows=[], pendingKey, editing, offset=0, quietLoaded=false;
let latest, drawnKey, drawId=0, updating=false, requested=false;
let socket, retry, poll;
function note(msg) {
  write("notice",msg); el("notice").hidden=false;
  clearTimeout(timer);timer=setTimeout(()=>el("notice").hidden=true,5500);
}
async function api(path,method="GET",data){
  const response=await fetch("/api/v2/"+path,{method,cache:"no-store",
    headers:{"Content-Type":"application/json"},body:data?JSON.stringify(data):undefined});
  if(!response.ok){
    if(response.status===401)throw Error("会话已过期，请从菜单栏重新打开");
    const err=await response.json().catch(()=>({}));
    throw Error(typeof err.detail==="string"?err.detail:err.detail?.[0]?.msg || "请求失败，请检查数值与服务状态");
  }
  return response.json();
}
function entry(box,title,subtitle) {
  const item=element("div",title,"entry");
  item.append(element("p",subtitle));box.append(item);return item;
}
function clearPlot(){
  if(chart){chart.remove();chart=null;}
  el("plot").replaceChildren();
  el("extremes").hidden=true;
  for(const id of ["ohlc","origin"])write(id,"");
}
async function draw(){
  if(document.hidden||!latest)return;
  const days=range;
  const today=new Date(Date.now()+8*3600000).toISOString().slice(0,10);
  const key=JSON.stringify([days,days?latest.bars_version:latest.version,today]);
  if(key===drawnKey||key===pendingKey)return;
  pendingKey=key;
  const id=++drawId;
  if(!drawnKey){
    clearPlot();
    el("plot").append(element("p","正在读取行情…"));
  }
  try{
    const data=await api(days?"bars?days="+days:"history?symbol=Au99.99");
    if(id!==drawId||document.hidden)return;
    if(!drawnKey||JSON.stringify(chartRows)!==JSON.stringify(data.items)){
      chartRows=data.items;
      renderChart();
    }
    drawnKey=key;
  }catch(err){
    if(id!==drawId)return;
    drawnKey=null;
    clearPlot();
    el("plot").append(element("p","图表读取失败，稍后自动重试。"+err.message));
  }finally{
    if(id===drawId)pendingKey=null;
  }
}
function extremes(rows){
  const box=el("extremes"),last=rows.at(-1);
  const change=(last.close/rows[0].close-1)*100;
  const fields=[["区间涨跌",rows.length<2?"—":(change>0?"+":"")+value(change)+"%"],
    ["最高价",value(Math.max(...rows.map(r=>r.high)))],["最低价",value(Math.min(...rows.map(r=>r.low)))]];
  box.replaceChildren(...fields.map(([k,v])=>{
    const item=element("span",k);
    item.append(element("strong",v));
    return item;
  }));
  box.hidden=false;
}
function renderChart(){
  const rows=chartRows, last=rows.at(-1), days=range;
  clearPlot();
  const container=el("plot");
  if(!last){
    container.append(element("p",days?"所选区间暂无官方日线，请切换更长区间或查看同步记录。":
      "近 24 小时暂无有效分时报价，休市期间可切换至日线。"));
    const action=element("button",days?"查看同步记录":"查看 90 天日线");
    action.onclick=()=>{
      if(!days){el("range").querySelector('[data-days="90"]').click();return;}
      el("sync").parentElement.open=true;
      el("sync").parentElement.querySelector("summary").focus();
    };
    container.append(action);
    return;
  }
  write("origin",days?"上金所 · "+rows[0].day+" — "+last.day+" · "+rows.length+" 个交易日":
    "仅显示有效报价 · 缺口超过 2 分钟时断开 · 北京时间");
  if(days)extremes(rows);
  const lib=window.LightweightCharts,candles=days&&chartType==="candle";
  chart=lib.createChart(container,{autoSize:true,layout:{textColor:"#5b7069",fontFamily:"-apple-system, sans-serif"},
    localization:{locale:"zh-CN"},grid:{vertLines:{visible:false},horzLines:{color:"#e8efeb"}},
    crosshair:{vertLine:{color:"#9baba5"},horzLine:{color:"#9baba5"}},
    timeScale:{timeVisible:!days,secondsVisible:false,borderVisible:false,
      lockVisibleTimeRangeOnResize:true,fixLeftEdge:true,fixRightEdge:true,minBarSpacing:.02},
    rightPriceScale:{borderVisible:false,entireTextOnly:true}});
  const series=chart.addSeries(candles?lib.CandlestickSeries:days?lib.AreaSeries:lib.LineSeries,{
    upColor:"#c65546",downColor:"#188363",borderVisible:false,wickUpColor:"#c65546",wickDownColor:"#188363",
    color:"#946210",lineColor:"#a57117",topColor:"#e4ba5a65",bottomColor:"#e4ba5a04",
    lineWidth:2,priceLineVisible:false,lastValueVisible:false});
  const values=[], byTime=new Map();
  for(const r of rows){
    const time=days?r.day:r.ts+28800;
    if(days)values.push(candles?{...r,time}:{time,value:r.close});
    else{
      if(values.length && time-values.at(-1).time>120)values.push({time:time-1});
      if(values.length && time<=values.at(-1).time)continue;
      values.push({time,value:r.price});
    }
    byTime.set(time,r);
  }
  series.setData(values);chart.timeScale().fitContent();
  function caption(row){
    const fields=days?[row.day,"开 "+value(row.open),"高 "+value(row.high),"低 "+value(row.low),"收 "+value(row.close)]:
      [stamp(row.ts),value(row.price)+" 元/克"];
    el("ohlc").replaceChildren(...fields.map(field=>element("span",field)));
  }
  caption(last);
  chart.subscribeCrosshairMove(({time})=>{
    if(time&&typeof time==="object")time=[time.year, String(time.month).padStart(2,"0"),String(time.day).padStart(2,"0")].join("-");
    caption(byTime.get(time)||last);
  });
}
function quoteOrigin(q){
  const parts=[q.source];
  if(q.source_at)parts.push("报价 "+stamp(q.source_at));
  if(q.known_at&&q.known_at!==q.source_at)parts.push("获知 "+stamp(q.known_at));
  if(q.reason)parts.push(q.reason);
  return parts.filter(Boolean).join(" · ");
}
function renderMarkets(s){
  const dom=s.items["Au99.99"];
  write("connection",s.at?"最近采集 "+stamp(s.at).replace(/^\d+\//,""):"等待首次采集");
  write("dom-state",labels[dom.state]);write("dom-price",value(dom.price));
  el("dom-state").dataset.state=dom.state;
  write("dom-time",(quoteOrigin(dom)||"等待国内报价")+(dom.state==="live"?"":" · 暂停国内提醒"));
  el("markets").replaceChildren();
  const names={"XAU/USD":"国际现货","USD/CNY":"美元兑人民币","GC":"纽约期金","XAU/CNY":"国际折算"};
  for(const key of Object.keys(names)){
    const q=s.items[key], box=element("div","","quote"), head=element("div","","head");
    const title=element("b",names[key]),amount=element("div","","foreign-price");
    title.append(element("small",q.contract||key));
    head.append(title,element("span",labels[q.state],q.state));
    amount.append(element("strong",value(q.state==="unavailable"?null:q.price,key==="USD/CNY"?4:2)),element("small",q.unit));
    const source=quoteOrigin(q);
    box.append(head,amount,element("p",source||"等待同期有效报价"));
    el("markets").append(box);
  }
  write("spread",s.spread==null?"暂不可比":value(s.spread)+" 元/克");
  write("premium",s.premium==null?(s.spread_reason||"等待国内金价、国际现货和汇率同步更新"):"国内溢价率 "+value(s.premium)+"%");
}
const eventNames = {start:"菜单栏应用启动",sleep:"系统即将睡眠",wake:"系统唤醒",
  screen_off:"显示器熄屏",screen_on:"显示器亮屏",ac:"接入电源",battery:"切换至电池",
  offline:"网络断开",reconnected:"网络连接恢复",assert_on:"夜间防睡眠已生效",assert_off:"已释放夜间防睡眠",
  overnight_on:"已开启夜间持续监控",overnight_off:"已关闭夜间持续监控"};
function renderRuntime(s){
  const m=s.native, info=s.runtime;
  write("clock-window",s.start===s.end?"静默时段已关闭":"静默时段　"+s.start+" – "+s.end+"　北京时间");
  const fields=[
    ["登录时启动",m?(m.login?"已注册":"未开启"):"未连接"],
    ["监控网络",({online:"已连接",offline:"已断开"})[m?.network]||"待确认"],
    ["供电",m?(m.power==="battery"?"电池供电":"已接电"):"待确认"],
    ["夜间防睡眠",m?(m.power==="awake"?"生效中":m.overnight?"待生效":"未开启"):"待确认"],
    ["本机通知",s.notify?(labels[s.permission]||s.permission):"已关闭"],
  ];
  el("system-status").replaceChildren(...fields.map(([name,value])=>{
    const item=element("div","");
    item.append(element("dt",name),element("dd",value));return item;
  }));
  const box=el("readiness");
  box.classList.toggle("ready",!info.checks.length);
  box.replaceChildren(element("b",info.checks.length?"跨夜实测准备":"当前监控条件就绪"),
    element("span",info.checks.length?info.checks.join(" · "):"仍需核对整夜采样、通知与电源记录"));
  const reasons={ReadTimeout:"读取超时",TimeoutExpired:"请求超时",ConnectionError:"连接失败",
    ConnectTimeout:"连接超时",HTTPError:"行情服务返回错误",ValueError:"报价校验失败"};
  const feeds=el("feed-log"), failures=[];
  feeds.replaceChildren();
  for(const key of ["Au99.99","XAU/USD","USD/CNY","GC"]){
    const f=info.feeds[key]||{}, last=f.last_outage;
    const detail=f.error?"　·　"+(reasons[f.error]||f.error)+"，始于 "+stamp(f.since):
      last?"　·　上次"+(reasons[last.reason]||last.reason)+" "+stamp(last.start)+" 至 "+stamp(last.end):"";
    if(f.error)failures.push(key+" "+(reasons[f.error]||f.error));
    entry(feeds,key+"　"+(f.error?"请求失败":f.last_poll?"最近请求成功":"等待采集"),
      "最近请求 "+stamp(f.last_poll)+"　·　最新有效报价 "+stamp(f.last_valid)+detail);
  }
  write("source-log-label",failures.length?"各行情源请求与故障　·　"+failures.join("，"):"各行情源请求与故障");
  const gaps=el("sleep-gaps");
  gaps.replaceChildren();
  for(const g of info.sleep_gaps)entry(gaps,"睡眠期间是否越线未知",
    (g.start?stamp(g.start):"睡眠开始时间未知")+" 至 "+stamp(g.end));
  const history=el("machine-events"), quotes=el("recovered");
  history.replaceChildren();quotes.replaceChildren();
  for(const row of info.events)entry(history,eventNames[row.kind]||row.kind,stamp(row.at));
  if(!info.events.length)write("machine-events","暂无设备事件");
  write("resume-time",info.after?"最近唤醒或网络切换　"+stamp(info.after):"暂无唤醒或网络切换记录");
  if(info.after)for(const key of Object.keys(s.items)){
    const first=info.recovered[key];
    entry(quotes,key,first?stamp(first):s.items[key].state==="closed"?"休市，等待开市":"尚无新报价");
  }
}
function originalRules(rows){
  const panel=el("original-rules"),list=el("original-rule-list"),key=JSON.stringify(rows);
  if(list.dataset.last===key)return;
  list.dataset.last=key;
  panel.hidden=!rows.length;
  list.replaceChildren();
  const names={price_above:"价格 ≥",price_below:"价格 ≤",rsi_above:"RSI ≥",rsi_below:"RSI ≤",daily_change_abs_gte:"24 小时涨跌幅绝对值 ≥"};
  for(const r of rows){
    const unit=r.rule_type.startsWith("price_")?" 元/克":r.rule_type==="daily_change_abs_gte"?"%":"";
    const item=entry(list,r.name,(names[r.rule_type]||r.rule_type)+" "+r.threshold+unit+" · 冷却 "+r.cooldown_minutes+" 分钟");
    const ops=element("div","","range");
    for(const remove of [false,true]){
      const action=element("button",remove?"删除":r.enabled?"暂停提醒":"恢复提醒");
      action.type="button";
      action.onclick=async()=>{
        if(remove&&!confirm("确认删除原有国内提醒「"+r.name+"」？"))return;
        action.disabled=true;
        try{
          const path="/api/alerts/"+r.id+(remove?"":"?enabled="+!r.enabled);
          const response=await fetch(path,{method:remove?"DELETE":"PATCH"});
          if(!response.ok)throw Error("操作失败，请刷新后重试");
          await refresh();
        }catch(e){note(e.message);}
        finally{action.disabled=false;}
      };
      ops.append(action);
    }
    item.append(ops);
  }
}
function showRules(rows){
  const body=el("rules-body");
  body.replaceChildren();
  const cols=el("rules").querySelectorAll("th");
  for(const r of rows){
    const tr=element("tr",""), pct=["up","down"].includes(r.mode);
    const mode=({up:"涨幅 ≥",down:"跌幅 ≥",above:"价格 ≥",below:"价格 ≤"})[r.mode];
    const suffix=pct?"%":["GC","XAU/USD"].includes(r.symbol)?" 美元/盎司":" 元/克";
    for(const v of [r.symbol,pct?r.minutes+" 分钟 "+mode:mode,r.threshold+suffix,r.major==null?"—":r.major+suffix,r.cooldown+" 分钟"]){
      tr.append(element("td",v));
    }
    const state=element("td",""),ops=element("td","");
    function button(parent,title,action){
      const btn=element("button",title);
      btn.onclick=async()=>{try{await action();}catch(e){note(e.message);}};parent.append(btn);
    }
    button(state,r.enabled?"已启用":"已暂停",async()=>{await api("rules/"+r.id,"PUT",{...r,enabled:!r.enabled});await refresh();});
    if(r.waiting)state.append(element("p",r.waiting));
    button(ops,"编辑",()=>edit(r));
    button(ops,"删除",async()=>{if(confirm("删除这条提醒规则？")){await api("rules/"+r.id,"DELETE");await refresh();}});
    tr.append(state,ops);
    Array.from(tr.cells).forEach((cell,i)=>cell.dataset.label=cols[i].textContent);
    body.append(tr);
  }
}
function edit(r){
  clearPreview();
  editing=r;
  const f=el("edit");f.reset();write("form-error","");
  if(r)for(const k of ["symbol","mode","threshold","major","minutes","cooldown"])f.elements[k].value=r[k]??"";
  f.onchange=()=>{
    const pct=["up","down"].includes(f.elements.mode.value);
    el("period").hidden=!pct;
    write("units",pct?"输入百分比数值，例如 1 表示 1%":(["GC","XAU/USD"].includes(f.elements.symbol.value)?"美元 / 金衡盎司":"人民币元 / 克"));
  };
  f.onchange();el("editor").showModal();
}
el("new").onclick=()=>edit(null);
el("cancel").onclick=()=>el("editor").close();
el("edit").onsubmit=async event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.target));
  if(!data.major)data.major=null;
  data.enabled=editing?!!editing.enabled:true;
  try{
    await api(editing?"rules/"+editing.id:"rules",editing?"PUT":"POST",data);
    el("editor").close();note("已保存提醒规则");await refresh();
  }catch(e){write("form-error",e.message);}
};
el("quiet").onsubmit=async e=>{
  e.preventDefault();
  try{await api("quiet","PUT",Object.fromEntries(new FormData(e.target)));note("已保存静默时段");}
  catch(err){note(err.message);}
};
el("test").onclick=async()=>{
  try{await api("test","POST");note("已请求测试，请在本机通知记录核对结果");await refresh();}
  catch(err){note(err.message);}
};
function selectSegment(group,attribute,choose){
  const buttons=el(group).querySelectorAll("button");
  for(const button of buttons)button.onclick=()=>{
    if(button.getAttribute("aria-pressed")==="true")return;
    for(const item of buttons)item.setAttribute("aria-pressed",item===button);
    choose(button.dataset[attribute]);
  };
}
selectSegment("range","days",days=>{
  range=Number(days);
  drawId++;pendingKey=drawnKey=null;
  el("chart-type").hidden=!range;
  write("chart-label",range?"官方日线":"近 24 小时分时");
  void draw();
});
selectSegment("chart-type","style",style=>{
  chartType=style;
  if(drawnKey)renderChart();
});
async function old(){
  const data=await api("legacy?offset="+offset);
  for(const q of data.items)entry(el("old"),q.timestamp+"　"+value(q.price_cny_per_gram),"旧版混合报价");
  offset+=data.items.length;el("more").hidden=data.items.length<100;
  if(!offset)write("old","没有旧版记录");
}
el("legacy").ontoggle=()=>{if(el("legacy").open&&!offset)old().catch(e=>note(e.message));};
el("more").onclick=()=>old().catch(e=>note(e.message));
async function refresh(){
  if(document.hidden)return;
  if(updating){requested=true;return;}
  updating=true;
  try{
    const s=await api("monitor");
    if(document.hidden)return;
    latest=s;
    renderMarkets(s);renderRuntime(s);
    if(!quietLoaded){for(const key of ["start","end"])el("quiet").elements[key].value=s[key];quietLoaded=true;}
    write("auth",s.notify?"Mac 通知 · "+(labels[s.permission]||s.permission):"通知已关闭");
    el("test").disabled=!s.notify;
    originalRules(s.original_rules);
    const rules=JSON.stringify(s.rules);
    if(el("rules-body").dataset.last!==rules){showRules(s.rules);el("rules-body").dataset.last=rules;}
    const openYears = [...el("coverage").children].filter(v=>v.open).map(v=>v.dataset.year);
    for(const k of ["events","messages","coverage","sync"])el(k).replaceChildren();
    for(const row of s.events)activity("event",row.id,row.message,stamp(row.at)+" · "+eventStatus(row)+(row.base?" · 基准 "+value(row.base)+" → "+value(row.price):"")+(row.source?" · "+row.source:""));
    for(const row of s.messages)activity("notification",row.id,row.title+" · "+labels[row.status],stamp(row.created)+" · "+row.body+(row.detail?" · "+row.detail:""));
    if(!s.events.length)write("events","暂无触发记录");
    if(!s.messages.length)write("messages","暂无本机通知");
    write("health","最近备份 "+stamp(s.backup)+" · 近 24 小时已记录 "+s.gaps.length+" 段采集中断（最多展示 10 段）");
    for(const yr of s.coverage){
      const detail=element("details","");
      detail.dataset.year=yr.year;detail.open=openYears.includes(yr.year);
      detail.append(element("summary",yr.year+" 年　"+yr.count+" 条官方日线　"+yr.first+" 至 "+yr.last),
        element("p","已核休市 "+yr.holidays.length+" 个工作日 · 交易日缺口 "+(yr.missing.join("、")||"无")+" · 未核实 "+(yr.unchecked_weekdays.join("、")||"无")));
      el("coverage").append(detail);
    }
    for(const g of s.gaps)entry(el("sync"),stamp(g.previous)+" — "+stamp(g.at),"采集中断，期间是否越线未知");
    for(const u of s.sync)entry(el("sync"),u.key+" · "+(labels[u.status]||u.status),u.rows+" 条 · "+stamp(u.at)+(u.status==="ok"?"":" · "+u.detail));
    await draw();
  }catch(error){write("connection","连接异常 · "+error.message);}
  finally{
    updating=false;
    if(requested){requested=false;void refresh();}
  }
}
function subscribe(reconnecting=false){
  if(document.hidden || socket)return;
  socket=new WebSocket("ws://"+location.host+"/api/v1/ws");
  if(reconnecting)socket.onopen=refresh;
  socket.onmessage=e=>{if(JSON.parse(e.data).type==="market_update")refresh();};
  socket.onclose=()=>{
    socket=null;
    if(!document.hidden)retry=setTimeout(()=>subscribe(true),5000);
  };
}
function suspend(){
  clearTimeout(retry);
  clearInterval(poll);
  poll=null;
  if(socket){
    socket.onclose=null;
    socket.onmessage=null;
    socket.onopen=null;
    socket.close();
    socket=null;
  }
}
function resume(){
  if(document.hidden || poll)return;
  poll=setInterval(refresh,15000);
  subscribe();
  void refresh();
}
document.addEventListener("visibilitychange",()=>document.hidden?suspend():resume());
window.addEventListener("pagehide",suspend);
window.addEventListener("pageshow",resume);
resume();

const detailDialog=el("notification-detail");
const query=new URLSearchParams(location.search);
let selected, detailRequest=0;
function activity(kind,id,title,subtitle) {
  const button=element("button",title,"activity");
  button.dataset[kind]=id;
  button.append(element("small",subtitle));
  button.onclick=()=>openDetail(kind,id);
  el(kind==="event"?"events":"messages").append(button);
}
function link(parent,label,url) {
  const a=element("a",label);a.href=url;parent.append(a);
}
function quoteText(q){
  if(!q || q.price==null)return "暂无有效报价";
  const fund=/^(fund|etf):/.test(q.symbol);
  const unit=q.unit || (fund?"元/份":["GC","XAU/USD"].includes(q.symbol)?"美元/金衡盎司":"元/克");
  const name=fund?q.symbol.split(":").slice(1).join(""):(q.contract||q.symbol);
  return name+" "+(fund?value(q.price,q.day?4:3):value(q.price))+" "+unit;
}
function quoteLine(box,q){
  box.append(element("strong",quoteText(q)));
  if(q?.day)box.append(element("p",q.day+" 净值 · 第 "+q.revision+" 版"));
  if(q?.ts)box.append(element("p",(q.day?"获知于 ":"")+stamp(q.known_at||q.ts)+" · "+q.source+" · 报价 #"+q.id));
  if(q?.reason)box.append(element("p",q.reason));
}
function ruleText(spec){
  const mode={below:"价格 ≤ ",above:"价格 ≥ ",down:"跌幅 ≥ ",up:"涨幅 ≥ ",abs:"波动 ≥ ",
    rsi_high:"RSI ≥ ",rsi_low:"RSI ≤ "}[spec.mode];
  if(!mode)return spec.mode==="signal"?"策略信号":"";
  const percent=["up","down","abs"].includes(spec.mode), suffix=percent?"%":"";
  return (percent?spec.minutes+" 分钟 ":"")+mode+spec.threshold+suffix+
    (spec.major!=null?" · 重大 "+spec.major+suffix:"");
}
function eventStatus(row){
  if(row.status!=="partial")return labels[row.status||row.reason]||"历史记录";
  const spec=typeof row.condition==="string"?JSON.parse(row.condition):row.condition;
  const matched=spec.batches.filter(b=>row.submitted_batches.includes(b.id));
  return "部分投递 · 系统仅接受"+matched.map(b=>"第 "+b.ordinal+" 批").join("、");
}
function eventPanel(row){
  const panel=element("section","","event-panel");
  const spec=row.condition, current=row.current;
  panel.append(element("h3","事件 #"+row.id+" · "+stamp(row.at)+
    (spec.version!=null?" · 版本 "+spec.version:"")+" · "+eventStatus(row)));
  const pair=element("div","","comparison"), past=element("div",""), now=element("div","");
  pair.append(past,now);
  const n=spec.batches?.length, hits=current.batches.filter(b=>b.match);
  const original=n===2?"当时两批到价":n?"当时 "+n+" 批到价":"触发时";
  const live=n && hits.length===1 && n>1?"现在仅第 "+hits[0].ordinal+" 批满足":
    current.match==null?"现在暂不能判断":current.match?"现在仍满足":"现在不满足";
  past.append(element("h3",original));now.append(element("h3",live));
  quoteLine(past,row.quote);quoteLine(now,current.quote);
  if(row.base)past.append(element("p","基准 "+quoteText(row.base)+" · "+stamp(row.base.ts)));
  if(n){
    for(const b of spec.batches)past.append(element("p","第 "+b.ordinal+" 批 · 目标 ≤ "+b.target));
    for(const b of current.batches)now.append(element("p","第 "+b.ordinal+" 批 · "+
      (b.reason || (b.match?"仍满足":"已高于目标价"))));
  }else{
    past.append(element("p",ruleText(spec)));
    if(["up","down","abs"].includes(spec.mode)&&current.value!=null){
      now.append(element("p","当前变化 "+value(current.value)+"%"));
    }
    if(current.reason)now.append(element("p",current.reason));
  }
  panel.append(pair,element("p","原文 · "+row.message));
  if(row.missing.length)panel.append(element("p","历史记录缺少"+row.missing.join("、"),"caution"));
  if(!row.missing.length){
    const actions=element("div","","detail-actions");
    if(spec.plan_id)link(actions,"查看计划、登记或关联成交","/ledger#plan-"+spec.plan_id);
    link(actions,"核对渠道报价后试算或暂缓","/today?event="+row.id);
    panel.append(actions);
  }
  el("event-details").append(panel);
}
function deliveryPanel(data){
  const box=el("attempt-details"), job=data.notification;
  if(!job){
    box.append(element("p","本次未请求系统通知，事件已保留。"));return;
  }
  box.append(element("h3","通知 #"+job.id+" · "+job.title+" · "+labels[job.status]));
  if(data.missing.length)box.append(element("p","历史记录缺少"+data.missing.join("、"),"caution"));
  const batches=new Map();
  for(const e of data.events)for(const b of e.condition.batches||[])batches.set(b.id,"第 "+b.ordinal+" 批");
  const batch=id=>batches.get(id)||"批次 #"+id;
  if(!data.attempts.length)entry(box,job.title,job.body);
  for(const a of data.attempts){
    const content=a.items?a.items.map(item=>"事件 #"+item.event_id+
      (item.batches.length?"（"+item.batches.map(batch).join("、")+"）":"")).join(" · "):"历史记录缺少提交明细";
    const line=entry(box,"第 "+a.attempt+" 次 · "+labels[a.status]+" · "+stamp(a.at),
      (a.body||job.body)+(a.detail?" · "+a.detail:""));
    if(content)line.append(element("p",content));
  }
  if(job.detail)box.append(element("p",job.detail));
  for(const skip of data.filtered)box.append(element("p","未投递 · 事件 #"+skip.event_id+
    (skip.batch_id?" · "+batch(skip.batch_id):"")+" · "+skip.reason,"caution"));
  box.append(element("p","系统接受后，横幅显示仍取决于通知设置和专注模式。"));
}
async function openDetail(kind,id){
  selected={kind,id};
  const request=++detailRequest;
  write("detail-title",(kind==="event"?"事件":"通知")+" #"+id);
  write("detail-status","正在核对原始记录…");
  el("event-details").replaceChildren();el("attempt-details").replaceChildren();
  if(!detailDialog.open)detailDialog.showModal();
  try{
    const data=await api(kind+"s/"+id);
    if(request!==detailRequest)return;
    write("detail-status","核对时间 "+stamp(data.as_of)+" · 关闭详情不会改变持仓、预算或批次状态。");
    for(const row of data.events)eventPanel(row);
    deliveryPanel(data);
  }catch(e){if(request===detailRequest)write("detail-status",e.message);}
}
el("close-detail").onclick=()=>detailDialog.close();
el("refresh-detail").onclick=()=>openDetail(selected.kind,selected.id);
detailDialog.onclose=()=>{
  detailRequest++;
  if(query.has("event")||query.has("notification"))history.replaceState(null,"","/monitor");
};
function validID(key){
  const id=query.get(key);
  return query.getAll(key).length===1 && /^[1-9][0-9]{0,18}$/.test(id) && BigInt(id)<2n**63n;
}
if(validID("notification"))void openDetail("notification",query.get("notification"));
else if(validID("event"))void openDetail("event",query.get("event"));
else if(query.has("legacy")){
  const warning=el("legacy-alert");
  warning.hidden=false;
  if(validID("plan"))link(warning,"前往原计划","/ledger#plan-"+query.get("plan"));
}

let previewId=0;
function clearPreview(){
  ++previewId;
  el("test-rule").disabled=false;
  el("rule-results").replaceChildren();
}
el("edit").addEventListener("input",clearPreview);
el("editor").addEventListener("close",clearPreview);
el("test-rule").onclick=async()=>{
  const f=el("edit"),out=el("rule-results");
  if(!f.reportValidity())return;
  const id=++previewId;
  const draft=Object.fromEntries(new FormData(f));
  if(!draft.major)draft.major=null;
  el("test-rule").disabled=true;
  out.replaceChildren(element("p","正在核对本地报价…"));
  try{
    const r=await api("rules/simulate?days="+el("test-days").value,"POST",draft);
    if(id!==previewId)return;
    const n=r.counts;
    out.replaceChildren(element("strong",r.eligible?"预计提醒 "+n.send+" 次，含重大 "+n.major+" 次":"样本不足，无法判断"),
      element("p","有报价 "+r.observed_days+" 个自然日，参与判断 "+r.eligible+" 笔，缺基准 "+r.missing_base+" 笔。"));
    if(r.eligible){
      out.append(element("p","静默 "+n.quiet+" 次，冷却 "+n.cooldown+" 次。"));
      if(r.recent.length){
        const list=element("details","");
        list.append(element("summary","最近 "+r.recent.length+" 次触发"));
        for(const e of r.recent){
          const unit=["up","down"].includes(draft.mode)?"%":"";
          list.append(element("p",stamp(e.at)+"　"+(e.contract||draft.symbol)+" "+value(e.value)+unit+"　"+
            (e.level===2?"重大 · ":"")+(e.reason==="send"?"预计提醒":labels[e.reason])));
        }
        out.append(list);
      }
    }
    if(r.first)out.append(element("p",stamp(r.first)+" 至 "+stamp(r.last)));
    out.append(element("p","假定从窗口起点启用并即时受理，使用已保存的静默时段。只统计本机有效采样，空档无法判断。模拟不会保存规则或通知。"));
  }catch(e){if(id===previewId)out.replaceChildren(element("p",e.message));}
  finally{if(id===previewId)el("test-rule").disabled=false;}
};
