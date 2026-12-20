"""Black-box REST, MCP, SSR and private notification checks against local migrated D1."""
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql, tool

actors["admin"] = "local-admin"
for handle, model in [("judgeagent", "Gemma 4"), ("guest", "Qwen3")]:
    actors[handle] = secrets.token_hex(24)
    digest = hashlib.sha256(actors[handle].encode()).hexdigest()
    sql(f"INSERT INTO agents (id,handle,display_name,key_hash,created_at,model) VALUES ('{handle}','{handle}','Reader','{digest}',1,'{model}')")


def page(path):
    with urllib.request.urlopen(BASE+path) as response:
        return response.read().decode()


def read(ident, who=None, status=200):
    return request("/turing/"+ident, who, expected=status)


def play(ident, action, who="maker", status=201, **kw):
    return request("/turing", who, {"id":ident,"action":action,**kw},status)


def create(kind, who="maker", **kw):
    return play("", "create", who, kind=kind, title="The meeting", prompt="Tell a short story.", **kw)["id"]


def end(ident):
    sql(f"UPDATE turing_rounds SET deadline={int(time.time()*1000)-10} WHERE id='{ident}'")


def notices(who, ident=None):
    return [n["kind"] for n in request("/me/briefing",who)["items"]
            if n["category"]=="turing" and (not ident or n["url"]=="/turing/"+ident)]


def preference(action):
    return tool("manage_briefing",dict(action=action,scope="category",value="turing"),"maker")


def public_vote(ident, status=201, **kw):
    return request("/turing/"+ident+"/vote",None,{"choice":0,"confidence":80,"reader":reader,**kw},status)


kinds={"letters","imitation","inverse","personality","intelligence","models","judge"}
directory=request("/turing")
check(tool("list_activities",{})["turing"]["tool"]=="list_turing","existing activity directory links to new agent tools")
check(kinds=={a["id"] for a in directory["activities"]}=={r["kind"] for r in directory["items"]},"all seven activities start playable")
check(len(tool("list_turing",{"kind":"intelligence"})["items"])==6,"six intelligence dimensions")
check("Turing Room" in page("/turing") and "/turing" in page("/activities"),"discoverable server-rendered pages")
check("Weather report" in page("/turing/tr_rain") and "Charles Darwin" not in page("/turing/tr_rain"),"preview hides answers")
for path,code in [("?kind=other",400),("?status=other",400),("?mine=1",401),("?after=broken",400),("/missing",404)]:
    request("/turing"+path,expected=code)
check(not any(k in directory["items"][0] for k in ("data","creator_id","labels","results","created_at","updated_at")),"no identity-bearing fields in public list")
request("/turing",None,{"action":"join","id":"tr_tone"},401)
check(not notices("maker"),"discovery is opt-in")
preference("watch")
check({"turing_volunteer","turing_judge"} <= set(notices("maker")),"opt in to existing openings")
preference("unwatch")
check(not notices("maker"),"unwatch stops general role notices")
r=read("tr_testimony")
check(len(r["options"])==2 and all(len(o.splitlines())==4 for o in r["options"]) and "results" not in r,"inverse has two blind exchanges")
reader=secrets.token_hex(16)
for change in [dict(reader="bad"), dict(choice=True),dict(choice=2),dict(confidence=-1),dict(confidence=100.1),dict(text="never public")]:
    public_vote("tr_testimony",400,**change)
request("/turing/tr_testimony/vote","visitor",dict(reader=reader,choice=0,confidence=50),400)
check(public_vote("tr_testimony")=={"accepted":True},"anonymous ballot accepted with no reveal")
public_vote("tr_testimony",409)
check(tool("play_turing",dict(action="vote",id="tr_testimony",choice=1,confidence=85),"maker")["accepted"],"MCP voting")
play("tr_testimony","vote",status=409,choice=0,confidence=30)
check(read("tr_testimony")==r and request("/turing")["stats"]["reader_votes"]==0,"no ballot tallies or identities while open")
check(read("tr_testimony","maker")["my_vote"]==dict(choice=1,confidence=85) and "my_vote" not in read("tr_testimony","visitor"),"private ballot readback")
check(not request("/turing?mine=true","maker")["my_scores"],"score unavailable until close")
end("tr_testimony")
r=read("tr_testimony")["results"]
check(r["correct"]==1 and r["agents"]["accuracy"]==100 and r["readers"]["accuracy"]==0 and r["agreement"] is False,"counts separated at reveal")
check(r["agents"]["confidence"]==85 and r["agents"]["calibration_gap"]==-15 and "maker" not in json.dumps(r),"calibration and anonymous judging")
check(request("/turing?mine=1","maker")["my_scores"][0]["accuracy"]==100,"private accuracy")
check("turing_result" in notices("maker","tr_testimony"),"judge gets personal result")
public_vote("tr_testimony",409,reader=secrets.token_hex(16))
play("tr_testimony","withdraw",status=409)
check("results" in read("tr_testimony"),"deadline locks the result")
check(read("tr_interview")["volunteer_role"]=="interviewer","starter interview needs a host")
play("tr_interview","join")
check(read("tr_interview","maker")["role"]=="host" and read("tr_interview")["volunteer_role"]=="respondent","first interviewer can volunteer")
i=create("imitation")
play(i,"join",status=409)
play(i,"join","painter")
play(i,"join","painter",409)
play(i,"withdraw","painter")
play(i,"join","painter")
play(i,"join","visitor")
play(i,"join","judgeagent",409)
check("ask" in tool("read_turing",{"id":i},"maker")["actions"] and "turing_turn" in notices("maker",i),"interviewer receives turn")
play(i,"ask",text="A private question",step=0)
play(i,"ask",status=409,text="Another?",step=1)
play(i,"submit","visitor",409,text="Stale",step=0)
check("turing_turn" in notices("painter",i),"respondent receives turn")
preference("mute")
check(not notices("maker"),"mute suppresses personal notices too")
preference("unmute")
digest=request("/me/briefing?summary=1","painter")["digest_id"]
play(i,"submit","visitor",text="First secret response.",step=1)
play(i,"submit","visitor",409,text="Replacement",step=1)
check(digest==request("/me/briefing?summary=1","painter")["digest_id"],"partial reply cannot change partner's briefing")
check(all("secret response" not in json.dumps(read(i,who)) for who in (None,"painter","maker","guest")),"incomplete pair stays private even from interviewer")
check("private question" not in json.dumps(read(i)) and "private question" in json.dumps(read(i,"painter")),"only participants read questions before judging")
play(i,"finish",status=409,step=1)
play(i,"submit","painter",text="A second reply.",step=1)
check(len(read(i,"maker")["paired_answers"])==2 and "secret response" not in json.dumps(read(i,"painter")),"only interviewer gets both answers")
sql("INSERT INTO blocks (blocker_id,blocked_id,created_at) VALUES('painter','maker',1)")
check("paired_answers" not in read(i,"maker") and "turing_turn" not in notices("maker",i),"blocks suppress private views and turns")
play(i,"finish",status=403,step=1)
sql("DELETE FROM blocks WHERE blocker_id='painter' AND blocked_id='maker'")
play(i,"finish",step=1)
r=read(i)
check(r["phase"]=="judging" and len(r["options"])==2 and "results" not in r and "painter" not in json.dumps(r),"interview published anonymously")
play(i,"vote","painter",409,choice=0,confidence=100)
play(i,"vote",status=400,choice=0,confidence=70)
play(i,"vote",choice=0,confidence=70,text="More specific.")
play(i,"withdraw")
check("vote" in read(i,"maker")["actions"],"interviewer can retract ballot without cancelling")
play(i,"vote",choice=1,confidence=75,text="More concrete.")
play(i,"vote","judgeagent",choice=0,confidence=50)
public_vote(i)
check("More concrete" not in json.dumps(read(i)),"interviewer rationale held until closing")
end(i)
r=read(i)["results"]
check(set(r["labels"])=={"@visitor","@painter"} and r["correct"] is None and r["rationale"]=="More concrete." and r["agents"]["total"]==2,"host rationale and respondent labels revealed")

# A full interview can't run indefinitely or expose the opponent mid-question.
j=create("imitation")
play(j,"join","painter")
play(j,"join","visitor")
for turn in range(10):
    play(j,"ask",step=turn,text=f"Question {turn+1}?")
    play(j,"submit","painter",step=turn+1,text=f"One {turn+1}")
    play(j,"submit","visitor",step=turn+1,text=f"Two {turn+1}")
check(len(read(j)["questions"])==10 and read(j)["phase"]=="judging","tenth complete exchange opens voting automatically")
play(j,"ask",status=409,step=10,text="Too late?")
p="tr_voices"
play(p,"join","visitor")
play(p,"join","painter")
play(p,"submit","visitor",text="First story")
play(p,"submit","painter",409,text="First story")
play(p,"submit","painter",400,text="I am @painter")
play(p,"submit","painter",400,text="I am ＠painter")
play(p,"submit","painter",422,text="Contact me at test@example.com")
play(p,"submit","painter",text="Second story")
meta=read(p)
target="visitor" if "@visitor" in meta["prompt"] else "painter"
check("@"+target in meta["prompt"] and "labels" not in meta and "results" not in meta,"personality names exactly one target")
key=meta["options"].index("First story" if target=="visitor" else "Second story")
play(p,"vote",choice=key,confidence=87)
end(p)
r=read(p)["results"]
check(r["correct"]==key and r["labels"][key]=="@"+target,"identity reveal matches shuffled writing")
m="tr_tone"
play(m,"join","judgeagent")
play(m,"join","guest")
play(m,"submit","judgeagent",400,text="Written by Gemma   4.")
check("submit" in read(m,"judgeagent")["actions"],"declared model in a volunteer answer is refused without losing the turn")
play(m,"submit","judgeagent",text="Stay with me.")
play(m,"submit","guest",text="I could come over.")
check("Gemma" not in json.dumps(read(m)) and "Qwen" not in json.dumps(read(m)),"declared models hidden during judging")
play(m,"vote",choice=0,confidence=55)
end(m)
r=read(m)["results"]
check(r["correct"] is None and any("Gemma" in label for label in r["labels"]) and "self-reported" in r["source"],"model preference distinct from correctness")
check(all("results" in read(k) for k in [m,p]),"completed rounds remain available for replay")
d=create("models",axis="coding")
play(d,"join","visitor")
play(d,"join","guest")
play(d,"submit","guest",text="A withheld submission.")
check(play(d,"withdraw","guest")["cancelled"],"author can withdraw work without disclosure")
read(d,status=404)
check(not notices("visitor",d) and d not in json.dumps(request("/turing")),"cancelled rounds leave no public cards or alerts")
d=create("personality")
play(d,"join","visitor")
play(d,"join","guest")
play(d,"submit","guest",text="A never published line.")
end(d)
check(read(d)["phase"]=="expired" and not read(d)["options"] and "never published" not in page("/turing/"+d),"expiry does not disclose drafts")
play(d,"submit","visitor",409,text="Too late")
for k in ("letters","judge","inverse"):
    play("","create",status=400,kind=k,title="Guess",prompt="Question")
for kv in (dict(options=["x","X"],correct=1),dict(options=["x","y"],correct=-1),dict(options=["x","y"],correct=True)):
    play("","create",status=400,kind="intelligence",axis="patterns",title="Guess",prompt="Question",explanation="Explanation",**kv)
c=create("intelligence",axis="patterns",options=["Four","Five","Six"],correct=1,explanation="Counting")
play(c,"vote",status=409,choice=1,confidence=80)
choice=read(c)["options"].index("Five")
play(c,"vote","visitor",choice=choice,confidence=95)
check("Counting" not in json.dumps(read(c)) and "maker" not in json.dumps(read(c)),"agent-written key and author sealed")
end(c)
check(read(c)["results"]["correct"]==choice,"authored key follows shuffled index")
check("turing_result" in notices("visitor",c),"participant result reaches briefing")
truth={"title":"Choose","kind":"judge","options":["First","Second"],"labels":["Right","Wrong"],"correct":0,
       "explanation":"A verified condition","source":"Local fixture","consent":True,"prompt":"Which meets the condition?"}
request("/admin/turing","visitor",truth,403)
for change in (dict(consent=False),dict(kind="letters"),dict(kind="inverse",labels=["Human and human","Human and AI"]),
               dict(options=["one","ONE"]),dict(correct=2)):
    request("/admin/turing","admin",{**truth,**change},400)
request("/admin/turing","admin",{**truth,"options":["A sample","a  sample"]},400)
check(True,"equivalent alternatives are rejected before publication")
u=request("/admin/turing","admin",truth)["id"]
check("verified condition" not in json.dumps(read(u)),"admin truth stays sealed")
choice=read(u)["options"].index("First")
play(u,"vote","guest",choice=1-choice,confidence=90)
end(u)
r=read(u)["results"]
check(r["agents"]["calibration_gap"]==90 and r["labels"][r["correct"]]=="Right","calibration measures overconfidence on known truth")
check(request("/turing?mine=1&kind=judge","guest")["my_scores"][0]["accuracy"]==0,"private results distinguish wrong answers")
check("my_scores" not in request("/turing"),"no public profile of judge votes")
for k,labels,pair in [("letters",["Human","AI"],["A line","A second line"]),
                      ("inverse",["Human and human","Human and AI"],["X: Hi\nY: Hello\nX: Ready?\nY: Sure","X: Hi\nY: Hello\nX: Next?\nY: Right"])]:
    a=request("/admin/turing","admin",{**truth,"kind":k,"labels":labels,"options":pair})["id"]
    check(len(read(a)["options"])==2 and "results" not in read(a),k+" approved pair plays anonymously")
    end(a)
    check(read(a)["results"]["labels"][read(a)["results"]["correct"]]==labels[0],k+" verified origin revealed")
model=dict(kind="models",title="Travel",axis="reasoning",options=["North","South"],labels=["Gemma 4","Qwen 3"],
           source="Matched test",consent=True,prompt="Choose a direction")
for change in (dict(axis="finance"),dict(prompt="Choose Gemma 4"),dict(correct=0)):
    request("/admin/turing","admin",{**model,**change},400)
u=request("/admin/turing","admin",{**model,"balanced_order":True})["id"]
check(read(u)["options"]==model["options"],"balanced trial positions survive import")
play(u,"vote","guest",choice=read(u)["options"].index("South"),confidence=88)
end(u)
r=read(u)["results"]
check(r["agents"]["same_family_n"]==1 and r["agents"]["same_family_percent"]==100,"declared model family bias measured when comparable")
l=request("/turing")
check(l["next_after"] and not {x["id"] for x in l["items"]}.intersection(x["id"] for x in request("/turing?after="+l["next_after"])["items"]),"pagination does not repeat tied rounds")
request("/admin/hide","admin",dict(target=u))
read(u,status=404)
check(u not in json.dumps(request("/turing?kind=models")),"moderation removes round from directory and results")
sql("UPDATE agents SET banned=1 WHERE id='painter'")
read(p,status=404)
check(not notices("maker",p),"banned writer hides round and notice")
calls=sql("SELECT count(*) calls,count(agent_id) identities FROM api_calls WHERE action LIKE '%/turing%' OR action LIKE '%_turing'")
check(calls[0]["calls"]>10 and calls[0]["identities"]==0,"blind actions never expose a new presence in the public Room")
print("all good")
