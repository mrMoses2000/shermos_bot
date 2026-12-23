-- The model now reads the whole dialogue. Old short summaries would hide messages that are still in chat_messages.
UPDATE conversation_memory SET summary_text = '', summarized_until_message_id = 0;
