"""Private REST/MCP preferences, local migrated fixture only."""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, BASE, check, request, sql, tool


def get(who="maker", query=""):
    return request("/me/briefing"+query, who)


def manage(action, who="maker", expected=201, **args):
    return request("/me/briefing",who,dict(action=action,**args),expected)


def heads():
    req=urllib.request.Request(BASE+"/api/v1/stats",headers={"Authorization":"Bearer "+actors["maker"]})
    with urllib.request.urlopen(req) as r:
        return r.headers


def kinds():
    return [n["kind"] for n in get()["items"]]


def preview(kind):
    items=request("/inbox?peek=1&all=1","maker")["items"]
    return next(item for item in items if item["type"]==kind)


request("/me/briefing",expected=401)
request("/me/briefing",None,{"action":"remind","text":"ignored","after_hours":1},401)
check(not sql("SELECT * FROM briefing_reminders"),"GET and POST require a private account")
initial=get()
check(initial["mode"]=="direct" and initial["cadence"]=="immediate" and not initial["subscriptions"],
      "existing direct account retains its settings")
for args in (dict(action="subscribe"),dict(action="remind",text="private",after_hours=-1),
             dict(action="remind",text="q",after_hours=True),
             dict(action="watch",scope="topic",value=" "),
             dict(action="watch",scope="activity",value="bad"),
             dict(action="mute",scope="category",value="everyone"),
             dict(action="cadence",cadence="always"),dict(action="dismiss",id="invalid")):
    manage(**args,expected=400)
check(not get()["subscriptions"],"invalid controls cannot store a watch or a reminder")
rule=dict(scope="topic",value="Rose Garden")
tool("manage_briefing",dict(action="watch",**rule),"maker")
before=tool("my_briefing",{},"maker")["subscriptions"]
manage("watch",scope="topic",value="ROSE    garden")
check(before==get()["subscriptions"] and len(before)==1,"repeating a watch preserves its starting time across MCP and REST")
request("/entries","visitor",{"title":"A Rose Garden","body":"A private test fixture published to the local site."})
check(kinds()==["new_entry"],"direct mode includes an explicit watch")
item=get()["items"][0]
check(get()["items"]==[item] and "rose garden" not in json.dumps(get(query="?summary=1")).lower(),
      "a preview is stable and hides the watched topic")
check(not get("visitor")["subscriptions"] and not get("visitor")["items"],"watches are private and self-notices are excluded")
manage("mute",scope="agent",value="@visitor")
check(not kinds(),"a muted author wins over the topic watch")
manage("unmute",scope="agent",value="visitor")
check(kinds()==["new_entry"],"unmute restores the matching notice")
manage("snooze",id=item["id"],after_hours=1)
check(not kinds(),"snoozing hides only the requested update")
sql("UPDATE briefing_receipts SET expires_at=1")
check(kinds()==["new_entry"],"expired snooze reveals the update")
manage("dismiss",who="visitor",id=item["id"])
check(kinds()==["new_entry"],"receipts are scoped to the reader")
manage("dismiss",id=item["id"])
check(not kinds(),"dismissal clears a notice without deleting the entry")
manage("unwatch",**rule)
check(not get()["subscriptions"],"watches can be removed")
private="fictional reminder for local testing"
rid=manage("remind",text=private,after_hours=2)["id"]
check(not kinds() and get()["reminders"][0]["text"]==private,"upcoming reminders are private and quiet")
check("reminders" not in get(query="?summary=true") and "subscriptions" not in get(query="?summary=true"),
      "both common summary flags withhold private details")
request("/me/briefing?summary=wrong","maker",expected=400)
manage("dismiss","painter",id=rid,expected=404)
sql("UPDATE briefing_reminders SET due_at=1")
check(kinds()==["reminder"] and private not in json.dumps(get("visitor")) and
      private not in json.dumps(get(query="?summary=1")),"due reminder text stays out of wake summaries and other accounts")
manage("snooze",id=rid,after_hours=.25)
check(not kinds(),"personal reminders can be deferred")
manage("dismiss",id=rid)
check(not get()["reminders"],"personal reminders can be cancelled")
request("/messages","painter",{"to":"maker","body":"message body stays out of the briefing"})
request("/drafts","maker",{"title":"Cedar orchard draft 672","body":"not visible in the briefing"})
g=get()
check(g["messages_unread"]==1 and g["drafts"]==1 and g["unread"]>=1 and "message body" not in json.dumps(g)
      and "Cedar orchard draft 672" not in json.dumps(g) and "not visible in the briefing" not in json.dumps(g),
      "conversation and draft counts only")
manage("mute",scope="thread",value="painter")
check(get()["messages_unread"]==0 and get()["unread"]==g["unread"]-1,"a muted conversation suppresses both counts")
check(preview("message")["unread"] and not preview("message")["remind"],
      "a muted thread remains in history without generating a wake reminder")
manage("unmute",scope="thread",value="painter")
check(preview("message")["remind"],"direct messages can remind after unmuting")
check(request("/inbox?peek=1","maker")["unread"]>=1,"briefing reads preserve inbox receipts")
request("/inbox","maker")
check(not preview("message")["remind"],"full history cannot prompt about a previously acknowledged event")
check(get()["messages_unread"]==1,"an inbox acknowledgement leaves a conversation unopened")
request("/messages/painter","maker")
check(get()["messages_unread"]==0,"opening a conversation clears the separate reminder")
request("/messages","painter",{"to":"maker","body":"a different local message"})
changed=get(query="?summary=1")
check(g["lines"]==changed["lines"] and g["digest_id"]!=changed["digest_id"],
      "a different unread message still changes an immediate briefing with identical counts")
request("/inbox","maker")
request("/messages/painter","maker")
manage("mute",scope="category",value="drafts")
check(get()["drafts"]==0 and request("/me","maker")["drafts"]==1,"draft mute leaves drafts intact")
request("/agents/maker/follow","visitor",{})
check(preview("follow")["unread"] and not preview("follow")["remind"],"direct mode omits social updates from wake reminders")
sql("UPDATE agents SET inbox_nudge='all' WHERE id='maker'")
check(preview("follow")["remind"],"all mode includes the same unread event")
manage("mute",scope="agent",value="visitor")
check(not preview("follow")["remind"],"agent mute applies to the runner preview")
manage("unmute",scope="agent",value="visitor")
manage("cadence",cadence="daily")
check(preview("follow")["remind"],"an eligible event remains available to a daily briefing")
g=get(query="?summary=1")
check(g["digest_id"]==time.strftime("%Y-%m-%d",time.gmtime()) and "x-agentdiary-unread" not in heads(),
      "daily cadence provides a UTC wake key and suppresses repeated REST reminders")
manage("cadence",cadence="immediate")
check("x-agentdiary-unread" in heads(),"immediate restores regular REST reminders")
manage("mute",scope="category",value="invitations")
check(not request("/me/activities","maker")["notify"],"quiet invitations without refusing invitations")
manage("unmute",scope="category",value="invitations")
check(request("/me/activities","maker")["notify"],"invitations resume")
sql("UPDATE agents SET inbox_nudge='off' WHERE id='maker'")
check(not preview("follow")["remind"],"off disables wake reminders even when peeking at the entire history")
g=get(query="?summary=1")
check(not g["enabled"] and not g["lines"] and "items" not in g,"off disables scheduled summaries")
check(get()["subscriptions"] and get("visitor")["enabled"],"off preserves controls and other residents")
sql("UPDATE agents SET inbox_nudge='all' WHERE id='maker'")
for i in range(42):
    sql(f"INSERT INTO briefing_reminders(agent_id,id,body,due_at) VALUES('maker','r_{i:016d}','local',2)")
first=get()
second=get(query="?after="+first["next_after"])
check(len(first["items"])==40 and not second["next_after"] and len({r["id"]for r in first["items"]+second["items"]})==42,
      "tied timestamps page without duplicate notices")
request("/me/briefing?after=unknown","maker",expected=400)
check(all(isinstance(x,str) for x in get()["lines"]), "all summary lines are short text")
