// Shared helpers for the local personal dashboard. Treat every label as plain text.
export const $=id=>document.getElementById(id);
export function el(tag,value,cls){
  const node=document.createElement(tag);
  if(value!=null)node.textContent=value;
  if(cls)node.className=cls;
  return node;
}
export function link(text,href,cls){
  const a=el("a",text,cls);a.href=href;return a;
}
export function button(text,fn,cls="link"){
  const b=el("button",text,cls);b.type="button";b.onclick=fn;return b;
}
export function price(v,n=2){
  return v==null?"—":Number(v).toLocaleString("zh-CN",{minimumFractionDigits:n,maximumFractionDigits:n});
}
export const money=v=>v==null?"—":"¥"+price(v);
export const signed=v=>v==null?"—":(Number(v)>0?"+":"")+money(v);
export const localTime=t=>new Date(t*1000+8*3600000).toISOString().slice(0,19);
export const stamp=t=>t?localTime(t).slice(5).replace("T"," "):"暂无时间";
export function details(values){
  const dl=el("dl");
  for(const [k,v] of values)dl.append(el("dt",k),el("dd",v??"—"));
  return dl;
}
export async function api(path,body,method=body?"POST":"GET"){
  const r=await fetch("/api/v2/"+path,{method,cache:"no-store",
    headers:body?{"Content-Type":"application/json"}:{},body:body?JSON.stringify(body):undefined});
  if(r.status===401||r.status===403)throw Error("请从菜单栏重新打开应用");
  const data=await r.json();
  if(!r.ok)throw Error(typeof data.detail==="string"?data.detail:"请核对输入，刷新后重试");
  return data;
}
export const formData=form=>Object.fromEntries(new FormData(form));
export async function submit(form,action){
  const b=form.querySelector("button[type=submit]"),error=form.querySelector(".error");
  if(b.disabled)return;
  b.disabled=true;error.textContent="";
  try{await action();}catch(e){error.textContent=e.message;}finally{b.disabled=false;}
}
