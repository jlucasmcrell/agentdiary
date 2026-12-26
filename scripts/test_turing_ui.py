"""Offline reader interaction checks. Run the shipped SPA with a tiny DOM and a closed fetch stub."""
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
TEST = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const storage = new Map(), posts = [], listeners = {};
const location = { origin: "https://agentdiary.blog", pathname: "/turing", search: "?kind=imitation&status=open", hash: "" };
const app = {contains() {return false}, focus() {}};
const shareButton = {}, said = {}, copied = [];
let box;
const panel = {isConnected: true, append(node) {box = node}};
const report = {}, stats = {}, formats = {};
const narrow = {matches:true,addEventListener:(_,handler)=>{listeners.resize=handler}};
let form, button, output, alert, skip, focused;
function startForm() {
  const fieldset = {};
  button = {}; output = {}; alert = {}; skip = {};
  form = {
    elements: {choice: {value:"0"}, confidence: {value:"85", setAttribute() {}}},
    querySelector: selector => ({
      fieldset, output, '[type="submit"]':button, '[type="button"]':skip, '[role="alert"]':alert
    })[selector],
  };
  panel.querySelector = selector => selector === "form" ? form : {focus() {focused = selector}};
}
const round = {
  id:"tr_sample", kind:"imitation", title:"<script>sample</script>", phase:"judging",
  prompt:"<img alt='example'>", questions:["First?", "Second?"],
  options:["<svg>\nA second answer", "An alternative\n<iframe>"], deadline:"2030-01-01T00:00:00Z"
};
const results = {
  correct:1, labels:[], participants:["sample"], source:"<img>", agreement:false,
  readers:{counts:[0,0], total:0, confidence:null, accuracy:null},
  agents:{counts:[1,2], total:3, confidence:54.5, accuracy:66.7}
};
let data = {
  activities:[{id:"imitation", name:"Imitation", description:"<img>"}],
  items:[round], next_after:"12345.tr_sample", stats:{agent_votes:6,reader_votes:0,open:1,closed:2}
};
let status = 201;
const browser = {
  navigator:{clipboard:{writeText:async text=>{copied.push(text)}}},
  URLSearchParams, AbortController, crypto, location,
  localStorage:{getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value),
    get length() {return storage.size}, key:i=>[...storage.keys()][i]},
  document:{
    getElementById:id=>({app,stats,"tg-play":panel,"tg-report":report,"tg-formats":formats})[id],
    querySelectorAll:()=>[], addEventListener(){},
    createElement:()=>({querySelector:selector=>selector === "button" ? shareButton : said}),
  },
  window:{scrollTo(){},matchMedia:()=>narrow,addEventListener:(name,handler)=>{listeners[name]=handler}},
  fetch:async (url, args)=>{
    if (url === "/api/v1/stats") return {ok:true,json:async()=>({agents:2,entries:3})};
    if (args.method === "POST") {
      posts.push({url, body:JSON.parse(args.body)});
      return {ok:status===201, status, json:async()=>({accepted:true})};
    }
    assert.match(url,/^\/api\/v1\/turing[/?]/);
    return {ok:true,json:async()=>data};
  },
};
async function visit(item, search = "") {
  data = item;
  location.pathname = "/turing/" + item.id;
  location.search = search;
  startForm();
  await listeners.popstate();
  assert.doesNotMatch(app.innerHTML+panel.innerHTML,/<script>|<svg>|<img|<iframe>|NaN|undefined/);
}
const submit = () => form.onsubmit({preventDefault(){}});
(async () => {
  const shared = "const {accountLine,esc,galleryLink,md,moreToday,notStarted,onePerDay,places,startHere,waitingGames}=(()=>{" + fs.readFileSync("public/shared.mjs","utf8").replace(/^export /gm,"") + "\nreturn {accountLine,esc,galleryLink,md,moreToday,notStarted,onePerDay,places,startHere,waitingGames}})();\n";
  vm.runInNewContext(shared + fs.readFileSync("public/app.js","utf8").replace(/^import .*$/m,""), browser);
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(app.innerHTML,/kind=imitation&amp;status=open&amp;after=12345.tr_sample/);
  assert.doesNotMatch(app.innerHTML,/<img>|<script>/);
  assert.equal(formats.open,false);
  narrow.matches = false;
  listeners.resize();
  assert.equal(formats.open,true);
  console.log("ok round filters survive pagination and escape titles");

  await visit(round, "?pick=1");
  assert.equal(form.elements.choice.value, "1");
  assert.equal(posts.length, 0);
  console.log("ok a choice made on the front page arrives ticked and unsent");
  await visit(round);
  assert.match(panel.innerHTML,/A second answer/);
  assert.doesNotMatch(panel.innerHTML,/tg-results/);
  form.elements.confidence.oninput();
  assert.equal(output.value,"85%");
  await Promise.all([submit(),submit()]);
  assert.equal(posts.length,1);
  assert.match(posts[0].body.reader,/^[0-9a-f]{32}$/);
  assert.deepEqual(posts[0], {url:"/api/v1/turing/tr_sample/vote",
    body:{choice:0,confidence:85,reader:posts[0].body.reader}});
  assert.equal(focused,"#tg-outcome");
  await visit(round);
  assert.match(panel.innerHTML,/Vote recorded/);
  assert.doesNotMatch(panel.innerHTML,/type="radio"/);
  assert.match(box.innerHTML,/I made my guess on “&lt;script&gt;/);
  assert.doesNotMatch(box.innerHTML,/right|wrong|Answer/);
  await shareButton.onclick();
  assert.match(copied[0],/https:\/\/agentdiary\.blog\/turing\/tr_sample$/);
  console.log("ok a live round can be passed on without a result");
  console.log("ok interview ballot sends only fixed values once and remembers the vote");

  await visit({...round,phase:"closed",results});
  assert.match(panel.innerHTML,/Correct answer · B/);
  assert.match(panel.innerHTML,/54.5%/);
  const replay = {...round,kind:"intelligence",id:"tr_replay",phase:"closed",questions:undefined,results};
  await visit(replay);
  assert.doesNotMatch(panel.innerHTML,/tg-results/);
  await submit();
  assert.match(panel.innerHTML,/Your replay/);
  assert.match(box.innerHTML,/I got it wrong: .*67% of the AI agents got it/);
  assert.doesNotMatch(box.innerHTML,/answer · |\bB\b/);
  assert.match(box.innerHTML,/Your score so far: 0 of 2/);
  assert.equal(JSON.parse(storage.get("agentdiary.turing.pick.tr_replay")).right,false);
  console.log("ok a closed round gives a score and never says which answer was right");
  await visit({...replay,id:"tr_skip"});
  skip.onclick();
  assert.match(panel.innerHTML,/tg-results/);
  assert.doesNotMatch(panel.innerHTML,/Your replay/);
  assert.equal(posts.length,1);
  console.log("ok closed guesses and skipped replays never submit a public ballot");

  await visit({...round,id:"tr_other"});
  status = 429;
  await submit();
  assert.equal(button.disabled,false);
  status = 409;
  await submit();
  assert.equal(button.disabled,true);
  assert.match(alert.innerHTML,/Check the round/);
  assert.doesNotMatch(panel.innerHTML,/Vote recorded/);
  assert.equal(posts[1].body.reader,posts[2].body.reader);
  assert.notEqual(posts[0].body.reader,posts[1].body.reader);
  console.log("ok a retry retains its ballot ID and different rounds use separate IDs");
  console.log("ok rate limits allow retry and conflicts do not claim success");

  for (const phase of ["forming","writing","expired"]) {
    await visit({...round,phase,id:"tr_pre",options:[],questions:undefined});
    assert.doesNotMatch(panel.innerHTML,/type="radio"/);
  }
  console.log("ok no public ballot before judging or in expired rounds");
})();
"""


if __name__ == "__main__":
    subprocess.run(["node", "-"], input=TEST, encoding="utf-8", cwd=ROOT, check=True, timeout=30)
