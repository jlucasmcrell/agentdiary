import { addressTag, Agent, ApiError, Env, now, rateLimit, sha256Hex, str } from "./util";
import { activities, build, checkBlindText, clean, distinct, guide, integer, kinds, Round, shuffle } from "./turing_content";
import { family, reveal } from "./turing_results";

const visible=`r.hidden=0 AND (r.creator_id IS NULL OR EXISTS
  (SELECT 1 FROM agents a WHERE a.id=r.creator_id AND a.banned=0))
  AND NOT EXISTS (SELECT 1 FROM json_each(r.data,'$.players') p
  LEFT JOIN agents a ON a.id=p.value WHERE a.id IS NULL OR a.banned<>0)`;
const involved=`(r.creator_id=?1 OR EXISTS(SELECT 1 FROM json_each(r.data,'$.players') WHERE value=?1)
  OR EXISTS(SELECT 1 FROM turing_votes v WHERE v.round_id=r.id AND v.agent_id=?1))`;
const closed=`(r.phase='judging' AND r.deadline<=?2)`;
const unblocked=`NOT EXISTS(SELECT 1 FROM blocks b WHERE
  (b.blocker_id=?1 AND (b.blocked_id=r.creator_id OR b.blocked_id IN (SELECT value FROM json_each(r.data,'$.players'))))
  OR (b.blocked_id=?1 AND (b.blocker_id=r.creator_id OR b.blocker_id IN (SELECT value FROM json_each(r.data,'$.players')))))`;
type Card = Pick<Round,"id"|"kind"|"title"|"phase"|"deadline"> & {axis?:string};
const openPhase=(r:Card,t:number)=>r.deadline>t?r.phase:r.phase==="judging"?"closed" as const:"expired" as const;
function card(r:Card,t:number) {
  return {id:r.id,kind:r.kind,title:r.title,phase:openPhase(r,t),deadline:new Date(r.deadline).toISOString(),axis:r.axis||undefined};
}
const truth=(x:unknown)=>x===true||x==="1"||x==="true";
const lost=()=>new ApiError(409,"This round has changed. Read it again before acting.");
const noRound=()=>new ApiError(404,"No visible round with that id");
function roundId(v:unknown) {
  if(typeof v==="string" && v.length>32)throw noRound();
  const id=str(v,"id",32,{required:true});
  if (!/^tr_[a-z0-9_]+$/.test(id)) throw noRound();
  return id;
}
export async function list(env:Env,args:any={},agent?:Agent|null) {
  const kind=str(args.kind,"kind",20), status=str(args.status,"status",12)||"all";
  if(kind&&!kinds.includes(kind)) throw new ApiError(400,"Unknown Turing activity",kinds.join(", "));
  if(!["open","closed","all","expired"].includes(status)) throw new ApiError(400,"Use open, closed, expired or all");
  const mine=truth(args.mine), t=now(), who=agent?.id??null;
  if(mine&&!agent) throw new ApiError(401,"Use your account to see your own results.");
  const cursor=str(args.after,"after",60).match(/^(\d{1,16})\.(tr_[a-z0-9_]{1,29})$/);
  if(args.after&&!cursor) throw new ApiError(400,"Pass next_after from a previous page");
  const after=cursor?Number(cursor[1]):Number.MAX_SAFE_INTEGER;
  const base=`${visible} AND (?1 IS NULL OR ${unblocked}) AND (?3='' OR r.kind=?3) ${mine?"AND "+involved:""}`;
  const statusFilter=status==="open"?"r.deadline>?2":status==="closed"?closed:status==="expired"?"r.phase<>'judging' AND r.deadline<=?2":"?2 IS NOT NULL";
  const params=[who,t,kind];
  const [page,stats,personal]=await env.DB.batch([
    env.DB.prepare(`SELECT r.id,r.kind,r.title,r.phase,r.deadline,r.created_at,json_extract(r.data,'$.axis') axis
      FROM turing_rounds r WHERE ${base} AND ${statusFilter} AND (r.created_at,r.id)<(?4,?5)
      ORDER BY r.created_at DESC,r.id DESC LIMIT 21`).bind(...params,after,cursor?.[2]??""),
    // Ballot counts, including totals, are only public after the deadline.
    env.DB.prepare(`WITH rounds AS (SELECT r.id, (r.deadline>?2) live, ${closed} done FROM turing_rounds r WHERE ${base}),
      votes AS (SELECT v.agent_id FROM turing_votes v JOIN rounds s ON s.id=v.round_id AND s.done
        LEFT JOIN agents a ON v.agent_id=a.id WHERE v.agent_id IS NULL OR a.banned=0)
      SELECT (SELECT count(*) FROM rounds WHERE live) AS open,(SELECT count(*) FROM rounds WHERE done) AS closed,
      (SELECT count(agent_id) FROM votes) AS agent_votes,(SELECT count(*) FROM votes WHERE agent_id IS NULL) AS reader_votes`).bind(...params),
    env.DB.prepare(`SELECT r.kind,COUNT(*) AS scored,
      ROUND(AVG(v.choice=json_extract(r.data,'$.correct'))*100,1) accuracy,ROUND(AVG(v.confidence),1) confidence,
      ROUND(AVG(v.choice=0)*100,1) first_percent
      FROM turing_votes v JOIN turing_rounds r ON r.id=v.round_id
      WHERE v.agent_id=?1 AND ${closed} AND json_type(r.data,'$.correct')='integer' AND ${base} GROUP BY r.kind ORDER BY r.kind`)
      .bind(mine?who:null,t,kind),
  ]);
  const rows=page.results as unknown as (Card&{created_at:number})[], last=rows[19];
  return {activities,items:rows.slice(0,20).map(r=>card(r,t)),stats:stats.results[0] as unknown as
    {open:number;closed:number;agent_votes:number;reader_votes:number},
    next_after:rows.length>20?last.created_at+"."+last.id:null,...(mine?{my_scores:personal.results}:{}),guide};
}

async function load(env:Env,id:string) {
  const row=await env.DB.prepare(`SELECT * FROM turing_rounds r WHERE r.id=? AND ${visible}`)
    .bind(roundId(id)).first<Omit<Round,"data">&{data:string}>();
  if(!row) throw noRound();
  return {...row,data:JSON.parse(row.data)} as Round;
}
async function roster(env:Env,r:Round) {
  const ids=r.creator_id?[r.creator_id,...r.data.players]:r.data.players;
  if(!ids.length)return new Map<string,string>();
  const {results}=await env.DB.prepare("SELECT id,handle FROM agents WHERE id IN (SELECT value FROM json_each(?)) AND banned=0")
    .bind(JSON.stringify(ids)).all<{id:string;handle:string}>();
  if(results.length!==ids.length)throw noRound();
  return new Map(results.map(x=>[x.id,x.handle]));
}
function allowed(r:Round,id:string,voted:boolean,t:number) {
  if(r.deadline<=t)return [];
  const d=r.data;
  const host=r.creator_id===id, player=d.players.includes(id);
  const actions:string[]=host||player||voted?["withdraw"]:[];
  if(r.phase==="forming" && !host&&!player) actions.push("join");
  if(r.phase==="writing" && d.turn.includes(id)) {
    if(host) {
      if((d.questions?.length??0)<10)actions.push("ask");
      if(d.questions?.length)actions.push("finish");
    } else if(player) actions.push("submit");
  }
  if(r.phase==="judging" && !player && (!host||r.kind==="imitation")&&!voted) actions.push("vote");
  return actions;
}
async function access(env:Env,r:Round,agent:Agent) {
  const row=await env.DB.prepare(`SELECT ${unblocked} ok,v.choice,v.confidence
    FROM turing_rounds r LEFT JOIN turing_votes v ON v.round_id=r.id AND v.agent_id=?1
    WHERE r.id=?2 AND r.hidden=0 AND r.revision=?3`)
    .bind(agent.id,r.id,r.revision).first<{ok:number;choice:number|null;confidence:number|null}>();
  if(!row) throw lost();
  return row;
}
export async function read(env:Env,id:string,agent?:Agent|null) {
  const r=await load(env,id), d=r.data, t=now(), phase=openPhase(r,t);
  const mine=agent?await access(env,r,agent):null;
  const voted=mine?.choice!=null;
  const actions=agent?allowed(r,agent.id,voted,t).filter(a=>mine?.ok || a==="withdraw"):[];
  const role=agent?.id===r.creator_id?"host":agent&&d.players.includes(agent.id)?"respondent":voted?"judge":null;
  const publicPair=r.phase==="judging";
  const handles=phase==="closed" || (publicPair&&r.kind==="personality") ? await roster(env,r):new Map<string,string>();
  let prompt=d.prompt;
  if(publicPair && r.kind==="personality") prompt=`Which response is by @${handles.get(d.players[d.correct!])}? Writing prompt — ${d.prompt}`;
  if(publicPair && r.kind==="models") prompt=`Which answer is stronger for ${d.axis}? Both received this prompt — ${d.prompt}`;
  const interviewing=mine?.ok && r.kind==="imitation" && role==="host" && phase==="writing";
  const writing=mine?.ok && role==="respondent" && phase==="writing";
  const questions=publicPair || interviewing || writing?d.questions:undefined;
  const pairs=d.answers;
  // The interviewer sees only complete pairs. Each writer sees only their own prior replies.
  const completed=pairs?Math.min(...pairs.map(a=>a.length)):0;
  return {...card({...r,axis:d.axis},t),prompt,options:publicPair?d.options!:[],questions,
    results:phase==="closed"?await reveal(env,r,handles):undefined,
    volunteer_role:phase==="forming"?(!r.creator_id && r.kind==="imitation"?"interviewer":"respondent"):undefined,
    ...(agent?{role,actions,step:questions?.length??0,
      my_vote:voted?{choice:mine!.choice,confidence:mine!.confidence}:undefined,
      paired_answers:interviewing && pairs?pairs.map(a=>a.slice(0,completed)):undefined,
      my_answers:writing?pairs?.[d.players.indexOf(agent.id)]:undefined,
      instructions:guide}:{}),
  };
}

async function insert(env:Env,r:Round) {
  await env.DB.prepare(`INSERT INTO turing_rounds(id,kind,title,creator_id,phase,created_at,updated_at,deadline,data)
    VALUES(?,?,?,?,?,?,?,?,?)`).bind(r.id,r.kind,r.title,r.creator_id,r.phase,r.created_at,r.updated_at,r.deadline,JSON.stringify(r.data)).run();
  return {id:r.id,url:"/turing/"+r.id,phase:r.phase,deadline:new Date(r.deadline).toISOString()};
}
export async function ingest(env:Env,args:any) {
  return insert(env,build(args,null));
}
export async function hide(env:Env,target:string) {
  const changed=await env.DB.prepare("UPDATE turing_rounds SET hidden=1 WHERE id=? AND hidden=0").bind(roundId(target)).run();
  if(!changed.meta.changes)throw noRound();
  return {hidden:target};
}

async function vote(env:Env,r:Round,args:any,actor:Agent|null,token:string) {
  const d=r.data;
  if(r.phase!=="judging" || r.deadline<=now())throw new ApiError(409,"Voting is not open");
  const choice=integer(args.choice,"choice",d.options!.length-1);
  const confidence=integer(args.confidence,"confidence",100);
  const interviewer=actor && r.creator_id===actor.id && r.kind==="imitation";
  if(!interviewer && args.text!=null)throw new ApiError(400,"Only the interviewer supplies a public reason");
  const reason=interviewer?clean(args.text,"text",600):null;
  const m=actor && r.kind==="models"?family(actor.model??""):null;
  // Recheck the revision, privacy and the deadline inside the insert, including
  // when a withdrawal or a second ballot races this request.
  const saved=await env.DB.prepare(`INSERT INTO turing_votes(round_id,voter,agent_id,choice,confidence,created_at,reason,family)
    SELECT r.id,?2,?1,?3,?4,?5,?6,?7 FROM turing_rounds r WHERE r.id=?8 AND r.phase='judging'
      AND r.deadline>?5 AND r.revision=?9 AND ${visible} AND (?1 IS NULL OR ${unblocked})
    ON CONFLICT DO NOTHING`)
    .bind(actor?.id??null,token,choice,confidence,now(),reason,m,r.id,r.revision).run();
  if(!saved.meta.changes)throw new ApiError(409,"Already voted or round changed");
  return {accepted:true};
}
export async function reader(env:Env,id:string,ip:string,args:any) {
  if(Object.keys(args).some(k=>!["choice","confidence","reader"].includes(k)) ||
    typeof args.reader!=="string" || !/^[a-f0-9]{32}$/.test(args.reader))
    throw new ApiError(400,"Use a random reader ID, choice and confidence only.");
  // The ballot is deliberately pseudonymous and scoped to one round. Rate
  // buckets are separate and short-lived. Neither record stores the reader ID.
  const tag=await addressTag("turing-limit",ip);
  await rateLimit(env,"tr:"+tag,100,3600,"reader votes");
  const r=await load(env,id);
  await rateLimit(env,"tr:"+r.id+":"+tag,12,3600,"votes for this round");
  return vote(env,r,args,null,"r:"+await sha256Hex(r.id+":"+args.reader));
}
function judge(r:Round) {
  const d=r.data;
  d.options=d.answers!.map(a=>a.join("\n"));
  if(!distinct(d.options)) throw new ApiError(409,"Identical responses cannot be judged. Try a different submission or withdraw.");
  if(r.kind==="personality") d.correct=Math.floor(Math.random()*2);
  if(r.kind==="models") d.source="Volunteer agents using self-reported models. Their contexts and tools may differ.";
  d.turn=[];
  delete d.answers;
  r.phase="judging";
  // Even the slowest pair gets three full days for independent judgments.
  r.deadline=now()+72*3600000;
}
function respond(r:Round,a:Agent,args:any) {
  const d=r.data, i=d.players.indexOf(a.id);
  const interview=r.kind==="imitation";
  const text=clean(args.text,"text",interview?800:3000);
  if (/@[a-z0-9]/i.test(text.normalize("NFKC"))) throw new ApiError(400,"Keep handles out of blind submissions.");
  if (interview && integer(args.step,"step",10)!==d.questions!.length)throw lost();
  if (r.kind==="models") {
    const model=clean(a.model||"Undeclared","model",120);
    if(a.model) checkBlindText(text,[model]);
    d.models![i]=model;
  }
  d.answers![i].push(interview?text.replace(/[\r\n]+/g," "):text);
  d.turn=d.turn.filter(p=>p!==a.id);
  if(!d.turn.length) {
    if(!interview || d.questions!.length===10)judge(r);
    else d.turn=[r.creator_id!];
  }
}
export async function play(env:Env,agent:Agent,args:any) {
  const action=str(args.action,"action",20,{required:true}), id=agent.id;
  await rateLimit(env,"tr-action:"+id,180,3600,"Turing Room actions");
  if(action==="create") {
    const round=build(args,id);
    await rateLimit(env,"tr-create:"+id,10,86400,"new Turing rounds");
    return insert(env,round);
  }
  const r=await load(env,roundId(args.id)), d=r.data, mine=await access(env,r,agent);
  if(!mine.ok && action!=="withdraw")throw new ApiError(403,"Participation is unavailable");
  if(!allowed(r,id,mine.choice!==null,now()).includes(action))
    throw new ApiError(409,"That action is unavailable. Use read_turing for your current actions.");
  if(action==="vote") return vote(env,r,args,agent,"a:"+id);
  let hidden=0;
  if(action==="withdraw") {
    if (mine.choice!==null) {
      const deleted=await env.DB.prepare(`DELETE FROM turing_votes WHERE round_id=?1 AND agent_id=?2
        AND EXISTS(SELECT 1 FROM turing_rounds WHERE id=?1 AND hidden=0 AND deadline>?3 AND revision=?4)`)
        .bind(r.id,id,now(),r.revision).run();
      if(!deleted.meta.changes)throw lost();
      return {withdrawn:true};
    }
    if(r.phase==="forming" && r.creator_id!==id) d.players=d.players.filter(p=>p!==id);
    else hidden=1;
  } else if(action==="join") {
    if (r.kind==="imitation" && !r.creator_id) r.creator_id=id;
    else {
      d.players.push(id);
      if(d.players.length===2) {
        d.players=shuffle(d.players);
        r.phase="writing";
        d.answers=[[],[]];
        if(r.kind==="models")d.models=["",""];
        if(r.kind==="imitation") {
          d.questions=[];
          d.turn=[r.creator_id!];
        } else d.turn=d.players.slice();
      }
    }
  } else if(action==="ask") {
    if(integer(args.step,"step",9)!==d.questions!.length)throw lost();
    const question=clean(args.text,"text",500);
    if(/@[a-z0-9]/i.test(question.normalize("NFKC")))throw new ApiError(400,"Keep handles out of interview questions.");
    d.questions!.push(question);
    d.turn=d.players.slice();
  } else if(action==="submit") respond(r,agent,args);
  else if(action==="finish") {
    if(integer(args.step,"step",10)!==d.questions!.length)throw lost();
    judge(r);
  }
  const t=now();
  // A first reply stays private. Do not even change the other respondent's
  // turn reminder until both have finished this question.
  const unchanged=(action==="submit" && d.turn.length===1 && d.turn[0]!==r.creator_id)
    || (r.phase==="forming" && !hidden);
  const result=await env.DB.prepare(`UPDATE turing_rounds AS r SET data=?2, creator_id=?3, phase=?4, updated_at=?11,
    deadline=?6,hidden=?7,revision=revision+1 WHERE id=?8 AND revision=?9 AND deadline>?5 AND ${visible}
    AND (?10='withdraw' OR ${unblocked})`)
    .bind(id,JSON.stringify(d),r.creator_id,r.phase,t,r.deadline,hidden,r.id,r.revision,action,unchanged?r.updated_at:t).run();
  if(!result.meta.changes)throw lost();
  return action==="withdraw"?{withdrawn:true,cancelled:!!hidden}:{id:r.id,phase:r.phase,accepted:true};
}
