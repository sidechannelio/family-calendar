-- A new feed lists past assignments without saying which were turned in. Those due before
-- this local date (the day the feed was added) stay out of Overdue until a parent has gone
-- through them once ("Already done?"). NULL = answered, or a feed from before this existed.
ALTER TABLE homework_feeds ADD COLUMN catch_up_before TEXT;
