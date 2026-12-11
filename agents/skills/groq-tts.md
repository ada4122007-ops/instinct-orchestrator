---
id: groq-tts
name: Groq Orpheus (Arabic speech)
url: https://console.groq.com/playground?model=canopylabs%2Forpheus-arabic-saudi
what: text to Arabic speech, so a note can be listened to instead of read
use_when: something should be heard in Arabic - a revision note, a narration, a summary for the way to a lecture
needs_from_user: the text, and one click in the Groq console to accept the model's terms
execution: api
status: needs_owner_action
api: Groq OpenAI-compatible /audio/speech with canopylabs/orpheus-arabic-saudi (the existing GROQ_API_KEY)
---

Checked live on 2026-12-11: the call comes back **400 `model_terms_required`** - "the
model requires terms acceptance. Please have the org admin accept the terms". The key is
fine and there is no credit problem; the model is simply not switched on for the account
until someone accepts its terms in the Groq console.

This is the one blocker in the voice path that the room cannot clear for the owner, and
it is a single click. Until then the room writes the script and says the speech step is
waiting on that click. Nothing here signs up for anything.
