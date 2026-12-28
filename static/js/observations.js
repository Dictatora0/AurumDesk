import {$,api,button,el,link,localTime,money,price,stamp,submit} from "./desk.js";

const titles={"就业":"美国就业报告",CPI:"美国 CPI",FOMC:"美联储利率决议"};
const dateTime=t=>localTime(t).slice(0,16).replace("T"," ");
function eventRow(event){
  const row=el("div",null,"calendar-row");
  const a=link(titles[event.kind]+" ↗",event.url);
  a.target="_blank";a.rel="noopener noreferrer";
  row.append(el("time",dateTime(event.at)),a);
  return row;
}
export async function refreshCalendar(){
  try{
    const r=await api("today/calendar"),next=r.upcoming[0];
    $("calendar-next").textContent=next?"下一项　"+dateTime(next.at)+"　"+titles[next.kind]:"内置日程已到期，请核对官方日历";
    const list=el("div"),past=el("div");
    list.append(el("h3","近期日程 · 北京时间"));
    for(const item of r.upcoming)list.append(eventRow(item));
    if(r.expired)list.append(el("p","没有后续已收录日程。请核对官方发布时间。"));
    past.append(el("h3","公布后 30 分钟"));
    for(const event of r.recent){
      const row=eventRow(event);
      if(event.status==="pending")row.append(el("p","观察中，公布 35 分钟后核对"));
      else{
        const changes=el("div",null,"event-moves");
        for(const [symbol,label] of [["XAU/USD","外盘"],["USD/CNY","汇率"],["Au99.99","国内"]]){
          const move=event.changes[symbol];
          const cell=el("span",label+" ");
          if(move){
            cell.append(el("b",(move.pct>0?"+":"")+price(move.pct,3)+"%"));
            cell.title=symbol+" "+stamp(move.before.ts)+"　"+move.before.price+" → "+stamp(move.after.ts)+"　"+move.after.price;
          }else cell.append(el("small","缺样本"));
          changes.append(cell);
        }
        row.append(changes);
      }
      past.append(row);
    }
    if(!r.recent.length)past.append(el("p","近 90 天无已收录事件。"));
    past.append(el("p","对比发布前 5 分钟的末笔与发布后第 30 至 35 分钟的首笔有效报价。同期涨跌不能证明因果关系。"));
    const note=el("p","日程核对于 "+r.verified+"，收录至 "+dateTime(r.through).slice(0,10)+"。发布时间可能调整，点击事件查看官方来源。");
    $("calendar-body").replaceChildren(list,past,note);
  }catch{
    $("calendar-next").textContent="日程读取失败，请刷新";
    $("calendar-body").replaceChildren();
  }
}

function bankPanel(openQuote){
  const modal=$("bank-modal"),board=$("bank-board"),reload=$("bank-refresh");
  let sequence=0,timer;
  async function load(){
    if(!modal.open||document.hidden||reload.disabled)return;
    const id=++sequence;
    reload.disabled=true;
    $("bank-status").textContent="正在核对公开报价…";
    board.replaceChildren();
    try{
      const result=await api("today/banks");
      if(id!==sequence)return;
      if(result.offline){
        $("bank-status").textContent="离线模式未请求银行行情，仍可手动登记渠道报价。";
        return;
      }
      const cards=result.items.map(q=>{
        const card=el("div",null,"bank-row"),main=el("div");
        main.append(el("b",q.name));
        card.append(main);
        if(q.error){card.append(el("p",q.error));return card;}
        const status=q.last?"仅参考":!q.at?"仅日期":q.fresh?"5 分钟内":"已过期";
        main.append(el("small",(q.at?dateTime(q.at):q.day)+" · "+status));
        const values=el("div",null,"bank-values");
        for(const [label,px] of q.last?[["参考价",q.last]]:[["本人买入",q.ask],["本人卖出",q.bid]]){
          const cell=el("div");cell.append(el("small",label),el("strong",money(px)));values.append(cell);
        }
        card.append(values);
        card.append(button(q.fresh?"核对并填写":"手动核对",()=>{
          modal.close();openQuote(q);
        }));
        return card;
      });
      board.replaceChildren(...cards);
      $("bank-status").textContent="读取于 "+stamp(result.fetched)+"。窗口打开时每分钟刷新，30 秒内复用结果。";
    }catch(e){if(id===sequence)$("bank-status").textContent=e.message;}
    finally{if(id===sequence)reload.disabled=false;}
  }
  $("bank-open").onclick=()=>{
    modal.showModal();load();
    timer=setInterval(load,60000);
  };
  reload.onclick=load;
  document.addEventListener("visibilitychange",load);
  modal.querySelector(".close").onclick=()=>modal.close();
  modal.onclose=()=>{++sequence;clearInterval(timer);reload.disabled=false;};
}

function costPanel(quotes){
  const modal=$("channel-modal"),form=$("channel-form"),options=$("channel-options"),out=$("channel-results");
  let revision=0,expiry;
  function clear(){
    ++revision;
    clearTimeout(expiry);
    out.replaceChildren();
    form.querySelector(".error").textContent="";
  }
  form.oninput=clear;
  $("compare-channels").onclick=()=>{
    form.reset();clear();
    const eligible=quotes().filter(q=>q.asset==="gold");
    options.replaceChildren();
    for(const q of eligible){
      const item=el("div",null,"cost-line");
      const label=el("label"),check=el("input");
      check.type="checkbox";check.value=q.id;
      label.append(check,document.createTextNode(" "+q.channel),el("small",q.at+"　买 "+(q.ask||"—")+"　卖 "+(q.bid||"—")));
      item.append(label);
      for(const [name,title,px] of [["buy_fee","买入总费用",q.ask],["sell_fee","卖出总费用",q.bid]]){
        const fee=el("label",title+"（元）"),input=el("input");
        input.inputMode="decimal";input.name=name;input.disabled=!px;input.placeholder=px?"待填写":"缺报价";
        fee.append(input);item.append(fee);
      }
      options.append(item);
    }
    const enough=eligible.length>=2;
    form.querySelector("[type=submit]").disabled=!enough;
    if(!enough)options.append(el("p","请先为至少两个渠道登记投资金报价。"));
    modal.showModal();
  };
  modal.querySelector(".close").onclick=()=>modal.close();
  modal.onclose=clear;
  form.onsubmit=e=>{
    e.preventDefault();
    clear();
    const id=revision;
    submit(form,async()=>{
      const selected=[...options.querySelectorAll("input:checked")];
      if(selected.length<2||selected.length>30)throw Error("请选择 2 至 30 个渠道。");
      const channels=selected.map(input=>{
        const item=input.closest(".cost-line");
        return {id:+input.value,buy_fee:item.querySelector("[name=buy_fee]").value,sell_fee:item.querySelector("[name=sell_fee]").value};
      });
      const d=await api("today/compare",{quantity:form.elements.quantity.value,channels});
      if(id!==revision)return;
      out.append(el("p",stamp(d.as_of)+"　每笔 "+d.quantity+" 克。只比较 5 分钟内且与最新报价相差不超过 120 秒的渠道。"));
      for(const r of d.items){
        const row=el("div",null,"row"),title=el("b",r.channel);
        row.append(title);
        if(r.state!=="ok"){
          row.append(el("p",({stale:"报价已过期",inverted:"买价低于卖价，请核对方向",skew:"与最新报价相差超过 120 秒"})[r.state]));
        }else{
          if(d.best_buy.includes(r.id))title.append(el("span","买入实付最低","badge"));
          if(d.best_sell.includes(r.id))title.append(el("span","卖出实收最高","badge"));
          row.append(el("p","买入实付 "+money(r.paid)+"　卖出实收 "+money(r.net)+"　往返成本 "+money(r.spread)));
        }
        out.append(row);
      }
      out.append(el("p","缺价或费用未知时不计算该方向，至少两项可比才标注最优。请自行核对交易单位和可售数量。"));
      const times=d.items.filter(r=>r.state==="ok").map(r=>r.at);
      if(times.length)expiry=setTimeout(()=>out.replaceChildren(el("p","报价已过期，请返回今日刷新并核对。")),
        Math.max(0,(Math.min(...times)+301)*1000-Date.now()));
    });
  };
}
export function observations(openQuote,quotes){
  bankPanel(openQuote);
  costPanel(quotes);
}
