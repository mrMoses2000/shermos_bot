-- A partition with a door is shown twice: closed and open. How many pictures of this result the client already has.
ALTER TABLE photo_jobs ADD COLUMN IF NOT EXISTS sent_pictures INT NOT NULL DEFAULT 0;

-- A picture that the client sent belongs to the order it was used for. Older conversations still kept it for the next one.
UPDATE conversation_state SET collected_params = collected_params - '_example'
WHERE collected_params ? '_example' AND collected_params ? '_rendered_order_id';
