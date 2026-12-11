# Tool skills: which tool, for which task

The room knows twenty outside tools by description, not by hope. One file per tool in
`agents/skills/` says what it does, when to reach for it, what it needs from the owner,
and how it would actually run. The leader reads all twenty as a short index and picks
the one that fits the task; the agent that gets the task gets that tool's rules with it.

Nothing in this repository holds an API key, and nothing here signs up for an account.
A tool that needs one is marked `needs_key` and stays that way until the owner adds it.

## The four states

| state | meaning |
| --- | --- |
| `ready` | a key or a connection is in place and the room can run it |
| `needs_key` | the tool has an API, and the key is not here |
| `needs_connection` | it has to be driven in a browser with the owner's account, or needs an instance of his |
| `needs_owner_action` | the key works, but only the owner can clear it: accept a model's terms, click an approval |
| `owner_only` | it runs on his own machine (dictation, meeting notes); the room cannot call it |

Two tools are `ready`: Gemini, the model the room already runs on, and Groq's Whisper for
transcription. Every other file says what it needs, and the leader is instructed to say
that in one line rather than claim the tool did something.

## The tools

| id | tool | what it does | runs by | state |
| --- | --- | --- | --- | --- |
| `canva-ai` | Canva AI | finished designs - social posts, posters, decks - with AI generation inside the editor | browser | needs_connection |
| `chatgpt` | ChatGPT | long writing, proposals, planning, and image generation | browser | needs_connection |
| `claude` | Claude | long-context writing, careful analysis and code review | api | needs_key |
| `cursor` | Cursor | an editor with an agent that writes and reviews code inside a repository | api | needs_key |
| `elevenlabs` | ElevenLabs | text to speech and voice work in many languages, Arabic included | api | needs_key |
| `flora` | Flora | a canvas where several image or video generations are chained into one creative workflow | browser | needs_connection |
| `gamma` | Gamma | a presentation generated from an outline or a document | browser | needs_connection |
| `gemini` | Gemini | the room's own model: reading, explaining, analysis, long documents, and images | api | ready |
| `genspark` | Genspark | an agent that researches a site or a topic and returns a structured briefing page | browser | needs_connection |
| `granola` | Granola | meeting and lecture notes: transcript, summary, action items, and questions asked afterwards | none | owner_only |
| `grok` | Grok | xAI's model: very recent information, and image or video generation in the app | api | needs_key |
| `groq-tts` | Groq Orpheus | text to Arabic speech | api | needs_owner_action |
| `groq-whisper` | Groq Whisper | voice note or recording to text, Arabic included | api | ready |
| `hedra` | Hedra | talking-head video: a still image plus audio becomes a lip-synced character video | browser | needs_connection |
| `make` | Make | hosted automation with a visual builder and thousands of app connectors | api | needs_key |
| `n8n` | n8n | self-hosted automation: triggers and steps that run recurring work | api | needs_connection |
| `napkin` | Napkin AI | turns a paragraph or an idea into a diagram, a visual or an infographic | browser | needs_connection |
| `notebooklm` | NotebookLM | grounded answers over the owner's own documents, plus audio overviews | browser | needs_connection |
| `perplexity` | Perplexity | search that answers with sources and citations | api | needs_key |
| `recraft` | Recraft | image generation built for design: illustrations, icons, and raster-to-SVG vector output that stays editable | api | needs_key |
| `tana` | Tana | a structured notes graph: nodes, tags, fields, and queries over them | api | needs_key |
| `wispr-flow` | Wispr Flow | dictation: speech to clean, punctuated text in whatever app he is typing in | none | owner_only |

## How a file looks

    ---
    id: napkin
    name: Napkin AI
    url: https://www.napkin.ai/
    what: turns a paragraph or an idea into a diagram, a visual or an infographic
    use_when: a concept should be shown, not explained
    needs_from_user: the text or the idea, and where the visual will be used
    execution: browser
    status: needs_connection
    api: none public
    ---
    body: how to use it, and what to do while it is not connected

`execution` is `api`, `browser`, `cli` or `none`. `status` is one of the four above.
A file whose id does not match its name, or whose state is not one of the four, is
refused by name at load: a leader reading a half-written skill is worse than a room
that refuses to start.

## How the leader uses it

For every message the leader's prompt carries the index (one line per tool) and three
rules: choose by the task and not by the order, name the chosen tool as
`"skill": "<id>"` in the dispatch, and never claim a tool that is not ready did
something. The chosen skill travels into the task prompt, so the agent knows the
tool's limits and what the owner must provide before it can produce anything.

## Adding a tool

1. Write `agents/skills/<id>.md` with the fields above, and fill the body with what the
   agent needs to know when it is finally connected.
2. Run the suite: `python3 -m unittest discover tests`. The directory test fails if a
   tool is missing a field, claims `ready` without a key, or if a browser tool claims an
   API it does not have.
3. Do not add a key. The file says `needs_key`; connecting it is a separate decision
   the owner makes.

## What is not verified

Whether each of these twenty has a public API today was not checked against every
vendor's current documentation. The files are conservative: a tool is only described as
`api` when that is well established, and everything else is `browser` or `owner_only`.
Before connecting any of them, check the vendor's own docs for that day's terms and
price.

## Checked against the owner's own keys (2026-12-11)

What was actually called, with the smallest request each time, and what came back:

| key | call | result |
| --- | --- | --- |
| Gemini (AI Studio) | `GET /v1beta/models`, then a 5-token `generateContent` | works: `gemini-3.5-flash-lite` answered. `gemini-2.5-flash` is retired for new keys and returns 404 |
| Groq | `GET /openai/v1/models`, then a 5-token completion | works |
| OpenRouter | `GET /api/v1/models` | works: the key is valid and lists 435 models |
| OpenRouter | `POST /chat/completions` on `anthropic/claude-haiku-5.5`, `x-ai/grok-4.5`, `perplexity/sonar` | **402 on all three**: "Insufficient credits. This account never purchased credits" |
| OpenRouter | one `:free` model (`meta/muse-ember-1.1:free`) | works |

The consequence for this room: OpenRouter does not make Claude, Grok or Perplexity usable.
The key authenticates and the key budget shows 100 USD remaining, but that is a spending
limit on the key, not credit on the account - a paid model is refused until the owner buys
credits. Free models on OpenRouter work, but they are not the tools this list is about.

Groq also lists `canopylabs/orpheus-arabic-saudi` (Arabic speech) and `whisper-large-v3-turbo`
(transcription). Those are not ElevenLabs and no skill claims them; they are worth a look
before buying a voice subscription.

### The voice path, checked the same day

| call | result |
| --- | --- |
| `POST /audio/transcriptions` with a 1-second tone | 200, empty text (silence is not an error) |
| `POST /audio/transcriptions` with a real Arabic recording, `language=ar` | 200, "شكرا" |
| `POST /audio/speech` with `canopylabs/orpheus-arabic-saudi` | **400 `model_terms_required`** - the account admin has to accept the model's terms in the Groq console |

So transcription is live today and speech is one click away, with no subscription either
way. The click is the owner's: nothing here accepts terms on his behalf.

**Voice / TTS.** `edge-tts` is the default for Arabic voice: free, no key, and the
tested `ar-EG-ShakirNeural` produced a real 5.59 s MP3 on 2026-12-11. Groq TTS is a
fallback only - it still answers 400 `model_terms_required`, so it is not the base
for voice in the room.
