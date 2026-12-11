---
id: groq-whisper
name: Groq Whisper (speech to text)
url: https://console.groq.com/docs/speech-to-text
what: turns a voice note or a recording into text, Arabic included
use_when: the owner sends a voice note, a lecture recording or a call and wants text, notes or a summary out of it
needs_from_user: the audio file itself, and the language when it is not Arabic
execution: api
status: ready
api: Groq OpenAI-compatible /audio/transcriptions with whisper-large-v3-turbo (the existing GROQ_API_KEY)
---

Checked live on 2026-12-11: an Arabic recording came back as "شكرا" - one call, no
credit, free tier. This is the room's transcription path, and it is the cheapest way
to get from a voice note to something that can be summarised.

Send the file as multipart with `language=ar` when it is Arabic; leave the language out
and the model guesses, which is worse on short clips. A one-second tone returns an empty
string, not an error, so an empty transcript means silence rather than a broken key.
