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
function niceStep(span,n){const raw=span/n,p=10**Math.floor(Math.log10(raw));return [1,2,5,10].map(k=>k*p).find(s=>s>=raw)}
async function get(url){const r=await fetch(url);const b=await r.json();if(!r.ok)throw new Error(b.error||r.status);return b}
// The title, and the links: the control page when this computer accepts orders, the site's own pages.
function heading(state,here){
  $('site').textContent=document.title=state.site+' — EMS';
  const links=[['/','État'],['/jours','Jours'],...(state.control?[['/commande','Commande']]:[]),...(state.strategy?[['/strategie','Stratégie']]:[]),...state.pages.map(p=>[p.path,p.title])];
  $('nav').replaceChildren(...(links.length>1?links:[]).map(([to,text])=>{
    const a=el('a',text);a.href=to;if(to===here)a.setAttribute('aria-current','page');return a}));
  who(state.login);
}
// Who is logged in. Reading needs nobody; an order opens the dialog when it needs one.
const mayOrder=state=>!state.login||!state.login.needed||!!state.login.name;
function who(login){
  let box=$('who');
  if(!login||!login.needed&&!login.name){if(box)box.remove();return}
  if(!box){box=el('span',null,'who');box.id='who';$('nav').after(box)}
  if(box.dataset.name===(login.name||''))return;
  box.dataset.name=login.name||'';
  const b=el('button',login.name?'Se déconnecter':'Se connecter');b.type='button';
  b.onclick=login.name?async()=>{await post('/api/logout',{});location.reload()}:askLogin;
  box.replaceChildren(...(login.name?[el('span',login.name,'muted')]:[]),b)}
function askLogin(){
  let d=$('login');
  if(!d){
    d=el('dialog');d.id='login';const f=el('form'),said=el('div',null,'said bad');said.setAttribute('role','alert');
    const input=(text,type,auto)=>{const l=el('label',text),i=el('input');i.type=type;i.autocomplete=auto;i.required=true;i.autocapitalize='none';l.append(i);f.append(l);return i};
    f.append(el('h2','Connexion'));
    const name=input('Nom','text','username'),password=input('Mot de passe','password','current-password');
    const go=el('button','Se connecter','go'),no=el('button','Annuler');no.type='button';no.onclick=()=>d.close();
    const line=el('div',null,'line');line.append(go,no);f.append(said,line);
    f.onsubmit=async e=>{e.preventDefault();go.disabled=true;said.textContent='';
      try{await post('/api/login',{name:name.value.trim().toLowerCase(),password:password.value});location.reload()}
      catch(x){said.textContent=x.message;password.value='';go.disabled=false}};
    d.append(f);document.body.append(d)}
  d.showModal()}
// An order: the header is what the server asks to know that it comes from this page.
async function post(url,body){
  const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},body:JSON.stringify(body)});
  const b=await r.json();if(r.status===401)askLogin();if(!r.ok)throw new Error(b.error||r.status);return b}
