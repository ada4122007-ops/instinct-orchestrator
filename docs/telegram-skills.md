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
| `owner_only` | it runs on his own machine (dictation, meeting notes); the room cannot call it |

Today exactly one tool is `ready`: Gemini, the model the room already runs on. Every
other file says what it needs, and the leader is instructed to say that in one line
rather than claim the tool did something.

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
