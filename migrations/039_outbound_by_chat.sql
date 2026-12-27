-- The list of conversations looks up the messages to every client.
CREATE INDEX IF NOT EXISTS idx_outbound_events_chat_created ON outbound_events (chat_id, created_at DESC);
