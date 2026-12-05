// Мини-движок для демонстрации сценариев Telegram-ботов (автопроигрывание диалога)
// Автор: Никита Кустов
(function(){
const $=s=>document.querySelector(s);
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/\n/g,'<br>').replace(/\*\*(.+?)\*\*/g,'<b>$1</b>');
const now=()=>{const d=new Date(2026,11,4,19,40+Math.floor(step/3));return d.getHours()+':'+String(d.getMinutes()).padStart(2,'0')};
let step=0,timer=null,speed=1;
const wait=ms=>new Promise(r=>{timer=setTimeout(r,ms/speed)});
const feed=()=>$('#feed');
function scroll(){const f=feed();f.scrollTo({top:f.scrollHeight,behavior:'smooth'})}
function add(html,cls){const d=document.createElement('div');d.className='msg '+cls;d.innerHTML=html;feed().appendChild(d);scroll();return d}
function typing(on){let t=$('#typing');if(on&&!t){t=document.createElement('div');t.id='typing';t.className='msg bot typing';t.innerHTML='<span></span><span></span><span></span>';feed().appendChild(t);scroll();$('#status').textContent='печатает…'}if(!on&&t){t.remove();$('#status').textContent='бот'}}
function tapEl(el){const r=el.getBoundingClientRect(),p=$('#phone').getBoundingClientRect(),t=$('#tapc');t.style.left=r.left-p.left+r.width/2+'px';t.style.top=r.top-p.top+r.height/2+'px';t.classList.remove('go');void t.offsetWidth;t.classList.add('go');el.classList.add('pressed')}
async function run(S){feed().innerHTML='<div class="date">Сегодня</div>';step=0;$('#side').innerHTML='';$('#replykb').innerHTML='';$('#replykb').classList.remove('on');
 for(const s of S){step++;
  if(s.wait){await wait(s.wait);continue}
  if(s.side){const d=document.createElement('div');d.className='sidecard';d.innerHTML=s.side;$('#side').prepend(d);requestAnimationFrame(()=>d.classList.add('on'));await wait(s.after||900);continue}
  if(s.u!==undefined){await wait(s.pre||700);if(s.fromReply){const b=[...document.querySelectorAll('#replykb button')].find(x=>x.textContent==s.u);if(b){tapEl(b);await wait(450)}$('#replykb').classList.remove('on')}else{const inp=$('#inp');for(let i=0;i<=s.u.length;i+=Math.max(1,Math.ceil(s.u.length/18))){inp.textContent=s.u.slice(0,i);await wait(28)}inp.textContent=s.u;await wait(250);inp.textContent='Сообщение'}
   add(`<div class="bub">${esc(s.u)}<span class="tm">${now()} <i>✓✓</i></span></div>`,'me');await wait(s.after||500);continue}
  if(s.b!==undefined||s.card||s.pay||s.img){typing(true);await wait(s.think||900);typing(false);
   let h='';if(s.card)h+=`<div class="card" style="background:${s.card.bg}"><div class="ce">${s.card.e}</div></div>`;
   if(s.img)h+=s.img;
   if(s.pay)h+=`<div class="inv"><div class="it">${s.pay.e}</div><b>${esc(s.pay.t)}</b><small>${esc(s.pay.d)}</small><div class="ip">${s.pay.p}</div></div>`;
   if(s.b)h+=`<div class="txt">${esc(s.b)}</div>`;
   const kb=s.kb?`<div class="kb">${s.kb.map(r=>`<div class="kr">${r.map(b=>`<button>${esc(b)}</button>`).join('')}</div>`).join('')}</div>`:'';
   const m=add(`<div class="bub">${h}<span class="tm">${now()}</span></div>${kb}`,'bot');
   if(s.reply){$('#replykb').innerHTML=s.reply.map(r=>`<div class="kr">${r.map(b=>`<button>${esc(b)}</button>`).join('')}</div>`).join('');$('#replykb').classList.add('on');scroll()}
   if(s.tap){await wait(s.tapDelay||1300);const b=[...m.querySelectorAll('.kb button')].find(x=>x.textContent.includes(s.tap));if(b){tapEl(b);await wait(500)}}
   await wait(s.after||600);continue}
  if(s.sys){add(`<div class="sys">${esc(s.sys)}</div>`,'center');await wait(s.after||800);continue}
 }
 await wait(2500);$('#again').classList.add('on')}
window.ChatDemo={start(S){$('#again').onclick=()=>{$('#again').classList.remove('on');clearTimeout(timer);run(S)};const q=new URLSearchParams(location.search);if(q.get('speed'))speed=+q.get('speed');run(S)}};
})();
