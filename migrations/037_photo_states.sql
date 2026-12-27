-- A partition with a door is shown twice: closed and open. How many pictures of this result the client already has.
ALTER TABLE photo_jobs ADD COLUMN IF NOT EXISTS sent_pictures INT NOT NULL DEFAULT 0;
