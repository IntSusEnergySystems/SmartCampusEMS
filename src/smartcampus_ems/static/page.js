'use strict';
// What the pages share.
const NS='http://www.w3.org/2000/svg';
const $=id=>document.getElementById(id);
function el(tag,text,cls){const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e}
function svg(tag,attrs,text){const e=document.createElementNS(NS,tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(text!=null)e.textContent=text;return e}
const nameOf=r=>r.label||r.channel;
const fmt=(v,unit)=>v==null?'—':v.toLocaleString('fr-BE',{maximumFractionDigits:2,minimumFractionDigits:unit==='°C'?1:0})+(unit?' '+unit:'');
const ago=s=>s<90?s+' s':s<5400?Math.round(s/60)+' min':s<172800?Math.round(s/3600)+' h':Math.round(s/86400)+' j';
const stamp=t=>new Date(t*1000).toLocaleString('fr-BE',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
async function get(url){const r=await fetch(url);const b=await r.json();if(!r.ok)throw new Error(b.error||r.status);return b}
// The title, and the links: the control page when this computer accepts orders, the site's own pages.
function heading(state,here){
  $('site').textContent=document.title=state.site+' — EMS';
  const links=[['/','État'],...(state.control?[['/commande','Commande']]:[]),...state.pages.map(p=>[p.path,p.title])];
  $('nav').replaceChildren(...(links.length>1?links:[]).map(([to,text])=>{
    const a=el('a',text);a.href=to;if(to===here)a.setAttribute('aria-current','page');return a}));
}
// An order: the header is what the server asks to know that it comes from this page.
async function post(url,body){
  const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},body:JSON.stringify(body)});
  const b=await r.json();if(!r.ok)throw new Error(b.error||r.status);return b}
