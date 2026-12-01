WEB_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Установка GRASINT</title>
<style>
:root{--bg:#f3f2ec;--panel:#fffdf8;--ink:#1b1c18;--muted:#6b6d63;--accent:#6f7f4f;--accent-ink:#f7f6ef;
--line:rgba(27,28,24,.14);--line2:rgba(27,28,24,.34);
--slide:cubic-bezier(.45,0,.1,1);--ease:cubic-bezier(.22,1,.36,1)}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:radial-gradient(1100px 650px at 85% -10%,#f8f7f1,var(--bg));color:var(--ink);
font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
display:flex;flex-direction:column;overflow:hidden;padding-bottom:86px}
.top{display:flex;align-items:center;justify-content:space-between;
padding:20px 32px 0}
.brand{display:flex;align-items:center;gap:10px;font-size:15px;font-weight:600;letter-spacing:.08em}
.brand .dot{width:10px;height:10px;border-radius:3px;background:var(--accent);display:block}
.brand em{font-style:normal;color:var(--muted);font-weight:400;letter-spacing:0;font-size:12px}
.pager{display:flex;gap:8px}
.topright{display:flex;align-items:center;gap:16px}
.lang{display:flex;gap:2px;border:1px solid var(--line2);border-radius:99px;padding:2px}
.lang button{border:0;background:transparent;color:var(--muted);font:11px ui-monospace,monospace;
letter-spacing:.08em;padding:6px 10px;border-radius:99px;cursor:pointer}
.lang button.on{background:var(--accent);color:var(--accent-ink)}
.pill{display:flex;align-items:center;gap:8px;height:34px;padding:0 12px;
border:1px solid var(--line2);border-radius:999px;font:12px ui-monospace,monospace;
letter-spacing:.06em;color:var(--muted);max-width:44px;overflow:hidden;
white-space:nowrap;transition:max-width .6s var(--ease),background .4s,color .4s,border-color .4s}
.pill .t{opacity:0;transition:opacity .3s}
.pill.done{color:var(--accent);border-color:var(--accent)}
.pill.now{max-width:190px;background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.pill.now .t{opacity:1;transition-delay:.25s}
.viewport{flex:1;display:flex;align-items:center;overflow:hidden;padding:18px 0;
-webkit-mask-image:linear-gradient(90deg,transparent,#000 5%,#000 95%,transparent);
mask-image:linear-gradient(90deg,transparent,#000 5%,#000 95%,transparent)}
.track{display:flex;align-items:center;gap:26px;width:max-content;
transition:transform .9s var(--slide);will-change:transform}
.panel{position:relative;display:grid;flex:none;width:212px;min-height:min(430px,54vh);
padding:26px 22px;background:var(--panel);border:1px solid var(--line);
border-radius:18px;align-content:start;gap:18px;box-shadow:0 12px 30px rgba(30,32,24,.05);
opacity:.5;pointer-events:none;overflow:hidden;
transition:width .9s var(--slide),min-height .9s var(--slide),padding .9s var(--slide),opacity .5s}
.panel.cur{width:min(740px,88vw);min-height:min(520px,62vh);padding:40px 40px 34px;
opacity:1;pointer-events:auto;animation:panelIn .55s var(--ease)}
.panel.cur::before{content:"";position:absolute;left:0;top:26px;bottom:26px;width:3px;border-radius:9px;background:var(--accent)}
.num{position:absolute;right:-8px;top:-18px;font-size:150px;font-weight:700;transition:font-size .9s var(--slide),opacity .5s;
letter-spacing:-.06em;line-height:1;color:transparent;
-webkit-text-stroke:1px var(--line2);opacity:.55;pointer-events:none}
.peek{position:absolute;inset:0;display:flex;flex-direction:column;justify-content:space-between;
padding:26px 22px;opacity:0;visibility:hidden;transition:opacity .4s .2s,visibility 0s .2s}
.panel:not(.cur) .peek{opacity:1;visibility:visible}
.panel:not(.cur) .num{font-size:54px;right:14px;top:6px;opacity:.4}
.peek-s{font:11px ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
.peek-t{font-size:23px;font-weight:400;letter-spacing:-.02em;line-height:1.15;
color:var(--ink);overflow-wrap:anywhere}
.peek-d{font-size:12px;line-height:1.45;color:var(--muted);margin-top:8px}
.panel:not(.cur)>:not(.peek):not(.num){display:none}
.kicker{font:11px ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;
color:var(--accent);margin:0}
h1{margin:0;font-size:52px;line-height:1;font-weight:300;letter-spacing:-.045em}
.lead{margin:0;color:var(--muted);font-size:17px}
.card{border:1px solid var(--line);border-radius:18px;padding:22px;font-size:15px}
.opt{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:10px 0}
.opt+.opt{border-top:1px solid var(--line)}
.opt b{font-weight:500}
.opt small{display:block;color:var(--muted);margin-top:2px}
.sw{width:46px;height:26px;border-radius:99px;background:#cfcec8;position:relative;
cursor:pointer;transition:background .25s}
.sw::after{content:"";position:absolute;top:4px;left:4px;width:18px;height:18px;
border-radius:99px;background:#fff;transition:transform .25s var(--ease)}
.sw.on{background:var(--accent)}
.sw.on::after{transform:translateX(20px)}
.req{font:11px ui-monospace,monospace;letter-spacing:.08em;
color:var(--accent);border:1px solid var(--accent);border-radius:99px;padding:5px 10px;
white-space:nowrap}
.field{width:100%;height:44px;min-width:0;border:1px solid var(--line);border-radius:12px;
background:#f1f0ec;color:var(--ink);padding:0 14px;font:14px system-ui;outline:none}
.field:focus{border-color:var(--line2)}
.row{display:flex;gap:10px;align-items:stretch}
.row .field{flex:1;width:auto}
.btn{border:0;border-radius:12px;height:50px;padding:0 26px;font:15px/1 system-ui;
cursor:pointer;background:var(--accent);color:var(--accent-ink);font-weight:600;
transition:transform .2s var(--ease),opacity .2s}
.btn:hover{transform:translateY(-2px)}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line2)}
.btn.small{height:42px;font-size:14px;padding:0 18px}
.btn[disabled]{opacity:.45;pointer-events:none}
.keys{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}
.keys label{font-size:12px;color:var(--muted);display:block;margin-bottom:4px}
.log{height:150px;overflow:auto;background:#f1f0ec;border:1px solid var(--line);
border-radius:14px;padding:12px;font:12px ui-monospace,monospace;color:var(--muted);
white-space:pre-wrap}
.foot{position:fixed;left:0;right:0;bottom:0;display:flex;justify-content:space-between;
padding:14px 32px 22px;background:linear-gradient(180deg,rgba(243,242,236,0),var(--bg) 35%)}
.bar{height:3px;background:var(--line);border-radius:9px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:var(--accent);transition:width .5s var(--ease)}
[hidden]{display:none!important}
@media (max-width:1280px){
.panel:not(.cur){display:none}
.track{justify-content:center;width:100%}
}
@keyframes panelIn{from{opacity:0;transform:translateY(14px) scale(.985)}to{opacity:1;transform:none}}
</style></head><body>
<div class="top">
<div class="brand"><span class="dot"></span>GRASINT <em data-i18n="installer">установка</em></div>
<div class="topright"><div class="pager" id="pager"></div>
<div class="lang" id="lang"><button data-l="ru">RU</button><button data-l="en">EN</button></div></div>
</div>
<div class="viewport"><div class="track" id="track">
<section class="panel" id="p0"><span class="num">01</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="01"></span><div><div class="peek-t" data-i18n="start"></div><div class="peek-d" data-i18n="start_d"></div></div></div>
<p class="kicker" data-i18n="k0"></p><h1 data-i18n="h0"></h1>
<p class="lead" data-i18n="l0"></p>
<div class="card"><p data-i18n="b0"></p><p data-i18n="b1"></p><p data-i18n="b2"></p><p data-i18n="b3"></p></div>
</section>
<section class="panel" id="p1"><span class="num">02</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="02"></span><div><div class="peek-t" data-i18n="folder"></div><div class="peek-d" data-i18n="folder_d"></div></div></div>
<p class="kicker" data-i18n="k1"></p><h1 data-i18n="h1"></h1>
<div class="row"><input class="field" id="dir" value=""><button class="btn ghost small" data-i18n="pick" onclick="pickDir()"></button></div>
<div class="card">
<div class="opt"><div><b data-i18n="o1t"></b><small data-i18n="o1s"></small></div><span class="req" data-i18n="req"></span></div>
<div class="opt"><div><b data-i18n="o2t"></b><small data-i18n="o2s"></small></div><span class="sw on" id="swModels" onclick="this.classList.toggle('on')"></span></div>
<div class="opt"><div><b data-i18n="o4t"></b><small data-i18n="o4s"></small></div><span class="sw on" id="sw3d" onclick="this.classList.toggle('on')"></span></div>
<div class="opt"><div><b data-i18n="o3t"></b><small data-i18n="o3s"></small></div><span class="sw on" id="swShort" onclick="this.classList.toggle('on')"></span></div>
</div></section>
<section class="panel" id="p2"><span class="num">03</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="03"></span><div><div class="peek-t" data-i18n="keys"></div><div class="peek-d" data-i18n="keys_d"></div></div></div>
<p class="kicker" data-i18n="k2"></p><h1 data-i18n="h2"></h1>
<p class="lead" data-i18n="l2"></p>
<div class="keys" id="keys"></div>
</section>
<section class="panel" id="p3"><span class="num">04</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="04"></span><div><div class="peek-t" data-i18n="install"></div><div class="peek-d" data-i18n="install_d"></div></div></div>
<p class="kicker" data-i18n="k3"></p><h1 id="instTitle" data-i18n="inst_title"></h1>
<p class="lead" id="instLead" data-i18n="inst_lead"></p>
<div class="bar"><i id="bar"></i></div>
<div id="pct" style="font:12px ui-monospace,monospace;color:var(--muted);margin-top:6px;text-align:right">0%</div>
<div class="log" id="log" data-i18n="log_ready"></div>
</section>
</div></div>
<div class="foot"><button class="btn ghost" id="back" onclick="go(-1)" data-i18n="back"></button>
<button class="btn" id="next" onclick="go(1)" data-i18n="next"></button></div>
<script>
const KEYS=[["mapillary_token","Mapillary","Mapillary"],["windy_key","Windy","Windy"],
["plantnet_key","PlantNet","PlantNet"],["ocr_space_key","OCR.space","OCR.space"],
["opensky_user","OpenSky: пользователь","OpenSky: user"],["opensky_pass","OpenSky: пароль","OpenSky: password"],
["aisstream_key","AISStream","AISStream"]];
const I18N={
ru:{installer:"установка",next:"Далее",back:"Назад",pick:"Выбрать",req:"обязательно",step:"Шаг",
names:["Старт","Папка","Ключи","Установка"],
start:"Старт",start_d:"Что устанавливается и что понадобится.",k0:"Шаг 01 · Старт",
h0:"Установка GRASINT",l0:"Определение места съёмки по фотографии.",
b0:"• Приложение установится в выбранную папку.",
b1:"• Скачиваются только нужные части: Python, PyTorch, библиотеки и приложение.",
b2:"• Веса моделей скачиваются один раз (~7 ГБ).",
b3:"• Ключи API можно пропустить — приложение всё равно запустится.",
folder:"Папка",folder_d:"Куда ставить, ставить ли окружение и веса.",k1:"Шаг 02 · Папка",
h1:"Куда установить",o1t:"Окружение",o1s:"Python, PyTorch CPU, библиотеки — качаются по частям",
o3t:"Создать ярлыки",o3s:"«Пуск» и рабочий стол",o4t:"3D-карта (~100 МБ)",o4s:"Streets GL: солнце и тени",o2t:"Веса моделей",o2s:"9 компонентов, ~7 ГБ, только отсутствующие",
keys:"Ключи",keys_d:"Сервисы карт, погоды и растений — по желанию.",k2:"Шаг 03 · Ключи",
h2:"Ключи API",l2:"Необязательно. Пустое поле — ключ не сохраняется.",
install:"Установка",install_d:"Скачивание, проверка и запуск приложения.",k3:"Шаг 04 · Установка",
inst_title:"Устанавливаю",inst_lead:"Это может занять несколько минут.",log_ready:"Готов к установке.",
launch:"Запустить",retry:"Повторить",installing:"Устанавливаю…",dont_close:"Не закрывайте окно.",
done_title:"Готово",done_lead:"Приложение установлено."},
en:{installer:"installer",next:"Next",back:"Back",pick:"Choose",req:"required",step:"Step",
names:["Start","Folder","Keys","Install"],
start:"Start",start_d:"What gets installed and what you need.",k0:"Step 01 · Start",
h0:"Install GRASINT",l0:"Estimate where a photo was taken.",
b0:"• The app is installed into the folder you choose.",
b1:"• Only the needed parts are downloaded: Python, PyTorch, libraries and the app.",
b2:"• Model weights are downloaded once (~7 GB).",
b3:"• API keys are optional — the app runs without them.",
folder:"Folder",folder_d:"Where to install, plus environment and weights.",k1:"Step 02 · Folder",
h1:"Install location",o1t:"Environment",o1s:"Python, PyTorch CPU, libraries — downloaded in parts",
o3t:"Create shortcuts",o3s:"Start menu and desktop",o4t:"3D map (~100 MB)",o4s:"Streets GL: sun and shadows",o2t:"Model weights",o2s:"9 components, ~7 GB, missing ones only",
keys:"Keys",keys_d:"Maps, weather and plant services — optional.",k2:"Step 03 · Keys",
h2:"API keys",l2:"Optional. An empty field is not saved.",
install:"Install",install_d:"Download, verification and launch.",k3:"Step 04 · Install",
inst_title:"Installing",inst_lead:"This may take a few minutes.",log_ready:"Ready to install.",
launch:"Launch",retry:"Retry",installing:"Installing…",dont_close:"Do not close this window.",
done_title:"Done",done_lead:"The app is installed."}};
function t(k){const v=I18N[lang][k];return v!==undefined?v:I18N.ru[k]}
let step=0, done=false, running=false, started=false, poll=null;
let lang=localStorage.getItem('grasint_lang')||'en';
const pager=document.getElementById('pager'), track=document.getElementById('track');
const dirEl=document.getElementById('dir');
dirEl.value=localStorage.getItem('grasint_dir')||'';
dirEl.addEventListener('change',()=>localStorage.setItem('grasint_dir',dirEl.value.trim()));
const keys=document.getElementById('keys');
KEYS.forEach(([id])=>{const d=document.createElement('div');
d.innerHTML='<label data-i18n="key_'+id+'"></label><input class="field" id="'+id+'">';keys.appendChild(d)});
function applyLang(){
document.documentElement.lang=lang;
document.querySelectorAll('[data-i18n]').forEach(el=>{
 const k=el.dataset.i18n;
 if(k==='step')el.textContent=t('step')+' '+(el.dataset.num||'');
 else if(k.indexOf('key_')===0){const row=KEYS.find(r=>r[0]===k.slice(4));
   el.textContent=lang==='en'?(row?row[2]:k):(row?row[1]:k)}
 else el.textContent=t(k);
});
KEYS.forEach(([id,ru,en])=>{const el=document.querySelector('[data-i18n="key_'+id+'"]');if(el)el.textContent=lang==='en'?en:ru});
[...document.querySelectorAll('#lang button')].forEach(b=>b.classList.toggle('on',b.dataset.l===lang));
pager.innerHTML='';
t('names').forEach((n,i)=>{const d=document.createElement('div');d.className='pill';
d.innerHTML='<b>'+(i<9?'0':'')+(i+1)+'</b><span class="t">'+n+'</span>';
d.onclick=()=>{if(!running&&i<=step)show(i)};pager.appendChild(d)});
layout();
}
function setLang(l){lang=l;localStorage.setItem('grasint_lang',l);applyLang()}
[...document.querySelectorAll('#lang button')].forEach(b=>b.onclick=()=>setLang(b.dataset.l));
function layout(){const kids=[...track.children];
kids.forEach((p,i)=>{p.classList.toggle('cur',i===step);p.hidden=Math.abs(i-step)>1});
const vw=document.querySelector('.viewport').clientWidth;
if(vw>1280){
  const gap=26, peekW=212, curW=Math.min(740,vw*.88);
  const left=(step>0?1:0)*(peekW+gap);
  track.style.transform='translateX('+(vw/2-left-curW/2)+'px)';
}else track.style.transform='';
[...pager.children].forEach((p,i)=>{p.classList.toggle('cur',false);
p.classList.toggle('now',i===step);p.classList.toggle('done',i<step)});
document.getElementById('back').disabled=step===0||running;
const next=document.getElementById('next');
if(step===3){next.textContent=done?t('launch'):(running?t('installing'):t('retry'));
next.disabled=running||(!done&&!started);}
else{next.textContent=t('next');next.disabled=running}
}
function show(i){step=i;layout();if(i===3&&!started)start()}
function go(d){if(d>0){if(step===0)return show(1);if(step===1)return show(2);
if(step===2)return show(3);if(step===3&&done)return openApp();}
if(d<0&&step>0)show(step-1)}
async function pickDir(){const r=await fetch('/api/pickdir',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({dir:dirEl.value,lang:lang})});
const j=await r.json();if(j.path){dirEl.value=j.path;localStorage.setItem('grasint_dir',j.path)}}
async function start(){started=true;running=true;done=false;layout();
const body={dir:dirEl.value,deps:true,models:document.getElementById('swModels').classList.contains('on'),three_d:document.getElementById('sw3d').classList.contains('on'),lang:lang,keys:{},shortcuts:document.getElementById('swShort').classList.contains('on')};
KEYS.forEach(([id])=>{const v=document.getElementById(id).value.trim();if(v)body.keys[id]=v});
localStorage.setItem('grasint_dir',body.dir);
await fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
poll=setInterval(refresh,600)}
async function refresh(){const j=await (await fetch('/api/state')).json();
document.getElementById('log').textContent=j.log.join('\n')||t('log_ready');
document.getElementById('bar').style.width=(j.progress||0)+'%';const _p=document.getElementById('pct');if(_p)_p.textContent=Math.round(j.progress||0)+'%';
if(j.running){document.getElementById('instTitle').textContent=t('installing');
document.getElementById('instLead').textContent=t('dont_close')}
if(j.done&&!done){done=true;running=false;started=true;clearInterval(poll);
document.getElementById('instTitle').textContent=t('done_title');
document.getElementById('instLead').textContent=t('done_lead');
document.getElementById('bar').style.width='100%'}layout()}
async function openApp(){await fetch('/api/open',{method:'POST'});window.close()}
fetch('/api/init').then(r=>r.json()).then(j=>{if(!dirEl.value)dirEl.value=j.dir;
if(!localStorage.getItem('grasint_lang')&&j.lang)lang=j.lang;applyLang()});
window.addEventListener('resize',layout);applyLang();
</script></body></html>"""
