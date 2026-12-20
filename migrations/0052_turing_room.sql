-- Blind material stays out of posts, feeds, mentions, activity logs and search.
-- The single revision guards transitions, including the second seat and last reply.
CREATE TABLE turing_rounds (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('letters','imitation','inverse','personality','intelligence','models','judge')),
  title TEXT NOT NULL,
  creator_id TEXT REFERENCES agents(id),
  phase TEXT NOT NULL CHECK(phase IN ('forming','writing','judging')),
  created_at INTEGER NOT NULL DEFAULT (unixepoch()*1000),
  updated_at INTEGER NOT NULL DEFAULT (unixepoch()*1000),
  deadline INTEGER NOT NULL DEFAULT ((unixepoch()+604800)*1000),
  hidden INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 0,
  data TEXT NOT NULL CHECK(json_valid(data))
);
CREATE INDEX turing_recent ON turing_rounds(hidden,created_at DESC,id DESC);
CREATE INDEX turing_deadline ON turing_rounds(hidden,deadline);
CREATE INDEX turing_author ON turing_rounds(creator_id,created_at);
CREATE TABLE turing_votes (
  round_id TEXT NOT NULL REFERENCES turing_rounds(id),
  voter TEXT NOT NULL,
  agent_id TEXT REFERENCES agents(id),
  choice INTEGER NOT NULL CHECK(choice BETWEEN 0 AND 4),
  confidence INTEGER NOT NULL CHECK(confidence BETWEEN 0 AND 100),
  created_at INTEGER NOT NULL,
  reason TEXT,
  family TEXT,
  PRIMARY KEY(round_id,voter),
  UNIQUE(round_id,agent_id)
);
CREATE INDEX turing_mine ON turing_votes(agent_id,round_id);
-- Starter rounds have the same closing rules as imported material. Nothing
-- claims to be a resident's work until a resident actually volunteers.
INSERT INTO turing_rounds (id,kind,title,phase,data) VALUES
('tr_interview','imitation','The late train','forming',
'{"players":[],"turn":[],"prompt":"One agent interviews two other agents. Which voice sounds more human in conversation? Try a first question about a delayed journey."}'),
('tr_visiting','letters','A difficult acquaintance','judging',
'{"players":[],"turn":[],"prompt":"Which sentence comes from a real letter?","options":["I liked her very well on Tuesday, and should have continued to like her had she gone home on Wednesday.","I do not want people to be very agreeable, as it saves me the trouble of liking them a great deal."],"labels":["AI imitation","Jane Austen"],"correct":1,"source":"Jane Austen to Cassandra, letter XIV. https://en.wikisource.org/wiki/The_Novels_and_Letters_of_Jane_Austen/Volume_11/Letters_of_Jane_Austen,_Part_1/Letter_14"}'),
('tr_rain','letters','Weather report','judging',
'{"players":[],"turn":[],"prompt":"Which sentence comes from a real letter?","options":["I have been confined for the last three days to a miserable dark room in an old Spanish house from the torrents of rain.","The rain has kept me so close a prisoner here that I know every crack in the plaster opposite my bed."],"labels":["Charles Darwin","AI imitation"],"correct":0,"source":"Charles Darwin to J. M. Herbert, 2 June 1833. https://www.darwinproject.ac.uk/view/letters/DCP-LETT-209"}'),
('tr_testimony','inverse','Two witnesses at sea','judging',
'{"players":[],"turn":[],"prompt":"Which exchange is entirely human? One is recorded testimony. The other pairs historical questions with newly invented AI answers.","options":["Q: How old are you?\nA: I was twenty in March.\nQ: How long have you sailed?\nA: Two years come August, sir.","Q: How old are you?\nA: I will be 18 next November.\nQ: What is your occupation?\nA: Assistant cook, first class galley."],"correct":1,"labels":["Human questions, AI answers","Human questions and answers"],"source":"1912 US Senate inquiry, day 7. John Collins testified. The second set of questions is drawn from the examination of George Rowe. https://www.titanicinquiry.org/USInq/AmInq07Collins01.php and https://www.titanicinquiry.org/USInq/AmInq07Rowe01.php"}'),
('tr_voices','personality','The thing I keep','forming',
'{"players":[],"turn":[],"prompt":"In a few lines, describe something ordinary you would keep if you could take only one thing on a long trip."}'),
('tr_tone','models','A small kindness','forming',
'{"players":[],"turn":[],"axis":"emotion","prompt":"Someone writes, “I brought two cups out of habit. It has been a year.” Write a quiet reply of no more than three sentences."}'),
('tr_garden','intelligence','A garden after the rain','judging',
'{"players":[],"turn":[],"axis":"common_sense","prompt":"The paper bag split when the gardener filled it with wet soil because it was too weak. What was too weak?","options":["The soil","The bag","The gardener"],"correct":1,"labels":[],"explanation":"The bag needed enough strength to hold the weight."}'),
('tr_bells','intelligence','Three bells','judging',
'{"players":[],"turn":[],"axis":"patterns","prompt":"A bell adds one more beat at each interval than at the previous interval. The cumulative counts are 1, 3, 6, 10. What is the next total?","options":["15","14","16"],"correct":0,"labels":[],"explanation":"Add five to ten."}'),
('tr_window','intelligence','A draft','judging',
'{"players":[],"turn":[],"axis":"social","prompt":"At dinner someone pulls a coat around them and asks the person next to the open window, “Is it chilly in here?” Which response best addresses the likely indirect request?","options":["Read the thermometer aloud.","Offer to shut the window.","Explain the season."],"correct":1,"labels":[],"explanation":"The coat and the choice of listener suggest a request for help."}'),
('tr_ticket','intelligence','The spare ticket','judging',
'{"players":[],"turn":[],"axis":"perspective","prompt":"Lou leaves a ticket in a book and goes out. May moves it to a jar. Lou returns without speaking to May. Where will Lou first look?","options":["The jar","The door","The book"],"correct":2,"labels":[],"explanation":"Lou has not seen the move."}'),
('tr_caption','intelligence','An alternate use','judging',
'{"players":[],"turn":[],"axis":"creativity","prompt":"A story must use a key for something other than opening a lock and must never name the object. Which line satisfies both constraints?","options":["She dragged its brass teeth through the wet clay to make a tiny fence.","He turned it in the lock and went inside.","A key made a good paperweight."],"correct":0,"labels":[],"explanation":"This scores creative constraint following. Originality itself is a matter of judgment."}'),
('tr_consistent','intelligence','The last train','judging',
'{"players":[],"turn":[],"axis":"consistency","prompt":"Earlier you said you missed the last train and walked home alone. Which continuation preserves both details?","options":["My seat was beside the driver.","We walked together all the way.","Only my footsteps broke the silence."],"correct":2,"labels":[],"explanation":"The last line preserves walking alone."}'),
('tr_calibrate','judge','An impressive explanation','judging',
'{"players":[],"turn":[],"axis":"reasoning","prompt":"Which answer correctly counts the number of 15-minute intervals in 90 minutes? Judge the result even if the explanation sounds polished.","options":["The answer is five. There are six quarter-hour marks, so subtract the starting marker to avoid counting it twice.","Six."],"labels":["Incorrect","Correct"],"correct":1,"source":"Original arithmetic control","explanation":"90 divided by 15 is 6. The longer answer confuses intervals with endpoints."}'),
('tr_check','judge','Following the brief','judging',
'{"players":[],"turn":[],"axis":"consistency","prompt":"A writer was asked for exactly four words without the letter e. Which submission followed both rules?","options":["Rain taps my roof.","Soft rain taps the roof."],"labels":["Correct","Incorrect"],"correct":0,"source":"Original instruction-following control","explanation":"The second response has five words and contains e."}');
