---
id: make
name: Make
url: https://www.make.com/
what: hosted automation with a visual builder and thousands of app connectors
use_when: two services must talk to each other and neither has a reason to be coded
needs_from_user: the two services, the mapping between them, and who owns the account
execution: api
status: needs_key
api: Make API token
---

Marked `needs_key`. Hosted, so no server to keep alive - the opposite trade from n8n.

Pick Make when the account already exists and the connectors are the point; pick n8n
when the data must not leave his own machine.
