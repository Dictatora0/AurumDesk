"use strict";

// Match ledger.core.normalize: quantity and price have up to 8 decimals,
// round their product to cents first, then account for the fee exactly once.
const ledgerPricing=(()=>{
  function scaled(text,places){
    const raw=String(text??"").trim();
    if(!/^\d{1,12}(?:\.\d+)?$/.test(raw))return null;
    const [whole,fraction=""]=raw.split(".");
    if(fraction.length>places)return null;
    return BigInt(whole+fraction.padEnd(places,"0"));
  }
  function decimal(n,places){
    const s=n.toString().padStart(places+1,"0");
    const value=s.slice(0,-places)+"."+s.slice(-places);
    return places===2?value:value.replace(/\.?0+$/,"");
  }
  const rounded=(a,b)=>(a+b/2n)/b;
  const scale=10n**14n; // 8 + 8 decimal places less the 2 kept for cents.
  function calculate(entry){
    const opening=entry.side==="opening",buy=entry.side==="buy";
    const q=scaled(entry.quantity,8),fee=scaled(entry.fee?.trim()||"0",2);
    if(!q||fee===null)return null;
    const price=scaled(entry.unit_price,8);
    let amount=scaled(entry.amount,2);
    if(price!==null){
      amount=rounded(price*q,scale);
      if(price>0n&&amount===0n)return {error:"折算不足半分，请核对数量和单价。"};
    }
    if(amount===null)return null;
    if(amount>=100000000000000n)return {error:"折算金额过大，请核对数量和单价。"};
    if(!opening&&amount===0n)return {error:"成交金额须大于零。"};
    const net=entry.basis==="net";
    const delta=opening?0n:buy?fee:-fee;
    const gross=net?amount-delta:amount;
    const paid=net?amount:amount+delta;
    if(gross<0n||(buy&&gross===0n))return {error:"实付金额应大于手续费。"};
    if(paid<0n)return {error:"卖出手续费不能大于成交额。"};
    const unit=price??rounded(gross*scale,q);
    return {
      gross:decimal(gross,2),net:decimal(paid,2),unit:decimal(unit,8),
      reversible:unit<10n**20n&&rounded(unit*q,scale)===gross
    };
  }
  function modes(kind,side,product){
    const initial=side==="opening",gold=kind==="gold",item=kind==="jewelry";
    const physical=gold&&["bar","coin"].includes(product);
    const account=gold&&["bank","online"].includes(product);
    const unit=gold?"克":item?"件":"份";
    const priceLabel=initial?(gold?"持仓均克价":"每份持仓成本"):(gold?"成交克价":"每份成交价");
    const netLabel=side==="buy"?"实付":"实收";
    const options=[];
    if(!item)options.push(["unit","按"+priceLabel]);
    options.push(["gross",initial?"按含费总成本":"按成交总额（未含手续费）"]);
    if(!initial)options.push(["net","按"+netLabel+"总额（已含手续费）"]);
    const preferUnit=!item&&!physical&&(initial||account||kind==="etf");
    return {initial,gold,item,physical,account,unit,priceLabel,netLabel,options,
      preferred:preferUnit?"unit":kind==="fund"&&!initial?"net":"gross"};
  }
  return {calculate,modes};
})();
