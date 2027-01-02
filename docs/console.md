# The web console

The server's address opens the console. The live numbers and the tabs are on [the stats page](running.md#the-stats-page);
this page covers the rest: the top bar, the chat, Salty, the Benchmark, the Share card, pricing and totals, the API keys, the Models
page and the Requests page. With `--web-port`, the console and both pages answer on the page's own port, not the API's
([its own port](running.md#the-page-on-its-own-port---web-port)).

## The top bar

From the left: the version, the three pages (Console, Models and Requests, with a count of the requests running), the model control, then
the icons: Chat, Share, the cogwheel and the `...` menu.

- **The model control** names the model, with its state as the colour of its outline; its menu lists every configured model with a power icon (load or
  unload) and, on a base model's row, a sleep icon ([start-up](running.md#start-up)). Adapter rows show an `adapter` label in
  place of the power and sleep icons: they share their base model's engine. Each row has a facts line, the context, the cards and an icon
  for image or video input, with the KV type and slots in its tooltip; click the name to copy it. Unload and Sleep are off, with
  the reason, while the model has a request running or queued. With several loaded, the control counts them.
  A yellow line names the settings the config file has [changed](#what-is-not-in-use-yet) and the model does not run with yet.
- **The cogwheel** opens the [config editor](#the-config-editor). A yellow arrow beside it says that the config file sets something
  the server does not run with, or has an error; it goes with a [reload](#reloading-a-model) or a restart, or when the file is changed back.
- **`...`:** the server's address, with a copy button, [API keys](#api-keys), Show Salty (he stands in the [chat](#salty)), and the language, one of the
  console's languages. The choice changes every label, the chat's included, and nothing the model reads.
- **The API key:** a server started with `api-key` shows a lock screen until the key is pasted; the console keeps it for the
  browser tab and sends it in the `Authorization` header, never in the address. A [named key](configuration/api-keys.md) can't open the
  console, and the lock screen says so.

The footer has the totals (below) and a heart that opens Support Basalt: the project's sponsorship links, and a community
benchmark run as the way to help without money. It never opens by itself.

## The chat

Chat in the top bar opens a drawer on the right, a test bench for the loaded model: one conversation, streamed from
`POST /v1/chat/completions`. Enter sends, Shift+Enter starts a new line, Stop ends a reply, `+` starts a new chat and Escape
closes the drawer. The conversation and both toggles are kept for the browser tab, so a reload keeps them and a new tab starts
fresh; a conversation over the few megabytes a browser keeps says so, and a reload then loses its newest messages, unless it is
a saved chat: that one is read back from there, without Salty's tool calls and cards. To keep chats for longer, turn on
[saved chats](#saved-chats). While the page is locked for want of an API key, the drawer is hidden.

- **Thinking on or off:** sends `enable_thinking` to the chat template; off also sends `reasoning_effort: "none"`. A reply's
  thinking folds into a Thinking row above the answer.
- **Salty on or off:** the console's assistant (below). Off, a request carries no system message and no tools, only the
  conversation's user and assistant text.
- **Priority:** its requests carry `priority: -1`, so a message goes ahead of other programs' waiting requests and may use a slot
  [kept for urgent ones](running.md#request-priority). The Benchmark tab's requests carry none.
- **Reply statistics:** when the server reports the prompt size, the line under the reply shows input and output tokens
  for the last request, alongside the generation rate and time to first token.
- **Pictures:** for a model that reads images, attach them with the button in the message field, paste them or drop them on the
  chat. At most 8 go in a message, from files of at most 32 MiB each, in any bitmap format the browser can decode (SVG is not
  taken). The browser scales each down to 2048 pixels on its long side and writes it again as PNG (from a PNG) or JPEG, so the
  file's metadata, such as where a photo was taken, is not sent. Every picture in the chat goes along with each message as a
  `data:` URL ([image sources](configuration/image-sources.md)), so a long chat of them can reach `max-payload-mib`.
- **Removing a sent picture:** each one has a remove button. The model then gets `[image omitted: removed from the chat]` in its
  place. This is also the way on when the server refuses a picture, which every later message would send again.
- **A model without image input:** the button is dim and says so ([`vision`](configuration/index.md#vision) turns image input on
  for a model that has it). Pictures already in the chat stay on screen, and the model gets
  `[image omitted: this model reads no images]` for each.
- **Pictures and a reload:** they are in the page's memory only. A reload keeps the text, lists the pictures it lost by name and
  tells the model that they are gone.
- **The context meter:** `~used / context`, a rough estimate from the characters of the conversation, the draft and, with
  Salty on, his prompt and tools. Characters say nothing about a picture, so a chat with pictures shows at least the tokens of the
  last reply that got them, as the server counted them, and a `+` while there are pictures no reply has counted yet.
- **Several models loaded:** the header is a menu of them. The chat talks to the one picked while it stays loaded, else the
  first one loaded and awake; an asleep model wakes for the request, and a model parked in RAM is not offered.
- Each reply ends with its tokens, decode rate and time to first token. One cut off at its token limit, or by a connection
  that ended early, says so under its text.

### Saved chats

The clock icon in the chat's header opens the saved chats in the conversation's place. Saving is off until you turn on **Keep
chats in this browser** there; that also saves the chat on screen. From then on a chat is saved with each message you send and
each reply that ends.

- **Where they are:** in the browser's own storage (IndexedDB) for the console's address and port, never on the server. Another
  browser, or the console opened under another name or port, has its own list. Clearing the site's data deletes them, and a browser
  short of space may too: it is no backup.
- **Who can read them:** they are not encrypted. Anyone who uses the browser profile can, and so can any other program served later
  at the same address and port. The API key is not stored with them.
- **What is saved:** your messages, the answers and their thinking, and the reply statistics. Of a picture only its name stays, and
  the model is told that it is gone, as after a reload. Salty's tool calls, their results and his config cards are left out: they
  quote the config file and the command line. His answers stay, with what they quote.
- **Open, search, delete:** a click opens a chat, which goes on where it ended. When the chat on screen is not saved, opening
  another takes a second press. The search looks through the messages and the pictures' names, whatever the case and the accents.
  Deleting one chat, or all, takes a second press within four seconds. A deleted chat too long for the tab does not survive a
  reload.
- **Turning it off** stops the saving at once and asks whether to delete what is stored, or says so when that can't be read.
- **One chat in two tabs:** the tab that saves second keeps its version as a second chat, and says so. A chat deleted while it is
  open in a tab stays deleted; what is added to it there is not saved.
- **Markdown:** the download icon writes one `.md` file, each message in a fenced block as it was typed or generated, so nothing in
  a message acts as Markdown or HTML of the file.
- **When it can't save:** a full storage, or a browser that allows none, is named under the message field and in the list, and the
  chat goes on unsaved; nothing is deleted to make room. A damaged chat is listed as unreadable and can only be deleted. Chats
  stored by a newer Basalt are left as they are.

## Salty

Salty is the assistant built into the console: a little basalt wizard, a hexagonal stone with lava in its cracks, a
rune-banded hat and a crystal staff, who reads the running server and these docs before he answers.
His greeting calls him a Hexpert: a wizard's expert in hexes, and in hexagons, the shape basalt columns cool into. Ask him why a model is slow, which settings fit your cards, which KV type buys a longer context, or what a flag does.

He runs on the loaded model itself, so he is as good as that model is at calling tools. He has four, and none of them
writes anything:

- **`live_state`:** the server as the console sees it now. The version and commit; each GPU with its VRAM used and how much
  of it is experts and KV cache; every configured model with its status (loaded, asleep, parked in RAM, unloaded, failed), its
  cards, context, slots and own decode rate; the model the chat talks to; the shown model's context and slots, recent and best
  decode and prefill, the last prompt and its cache hit, and where the last request's expert lookups were served (VRAM, a
  peer card, CPU and RAM, the SSD); the last Benchmark run in this tab; and the `--config` file as written and the command line,
  with the value of every secret hidden (`GET /api/salty/config`), the machine's cards, in use or not, and the model files beside yours that the config does not use.
- **`search_docs`:** the best-matching sections of `docs/` for a query, each with a short snippet (`GET /api/docs/search?q=`). A
  section needs one of the words; one that matches more of them, or matches in its heading or file name, ranks first.
- **`read_doc`:** one page, or the section under one heading (`GET /api/docs/read?path=&section=`); a long one is cut.
- **`suggest_config`:** a change to one block of the config file, a model entry, `engine` or `server`, shown to you as a card
  ([below](#changing-the-config)).

His prompt has him check `live_state` before he answers about this server, its model or its speed, and search the docs before
he explains a feature or suggests a setting, never from memory. A config change comes as a card, never as JSON in the
answer. If the tools do not show it, he says he
does not know.

What he does not do: apply a change, load or unload a model, read the console log, or see other requests' text. He suggests;
you apply.

He gets a fixed number of rounds of tool calls per question, and calls several tools in a round when he can. After the last
round the request offers no tools and asks him to answer from what he has; a call he still writes is shown as text. His tool
calls fold into a Worked row above the answer, each with its argument and, opened, its result.

With Salty on, the header reads `Salty on · ~N tokens`: what his prompt and tools add to every request. He needs the `docs/`
folder the server ships beside `serve/`; without it his toggle is off and says why.

He stands on the chat's message field and shows what goes on there: thinking, reading the docs, writing, a change that waits for Apply.
In an empty chat with Salty on he has a tip in a bubble, the next one on a click. Drag him to another place; right click or hold him to
hide him, and Show Salty in the `...` menu brings him back.

### Changing the config

Ask for a change ("use both cards", "give Mistral more context") and the answer ends with a card, one per
block: the settings that change, old and new, and Apply. Its tooltip names the model, or the `engine` or `server` block, it
is for, and Salty says it in his answer. Apply opens the change in the [config editor](#the-config-editor), marked in its place in
the file, and nothing is written until you press Save there.

- **What Save does:** the server makes the edit in the file itself, so comments, order and formatting stay, after the checks a
  start makes. If the file changed since the card was drawn, the card and the editor show the change against the new file and wait for another press.
- **When it takes effect:** a model's settings when you [reload the model](#reloading-a-model), those of the whole server at its next
  start. Saving alone changes nothing that runs, and unloading, loading, sleeping or waking a model keeps its settings. A flag on the command line wins over the file, and the card says so.
- **Going back:** the file from before is kept beside it as `basalt_config.prev.json` (the config's name with `.prev.json`), with the
  same permissions. Several changes in a row keep the version from before the first of them, and an edit you make by hand in
  between is what the next change keeps. Once every model has loaded with the file, that version counts as before. If the server does not start with a change, put that file back.
- **What can change:** every setting of a model or of `engine`, the models themselves (add one, from the model files beside
  yours or a path you give; rename, move to another file, remove) and the ordinary `server` settings. A value has to be of the
  setting's kind, a card has to be one the machine has, and a wrong name is answered with the closest real one.
- **What Salty can't change:** who may use the server (API keys, hosts, CORS, image access), programs, files that get written
  over, and debug or diagnostic flags: the flags marked `by_hand` in `data/flags.toml`. He tells you where to set those
  yourself. An API key's value is hidden from him too.
- **Who can apply a change:** the server's own page only. With an [API key](configuration/index.md#server), whoever has the key. **Without one,
  everybody on the same private network can change these settings**, from a browser that opens the server by its address or a
  name it answers to. From a public address or through a reverse proxy the card shows the lines to paste instead. A proxy, a
  port forward or a container network that hides the real client makes a visitor from the internet look like one of the
  network: give a server that is reachable from outside an API key.
- **No config file, or one the server cannot write:** the card shows what to add to the command line or the file.

The page calls `POST /api/salty/propose` (`target`, `changes` or `remove`; writes nothing) and `POST /api/salty/save` (the same and the
`revision` the proposal named; 409 when the file is another one by now).

## The config editor

The cogwheel in the top bar opens the server's `--config` file as text, over the console. A change is marked where it is made: the
new line with a `+`, the old one dim above it. Save writes the file, and the line beside it says how
things stand. The X, Escape or a click outside closes the editor, after a question when there is an unsaved edit.

- **Checks while you type:** the ones a start makes, each with its line, and the closest real name for an unknown key. The editor
  also flags a repeated key in a block or at the top of the file, such as a second `models` list. Key names complete as you type
  them. Save is off while something is wrong.
- **Salty's changes:** Apply on his card opens the file with his lines marked, beside the chat where the window has room for both.
  Save writes them. Closing leaves the file as it is and the card in the chat. With an unsaved edit in the editor his change is
  put on that, and Save writes both.
- **The file changed meanwhile:** an unsaved edit is put on the new file. Where both changed the same lines, you pick which to
  keep. A save never writes over a file you have not seen.
- **Saving:** the file from before is kept as `basalt_config.prev.json`, by the same rule as [above](#changing-the-config), and the
  new one is used after a reload or a restart. A save that changes nothing for the running server says so.
- **Who can edit:** whoever can apply Salty's changes. What Salty can't change, the flags marked `by_hand` in
  `data/flags.toml`, changes only in a browser on the server's own machine: who may use the server, programs, files that get
  written over, debug and diagnostic flags. A browser that may not edit sees the settings without the comments. A value that
  may be a secret shows as dots, and a save keeps it.
- **On a phone** the editor shows the file and applies Salty's changes; typing needs a wider screen.

The page calls `POST /api/config/read`, `check`, `merge`, `save` and [`reload`](configuration/models.md#reloading-a-model), all only from the server's own page.

### What is not in use yet

After a change, saved here or made on disk, the editor lists under the file each model that runs with other settings than the
file gives, and which ones, by name. `Whole server` holds the settings no single model has: those of `server`, and `models` or
`alias` when a model was added, removed or renamed. An adapter entry's settings stand with its base model as `ALIAS.KEY`.

- **Not listed:** comments, the order of keys, and a setting the command line or the model's own entry wins over.
- **A new `engine` flag** is listed for every model, also for one that does not have it: the engine says so only at a reload or the next start.
- **A file with an error**, one the next start would refuse, is reported as that, with no list. A model file that is not there counts.

The arrow and the yellow line show only in a browser that may edit the config; [`GET /v1/status`](configuration/models.md#settings-changed-since-the-start)
gives the same names to every client that may call it.

### Reloading a model

Reload, on a model's row in that list, gives it its settings from the file without a restart of the server. The line at the bottom says where it is:

- **It waits** for the model's running replies, ten minutes at most, and Cancel stops it until then. New requests for the model wait
  and go on with the new settings; other models serve as before.
- **It loads** the model again, so conversations kept in memory are read anew. A model that is not loaded just uses the settings at its next load.
- **When the new settings do not load,** the model runs with the old ones again and the editor shows the error. The file keeps your
  change, so the next restart uses it and may not start. `Put the previous settings back` opens the version from before your saves as an
  edit, and Save writes it.

Closing the editor or the page does not stop a reload. Whoever may save the file may reload, also on a phone.
[The steps and the limits](configuration/models.md#reloading-a-model).

## Will it fit?

At the foot of the model menu: the engine's estimate of a start before anything is loaded. Pick a model of the config file, or a
pack in the same folders that the file does not use, a context and a KV type, and press Check. The answer says whether the model
fits on the GPU, starts there and moves experts to RAM as the context fills, starts with part of it in RAM, or does not start, and
why; what goes on each card and in RAM; and for every KV type the largest context that starts and the largest that stays on the GPU. A click on a context fills the fields.

- **What is estimated** is the start the file and the command line ask for, with your context and KV type in the place of theirs.
  It is the engine's [`--gpu-plan`](configuration/gpus.md#what-fits-the-plans-memory-section): no weight is read.
  The KV type field starts on the one that is set, if any; a shared one that the model does not have is left out, as at a start.
- **System RAM** is the most the start can take: experts that are on the GPU may need no copy in RAM.
- **What the start would end** counts as free: the model itself, if it is loaded, and the models the server ends to load it, which with
  the default `max-loaded-models` of `1` is every other one. With more, a model on other cards
  [stays loaded](configuration/models.md#several-models-loaded-at-once); with a [model cache](configuration/models.md#parking-models-in-ram)
  one that ends may be parked, which frees its VRAM but not its RAM. The page names both, and that memory is not counted as free.
  Where the system does not tell how much VRAM or RAM they hold (a container, Windows, card names in `CUDA_VISIBLE_DEVICES`), the page says
  that it is not counted: unload the model for a better estimate.
- **The server is held meanwhile,** as the engine opens every chosen card. New requests wait until the answer is there, a minute for
  all of it at most, and closing the window ends it. While a request runs, or a model loads, sleeps, reloads or unloads, the check is refused.
- **Use these settings** opens the change in the [config editor](#the-config-editor); nothing is written until you press Save. It
  is off where the command line sets another value, which would win over the file.
- **Can't be checked:** a model or GPU mode the engine has no dry run for, with its reason. `gpu-mode pool` is refused.

Whoever can save the config can run it. The page calls `POST /api/fit`: `{}` lists the choices, `{"model": NAME}` or `{"pack": FILE}` with
`context` and `kv` gives the engine's answer.

## Auto-tune

Also at the foot of the model menu: `basalt-bench` measures a few drafting settings of one model of the config file on this machine,
`spec` 0, 4 and 12 and `suffix-draft` 0 and 6, as far as the model has them and the command line does not set them. The fastest is
suggested, and Review change opens it in the [config editor](#the-config-editor): nothing is written until you press Save, and Reload then applies it.

- **How it is measured:** each setting runs twice, in mirrored order, the current settings first and last, every time with a fresh
  engine and the entry's other settings. The fastest and the current settings run a third time. The table shows every run. If the
  runs so far show that all of them would not fit in the hour, it ends at once and says so.
- **When a setting counts as faster:** conversation has to gain 12%, structured JSON 5% or prose 10%, with no test slower by as much.
  Ten equal runs on an RTX 5090 (Qwen4-35B-A3B, 400 W) differed by up to 11%, 3% and 6%, and one lost a quarter of its prose speed
  to a stall, so one slow run never decides. A gain on one kind of text is named as that: on that card `spec` 12 made structured
  JSON a third faster and left the other two alone. A setting that gains on one and loses on another is named, not suggested.
- **Experts:** those ten runs had every expert pinned in VRAM. An auto-tune runs your entry as it is, and `spec` changes how much VRAM is
  left for experts, so a model with experts in RAM may vary by more than these limits, and a gain may come from the placement. The
  table shows the experts in VRAM and on the SSD where they differ between the runs.
- **The server is held meanwhile,** 5 to 10 minutes with a model that loads in seconds, an hour at most. Everything loaded is ended, parked
  models too, and what was loaded is loaded again before the waiting requests go on. It does not start while a request runs or the
  server is paused. Closing the page does not stop it; Stop does, and so does the end of the server.
- **Not touched:** the learned expert profile (`expert-profile-save`), conversations on disk, totals and the results of Benchmark.
- **Not tuned:** `gpu-mode pool`, and a server without `basalt-bench` beside its engine. Without a `max-context` in the config the
  benchmark takes a small one, so more experts may fit in VRAM than when serving.

Whoever can save the config can start, stop and read it. The page calls `POST /api/tune`: `{"model": NAME}` starts, `{"stop": true}` stops, and
`{}` lists the models and the run under way or the last one, which stays until the server ends. Once the model's entry in the config has
changed, the page says so and no longer offers the change.

## Benchmark

Share, then Benchmark, measures the loaded model's decode and prefill speed: fixed prompts, run once, with thinking off.

| Fixture | Prompt | Output |
| --- | --- | --- |
| Conversation | a technical explanation | decode rate, sampled |
| Structured JSON | a long JSON array | decode rate, greedy |
| Prose | an essay | decode rate, sampled |
| Prefill | a long fixed prompt and one question | the prompt read rate; the reply is a few tokens |

The order is fixed: the drafter's proposal width carries over from one request to the next, so a single fixture or another
order does not compare. The prefill prompt starts with a fresh nonce, so the prompt cache never serves it. The run needs an
idle server. A generation row reports decode tokens a second and, with a drafter, the acceptance and the tokens per
verify pass; rates come from the server's `timings`, else from the wall clock, and the panel says so.

It is one pass, a quick look at this machine. A number to publish comes from `basalt-bench`
([community runs](community.md)). The latest result stays with the tab; Salty's `live_state` includes it.

### Benchmark history

The server keeps each finished run, and the line under the result card says how it compares with the last run of another build.
History, on the card and in the Benchmark panel, lists the runs with one sentence on the newest: decode (the geometric mean of
its three rows) and prefill, in percent. It states the difference, never a cause. Each run is a single pass and speeds vary from
run to run, so run it again before you trust a difference.

- **What is compared:** runs with the same setup and the same benchmark prompts. The setup is the model file (name and size), the
  cards, the engine settings as you wrote them in the config and on the command line, `gpu`, `gpu-mode`, `gpu-share`, `vision`,
  `max-running`, `more-samplers`, the sampling defaults, and the VRAM reserve when `POST /v1/vram` has changed it since the
  start. A default that changes with an update is part of the build. With other settings the page says so and gives no
  percentage; the older figures stay in the list.
- **What is not:** a run during which this server handled other requests, one without the server's `timings`, and one of an
  unknown build. Another program on the machine is not noticed. A changed power limit or driver is named beside the figures.
- **What is kept:** the time, the build, a hash of the setup, the cards with their power limits and driver, the KV type, slots
  and context, and the figures; no prompt, answer or key. The newest 200 runs of each model stay.
- **Where:** beside the [totals file](#pricing-and-totals), as `<config>.totals.bench.jsonl`, or `<config>.totals.<model>.bench.jsonl` with
  several models; a `totals-file` name that does not end in `.json` stays whole (`run.a.bench.jsonl`). With `totals-file`
  set to `none`, or no config and no `totals-file`, the runs last until the server stops, and the page says so. To clear the history, stop the server and delete the file; Reset totals leaves it.
- **A damaged file:** lines that do not read are left out with a warning, and the file as it was is kept as `.bench.bad.jsonl`, a later
  one as `.bench.bad2.jsonl` and so on. What a newer build added to a run is not damage: the run stays without it. A file that
  cannot be read is left alone. After a failed write the next run tries again and writes the missed ones too.

The page calls `GET /api/bench?model=` and `POST /api/bench` (`model`, `rev`, `took_s`, `rows`); the POST only from the server's own page.

### Speeds by day

Speeds by day, under the totals in the Stats tab, shows how fast this server's finished requests were on each day: two charts,
decode and prefill, and the same figures as a list. Each day has its average (all tokens over all their time), the range from its
slowest to its fastest request and how many requests there were. The charts cover the 30 days up to the newest one, and the list
every day kept, so a day counted while the clock was wrong does not squeeze the others together.

**How much these figures vary from day to day by themselves has not been measured on real hardware.** They also depend on what was
asked, such as how well the drafter guesses the text. So the page gives no percentage, warning or verdict; to check an
update, run the [Benchmark](#benchmark) before and after it.

- **Which requests count:** the ones that ended by themselves or at their token limit, with at least 256 output tokens for decode and
  4,096 newly read prompt tokens for prefill. The Benchmark's own requests count too, and an adapter's count with its base model.
- **What is kept apart:** the build, the setup (as the Benchmark history defines it), the prompt size (under 8,192 tokens, 8,192 to
  32,767, more) and whether another request ran on this server at any time meanwhile, of any model. The two menus pick the size and
  that; the chart draws one line per setup and a dashed line on the first day of another build. Another server or program on the
  machine is not noticed, and a changed power limit or driver is not recorded.
- **The day** is the one the request ended on, by the server's local clock. The times are the engine's own durations, so a clock change or
  correction never changes a speed.
- **What is kept:** the day, the build, a hash of the setup, the two groups and the sums: requests, tokens, time, slowest and fastest.
  No prompt, answer, key or client. The newest 400 days with requests stay, and at most 24 rows of a day, the last ones used.
- **Where:** beside the totals file as `<config>.totals.speeds.jsonl`, or `<config>.totals.<model>.speeds.jsonl` with several models,
  with an empty `.speeds.lock`. Without a totals file the days last until the server stops. To clear them, stop the server and delete the file.
- **The cards' names** are part of the setup. While the driver does not give them, requests are kept under a setup of their own.
- **When it is written:** every 10 minutes while there is something new, when the page opens it, and at shutdown, never by a request; a crash
  loses at most the last 10 minutes. Servers that share the file each add to what is there. A failed write warns once and
  is tried again with the next one; meanwhile the page shows the stored days with the new figures, and says that these are not saved.
  Damaged lines are left out, with the file as it was kept as `.speeds.bad.jsonl`.

The page calls `GET /api/speeds?model=`.

## Share card

Share in the top bar draws a share card, a PNG to post, of two kinds:

- **Best this session:** the best decode and best prefill since the server started, with the model, cards, CPU and engine
  build. It needs a loaded model with a measured speed.
- **Bench:** the Benchmark's results, with Run again.

Switch style flips a card to Salty's look, a trading card in one of his poses; he moves on screen and stands still in the image. Copy image needs HTTPS or `localhost`;
Download works anywhere. The card is always in English, whatever the console's language.

## Pricing and totals

The footer counts the work done: requests, prompt tokens and output tokens, and with prices set, what an API would have
charged for it. Its tooltip splits the prompt tokens into new and reused (from cache) and gives the time spent reading and
generating. A click opens Pricing and totals: type the API prices to compare against, in US dollars per million tokens
(input, output, and optionally cache write and cache hit), and the dialog shows the dollar figure as you type. Save keeps them.

The figure is new prompt tokens at the cache-write price, reused ones at the cache-hit price and output tokens at the output
price; an empty cache price charges like input, as an API without prompt caching would. It counts this server's tokens, so it
is what the same work would have cost at those prices, not a bill: roughly the money running it here saved against that API,
before the cost of the hardware and its power.

The counts and prices are kept in a totals file beside the config (with several models, one per model), so they survive
a restart; with no config file and no `totals-file` they last until the server stops. Reset totals starts the count fresh and keeps the old file
as `.prev.json`. The same prices can be set at start, where the command line wins over the saved ones, or changed with
`POST /api/pricing`. See the `cost-*` and `totals-*` [settings](configuration/index.md).

The pricing dialog keeps the model shown when you opened it, even if another model starts serving requests.
For `POST /api/pricing` and `POST /api/totals-reset`, the optional `model` field names the configured model whose
totals to change. Omitting it selects the model shown when the server handles the request.

If access to the totals file is denied, the server warns once and tries again after each completed request.
The next successful save includes the counts accumulated while the file was unavailable.

## API keys

API keys in the `...` menu lists the [named keys](configuration/api-keys.md): each one's name, when it was made and last used, and
its requests, tokens and, with prices set, cost on each model. Revoked keys stay in a list of their own, so their use keeps its name.

- **Create key** makes one under the name you type and shows it once, with a copy button. The page forgets it at Done or when the
  dialog closes, and asks first if it was not copied. While a key is being made the dialog stays open. A lost key can't be shown
  again: revoke it and make another.
- **Priority** is the most urgent one the key's requests may have: Urgent (-1) goes ahead of other waiting requests, Background (1)
  behind them. It can't be changed later. The [API](configuration/api-keys.md#priority) takes other numbers too.
- **Revoke** asks with the key's name, then ends that key alone, from its next request on. It can't be undone.
- **Without the server's own key** (`--api-key`), or without a file to keep keys in, the dialog says what the start needs.
- **Last used and the counts** are kept with the model's [totals](#pricing-and-totals) and go back to none when those are reset.

## The Models page

Models in the top bar (`/model-catalog`) lists every model in [models.json](models/models.json) with the packs this machine has for
it, and under them the packs in the same folders that belong to no listed model. A pack the config names loads and unloads from
its row.

- **Download:** the server looks the model's pack up on Hugging Face, then the page shows the file, its size, the folder and the
  space free there, and starts when you confirm. Pause keeps what is there and Resume goes on from it; Cancel drops it. One
  download runs at a time.
- **A download that failed, or that a restart ended:** Download goes on from the partial file as long as the repository still has the
  same file, whatever else changed there. After a failure the page also shows the size of the partial file and can drop it; until then
  the model folder cannot change. When the disk is too full, the message names the partial files in the folder, which can be deleted
  by hand.
- **What is checked:** the size, the hash and the bytes all come from one commit of the repository. The file gets its name only
  when its SHA-256 is the one Hugging Face publishes for it; bytes that do not match are dropped. A file without a
  published hash is not downloaded, and the page says so; neither is a pack with a part missing in its repository. A download
  that would not fit the disk does not start.
- **While a pack downloads,** its bytes are in `NAME.basalt.part`, and `NAME.basalt.lock` keeps another Basalt server from writing
  the same pack; neither counts as a pack. A folder whose file system has no file locks takes no download.
- **Gated repositories:** set `HF_TOKEN` in the server's environment. The token goes to huggingface.co alone, never to the storage it
  redirects to.
- **Add to config:** writes a model entry for the pack, by the rules of [changing the config](#changing-the-config). The server loads
  the pack after its next start.
- **Delete:** after a question that names the file, or every file of a pack in parts, deletes the pack and its entries in the config. A
  loaded model has to be unloaded first.
- **Model folder:** where downloads go, by default the folder of the first pack in the config. The page keeps the choice in
  `serve-settings.json` beside the config.
- **Who can do it:** downloading, deleting and changing the folder work only from the server's own page: with an
  [API key](configuration/index.md#server), for whoever has the key; without one, only in a browser on the server's own machine.
  Others on the private network can see the page and, as with other config changes, add a pack to the config.

The page calls `POST /api/model-catalog/download/check` (`model`), which answers with the `revision` that
`POST /api/model-catalog/download` (`model`, `revision`) needs, and `POST /api/model-catalog/delete` (`path`, and the file's name as `confirm`).

## The Requests page

Requests in the top bar (`/api-monitor`) is the request monitor: the recent API calls, with a count of those running. The list
names a request's [priority](running.md#request-priority) when it is not 0. Pick one to read it:

- **Read:** the conversation as sent, then the thinking, the answer and any tool calls, with a line for its timing (time to
  first token, how much of it went to reading the prompt, the tokens from cache, then the decode rate).
- **Tools:** the tools the request offered, with their parameters.
- **Request:** the body as it arrived.
- **Response:** the JSON body the server replied with; a streamed reply has one only if it failed, and its text is under Read.

Keys: `j`/`k` or the arrows step through the list, the number keys pick the view, `c` copies it, `/` filters by id, path or model.
All, Active and Errors filter the list. The server keeps each model's recent requests in memory until it restarts, long
fields cut; Clear all empties it.

While Mistral 5 is writing a tool call, `GET /api/monitor?id=…` can include a `pending_tool_call` in the active request's
details. It shows the tool `name` (up to 240 characters) and the last 2,048 characters of `arguments`. When `truncated`
is true, the beginning of the arguments is missing. This text is **unvalidated** (`unvalidated: true`) and may be
incomplete or rejected. Never execute it. The preview disappears when the call ends and stays out of the request
list, history and client streams. Only validated calls enter `tool_calls`.
