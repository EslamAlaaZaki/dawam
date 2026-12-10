# Redis for the Assistant's live events

The maintainer decided (#739) that an Assistant answer runs in the background, in a thread the app process owns, and streams its events through Redis. Reloading the page, switching conversations or closing the tab no longer stops an answer.

**Why not in the request.** The answer used to run inside `POST …/messages`. When the browser disconnected, the run was marked `cancelled`, so the panel had to lock New, switching and Delete while it answered. An answer that outlives its request needs somewhere for the events to wait until a page (a reload, a second tab, another member of a shared conversation) reads them.

**Why Redis.** A Redis Stream per conversation is exactly that: the runner appends each event (`XADD`), and any number of readers replay it (`XRANGE`) and then follow it (`XREAD BLOCK`). Several app processes share it, and a key with a TTL makes a heartbeat. PostgreSQL `LISTEN/NOTIFY` can't replay what a late reader missed, and writing every text delta to a table would add load to the metadata database for data that is thrown away seconds later. The job worker was not used: it runs one job at a time and polls, while a chat answer must start at once and many run in parallel.

**What lives there.** Only what is live: the events of each conversation's current answer (`started`, `text`, `reasoning`, `step`, `tool`, `done`), which expire a few seconds after `done`, and one heartbeat key per running answer, renewed while it runs. Reasoning is never saved anywhere else, as before. Nothing in Redis needs a backup.

**The database stays the source of truth.** The run's row says whether an answer is running. A finished answer is saved to the database first, and only then is `done` published. A `running` run whose heartbeat is gone was lost with its process: it is closed as `failed` (`interrupted`), keeping the text it had streamed, at startup and whenever its conversation is read or sent to. That is safe with several app processes, and a conversation is never stuck on `run_in_progress`. After this change `cancelled` only means Stop was pressed or the conversation was deleted.

**Cost.** One more service in every installation (`redis` in the Compose files, `DAWAM_REDIS_URL` otherwise). Only `app` uses it; the worker does not.
