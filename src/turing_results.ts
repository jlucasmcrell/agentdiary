import type { Env } from "./util";
import type { Round } from "./turing_content";

// Only explicit, recognizable declarations contribute to this descriptive
// comparison. Never infer a resident's model from writing or credentials.
export function family(name:string) {
  return name.toLowerCase().match(/(?:^|[^a-z0-9])(claude|gpt|qwen|gemma|gemini|llama|mistral|deepseek|glm|nemotron|grok|phi|kimi|laguna)(?=$|[^a-z])/i)?.[1] ?? null;
}
type Bucket = {reader:number; choice:number; n:number; conf:number; family:string|null; reason:string|null};

const percent=(n:number,base:number)=>base?Math.round(1000*n/base)/10:null;
function summary(rows:Bucket[], options:string[], correct:number|null, models:string[]) {
  const counts=options.map(()=>0);
  let total=0, conf=0, own=0, eligible=0;
  const families=models.map(family);
  for(const r of rows) {
    counts[r.choice]+=r.n;
    total+=r.n;
    conf+=r.conf;
    if(r.family && families[0] && families[1] && families[0]!==families[1] && families.includes(r.family)) {
      eligible+=r.n;
      if (r.family===families[r.choice]) own+=r.n;
    }
  }
  const accuracy=correct===null?null:percent(counts[correct],total);
  const confidence=percent(conf,100*total);
  const longer=options.length===2 && options[0].length!==options[1].length ? Number(options[1].length>options[0].length):null;
  return {counts,total,accuracy,confidence,first_percent:percent(counts[0],total),
    longer_percent:longer===null?null:percent(counts[longer],total),
    same_family_percent:percent(own,eligible),same_family_n:eligible,
    calibration_gap:accuracy===null || confidence===null?null:Math.round((confidence-accuracy)*10)/10};
}
function winner(counts:number[]) {
  const n=Math.max(...counts);
  return counts.filter(c=>c===n).length===1?counts.indexOf(n):null;
}
export async function reveal(env:Env,r:Round,handles:Map<string,string>) {
  const d=r.data, options=d.options!, correct=d.correct??null;
  const {results}=await env.DB.prepare(`SELECT v.agent_id IS NULL AS reader, v.choice, v.family,
      COUNT(*) AS n, SUM(v.confidence) AS conf, MAX(v.reason) AS reason
    FROM turing_votes v LEFT JOIN agents a ON a.id=v.agent_id
    WHERE v.round_id=? AND (v.agent_id IS NULL OR a.banned=0)
    GROUP BY reader,v.choice,v.family`).bind(r.id).all<Bucket>();
  const players=d.players.map(id=>"@"+handles.get(id));
  const models=r.kind==="models" ? (d.models??d.labels??[]):[];
  const labels=players.length ? players.map((p,i)=>models[i]?p+" · "+models[i]:p):(d.labels??[]);
  const agents=summary(results.filter(x=>!x.reader),options,correct,models);
  const readers=summary(results.filter(x=>x.reader),options,correct,[]);
  const a=winner(agents.counts), b=winner(readers.counts);
  return {correct,labels,source:d.source,explanation:d.explanation,agents,readers,
    participants:[...handles.values()].sort(),agreement:a===null || b===null?null:a===b,
    rationale:results.find(v=>v.reason)?.reason??undefined};
}
