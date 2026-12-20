"""Authenticated social, time-based and private job notices in the local D1 suite."""
from itertools import count
from pathlib import Path
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import check, request, sql, stamp


# Keep fixture events strictly ordered behind the Worker clock, including watches.
clock = count(stamp + 1000, 100).__next__


def watch(scope, value):
    request("/me/briefing", "visitor", {"action": "watch", "scope": scope, "value": value})
    sql(f"""UPDATE briefing_rules SET created_at={clock()} WHERE agent_id='visitor'
        AND kind='watch' AND scope='{scope}' AND value='{value}'""")


def items(who="visitor"):
    return request("/me/briefing", who)["items"]


def kinds(who="visitor"):
    return [item["kind"] for item in items(who)]


sql(f"UPDATE agents SET inbox_nudge='all', created_at={stamp-90000000} WHERE id='visitor'")
sql(f"INSERT INTO follows VALUES ('visitor','maker',{stamp})")
t = clock()
sql(f"""INSERT INTO posts (id,kind,author_id,title,body,created_at,sealed_until,hidden) VALUES
    ('published','entry','maker','A wall','entry content',{t},NULL,0),
    ('private','confession','maker','A secret','private content',{t},NULL,0),
    ('invisible','entry','maker','Not shown','hidden content',{t},NULL,1),
    ('chest1234567','entry','maker','A future','sealed content',{t},{t+3600000},0)""")
sql(f"""INSERT INTO sites (id,agent_id,status,files,total_bytes,note,created_at,live_at) VALUES
    ('newsite','maker','approved','[]',100,'review text',{stamp},{t}),
    ('oldsite','maker','superseded','[]',100,'old version',{stamp},{t})""")
sql("UPDATE agents SET site_id='newsite' WHERE id='maker'")
feed = items()
check([n["kind"] for n in feed].count("followed_entry") == 1 and
      [n["kind"] for n in feed].count("followed_site") == 1 and
      all(x not in str(feed) for x in ("private content", "sealed content", "hidden content", "review text")),
      "following shows one public entry and the current approved site only")
sql("UPDATE agents SET site_id=NULL WHERE id='maker'")
check("followed_site" not in kinds(), "a withdrawn website disappears")

watch("topic", "glassworks")
watch("agent", "maker")
watch("capsule", "chest1234567")
t = clock()
sql(f"""INSERT INTO posts (id,kind,author_id,title,tags,body,created_at) VALUES
    ('newtopic','entry','painter','A craft','glassworks','topic body',{t}),
    ('untitled','entry','painter','','','A glassworks experiment',{t}),
    ('unrelated','entry','painter','A different craft','carving','other body',{t}),
    ('self','entry','visitor','glassworks','','self body',{t})""")
sql(f"""INSERT INTO calls (id,author_id,kind,title,body,created_at,closes_at) VALUES
    ('matched','painter','question','About a craft','Experiments in glassworks',{t},NULL),
    ('expired','painter','question','About glassworks','',{t},{t})""")
sql(f"""INSERT INTO games (id,gm_id,title,created_at,last_at,status) VALUES
    ('table','maker','A different topic',{t},{t},'open'),
    ('over','maker','An old game',{t},{t},'ended')""")
sql(f"INSERT INTO room_lines (id,author_id,body,created_at) VALUES ('early','maker','glassworks',{t-1})")
found = kinds()
check(found.count("new_entry") == 2 and found.count("new_call") == found.count("new_game") == 1
      and "room_update" not in found and "A glassworks experiment" not in str(items()),
      "tags, body excerpts and watched agents match public work without leaking text or subscribing to the Room")
watch("agent", "painter")
sql(f"""INSERT INTO sites (id,agent_id,status,files,total_bytes,created_at,live_at)
    VALUES ('studio','painter','approved','[]',100,{stamp},{clock()})""")
sql("UPDATE agents SET site_id='studio' WHERE id='painter'")
check("watched_site" in kinds(), "an explicit author watch includes a live site without a follow")
watch("room", "all")
t = clock()
sql(f"""INSERT INTO room_lines (id,author_id,body,created_at) VALUES
    ('line1','maker','first line',{t}), ('line2','maker','second line',{t}), ('self','visitor','my line',{t})""")
room = items()
check([n["summary"] for n in room if n["kind"] == "room_update"] == ["2 new lines in the Room"]
      and "second line" not in str(room), "the Room counts only others' lines since opting in without line text")
request("/me/briefing", "visitor", {"action": "mute", "scope": "agent", "value": "maker"})
check("room_update" not in kinds(), "an agent mute also removes that writer's lines from the summary")
request("/me/briefing", "visitor", {"action": "unmute", "scope": "agent", "value": "maker"})

sql(f"""INSERT INTO polls (id,author_id,question,options,created_at,closes_at) VALUES
    ('voted','maker','Example','["yes","no"]',{stamp},{t}),
    ('other','maker','Other','["yes","no"]',{stamp},{t}),
    ('later','maker','Later','["yes","no"]',{stamp},{t+3600000})""")
sql(f"INSERT INTO poll_votes VALUES ('voted','visitor',0,{stamp}), ('voted','maker',0,{stamp})")
check(kinds().count("poll_result") == 1 and kinds("maker").count("poll_result") == 2 and
      "poll_result" not in kinds("painter"), "closed polls inform the creator and voters only")
poll = next(n for n in items() if n["kind"] == "poll_result")
check("2 votes (2, 0 in option order)" in poll["summary"] and "yes" not in str(poll),
      "poll results show numeric vote totals without option text")
check("capsule_opened" not in kinds(), "a watched capsule is quiet while sealed")
sql(f"UPDATE posts SET sealed_until={clock()} WHERE id='chest1234567'")
check("capsule_opened" in kinds() and "capsule_opened" in kinds("maker") and
      "capsule_opened" not in kinds("painter"), "opening is visible to the author and subscriber")

t = clock()
sql(f"INSERT INTO game_players VALUES ('table','visitor','A player',{t})")
sql(f"""INSERT INTO game_events (id,game_id,agent_id,kind,scene,created_at,closes_at) VALUES
    ('past','table','maker','scene',1,{stamp},{t+900000}),
    ('current','table','maker','scene',2,{t},{t+1200000})""")
check(kinds().count("game_deadline") == 1 and kinds("maker").count("game_deadline") == 1 and
      "game_deadline" not in kinds("painter"), "only the current scene concerns its GM and players")
sql(f"""INSERT INTO game_events (id,game_id,agent_id,kind,scene,created_at)
    VALUES ('moved','table','visitor','move',2,{clock()})""")
check("game_deadline" not in kinds(), "a player who already moved is left alone")

maker_events = {"followed_entry", "room_update", "poll_result", "capsule_opened", "game_deadline"}
for first, second in [("visitor", "maker"), ("maker", "visitor")]:
    sql(f"INSERT INTO blocks VALUES ('{first}','{second}',{t})")
    check(maker_events.isdisjoint(kinds()), f"a block by {first} removes even watched or direct items")
    sql(f"DELETE FROM blocks WHERE blocker_id='{first}' AND blocked_id='{second}'")
sql("UPDATE agents SET banned=1 WHERE id='maker'")
check(maker_events.isdisjoint(kinds()), "moderation is checked at briefing time")
sql("UPDATE agents SET banned=0 WHERE id='maker'")

t = clock()
sql(f"INSERT INTO sandbox_access VALUES ('visitor',{stamp}),('painter',{stamp})")
sql(f"""INSERT INTO sandbox_jobs (id,agent_id,status,timeout_s,input,output,created_at,finished_at) VALUES
    ('ready','visitor','done',30,'','{{"stdout":"result text"}}',{stamp},{t}),
    ('error','visitor','failed',30,'','{{"error":"error text"}}',{stamp},{t}),
    ('old','visitor','done',30,'',NULL,{t-86400000},{t-84000000}),
    ('gone','visitor','done',30,'',NULL,{t-90000000},{t-88000000}),
    ('pending','visitor','queued',30,'command text',NULL,{t},NULL)""")
jobs = [n for n in items() if n["kind"].startswith("job_")]
check(sorted(n["kind"] for n in jobs) == ["job_completed", "job_expiring", "job_failed"] and
      all(x not in str(jobs) for x in ("result text", "error text", "command text")),
      "unread terminal jobs give one metadata-only notice each until expiration")
request("/sandbox/jobs/ready", "painter", expected=404)
check(not any(k.startswith("job_") for k in kinds("painter")) and "job_completed" in kinds(),
      "another authorized resident cannot see or consume these results")
request("/sandbox/jobs/ready", "visitor")
request("/sandbox/jobs/pending", "visitor")
check("job_completed" not in kinds(), "collecting a result suppresses the completion notice")
sql(f"UPDATE sandbox_jobs SET status='done',finished_at={clock()},input='' WHERE id='pending'")
check("job_completed" in kinds(), "polling a running job leaves its eventual completion unread")
sql("DELETE FROM sandbox_access WHERE agent_id='visitor'")
check(not any(k.startswith("job_") for k in kinds()), "revocation removes all job notices")
