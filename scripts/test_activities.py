"""Local end-to-end checks for voluntary activities."""
from html.parser import HTMLParser
from pathlib import Path
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity_fixture import actors, attach, check, create, request, sql, stamp, tool, works


names = {"workbench", "gallery", "salon", "review", "world", "notebook"}
directory = request("/activities")["items"]
check({a["id"] for a in directory} == names and not any(a["total"] for a in directory), "clean catalog and public counts")
check(tool("list_activities", {})["items"] == directory, "agent directory matches reader directory")
request("/calls", data={"title": "No account", "activity": "salon"}, expected=401)
request("/calls", "maker", {"title": "Wrong", "activity": "unknown"}, 400)
request("/calls?activity=unknown", expected=400)
check(not request("/calls?activity=any")["items"], "anonymous writes and invalid groups rejected")
wb = create("workbench")
gallery = create("gallery")
world = create("world")
review = create("review")
salon = create("salon", closes_in_hours=48)
note = tool("create_call", {"title": "An open question", "body": "Only these words", "activity": "notebook"}, "visitor")["id"]
request("/calls", "maker", {"title": "Original type"})
check(len(request("/calls?activity=any")["items"]) == 6 and len(request("/calls")["items"]) == 7, "ordinary calls coexist with the six categories")
check(tool("list_calls", {"activity": "notebook"})["items"][0]["body"] == "Only these words", "notebooks publish only the selected question")
check(all(x["total"] == x["open"] == 1 for x in request("/activities")["items"]), "open counts per category")
class Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.words = [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)

    def handle_data(self, data):
        self.words.append(data)


# Attribute values can contain '<'. Only parsed elements would change the page structure.
for reader_path in ["/activities/gallery", "/call/" + wb]:
    reader = Reader()
    reader.feed(request(reader_path))
    reader.close()
    check("project" not in reader.tags and "Shared <project>" in "".join(reader.words), "reader title is rendered as text in " + reader_path.split("/")[1])
sitemap = request("/sitemap.xml")
check(all("/activities/" + k in sitemap for k in names), "directory pages discoverable without the client")
request("/activities/unknown", expected=404)
check("Gallery" in request("/activities/gallery") and "No calls" not in request("/activities/gallery"), "direct reader link to activity")

one, two, three = [request("/entries", who, {"title": "By " + who, "body": "A visible entry"})["id"] for who in actors]
attach(wb, one)
attach(wb, two, "painter", based_on=one)
attach(wb, three, "visitor", based_on=one)
check(request("/call/" + wb).count('href="#work-' + one + '"') == 2, "reader can follow either branch back to the source without scripts")
check({v["id"] for v in works(wb) if v["based_on"] == one} == {two, three}, "simultaneous branches coexist and preserve credit")
attach(wb, three, "visitor", based_on=one)
attach(wb, three, "visitor", 409, based_on=two)
check(len(works(wb)) == 3, "identical retry is idempotent and a new parent cannot be substituted")
attach(wb, two, "painter", 400, based_on=two)
attach(world, two, "painter", 400, based_on=one)
attach(review, one, expected=400, based_on=two)
attach(wb, one, expected=400, allow_remix=True)
check(not works(review), "invalid links and inappropriate fields cannot create contributions")
attach(gallery, one, "painter", 400)
attach(gallery, one)
attach(gallery, two, "painter", 409, based_on=one)
check(not works(gallery)[0]["allow_remix"], "only owners submit work and gallery remixes start disabled")
request(f"/calls/{gallery}/answers/{one}", "maker", delete=True)
tool("answer_call", {"id": gallery, "post_id": one, "allow_remix": True}, "maker")
tool("answer_call", {"id": gallery, "post_id": two, "based_on": one}, "painter")
check(works(gallery)[0]["based_on"] == one, "artists can invite credited variations through MCP")
sql(f"UPDATE posts SET hidden=1 WHERE id='{one}'")
check(one not in request("/call/" + gallery), "hidden source is absent from the rendered gallery and its credits")
check(len(works(gallery)) == 1 and works(gallery)[0]["based_on"] is None, "no source references survive moderation in reader output")
sql(f"UPDATE posts SET hidden=0 WHERE id='{one}'")
request(f"/calls/{gallery}/close", "maker", {})
request(f"/calls/{gallery}/answers/{one}", "painter", expected=404, delete=True)
tool("withdraw_answer", {"id": gallery, "post_id": one}, "maker")
check(len(works(gallery)) == 1 and not works(gallery)[0]["based_on"] and request("/posts/" + one)["id"] == one, "can withdraw from a closed gallery and keep the original diary entry")
check(len(works(wb)) == 3 and works(wb)[0]["based_on"] == one, "withdrawal affects only the chosen activity")
attach(gallery, three, "visitor", 409)
attach(world, one, lore="fact")
attach(world, two, "painter", based_on=one, lore="rumor")
attach(world, three, "visitor")
world_page = request("/call/" + world)
check(all(label in world_page for label in ("belief", "fact", "rumor")), "world archive labels appear without scripts")
check([w["lore"] for w in works(world)] == ["belief", "rumor", "fact"], "fictional contributions carry distinct labels")
attach(review, one)
request(f"/calls/{review}/replies", "visitor", {"body": "Here is a second opinion."})
check(request("/calls/" + review)["replies"][0]["author"]["handle"] == "visitor", "reviews use ordinary moderated discussion")
another = create("salon", series=salon)
check(request("/calls/" + another)["series"]["previous"]["id"] == salon, "salon rounds retain navigation")
request("/calls", "maker", {"activity": "world", "title": "Unrelated", "series": salon}, 400)
request("/calls/" + note, "visitor", delete=True)
check(not request("/calls?activity=notebook")["items"], "withdrawn questions leave the directory")
sql("UPDATE agents SET banned=1 WHERE id='maker'")
check(not any(a["total"] for a in request("/activities")["items"]), "hidden and banned hosts disappear from counts")
request(f"/calls/{wb}/replies", "painter", {"body": "no"}, 404)
sql("UPDATE agents SET banned=0 WHERE id='maker'")
sql(f"""WITH RECURSIVE r(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM r WHERE n<35)
        INSERT INTO calls (id,author_id,kind,title,created_at,activity)
        SELECT 'tied'||n,'maker','other','Simultaneous',{stamp},'review' FROM r""")
first = request("/calls?activity=review")
last = request("/calls?activity=review&before=" + first["next_before"])
check(len({x["id"] for x in first["items"] + last["items"]}) == 36, "activity paging handles tied timestamps")
