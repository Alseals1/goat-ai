// Optional JavaScript contract smoke test (Node, no dependencies). Not a browser-rendering test.
const fs=require("fs"), vm=require("vm"), assert=require("assert"), path=require("path");
const {execFileSync}=require("child_process");
process.chdir(path.resolve(__dirname,"../.."));
const html=fs.readFileSync("dashboard/index.html","utf8"), script=fs.readFileSync("dashboard/dashboard.js","utf8");
class E{constructor(tag="div"){this.tag=tag;this.children=[];this.dataset={};this.hidden=false;this.value="";this.handlers={};this.classList={toggle(){}};}append(...args){this.children.push(...args)}replaceChildren(...args){this.children=args}setAttribute(k,v){this[k]=v}removeAttribute(k){delete this[k]}addEventListener(k,v){this.handlers[k]=v}get options(){return this.children}}
const ids={};for(const m of html.matchAll(/id="([^"]+)"/g))ids[m[1]]=new E();
const nav=Array.from(html.matchAll(/data-page="([^"]+)"/g),m=>Object.assign(new E("button"),{dataset:{page:m[1]}}));
const pages=["overview","pipeline","team","intelligence","usage"].map(id=>Object.assign(ids[id],{id}));
const document={getElementById:id=>ids[id],createElement:t=>new E(t),querySelectorAll:q=>q===".page"?pages:q===".nav-item"||q==="[data-page],[data-jump]"?nav:[]};
const Option=function(text,value){this.textContent=text;this.value=value};
const fixture=JSON.parse(execFileSync("python3",["-c","import json; from dashboard.server import demo; from goat.health import utc_now; print(json.dumps(demo(utc_now())))"],{encoding:"utf8"}));
const sandbox={document,Option,URL,Intl,Date,fetch:async()=>({ok:true,json:async()=>fixture}),setInterval(){},console};
vm.runInNewContext(script,sandbox);
setTimeout(()=>{
 assert.equal(ids["m-work"].textContent,"8");
 assert.equal(ids["m-quality"].textContent,"75%");
 assert.equal(ids["mode"].textContent,"DEMO DATA");
 assert.equal(ids["agent-cards"].children.length,8);
 nav[1].handlers.click();assert.equal(ids["pipeline"].hidden,false);assert.equal(ids["overview"].hidden,true);
 ids["search"].value="overlapping";ids["search"].handlers.input();assert.equal(ids["issue-table"].children.length,1);
 ids["search"].value="";ids["status-filter"].value="attention";ids["status-filter"].handlers.change();assert.equal(ids["issue-table"].children.length,4);
 assert.equal(ids["learning-list"].children.length,2);
 assert.equal(ids["score-table"].children.length,1);
 const incomplete=JSON.parse(JSON.stringify(fixture));
 incomplete.boards[0].error="Snapshot unavailable";
 incomplete.scorecards={data:null,error:"Source unavailable"};
 sandbox.incomplete=incomplete;
 vm.runInNewContext("render(incomplete)",sandbox);
 assert.equal(ids["m-work"].textContent,"Unknown");
 assert.equal(ids["m-quality"].textContent,"Unknown");
 assert.ok(ids["notice"].textContent.includes("stale"));
 assert.equal(vm.runInNewContext('safeLink("javascript:alert(1)")',sandbox),null);
 console.log("PASS: demo renders, navigation, search, status filter, learning, scorecards (DOM shim; not visual/browser validation)");
},30);
