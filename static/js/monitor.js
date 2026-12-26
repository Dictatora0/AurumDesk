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
  pending:"待提交",sending:"提交中",submitted:"系统已接受",failed:"提交失败",unknown:"结果未知",expired:"已过期",denied:"权限被拒",
  quiet:"夜间静默",cooldown:"冷却中",send:"已触发",authorized:"已授权",ok:"成功"};
const stamp=s=>s?new Date(s*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"暂无";
const value=(x,d=2)=>x==null?"—":Number(x).toFixed(d);
let timer, range=90, chart, previousChart="", editing, offset=0, quietLoaded=false;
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
    throw Error(err.detail?.[0]?.msg || "请求失败，请检查数值与服务状态");
  }
  return response.json();
}
function entry(box,title,subtitle) {
  const item=element("div",title,"entry");
  item.append(element("p",subtitle));box.append(item);
}
async function draw(){
  if(document.hidden || !latest)return;
  const days=range;
  const today=new Date(Date.now()+8*3600000).toISOString().slice(0,10);
  const key=JSON.stringify([days,days?latest.bars_version:latest.version,today]);
  if(key===drawnKey)return;
  const id=++drawId;
  const data=await api(days?"bars?days="+days:"history?symbol=Au99.99");
  if(id!==drawId || days!==range || document.hidden)return;
  drawnKey=key;
  const rows=data.items, last=rows.at(-1);
  const fingerprint=JSON.stringify([days,rows]);
  if(fingerprint===previousChart)return;
  previousChart=fingerprint;
  if(chart){chart.remove();chart=null;}
  const container=el("plot");
  container.replaceChildren();
  write("chart-label",days?"官方日线":"近 24 小时分时");
  write("origin",days?"上海黄金交易所 · 按交易日 · "+rows.length+" 条有效日线":"仅展示有效 Au99.99 报价 · 超过 2 分钟的缺口断开");
  write("ohlc","");
  if(!last){container.append(element("p","这个时段暂时没有可用行情。"));return;}
  const lib=window.LightweightCharts;
  chart=lib.createChart(container,{autoSize:true,layout:{textColor:"#65706b",fontFamily:"-apple-system, sans-serif"},
    localization:{locale:"zh-CN"},grid:{vertLines:{visible:false},horzLines:{color:"#eef0eb"}},
    timeScale:{timeVisible:!days,secondsVisible:false,borderVisible:false},rightPriceScale:{borderVisible:false}});
  const series=chart.addSeries(days?lib.CandlestickSeries:lib.LineSeries,{
    upColor:"#bf5345",downColor:"#287966",borderVisible:false,wickUpColor:"#bf5345",wickDownColor:"#287966",
    color:"#966416",lineWidth:2,priceLineVisible:false,lastValueVisible:false});
  const values=[];
  for(const r of rows){
    if(days) values.push({...r,time:r.day});
    else{
      const time=r.ts+28800;
      if(values.length && time-values.at(-1).time>120)values.push({time:time-1});
      if(!values.length || time>values.at(-1).time)values.push({time,value:r.price});
    }
  }
  series.setData(values);chart.timeScale().fitContent();
  function caption(row){
    write("ohlc",days?row.day+"　开 "+value(row.open)+"　高 "+value(row.high)+"　低 "+value(row.low)+"　收 "+value(row.close):
      stamp(row.ts)+"　"+value(row.price)+" 元/克");
  }
  caption(last);
  chart.subscribeCrosshairMove(p=>caption(rows.find(r=>days?r.day===p.time:r.ts+28800===p.time)||last));
}
function renderMarkets(s){
  const dom=s.items["Au99.99"];
  write("connection","本机服务已连接 · "+(s.at?stamp(s.at):"等待采集"));
  write("dom-state",labels[dom.state]);write("dom-price",value(dom.price));
  write("dom-time",(dom.source||"等待国内报价")+"　"+stamp(dom.ts)+(dom.state==="live"?"":"　· 暂停国内提醒"));
  el("markets").replaceChildren();
  for(const key of ["XAU/USD","XAU/CNY","USD/CNY","GC"]){
    const q=s.items[key], box=element("div","","quote"), head=element("div","","head");
    head.append(element("b",q.contract?"纽约黄金 "+q.contract:key),element("strong",value(q.state==="unavailable"?null:q.price,key==="USD/CNY"?4:2)));
    box.append(head,element("p",q.unit+" · "+labels[q.state]+" · "+stamp(q.ts)),element("p",q.source||"等待有效输入"));
    el("markets").append(box);
  }
  write("spread",s.spread==null?"暂不可比":value(s.spread)+" 元/克");
  write("premium",s.premium==null?"国内、现货和汇率须在可比时间内更新":"国内溢价率 "+value(s.premium)+"%");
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
function showRules(rows){
  const body=el("rules-body");
  body.replaceChildren();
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
    tr.append(state,ops);body.append(tr);
  }
}
function edit(r){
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
el("range").onclick=e=>{
  if(!e.target.dataset.days)return;
  range=Number(e.target.dataset.days);
  for(const button of el("range").children)button.classList.toggle("on",button===e.target);
  draw().catch(err=>note(err.message));
};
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
    const rules=JSON.stringify(s.rules);
    if(el("rules-body").dataset.last!==rules){showRules(s.rules);el("rules-body").dataset.last=rules;}
    const openYears = [...el("coverage").children].filter(v=>v.open).map(v=>v.dataset.year);
    for(const k of ["events","messages","coverage","sync"])el(k).replaceChildren();
    for(const row of s.events)entry(el("events"),row.message,stamp(row.at)+" · "+(labels[row.status||row.reason]||row.reason)+(row.base?" · 基准 "+value(row.base)+" → "+value(row.price):"")+(row.source?" · "+row.source:""));
    for(const row of s.messages)entry(el("messages"),row.title+" · "+labels[row.status],stamp(row.created)+" · "+row.body+(row.detail?" · "+row.detail:""));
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
    for(const g of s.gaps)entry(el("sync"),stamp(g.previous)+" — "+stamp(g.at),"采集中断");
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
