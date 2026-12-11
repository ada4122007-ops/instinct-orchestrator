---
id: perplexity
name: Perplexity
url: https://www.perplexity.ai/
what: search that answers with sources and citations
use_when: a fact has to be current and cited - a price, a policy, a paper, a date - rather than recalled
needs_from_user: the question, and how strict the sources must be
execution: api
status: needs_key
api: Perplexity API key (Sonar)
---

Marked `needs_key`. The room's own researcher already searches the web and cites
links, so this is an upgrade for citation-heavy work, not a requirement.

Checked through OpenRouter on 2026-12-11: `perplexity/sonar` is listed, but the call
returns **402 insufficient credits**. The status stays `needs_key`.


A medical or legal fact that will be acted on is exactly when the difference between
"the model remembers" and "the source says" matters.
