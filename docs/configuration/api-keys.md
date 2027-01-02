# Named API keys

`--api-key` is the server's own key: whoever has it can use the models and control the server. Named keys are for everyone else. Each
one can use the models and nothing more, and can be revoked alone, without a restart. They need the server's own key; a server without
named keys works as it does with `--api-key` alone.

## Making and revoking keys

[API keys](../console.md#api-keys) in the console's `...` menu lists, makes and revokes them. So do these routes, which take the
server's own key and a JSON body. With `--web-port` they answer on the page's port; a key works on `--port`.

| Route | Body | Answer |
|---|---|---|
| `POST /api/keys/create` | `{"name": "laptop"}`, optionally with a [`priority`](#priority) | `id`, `name`, `created`, `revoked`, `priority` and `key`, the key itself |
| `POST /api/keys/revoke` | `{"id": "key_..."}` | the same without `key`; 404 for an unknown id |
| `GET /api/keys` | | `keys`: every key ever made, without the keys themselves but with their [usage](#usage), and `unavailable`: why none can be made, as a `code` (`no_server_key` or `no_keys_file`) and a `message`, or null |

```bash
curl -s http://127.0.0.1:8080/api/keys/create -H "Authorization: Bearer $ADMIN_KEY" \
     -H 'Content-Type: application/json' -d '{"name": "laptop"}'
```

The server makes the key and shows it in this one answer. A lost key cannot be read back: revoke it and make another. A name has 1 to
64 printable characters and no two active keys share one; up to 256 keys can be active. A revoked key gets a 401 from its next request
on, and a reply already running finishes.

## Priority

A key's `priority`, 0 unless given, is the most urgent [request priority](../running.md#request-priority) it may use: a whole number
from -1000 to 1000, where the lower number goes first. It is set when the key is made.

| Key's `priority` | Request asks for | It runs with |
|---|---|---|
| 0 | nothing, or -5 | 0 |
| 1, such as for background agents | nothing, 0 or -5 | 1 |
| 1 | 3 | 3 |
| -1, such as for a chat app | nothing, -1 or -5 | -1 |
| -1 | 0 | 0 |

- A request that asks for more is not refused: it runs with the key's. The request monitor shows the priority it ran with.
- A request that names none gets the key's, so an app that cannot send `priority` goes first or last by its key.
- The limit is not one on how many requests wait. A key with priority 0 can still send 1000, then 999 and so on, and each passes
  [`max-queue`](models.md#queue-limits), which counts only the requests ahead.
- The server's own key and a server without an API key have no limit: there, any client can ask for any priority.

## What a named key can do

- **Allowed:** chat completions, completions, messages, token counting, responses and its own [stored ones](stored-responses.md), the
  tokenizer and Kobold routes, the model list, `/props` (without the model file's path) and `/v1/answer_now`.
- **Without the reason:** when a model did not start or load, or its engine stopped, a named key reads only that in the model list and in
  the 503. The reason can name files on the server: it is in the answers to the server's own key and in the server window.
- **Refused:** everything else, with a 403 and the code `admin_key_required`: the console and its data, logs, `/metrics`, `/slots`,
  the config, loading and unloading, the keys.

Keys are kept apart. Two keys that send the same session id, `x-client-request-id` or image `uuid` do not meet, and another key's
request is unknown to `/v1/answer_now`. The server's own key can answer now for every request. A [stored response](stored-responses.md)
is found only with the key it was made with, not with the server's own key either. A named key counts as another machine for
[image sources](image-sources.md) wherever it connects from, so it reads no local file unless `--image-dir` allows it.

All keys share the model and its prompt cache: how fast a prompt is read, and the cached tokens in its usage, can show that someone sent
the same beginning before. Plain HTTP carries keys readable on the network; put a TLS proxy in front where that matters.

## Usage

`GET /api/keys` gives each key's `usage`: one entry per model it used, with `requests`, `prompt`, `reused` and `written` tokens,
`prompt_ms`, `decode_ms`, `cost_usd` at that model's prices, and `last`, when the latest of those requests ended. They start with the
model's totals (`since`), are kept in the same file (`totals-file`) and are reset with them. Without one they last until a restart. The totals still count every request, so what the
server's own key used is the total less the named keys. Only this route shows usage per key: `/metrics` and the console's live data name
no key. The request monitor shows the name of the key a request came with.

## The keys file

The keys are kept in `<config>.keys.json` next to the config file, or in `--keys-file FILE`. Without either, none can be made. The file
holds names, dates, priorities and the SHA-256 of each key, and on Linux only its owner can read it; on Windows it has its folder's permissions.

- **One server per file.** It is read at the start. If something else changed it since, making or revoking a key answers 409 until a
  restart, so a key revoked elsewhere never comes back.
- **The start stops** when the file is damaged or can't be read, and when it holds active keys but no `--api-key` is given.
- A change that can't be written answers 500 and changes nothing: a key that was to be revoked still works.
- A change that is answered with 200 is on the disk, so a revoked key stays revoked after a power loss. The server window warns when the
  file's folder can't be synced and that is not certain.
- A server run by another user, such as root, leaves the file to the user who owned it.
