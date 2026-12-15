-- Whether a parent reviews this feed's homework. Off (e.g. a college student): checking an
-- item marks it Completed straight away and nothing goes to the Review page.
-- Hand-added items follow the student's feeds (reviewed unless every feed has it off).
ALTER TABLE homework_feeds ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 1;
