// The overview always uses published domestic closes, never intraday quotes.
import {$,el,price,api,localTime} from "./desk.js";

const plot=$("trend-plot"), buttons=$("trend-days").querySelectorAll("button");
let days=90, sample=[], loadedAt=0, request=0;
const svg=(type,attrs,parent)=>{
  const node=document.createElementNS("http://www.w3.org/2000/svg",type);
  for(const [name,value] of Object.entries(attrs))node.setAttribute(name,value);
  parent.append(node);
  return node;
};

function message(text){
  $("trend-value").textContent="";
  $("trend-change").textContent="";
  $("trend-period").textContent="上海黄金交易所";
  plot.replaceChildren(el("p",text));
}
function render(rows){
  const first=rows[0],last=rows.at(-1);
  if(!last){message("这段时间暂无官方日线，可切换更长区间。");return;}
  const label=$("trend-value");
  label.textContent=last.day+"　"+price(last.close)+" 元/克";
  const delta=100*(last.close-first.close)/first.close;
  $("trend-change").textContent=rows.length>1?"区间 "+(delta>0?"+":"")+price(delta)+"%":"";
  $("trend-period").textContent=first.day+" — "+last.day+" · "+rows.length+" 个交易日";
  if(rows.length===1){
    plot.replaceChildren(el("p","仅有一个交易日，暂无法绘制走势。"));
    return;
  }
  const values=rows.map(r=>r.close);
  const low=Math.min(...values),high=Math.max(...values);
  const box=el("div",null,"curve"),scale=el("div",null,"scale");
  const width=600,height=150;
  const x=i=>i*width/(values.length-1);
  const y=v=>high===low?height/2:10+(high-v)/(high-low)*(height-20);
  const chart=svg("svg",{viewBox:"0 0 600 150",preserveAspectRatio:"none","aria-hidden":true},box);
  const gradient=svg("linearGradient",{id:"gold-wash",x2:0,y2:1},svg("defs",{},chart));
  for(const [offset,opacity] of [[0,.33],[1,.01]]){
    svg("stop",{offset,"stop-color":"#efc168","stop-opacity":opacity},gradient);
  }
  for(const v of high===low?[high]:[high,(high+low)/2,low]){
    svg("path",{d:"M0 "+y(v)+"H600",stroke:"#ffffff29","stroke-dasharray":"3 4"},chart);
    const tick=el("span",price(v));
    tick.style.top=y(v)/height*100+"%";
    scale.append(tick);
  }
  const path=values.map((v,i)=>(i?"L":"M")+x(i)+" "+y(v)).join("");
  svg("path",{d:path+"V150H0Z",fill:"url(#gold-wash)"},chart);
  svg("path",{d:path,fill:"none",stroke:"#f5ce78","stroke-width":2,
    "stroke-linejoin":"round","vector-effect":"non-scaling-stroke"},chart);
  const cursor=el("div",null,"cursor"),pin=el("div",null,"pin");
  box.append(cursor,pin);
  plot.replaceChildren(box,scale);
  box.tabIndex=0;
  box.setAttribute("role","slider");
  box.setAttribute("aria-label","按左右方向键查看每天的收盘价");
  box.setAttribute("aria-valuemin","0");
  box.setAttribute("aria-valuemax",rows.length-1);
  let active;
  function show(index){
    const i=Math.max(0,Math.min(index,rows.length-1));
    if(i===active)return;
    active=i;
    const row=rows[i];
    label.textContent=row.day+"　"+price(row.close)+" 元/克";
    box.setAttribute("aria-valuenow",i);
    box.setAttribute("aria-valuetext",label.textContent);
    cursor.style.left=pin.style.left=x(i)/width*100+"%";
    pin.style.top=y(row.close)/height*100+"%";
  }
  const reset=()=>show(rows.length-1);
  const inspect=e=>{
    const rect=box.getBoundingClientRect();
    show(Math.round((e.clientX-rect.left)/rect.width*(rows.length-1)));
  };
  box.onpointermove=box.onpointerdown=inspect;
  box.onpointerleave=e=>{if(e.pointerType==="mouse")reset();};
  box.onblur=reset;
  box.onkeydown=e=>{
    const move={ArrowLeft:active-1,ArrowRight:active+1,ArrowUp:active+1,ArrowDown:active-1,
      Home:0,End:rows.length-1,Escape:rows.length-1};
    if(!Object.hasOwn(move,e.key))return;
    e.preventDefault();show(move[e.key]);
  };
  reset();
}
function select(){
  const start=localTime(Date.now()/1000-days*86400).slice(0,10);
  render(sample.filter(row=>row.day>=start));
}
for(const button of buttons)button.onclick=()=>{
  days=Number(button.dataset.days);
  for(const other of buttons)other.setAttribute("aria-pressed",other===button);
  if(loadedAt)select();
  else refreshTrend(true);
};
export async function refreshTrend(force){
  const now=Date.now();
  const newDay=localTime(now/1000).slice(0,10)!==localTime(loadedAt/1000).slice(0,10);
  if(!force&&!newDay&&now-loadedAt<600000)return;
  const id=++request;
  try{
    const data=await api("bars?days=365");
    if(id!==request)return;
    const changed=JSON.stringify(sample)!==JSON.stringify(data.items);
    sample=data.items;
    if(force||changed||newDay)select();
    loadedAt=now;
  }catch{
    if(id!==request)return;
    loadedAt=0;
    message("日线读取失败，请点击刷新重试。");
  }
}
