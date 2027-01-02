# Stored responses

`/v1/responses` keeps nothing by default: a client sends the whole conversation each time, and `previous_response_id` is refused with
a 400. Start the server with `--responses-store-mib N` and it keeps replies in up to N MiB of RAM, so an app can send only the new
input and the id of the reply it follows.

```bash
curl -s http://127.0.0.1:8080/v1/responses -H 'Content-Type: application/json' \
     -d '{"model": "basalt", "input": "My name is Ada."}'                       # "id": "resp_..."
curl -s http://127.0.0.1:8080/v1/responses -H 'Content-Type: application/json' \
     -d '{"model": "basalt", "previous_response_id": "resp_...", "input": "What is my name?"}'
```

| Route | Answer |
|---|---|
| `POST /v1/responses` with `previous_response_id` | the next reply; 400 `previous_response_not_found` for an id that is not there |
| `GET /v1/responses/{id}` | the reply as it was returned; 404 `not_found` |
| `DELETE /v1/responses/{id}` | `{"id": ..., "object": "response", "deleted": true}`; 404 `not_found` |

## What is stored

- **Every finished reply**, streamed or not, also one that `max_output_tokens` cut off. A failed or cancelled reply is not.
- **Not with `"store": false`.** Such a request can still continue a stored reply; its own id cannot be continued.
- **The reply says so.** Its `store` is true when it was kept. A reply that did not fit ends with `store: false`.
- **The whole reply**, with the `instructions`, `tools` and `metadata` it echoes, and the request's input. All of it counts towards
  the budget, on every turn.
- **Only input and output items go on.** The next turn does not take over `instructions`, `tools` or the sampling fields: send them
  each time. A tool call that was cut off is left out when the conversation goes on.
- An image given by `uuid` is stored with its data. A URL or a file path is stored as sent, read again on each turn, and must be
  allowed for the connection that continues. See [image sources](image-sources.md).

The model reads the same prompt as if the client had sent the whole conversation, so the prompt cache works as before. A conversation
can go on with another model of the same server.

## Who can read a reply

With an API key, a reply belongs to the key its request came with. Any other key, the server's own key included, gets the same answer
as for an id that never existed, for reading, continuing and deleting. People who share a key share its replies. A revoked
[named key](api-keys.md) can no longer reach its own. The server's owner
still sees recent requests in the console's request monitor, which shows what each one sent and not the conversation it continues.

Without an API key, whoever knows an id can use it. Ids are random and no route lists them, but each is also the reply's
`X-Request-Id`, which a proxy may log.

## Limits

- **Memory:** `responses-store-mib` is for all keys and models together and counts the JSON text. The least recently used replies go
  first, and the last turns of a conversation before its first. A conversation that is larger than the whole budget is not kept
  further; the server window says so the first time.
- **Time:** a reply goes an hour after it was stored or last continued, from memory too. Continuing renews the whole
  conversation; reading does not.
- **Length:** a stored conversation with its new input may be as large as one request (`max-payload-mib`); over it the answer is a 413.
- **At once:** the stored conversations of all open requests, waiting ones included, and the replies being read may together be as large
  as one request (`max-payload-mib`). One more is a 429 with `Retry-After`; a single one always fits.
- **Deleting** a reply also ends the turns after it: they can be read but not continued. One still running is then not stored.
- **Restart:** everything is in memory only and gone when the server stops. Nothing is written to disk.

After a `previous_response_not_found`, send the whole conversation in `input`.

`conversation`, `background`, `item_reference`, `POST .../cancel` and `GET .../input_items` are not supported.
