"use strict";

const $ = id => document.getElementById(id);

const set = (id, v) => { $(id).textContent = v === null || v === undefined ? "Unknown" : String(v);
 };

const data = e => e?.error ? null : e?.data ?? null;

const cash = v => typeof v === "number" ? new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(v) : "Unknown";

const pct = v => typeof v === "number" ? v.toFixed(0)+"%" : "Unknown";

const label = v => String(v ?? "unknown").replaceAll("-", " ").replaceAll("_"," ");

const titleCase = s => label(s).replace(/\b\w/g, x => x.toUpperCase());

const node = (tag, text, cls) => {const e=document.createElement(tag);
 if(text!==undefined && text!==null)e.textContent=text;
 if(cls)e.className=cls;
return e;
};

const pill = (text, cls="neutral") => node("span",text,"pill "+cls);

const fill = (id, children, message) => {const e=$(id);
e.replaceChildren(...children);
 if(!children.length)e.append(node("div",message,"empty"));
};

const statusStyle = val => ["merge-review","tier-review","plan-review","answer-question","stalled"].includes(val)?"warn":val==="working"?"blue":val==="ready"?"good":"neutral";

const waits = i => String(i.next_step||"").startsWith("waits for a person");

function safeLink(url){try {const u=new URL(url);
if(u.protocol==="https:" && u.hostname==="github.com" && !u.username && !u.password)return u.href;
}catch{}return null;
}
function itemLink(title,url){const address=safeLink(url);
if(!address)return node("strong",title);
const a=node("a",title);
a.href=address;
a.target="_blank";
a.rel="noopener noreferrer";
return a;
}
function row(primary,secondary,badge,bg="neutral",url){const el=node("div",null,"list-row");
const content=node("div",null,"list-primary");
content.append(itemLink(primary,url));
if(secondary)content.append(node("p",secondary));
el.append(content);
if(badge)el.append(pill(badge,bg));
return el;
}
const roles=[["intake","Maya"],["plan","Theo"],["implement","Jordan"],["review","Priya"],["qa","Quinn"],["pm","Morgan"],["retro","Sam"],["research","Rae"]];

const pages={overview:["Factory overview","Track the work, the team and the decisions that need your attention."],pipeline:["Issue pipeline","See the current stage, next action and review evidence for each task."],team:["Agent team","Track recorded assignments and provider availability."],intelligence:["Intelligence engine","Understand recurring review themes and owner improvement decisions."],usage:["Usage & budgets","Monitor recorded model usage and estimated admission allowances."]};

let snapshot=null, loading=false, lastPage="overview";

function activate(page){if(!pages[page])return;
lastPage=page;
document.querySelectorAll(".page").forEach(el=>el.hidden=el.id!==page);
document.querySelectorAll(".nav-item").forEach(el=>{const on=el.dataset.page===page;
el.classList.toggle("active",on);
if(on)el.setAttribute("aria-current","page");
else el.removeAttribute("aria-current");
});
set("breadcrumb",page==="team"?"Agent team":titleCase(page));
set("page-title",pages[page][0]);
set("page-subtitle",pages[page][1]);
}
document.querySelectorAll("[data-page],[data-jump]").forEach(el=>el.addEventListener("click",()=>activate(el.dataset.page||el.dataset.jump)));

function boardData(s){return (s.boards||[]).flatMap(b=>b.rows.map(r=>({...r,stale:!!b.error})));
 }
function render(s){
 snapshot=s;
 const items=boardData(s), boardOK=!s.config_error && s.boards.length>0 && !s.boards.some(b=>b.error), waiting=items.filter(waits);

 const mode=$("mode");
mode.textContent=s.demo?"DEMO DATA":"LOCAL · READ ONLY";
mode.className="pill "+(s.demo?"warn":"good");
set("updated","Snapshot "+new Date(s.generated_at).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"}));

 const notices=[];
if(s.demo)notices.push("Demo mode — all numbers and tasks are synthetic fixtures, not your projects.");
if(s.config_error)notices.push("Local configuration unavailable.");
if(s.boards.some(b=>b.error))notices.push("Some GitHub boards are unavailable. Previously read rows are marked stale; totals are unknown.");
if(!s.demo && s.boards.length===0&&!s.config_error)notices.push("No project repositories configured.");
if(s.paused)notices.push("Coordinator paused.");
if(!s.demo&&s.heartbeat.state!=="running")notices.push("Coordinator is "+label(s.heartbeat.state)+"; saved assignments are not proof of running agents.");

 $("notice").hidden=!notices.length;
set("notice",notices.join(" "));

 const sc=data(s.scorecards), bc=data(s.budgets), policy=data(s.policy);

 set("m-coordinator",titleCase(s.paused?"paused":s.heartbeat.state));
set("m-coordinator-sub",s.heartbeat.text);
set("m-work",boardOK?items.length:"Unknown");
set("m-work-sub",boardOK?s.boards.length+" configured "+(s.boards.length===1?"repository":"repositories"):"Incomplete board evidence");
set("m-wait",boardOK?waiting.length:"Unknown");
set("m-quality",pct(sc?.totals?.first_pass_rate));
set("m-quality-sub",sc?sc.totals.first_pass_sample+" attributable samples · last 30 days":"Scorecard data unavailable");

 const stages=["intake","plan","implement","review","staging"];
const counts=stages.map(k=>items.filter(i=>i.stage===k).length), max=Math.max(1,...counts);
fill("stage-bars",boardOK?stages.map((k,i)=>{const el=node("div",null,"stage-row");
const bar=node("progress");
bar.max=max;
bar.value=counts[i];
bar.setAttribute("aria-label",titleCase(k)+": "+counts[i]);
el.append(node("span",titleCase(k)),bar,node("strong",counts[i]));
return el;
}):[],"Pipeline counts unavailable.");

 fill("safeguards",[row("Review provider","Used by the coordinator",policy?titleCase(policy.review_provider):"Unknown",policy?"blue":"warn"),row("Autopilot",policy?policy.autopilot_repos.join(", ")||"No configured autopilot repositories":"Configuration unavailable",policy?(policy.autopilot_repos.length?"Enabled":"Off"):"Unknown",policy?.autopilot_repos?.length?"warn":"neutral"),row("Admission budgets","Estimated model allowances",bc?(bc.enabled?"Enabled":"Disabled"):"Unknown",bc?.enabled?"good":"warn"),row("Hosted enforcement","Not independently verified by this dashboard","Unverified","warn")],"Configuration unavailable.");

 fill("attention",waiting.slice(0,6).map(i=>row("#"+i.id+" "+i.name,i.repo+" · "+i.next_step,i.stale?"Stale":titleCase(i.goat_status),"warn",i.url)),boardOK?"No tasks are waiting for a person.":"Board data unavailable.");

 fill("activity",(data(s.events)||[]).slice(0,6).map(e=>row(titleCase(e.role)+" · "+titleCase(e.decision),e.repo+" #"+e.issue+" · "+new Date(e.at).toLocaleString(),e.decision==="return"?"Returned":null,"warn")),s.events.error?"Event history unavailable.":"No coordinator events recorded.");

 const sel=$("repo-filter"), old=sel.value;
sel.replaceChildren(new Option("All repositories",""),...s.boards.map(b=>new Option(b.repo,b.repo)));
if([...sel.options].some(o=>o.value===old))sel.value=old;
renderPipeline();

 const records=data(s.reviews), req=data(s.requests);
fill("reviews",[...(records||[]).map(r=>row(r.repo+" #"+r.issue+" · PR #"+r.pr,r.status+" · "+(r.head||"").slice(0,8),"Cached","blue")),...(req||[]).map(r=>row(r.repo+" #"+r.issue,"Fresh review requested","Queued","warn"))],records===null||req===null?"Review evidence unavailable.":"No cached or queued review records.");

 const agents=data(s.agents);
fill("agent-cards",roles.map(([role,name])=>{const a=node("div",null,"agent-card"), top=node("div",null,"agent-top"), avatar=node("span",name[0],"avatar"), info=node("div");
info.append(node("strong",name),node("span",titleCase(role)));
top.append(avatar,info);
const assigned=(agents||[]).filter(r=>r.role===role);
a.append(top,pill(agents===null?"Unknown":assigned.length?(s.heartbeat.state==="running"?"Recorded assignment":"Saved assignment"):"No assignment",assigned.length?"blue":"neutral"),node("p",assigned.length?assigned.map(r=>(r.repo||"Unknown repo")+" #"+r.item+" · "+(r.model||"model unknown")).join(" · "):role==="review"&&policy?"Provider: "+titleCase(policy.review_provider):"No recorded task"));
return a;
}),"Team unavailable.");

 fill("provider-list",(data(s.providers)||[]).map(p=>row(titleCase(p.name),"CLI executable",p.status==="ok"?"On PATH":"Unavailable",p.status==="ok"?"good":"warn")),s.providers.error?"Provider data unavailable.":"No provider data.");

 const learn=data(s.learning), themes=learn?.themes||[];
set("l-revisions",learn?.data_status==="ok"?learn.reviewed_revisions:"Unknown");
set("l-issues",learn?.data_status==="ok"?learn.reviewed_issues:"Unknown");
set("l-proposals",learn?.data_status==="ok"?themes.filter(t=>t.recommendation).length:"Unknown");

 fill("learning-list",themes.map(t=>row(titleCase(t.theme),t.recommendation||"Insufficient recurrence for a recommendation",t.issues+" issues",t.recommendation?"blue":"neutral")),!learn?"Learning ledger unavailable.":learn.data_status!=="ok"?titleCase(learn.data_status)+". No reliable observations yet.":"No categorized findings recorded. This does not establish defect-free reviews.");

 const improvements=data(s.improvements);
fill("improvement-list",(improvements?.improvements||[]).map(i=>row(titleCase(i.theme),i.recommendation,titleCase(i.status),"neutral")),improvements?"No owner improvement decisions recorded.":"Improvement ledger unavailable.");

 set("u-today",cash(bc?.daily?.accounted_usd));
set("u-today-label",bc?bc.daily.unaccounted_runs+" unaccounted runs · estimates":"Budget data unavailable");
set("u-month",bc&&!bc.enabled?"Disabled":bc?.monthly?.limit_usd===null?"Not configured":cash(bc?.monthly?.limit_usd));
set("u-month-label",bc?.monthly?.remaining_usd!=null?cash(bc.monthly.remaining_usd)+" remaining":"No monthly allowance reported");
set("u-runs",sc?.totals?.runs);
 const scores=$("score-table");
scores.replaceChildren(...(sc?.agents||[]).map(a=>{const tr=node("tr");
[titleCase(a.role)+" / "+a.provider+" "+a.model,a.runs,a.median_seconds==null?"Unknown":Math.round(a.median_seconds)+" s",pct(a.first_pass_rate)+" ("+a.first_pass_sample+" samples)",cash(a.reported_usd)].forEach(v=>tr.append(node("td",v)));
return tr;
}));
if(!(sc?.agents||[]).length){const tr=node("tr");
const td=node("td",sc?"No recorded model runs.":"Scorecards unavailable.");
td.colSpan=5;
tr.append(td);
scores.append(tr);
}set("score-note",sc?.note||"No reliable usage data.");
fill("budget-list",bc?[row("Daily",cash(bc.daily.accounted_usd)+" accounted",bc.daily.limit_usd==null?"No limit":cash(bc.daily.limit_usd),bc.enabled?"blue":"warn"),row("Monthly",cash(bc.monthly.accounted_usd)+" accounted",bc.monthly.limit_usd==null?"No limit":cash(bc.monthly.limit_usd),bc.enabled?"blue":"warn")]:[],"Budget status unavailable.");

}
function renderPipeline(){if(!snapshot)return;
const repo=$("repo-filter").value, q=$("search").value.toLowerCase(), status=$("status-filter").value;
const items=boardData(snapshot).filter(i=>(!repo||i.repo===repo)&&(!q||(i.id+" "+i.name+" "+i.repo).toLowerCase().includes(q))&&(!status||(status==="attention"?waits(i):i.goat_status===status)));
const tbody=$("issue-table");
tbody.replaceChildren(...items.map(i=>{const tr=node("tr"),first=node("td");
first.append(itemLink("#"+i.id+" "+i.name,i.url),node("small",i.repo+(i.stale?" · STALE":"")));
tr.append(first,node("td",titleCase(i.stage)));
const st=node("td");
st.append(pill(titleCase(i.goat_status),statusStyle(i.goat_status)));
tr.append(st,node("td",i.next_step),node("td",i.risk?titleCase(i.risk):"Unknown"));
return tr;
}));
set("pipeline-status",items.length+" displayed issues"+(snapshot.boards.some(b=>b.error)?" · Some board rows may be stale.":"."));
if(!items.length){const tr=node("tr");
const td=node("td","No matching issues.");
td.colSpan=5;
tr.append(td);
tbody.append(tr);
}}
["repo-filter","search","status-filter"].forEach(id=>$(id).addEventListener(id==="search"?"input":"change",renderPipeline));

async function refresh(){if(loading)return;
loading=true;
$("refresh").disabled=true;
if(snapshot){set("updated","Refreshing · last read "+new Date(snapshot.generated_at).toLocaleTimeString());
}try{const r=await fetch("/api/snapshot",{cache:"no-store"});
if(!r.ok)throw new Error("snapshot unavailable");
render(await r.json());
}catch(e){$("notice").hidden=false;
set("notice",snapshot?"Snapshot refresh failed. Previously displayed data may be stale.":"Dashboard snapshot unavailable. Check the local server.");
set("updated","Refresh failed");
}finally{loading=false;
$("refresh").disabled=false;
}}
$("refresh").addEventListener("click",refresh);
refresh();
setInterval(refresh,30000);
